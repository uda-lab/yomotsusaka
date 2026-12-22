"""Compare two candidate guards on one Muse response per synthetic message."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import get_args

from benchmark_raw import INPUTS, MeasuredBackend, collect, dataset, summarize
from guard_controls import BASE, adjudicate, baseline, quotes, response
from notice_cases import REQUESTS

from yomotsusaka import local_mail
from yomotsusaka.eval.mail_quality import Role, evaluate, private_only
from yomotsusaka.inference_backend import InferenceBackendError, InferenceBackendReason
from yomotsusaka.local_mail import MailHold
from yomotsusaka.ollama_backend import MUSE
from yomotsusaka.redactor import redact

ARMS = ("reference", "candidate")
GROUPS = {
    (True, True): "common", (False, True): "gained",
    (True, False): "lost", (False, False): "both_held",
}


def positions(text, reply):
    """Only closed enums and offsets leave the quote boundary, including on holds."""
    try:
        data = local_mail._response(reply, local_mail._CANDIDATES)
    except MailHold:
        return None
    if data["decision"] not in ("redact", "clear", "hold") or not isinstance(data["values"], list):
        return None
    locations = []
    for item in data["values"]:
        if (
            not isinstance(item, dict) or item.keys() != {"value", "kind"}
            or item["kind"] not in local_mail._KINDS or not isinstance(item["value"], str)
            or not item["value"].strip()
        ):
            return None
        start = text.find(item["value"])
        if start < 0:
            return None
        locations.append([start, start + len(item["value"]), item["kind"]])
    return {"decision": data["decision"], "locations": locations}


def matches(proposal, expected):
    return (
        proposal is not None and proposal["decision"] == expected["decision"]
        and sorted(proposal["locations"]) == sorted(expected["locations"])
    )


def literal_leak(case, spans):
    projection, _, _ = redact(case.text, spans)
    return any(
        case.text[c.start:c.end] in projection for c in case.gold if c.role is Role.PRIVATE
    )


def backend_reason(error):
    if error.reason not in get_args(InferenceBackendReason):
        raise ValueError("unknown backend failure") from None
    return error.reason


def score(case, decision, backend):
    spans, reason = decision
    row = {}

    def propose(_):
        if spans is None:
            row["candidate_reason"] = reason
            raise MailHold(reason)
        row["spans"] = [[s.start, s.end, s.kind.value] for s in spans]
        return private_only(spans)

    def task(text):
        if row["literal_leak"]:
            row["todo_reason"] = "unsafe_projection"
            return None
        started = time.monotonic()
        try:
            result = local_mail.extract_todo(backend, text)
            row["task"] = asdict(result)
            if result.state == "hold":
                row["todo_reason"] = "model_hold"
            return result
        except MailHold as exc:
            row["todo_reason"] = exc.reason
            return None
        except InferenceBackendError as exc:
            row["todo_reason"] = backend_reason(exc)
            return None
        finally:
            row["todo_seconds"] = round(time.monotonic() - started, 4)

    if spans is not None:
        row["literal_leak"] = literal_leak(case, spans)
    row["score"] = evaluate([case], propose, task)
    if row["score"]["todo"].get("unavailable") and "todo_reason" not in row:
        raise RuntimeError("unclassified ToDo failure")
    if bool(row["score"]["documents"]["held"]) != (spans is None):
        raise RuntimeError("unexpected candidate failure")
    return row


def measure(case, backend, *, reference):
    started = time.monotonic()
    try:
        reply = backend.generate(
            local_mail._PROMPT + json.dumps(case.text, ensure_ascii=False),
            max_tokens=local_mail.CANDIDATE_TOKENS, schema=local_mail._CANDIDATES,
        )
    except InferenceBackendError as exc:
        reply = None
        left = right = (None, backend_reason(exc))
    elapsed = round(time.monotonic() - started, 4)
    if reply is not None:
        left, right = [adjudicate(g, case.text, reply) for g in (reference, local_mail)]
    old, new = left[0] is not None, right[0] is not None
    if old and new and left[0] != right[0]:
        raise RuntimeError("shared ToDo requires identical projections")
    # The only possible second scoring call here is on a held arm.
    first = score(case, left, backend)
    second = first if left == right else score(case, right, backend)
    simulated = response(quotes(case))
    proposal = positions(case.text, reply) if reply is not None else None
    if proposal is None and (old or new):
        raise RuntimeError("unreplayable acceptance")
    return {
        "group": GROUPS[old, new], "reference": first, "candidate": second,
        "candidate_seconds": elapsed,
        "todo_seconds": max(first.get("todo_seconds", 0), second.get("todo_seconds", 0)),
        "proposal": proposal, "quote_exact": matches(proposal, positions(case.text, simulated)),
        "correct_control": {
            arm: adjudicate(g, case.text, simulated)[1]
            for arm, g in zip(ARMS, (reference, local_mail), strict=True)
        },
    }


def aggregate(cases, rows):
    result = {}
    for arm in ARMS:
        result[arm] = summarize(cases, [r[arm] for r in rows])
        # Inference is shared. Only the top-level times describe calls to Ollama.
        for stage in ("candidate_seconds", "todo_seconds"):
            del result[arm][stage]
        result[arm]["correct_control"] = dict(Counter(r["correct_control"][arm] for r in rows))
    for stage in ("candidate_seconds", "todo_seconds"):
        result[stage] = round(sum(r[stage] for r in rows), 3)
    groups = {}
    for key in ("all", "common", "gained", "lost", "both_held"):
        subset = [r for r in rows if key == "all" or r["group"] == key]
        group = {"n": len(subset), "quote_exact": sum(r["quote_exact"] for r in subset)}
        for arm in ARMS:
            scores = [r[arm]["score"] for r in subset]
            group[arm] = {
                "accepted": sum(s["redaction"]["documents"] for s in scores),
                "leaks": sum(s["redaction"]["documents_with_leak"] for s in scores),
                "literal_leaks": sum(r[arm].get("literal_leak", False) for r in subset),
                "excess": sum(s["redaction"]["documents_with_excess"] for s in scores),
                "date_documents": sum(s["redaction"].get("dates_masked_chars", 0) > 0
                                      for s in scores),
                "date_chars": sum(s["redaction"].get("dates_masked_chars", 0) for s in scores),
                "todo_exact": sum(s["todo"]["exact"] for s in scores),
                "joint": sum(s["documents"]["joint_exact"] for s in scores),
                "ready": sum(s["documents"]["joint_ready_exact"] for s in scores),
            }
        groups[key] = group
    result["groups"] = groups
    return result


def verify(case, row, reference):
    correct = response(quotes(case))
    proposal = row["proposal"]
    if row["quote_exact"] != matches(proposal, positions(case.text, correct)):
        raise ValueError("incorrect quote classification")
    if proposal is not None:
        reply = json.dumps({
            "decision": proposal["decision"],
            "values": [dict(value=case.text[a:b], kind=k) for a, b, k in proposal["locations"]],
        })
        if positions(case.text, reply) != proposal:
            raise ValueError("invalid quote coordinates")
    for arm, guard in zip(ARMS, (reference, local_mail), strict=True):
        saved = row[arm]
        if adjudicate(guard, case.text, correct)[1] != row["correct_control"][arm]:
            raise ValueError("incorrect control")
        if ("spans" in saved) == ("candidate_reason" in saved):
            raise ValueError("ambiguous disposition")
        if proposal is None:
            if "candidate_reason" not in saved:
                raise ValueError("missing quote coordinates")
            continue
        spans, reason = adjudicate(guard, case.text, reply)
        if reason != saved.get("candidate_reason", "accepted"):
            raise ValueError("incorrect disposition")
        if spans is not None and saved["spans"] != [[s.start, s.end, s.kind.value] for s in spans]:
            raise ValueError("incorrect spans")
        if spans is not None and saved["literal_leak"] != literal_leak(case, spans):
            raise ValueError("incorrect literal check")
    if row["group"] != GROUPS[tuple("candidate_reason" not in row[a] for a in ARMS)]:
        raise ValueError("incorrect comparison group")


def replay(output):
    manifest = json.loads((output / "manifest.json").read_bytes())
    config = manifest["config"]
    split = config["split"]
    cases = dataset(split)
    if (
        manifest["status"] != "complete" or manifest["completed"] != len(cases)
        or manifest["total"] != len(cases) or config["model"] != asdict(MUSE)
        or config["reference"] != BASE or config["input_sha256"] != INPUTS[split]
    ):
        raise ValueError("wrong run identity")
    reference = baseline()
    rows = []
    for i in range(len(cases)):
        row = json.loads((output / f"case-{i:03d}.json").read_bytes())
        if row["i"] != i or row["input_sha256"] != INPUTS[split]:
            raise ValueError("misaligned case")
        verify(cases[i], row, reference)
        for arm in ARMS:
            # Validate per-case counts before aggregating smaller, selected groups.
            summarize([cases[i]], [row[arm]])
        rows.append(row)
    result = aggregate(cases, rows)
    recorded = json.loads((output / "summary.json").read_bytes())
    result["inference_seconds"] = round(result["candidate_seconds"] + result["todo_seconds"], 2)
    if result != recorded:
        raise ValueError("replay mismatch")
    if split == "notices":
        # Retain the six observations per layout, without treating them as
        # independent replications of the layout itself.
        result["layouts"] = []
        for i in range(0, len(rows), len(REQUESTS)):
            block = rows[i:i+len(REQUESTS)]
            result["layouts"].append({
                "first": i, "n": len(block), "groups": dict(Counter(r["group"] for r in block)),
                "quote_exact": sum(r["quote_exact"] for r in block),
                "joint": sum(r["candidate"]["score"]["documents"]["joint_exact"] for r in block),
                "held": dict(Counter(r["candidate"]["candidate_reason"] for r in block
                                     if "candidate_reason" in r["candidate"])),
            })
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--split", choices=INPUTS)
    mode.add_argument("--replay", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.replay:
        if args.resume:
            parser.error("cannot resume a replay")
        result = replay(args.output)
        report = result["groups"].copy()
        if "layouts" in result:
            report["layouts"] = result["layouts"]
        print(json.dumps(report, indent=2))
    else:
        collect(args.output, args.split, MeasuredBackend(MUSE), partial(measure, reference=baseline()),
                aggregate, {"command": "paired_guard.py", "reference": BASE}, resume=args.resume)
