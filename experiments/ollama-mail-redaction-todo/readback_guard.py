"""Reopen a completed synthetic CLI run in a new process and compare the public views."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from benchmark_raw import INPUTS, dataset
from paired_guard import replay
from smoke_local import SAMPLES, check

from yomotsusaka.boundary import InspectRequest, InspectResponse, SearchRequest
from yomotsusaka.eval.mail_quality import Role
from yomotsusaka.facade import LocalFacade
from yomotsusaka.redactor import Span, redact
from yomotsusaka.schemas import EntityKind


def readback(cli: Path, paired: Path) -> dict:
    state = json.loads((cli / "manifest.json").read_bytes())
    run = json.loads((paired / "manifest.json").read_bytes())
    config = state["config"]
    split = config["split"]
    check(state["status"] == "complete" and config["command"] == "smoke_local.py"
          and config["selection"] == list(SAMPLES[split]), "expected completed CLI sample")
    check(all(config[k] == run["config"][k] for k in (
        "split", "input_sha256", "model", "options", "limits", "think", "fallback",
    )) and config["input_sha256"] == INPUTS[split], "different conditions")
    replay(paired)
    cases = dataset(split)
    facade = LocalFacade(cli / "vault")
    n = state["first"]["committed"]
    check(facade.gateway.load(facade.vault_root) == n, "wrong reopened index size")
    result = facade.search(SearchRequest(query="。", top_k=len(SAMPLES[split]) + 1))
    views = {}
    for hit in result.hits:
        found = facade.inspect(InspectRequest(locator=hit.handle.locator))
        check(isinstance(found, InspectResponse), "unresolvable search hit")
        view = found.manifest
        check(view.doc_id not in views, "duplicate search result")
        views[view.doc_id] = view
    check(len(views) == n, "missing public view")

    counts = Counter(sample=len(SAMPLES[split]), hits=n)
    for i in SAMPLES[split]:
        case = cases[i]
        name = f"case-{i:03d}"
        key = "local-" + hashlib.sha256(f"{name}.txt".encode()).hexdigest()
        saved = json.loads((cli / f"{name}.json").read_bytes())
        measured = json.loads((paired / f"{name}.json").read_bytes())["candidate"]
        view = views.pop(key, None)
        check(saved["i"] == i and saved["committed"] == (view is not None), "disposition changed")
        ready = facade.vault_root / "todos" / f"{key}.json"
        counts["same_disposition"] += int(saved["committed"] == ("spans" in measured))
        if view is None:
            check(not ready.exists(), "task for held document")
            counts["held"] += 1
            continue
        check(not any(
            case.text[c.start:c.end] in view.model_dump_json()
            for c in case.gold if c.role is Role.PRIVATE
        ), "private value in public view")
        if "spans" in measured:
            spans = [Span(a, b, EntityKind(k)) for a, b, k in measured["spans"]]
            expected, _, _ = redact(case.text, spans)
            counts["comparable"] += 1
            counts["same_projection"] += int(expected == view.redacted_text)
        if ready.is_file():
            completion = json.loads(ready.read_bytes())
            check(completion["projection"] == hashlib.sha256(view.redacted_text.encode()).hexdigest(),
                  "completion refers to another projection")
            counts["completed"] += 1
            counts["same_task"] += int(completion["task"] == measured.get("task"))
        else:
            counts["task_pending"] += 1
    check(not views, "unaccounted document")
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--paired", type=Path, required=True)
    print(json.dumps(readback(**vars(parser.parse_args())), sort_keys=True))
