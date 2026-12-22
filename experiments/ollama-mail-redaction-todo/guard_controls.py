"""Offline quote controls for synthetic mail. Never load or call a model."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from benchmark_raw import ROOT, dataset

from yomotsusaka import local_mail
from yomotsusaka.eval.mail_quality import Case, Role
from yomotsusaka.redactor import redact
from yomotsusaka.schemas import DocumentManifest
from yomotsusaka.validator import ValidationError, Validator

BASE = "44148d317f9d6e95b08f56baf54e363d077b15b4"
BASE_GUARD_SHA256 = "034e2e2be0b094767d55ebe7e535b84b612d5646cb57a3e406c78b83be7585db"


def baseline():
    """Load only the pinned historical checker for the offline comparison."""
    source = subprocess.check_output(
        ["git", "show", f"{BASE}:src/yomotsusaka/local_mail.py"], cwd=ROOT,
    )
    if hashlib.sha256(source).hexdigest() != BASE_GUARD_SHA256:
        raise ValueError("unexpected reference guard")
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "reference.py"
        path.write_bytes(source)
        spec = importlib.util.spec_from_file_location("reference", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    for key in ("_PROMPT", "_CANDIDATES", "_TODO_PROMPT", "_TASK", "CANDIDATE_TOKENS", "TODO_TOKENS"):
        if getattr(module, key) != getattr(local_mail, key):
            raise ValueError("identical prompts, formats and limits required")
    return module


def adjudicate(guard, text, reply):
    """Exercise the actual resolver and the unchanged, literal-value validator."""
    try:
        spans = guard._resolve(text, reply)
    except guard.MailHold as exc:
        return None, exc.reason
    projection, entities, entries = redact(text, spans)
    try:
        Validator().validate(DocumentManifest(
            doc_id="case", source_ref="case", redacted_text=projection, entities=entities,
        ), entries)
    except ValidationError:
        return None, "validator"
    return spans, "accepted"


def quotes(case: Case) -> list[dict]:
    values = {}
    for c in case.gold:
        if c.role is Role.PRIVATE:
            value = case.text[c.start:c.end]
            if values.setdefault(value, c.kind.value) != c.kind.value:
                raise ValueError("inconsistent synthetic roles")
    return [dict(value=v, kind=k) for v, k in values.items()]


def response(values):
    return json.dumps(dict(decision="redact" if values else "clear", values=values))


def probes(case):
    """Vary one quotation at a time, preserving the rest of the document."""
    values = quotes(case)
    yield "correct", response(values)
    if not values:
        return
    yield "empty", response([])
    for i, quote in enumerate(values):
        yield "omit", response(values[:i] + values[i+1:])
        for key, fragment in (("remove_first", quote["value"][1:]),
                              ("remove_last", quote["value"][:-1])):
            yield key, response(values[:i] + [dict(quote, value=fragment)] + values[i+1:])


def controls(guard, cases):
    counts = defaultdict(Counter)
    for case in cases:
        for name, reply in probes(case):
            _, reason = adjudicate(guard, case.text, reply)
            counts[name][reason] += 1
    return dict(counts)


def isolate(guard):
    """Ablate only the delimiter or object label of the known diagnostic set."""
    counts = defaultdict(Counter)
    for case in dataset("transfer"):
        reply = response(quotes(case))
        for key in ("original", "delimiter", "object", "both"):
            text = case.text
            if key in ("delimiter", "both"):
                text = text.replace(" / ", "：")
            if key in ("object", "both"):
                text = text.replace("貸出用物品の資産記号", "物品記号")
            _, reason = adjudicate(guard, text, reply)
            counts[key][reason] += 1
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", action="store_true")
    guard = baseline() if parser.parse_args().reference else local_mail
    report = {split: controls(guard, dataset(split)) for split in ("dev", "independent", "transfer")}
    report["intervention"] = isolate(guard)
    print(json.dumps(report, sort_keys=True, indent=2))
