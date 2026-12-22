"""Serial loopback-only evaluation. Checkpoints contain no document or model text."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import time
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path

from evaluate_raw import fixed_subset
from notice_cases import NOTICE_SEED, notice_cases
from synthetic import SEED
from transfer_cases import TRANSFER_SEED, transfer_cases

from yomotsusaka.eval.mail_quality import Candidate, Case, Role, evaluate, private_only
from yomotsusaka.inference_backend import InferenceBackendError
from yomotsusaka.local_mail import (
    CANDIDATE_TOKENS,
    TODO_TOKENS,
    LocalMailProposer,
    MailHold,
    extract_todo,
)
from yomotsusaka.ollama_backend import MUSE, OPTIONS, Model, OllamaBackend
from yomotsusaka.schemas import EntityKind, Todo

ROOT = Path(__file__).resolve().parents[2]
MODELS = {
    "muse": MUSE,
    "gemma": Model(
        "gemma4:26b",
        "5571076f3d70050487b26b341705799e0ab29b808164f90d20d4cf84f699d251",
    ),
}
INPUTS = {
    "notices": "242d8c16d74b4d51430be9660660f80abb8ac00beb0d663db5129e4bceead3c4",
    "transfer": "165585030f157153f396e5cbf5ef3a9d70cd9efa0cc0b975a1b7b7d91d8c3edf",
    "dev": "76f7da9377269cbff54c83a428b2a0be32f4eb23124a96bcf825bdd22586729e",
    "independent": "86cf6f440f5c3a7866aac3a4b6e6045fbb9bb46cdf1d9ad1e2e6023c143c157e",
}
GENERATORS = {
    "dev": (SEED, fixed_subset),
    "independent": (SEED, partial(fixed_subset, independent=True)),
    "transfer": (TRANSFER_SEED, transfer_cases),
    "notices": (NOTICE_SEED, notice_cases),
}


class MeasuredBackend(OllamaBackend):
    """Count generated tokens even if the response is rejected as truncated."""

    tokens: int | None = None

    def _json(self, method: str, path: str, **kwargs) -> dict:
        self.tokens = None
        envelope = super()._json(method, path, **kwargs)
        count = envelope.get("eval_count")
        if path == "/api/chat" and type(count) is int and count >= 0:
            self.tokens = count
        return envelope


def dataset(split: str) -> list[Case]:
    cases = GENERATORS[split][1]()
    payload = [
        {
            "text": x.text,
            "gold": [(c.start, c.end, c.role.value, c.kind.value if c.kind else None)
                     for c in x.gold],
            "todo": [x.todo.state, x.todo.actions],
        }
        for x in cases
    ]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    if hashlib.sha256(encoded).hexdigest() != INPUTS[split]:
        raise ValueError("synthetic input differs from frozen selection")
    return cases


def write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def predict(case: Case, backend: MeasuredBackend) -> dict:
    """Never attach gold, group identifiers or positions to a model request."""
    row = {}
    proposer = LocalMailProposer(backend)

    def measure(stage, call, text):
        t = time.monotonic()
        backend.tokens = None
        try:
            return call(text)
        except (MailHold, InferenceBackendError) as exc:
            row[stage + "_reason"] = exc.reason
            raise
        finally:
            row[stage + "_tokens"] = backend.tokens
            row[stage + "_seconds"] = round(time.monotonic() - t, 4)

    def propose(raw):
        spans = measure("candidate", proposer.propose, raw)
        row["spans"] = [[s.start, s.end, s.kind.value] for s in spans]
        return private_only(spans)

    def todo(redacted):
        task = measure("todo", lambda text: extract_todo(backend, text), redacted)
        row["task"] = asdict(task)
        if task.state == "hold":
            row["todo_reason"] = "model_hold"
        return task

    score = evaluate([case], propose, todo)
    if score["documents"]["held"] and "candidate_reason" not in row:
        raise RuntimeError("unclassified candidate failure")
    if score["todo"].get("unavailable") and "todo_reason" not in row:
        raise RuntimeError("unclassified task failure")
    row["score"] = score
    return row


def summarize(cases: list[Case], rows: list[dict]) -> dict:
    """Replay validated coordinates across the whole sample for placeholder consistency."""
    if len(rows) != len(cases):
        raise ValueError("incomplete run")
    predictions = iter(rows)
    current = {}

    def propose(_):
        nonlocal current
        current = next(predictions)
        if "candidate_reason" in current:
            raise MailHold("held")
        return [Candidate(a, b, Role.PRIVATE, EntityKind(k)) for a, b, k in current["spans"]]

    def todo(_):
        if "task" not in current:
            return None
        task = current["task"]
        return Todo(task["state"], tuple(task["actions"]))

    score = evaluate(cases, propose, todo)
    for stage in ("documents", "candidate", "redaction", "todo"):
        counts = Counter()
        for row in rows:
            counts.update(row["score"][stage])
        if counts != Counter(score[stage]):
            raise ValueError("checkpoint score mismatch")
    for stage in ("candidate", "todo"):
        key = stage + "_reason"
        score[key] = dict(Counter(r[key] for r in rows if key in r))
        score[stage + "_seconds"] = round(sum(r.get(stage + "_seconds", 0) for r in rows), 3)
    return score


def identity(backend: OllamaBackend, split: str) -> dict:
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if git("status", "--porcelain"):
        raise RuntimeError("commit source before collecting measurements")
    backend._require_model()
    if backend._json("GET", "/api/ps", timeout=5)["models"]:
        raise RuntimeError("model already loaded; start with an idle server")
    return {
        "revision": git("rev-parse", "HEAD"),
        "command": "benchmark_raw.py",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "lock_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest(),
        "split": split, "input_sha256": INPUTS[split], "generator_seed": GENERATORS[split][0],
        "backend": "Ollama loopback /api/chat",
        "ollama": backend._json("GET", "/api/version", timeout=5)["version"],
        "model": asdict(backend.model), "options": OPTIONS, "think": False,
        "limits": {"candidate": CANDIDATE_TOKENS, "todo": TODO_TOKENS},
        "fallback": False,
    }


def run(output: Path, split: str, model: str, *, resume: bool) -> None:
    backend = MeasuredBackend(MODELS[model])
    collect(output, split, backend, predict, summarize, {}, resume=resume)


def collect(output, split, backend, measure, aggregate, protocol, *, resume):
    """Checkpoint each document once, independent of the scoring protocol."""
    output = output.resolve()
    if output == ROOT or ROOT in output.parents:
        raise ValueError("choose a new directory outside the repository")
    cases = dataset(split)
    config = {**identity(backend, split), **protocol}
    manifest = output / "manifest.json"
    if resume:
        previous = json.loads(manifest.read_bytes())
        if previous["config"] != config or previous["status"] == "complete":
            raise ValueError("resume requires an identical, incomplete run")
    else:
        output.mkdir(mode=0o700)
    state = dict(config=config, status="running", total=len(cases), completed=0,
                 artifacts=["case-*.json", "summary.json"])
    write(manifest, state)
    rows = []
    started = time.monotonic()
    try:
        for i, case in enumerate(cases):
            path = output / f"case-{i:03d}.json"
            if resume and path.exists():
                row = json.loads(path.read_bytes())
                if row["i"] != i or row["input_sha256"] != INPUTS[split]:
                    raise ValueError("incorrect checkpoint")
            else:
                row = dict(i=i, input_sha256=INPUTS[split], **measure(case, backend))
                write(path, row)
            rows.append(row)
            state["completed"] = len(rows)
            write(manifest, state)
            print(len(rows), row.get("group", row.get("candidate_reason", "accepted")),
                  row.get("todo_reason", "-"), flush=True)
        summary = aggregate(cases, rows)
        summary["inference_seconds"] = round(
            summary["candidate_seconds"] + summary["todo_seconds"], 2
        )
        write(output / "summary.json", summary)
        state["status"] = "complete"
        print(json.dumps(summary, sort_keys=True), flush=True)
    except BaseException:
        state["status"] = "failed"
        raise
    finally:
        state["session_seconds"] = round(time.monotonic() - started, 2)
        write(manifest, state)
        backend._json("POST", "/api/generate", timeout=30, body=json.dumps({
            "model": backend.model.name, "keep_alive": 0,
        }).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=INPUTS, required=True)
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--resume", action="store_true")
    run(**vars(parser.parse_args()))
