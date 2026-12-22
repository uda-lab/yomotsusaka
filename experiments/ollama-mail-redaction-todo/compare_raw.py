"""Offline comparison of two complete raw-mail runs on identical cases."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from benchmark_raw import INPUTS, MODELS, dataset, summarize


def load_run(root: Path, model: str) -> tuple[dict, list[dict]]:
    manifest = json.loads((root / "manifest.json").read_bytes())
    config = manifest["config"].copy()
    expected = MODELS[model]
    if (
        manifest["status"] != "complete"
        or manifest["completed"] != manifest["total"]
        or config.pop("model") != {"name": expected.name, "digest": expected.digest}
        or config["input_sha256"] != INPUTS[config["split"]]
    ):
        raise ValueError("expected a complete run for the requested model and split")
    cases = dataset(config["split"])
    rows = []
    for i in range(len(cases)):
        row = json.loads((root / f"case-{i:03d}.json").read_bytes())
        if row["i"] != i or row["input_sha256"] != config["input_sha256"]:
            raise ValueError("misaligned case")
        rows.append(row)
    recorded = json.loads((root / "summary.json").read_bytes())
    if not summarize(cases, rows).items() <= recorded.items():
        raise ValueError("recorded scores do not match replay")
    return config, [row["score"] for row in rows]


def paired(muse: list[dict], gemma: list[dict]) -> dict:
    """Do not interpret a smaller accepted set as lower risk on all inputs."""
    groups = {
        "total": list(zip(muse, gemma, strict=True)),
        "both_accepted": [],
        "both_todo_attempted": [],
    }
    for pair in groups["total"]:
        if all(r["redaction"]["documents"] for r in pair):
            groups["both_accepted"].append(pair)
        if all(r["todo"]["attempted"] for r in pair):
            groups["both_todo_attempted"].append(pair)
    report = {}
    for group, pairs in groups.items():
        counts = {"n": len(pairs)}
        for j, name in enumerate(("muse", "gemma")):
            scores = [pair[j] for pair in pairs]
            counts[name] = {
                "accepted": sum(r["redaction"]["documents"] for r in scores),
                "leak": sum(r["redaction"]["documents_with_leak"] for r in scores),
                "excess": sum(r["redaction"]["documents_with_excess"] for r in scores),
                "date_also_masked": sum(r["redaction"].get("dates_masked_chars", 0) > 0
                                        for r in scores),
                "todo_attempted": sum(r["todo"]["attempted"] for r in scores),
                "todo_exact": sum(r["todo"]["exact"] for r in scores),
                "joint_exact": sum(r["documents"]["joint_exact"] for r in scores),
                "joint_ready_exact": sum(r["documents"]["joint_ready_exact"] for r in scores),
            }
        report[group] = counts
    return report


def compare(muse: Path, gemma: Path) -> dict:
    config, a = load_run(muse, "muse")
    other, b = load_run(gemma, "gemma")
    if config != other:
        raise ValueError("model must be the only differing condition")
    return paired(a, b)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--muse", type=Path, required=True)
    parser.add_argument("--gemma", type=Path, required=True)
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2))
