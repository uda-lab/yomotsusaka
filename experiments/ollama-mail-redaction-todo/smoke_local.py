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

SAMPLE = (0, 1, 2, 3, 5, 8)


def check(ok, category):
    if not ok:
        raise RuntimeError(category)


def invoke(inbox, vault, literals):
    result = subprocess.run(
        [sys.executable, "-m", "yomotsusaka.cli.run_batch", str(inbox),
         "--vault-root", str(vault), "--engine", "ollama"],
        cwd=ROOT, capture_output=True, text=True,
    )
    messages = result.stdout + result.stderr
    check(not any(v in messages for v in [*literals, str(inbox), str(vault)]), "unsafe diagnostic")
    check(result.returncode == 2 and "ollama_context_limit" in result.stderr, "hold not reported")
    match = re.search(r"committed=(\d+) failed=(\d+)\s+local todo_ready=(\d+) todo_held=(\d+)",
                      result.stdout)
    check(match is not None, "missing summary")
    return dict(zip(("committed", "failed", "ready", "todo_held"), map(int, match.groups()),
                    strict=True))


def run(output: Path):
    output = output.resolve()
    check(ROOT != output and ROOT not in output.parents, "choose external destination")
    cases = dataset("dev")
    backend = OllamaBackend()
    config = identity(backend, "dev")
    config.update(command="smoke_local.py", selection=SAMPLE, control="context limit")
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
        for i in SAMPLE:
            case = cases[i]
            name = f"case-{i:03d}.txt"
            ids[i] = "local-" + hashlib.sha256(name.encode()).hexdigest()
            (inbox / name).write_text(case.text, encoding="utf-8")
            literals.update(case.text[s.start:s.end] for s in case.gold if s.role is Role.PRIVATE)
        (inbox / "oversize.txt").write_text("長文。" * 1500, encoding="utf-8")
        first = invoke(inbox, vault, literals)
        check(first["committed"] > 0 and first["failed"] >= 1, "expected mixed batch")
        state.update(first=first)
        write(manifest, state)
        # Read the agent-visible snapshot only after the batch process exits.
        facade = LocalFacade(vault)
        check(facade.gateway.load(vault) == first["committed"], "index count")
        public = []
        for folder in ("manifests", "index", "todos"):
            public.extend(p.read_text() for p in (vault / folder).glob("*.json*"))
        check(not any(v in s for s in public for v in literals), "private value in public output")
        committed = {}
        for i, doc_id in ids.items():
            found = committed_manifest_for_index(vault, doc_id)
            row = {"i": i, "committed": found is not None}
            if found is not None:
                committed[doc_id] = (vault / "manifests" / f"{doc_id}.json").stat().st_mtime_ns
                row["entities"] = len(found.entities)
                path = vault / "todos" / f"{doc_id}.json"
                row["task_ready"] = path.exists()
                if path.exists():
                    task = json.loads(path.read_bytes())["task"]
                    row["task_exact"] = task == json.loads(json.dumps(asdict(cases[i].todo)))
            write(output / f"case-{i:03d}.json", row)
        check(len(committed) == first["committed"], "unaccounted commit")
        response = facade.search(SearchRequest(query="<"))
        check(response.hits and not any(v in response.model_dump_json() for v in literals),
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
        # Lose only this run's generated mirror. A new CLI process must rebuild it.
        (vault / "index" / "manifests.jsonl").unlink()
        second = invoke(inbox, vault, literals)
        check(all((vault / "manifests" / f"{key}.json").stat().st_mtime_ns == stamp
                  for key, stamp in committed.items()), "duplicate commit")
        reopened = LocalFacade(vault)
        check(reopened.gateway.load(vault) == second["committed"], "recovery count")
        check(reopened.search(SearchRequest(query="<")).hits, "missing recovered hit")
        state.update(second=second, rebuilt=True, status="complete")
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
    run(parser.parse_args().output)
