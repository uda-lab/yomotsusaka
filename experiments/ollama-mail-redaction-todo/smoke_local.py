"""Exercise the installed Muse through run_batch and reopen a generated test vault."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from benchmark_raw import ROOT, dataset, identity, write
from notice_cases import LAYOUTS, REQUESTS

from yomotsusaka.boundary import (
    RestorationFailureReason,
    RestorationRequest,
    SearchRequest,
    committed_manifest_for_index,
)
from yomotsusaka.eval.mail_quality import Role
from yomotsusaka.facade import LocalFacade
from yomotsusaka.ollama_backend import OllamaBackend
from yomotsusaka.schemas import EntityKind

SAMPLES = {
    "dev": (0, 1, 2, 3, 5, 8),
    "transfer": tuple(range(16)),
    "notices": tuple(i * len(REQUESTS) + i % len(REQUESTS) for i in range(len(LAYOUTS))),
}


def check(ok, category):
    if not ok:
        raise RuntimeError(category)


def invoke(inbox, vault, literals, *, expected_rc, reason=None):
    result = subprocess.run(
        [sys.executable, "-m", "yomotsusaka.cli.run_batch", str(inbox),
         "--vault-root", str(vault), "--engine", "ollama"],
        cwd=ROOT, capture_output=True, text=True,
    )
    messages = result.stdout + result.stderr
    check(not any(v in messages for v in [*literals, str(inbox), str(vault)]), "unsafe diagnostic")
    check(result.returncode == expected_rc, "unexpected CLI exit status")
    if reason:
        check(reason in result.stderr, "hold not reported")
    match = re.search(r"committed=(\d+) failed=(\d+)\s+local todo_ready=(\d+) todo_held=(\d+)",
                      result.stdout)
    check(match is not None, "missing summary")
    return dict(zip(("committed", "failed", "ready", "todo_held"), map(int, match.groups()),
                    strict=True))


def run(output: Path, split: str):
    output = output.resolve()
    check(ROOT != output and ROOT not in output.parents, "choose external destination")
    cases = dataset(split)
    sample = SAMPLES[split]
    backend = OllamaBackend()
    config = identity(backend, split)
    config.update(command="smoke_local.py", selection=sample, control="context limit")
    output.mkdir(mode=0o700)
    inbox, vault = output / "inbox", output / "vault"
    inbox.mkdir()
    state = dict(config=config, status="running")
    manifest = output / "manifest.json"
    write(manifest, state)
    start = time.monotonic()
    try:
        literals = set()
        ids = {}
        for i in sample:
            case = cases[i]
            name = f"case-{i:03d}.txt"
            ids[i] = "local-" + hashlib.sha256(name.encode()).hexdigest()
            (inbox / name).write_text(case.text, encoding="utf-8")
            literals.update(case.text[s.start:s.end] for s in case.gold if s.role is Role.PRIVATE)
        (inbox / "oversize.txt").write_text("長文。" * 1500, encoding="utf-8")
        first = invoke(inbox, vault, literals, expected_rc=2, reason="ollama_context_limit")
        check(first["committed"] > 0 and first["failed"] >= 1, "expected mixed batch")
        state.update(first=first)
        write(manifest, state)
        # Read the agent-visible snapshot only after the batch process exits.
        facade = LocalFacade(vault)
        check(facade.gateway.load(vault) == first["committed"], "index count")
        committed = {}
        for i, doc_id in ids.items():
            found = committed_manifest_for_index(vault, doc_id)
            row = {"i": i, "committed": found is not None}
            if found is not None:
                committed[doc_id] = (vault / "manifests" / f"{doc_id}.json").stat().st_mtime_ns
                check(not any(v in found.redacted_text for v in literals), "private projection")
                row["entities"] = len(found.entities)
                path = vault / "todos" / f"{doc_id}.json"
                row["task_ready"] = path.exists()
                if path.exists():
                    task = json.loads(path.read_bytes())["task"]
                    row["task_exact"] = task == json.loads(json.dumps(asdict(cases[i].todo)))
            else:
                check(not (vault / "todos" / f"{doc_id}.json").exists(), "task for held input")
                check(not (vault / "manifests" / f"{doc_id}.json").exists(), "held manifest")
            write(output / f"case-{i:03d}.json", row)
        check(len(committed) == first["committed"], "unaccounted commit")
        check(first["ready"] + first["todo_held"] == len(committed), "wrong task count")
        snapshot = (vault / "index" / "manifests.jsonl").read_text().splitlines()
        indexed = {json.loads(line)["doc_id"] for line in snapshot}
        check(indexed == set(committed), "unexpected indexed document")
        state["candidate_held"] = len(sample) - len(committed)
        # All samples include a sentence stop, including messages with no masks.
        query = SearchRequest(query="。", top_k=len(sample) + 1)
        response = facade.search(query)
        check(len(response.hits) == len(committed)
              and not any(v in response.model_dump_json() for v in literals),
              "unsafe or missing search hits")
        denied = facade.request_restore(RestorationRequest(
            caller_label="synthetic-evaluation", reason="check public scope",
            timestamp=datetime.now(timezone.utc), document_id=next(iter(committed)),
            requested_entity_kinds=[EntityKind.PERSON],
        ))
        check(denied.reason is RestorationFailureReason.ScopeDenied and denied.private_entries is None,
              "ordinary restoration not denied")
        audit = (vault / "audit" / "restoration.jsonl").read_text()
        check(denied.audit_record_id in audit and not any(v in audit for v in literals), "audit")
        state.update(search_hits=len(response.hits), denied_audited=True)
        write(manifest, state)
        # Test the durable pending state without another copy of any source document.
        # Remove one success record and the snapshot from this disposable vault only.
        empty = output / "empty-inbox"
        empty.mkdir()
        todos = {p: p.stat().st_mtime_ns for p in (vault / "todos").glob("*.json")}
        check(len(todos) >= 2 and len(todos) == first["ready"], "missing completed ToDos")
        missing = min(todos)
        del todos[missing]
        missing.rename(output / "original-task.json")
        (vault / "index" / "manifests.jsonl").unlink()
        second = invoke(empty, vault, literals, expected_rc=0)
        check(second["committed"] == 0 and missing.is_file(), "pending retry failed")
        check(second["ready"] + second["todo_held"] == first["todo_held"] + 1,
              "wrong retry set")
        check(all(p.stat().st_mtime_ns == stamp for p, stamp in todos.items()), "duplicate ToDo")
        reopened = LocalFacade(vault)
        check(reopened.gateway.load(vault) == len(committed), "recovery count")
        check(len(reopened.search(query).hits) == len(committed), "missing recovered hit")
        state.update(second=second, rebuilt=True, pending_retried=True)
        write(manifest, state)

        # Move this experiment's public manifests aside. The dictionary-only
        # artifacts must block reinference, including when the inbox still exists.
        accepted = output / "previously-accepted"
        accepted.mkdir()
        for i, key in ids.items():
            if key in committed:
                source = inbox / f"case-{i:03d}.txt"
                (accepted / source.name).hardlink_to(source)
        saved = output / "saved-manifests"
        manifests = vault / "manifests"
        manifests.rename(saved)
        try:
            rejected = invoke(accepted, vault, literals, expected_rc=2,
                              reason="incomplete existing artifact")
            check(rejected["failed"] == len(committed) and not manifests.exists(), "recommit")
            clean = LocalFacade(vault)
            check(clean.gateway.load(vault) == 0, "stale snapshot")
            check(not clean.search(query).hits, "stale search")
        finally:
            saved.rename(manifests)
        final = invoke(empty, vault, literals, expected_rc=0)
        check(all((manifests / f"{key}.json").stat().st_mtime_ns == stamp
                  for key, stamp in committed.items()), "duplicate commit")
        restored = LocalFacade(vault)
        check(restored.gateway.load(vault) == len(committed), "final snapshot")
        check(len(restored.search(query).hits) == len(committed), "final search")
        state.update(rejected=rejected, stale_hits=0, final=final, status="complete")
        print(json.dumps({k: v for k, v in state.items() if k != "config"}))
    except BaseException:
        state["status"] = "failed"
        raise
    finally:
        state["seconds"] = round(time.monotonic() - start, 2)
        write(manifest, state)
        backend._json("POST", "/api/generate", timeout=30, body=json.dumps({
            "model": backend.model.name, "keep_alive": 0,
        }).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=SAMPLES, required=True)
    run(**vars(parser.parse_args()))
