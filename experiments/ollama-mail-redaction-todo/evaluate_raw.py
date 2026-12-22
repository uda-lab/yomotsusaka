"""Deterministically regenerate a small raw-text subset of the frozen corpus."""

import json

from synthetic import build

from yomotsusaka.eval.mail_quality import Candidate, Case, Role, Todo, evaluate, private_only
from yomotsusaka.schemas import EntityKind
from yomotsusaka.span_proposer import DeterministicSpanProposer

PRIVATE = {
    "n": EntityKind.PERSON,
    "m": EntityKind.CUSTOM,
    "h": EntityKind.CUSTOM,
    "i": EntityKind.ID_NUMBER,
    "t": EntityKind.ID_NUMBER,
}


def fixed_subset(*, independent: bool = False) -> list[Case]:
    """Within each stratum use 1–2 for development and 3–14 for held-out scoring."""
    first, count = (2, 12) if independent else (0, 2)
    quota: dict[str, int] = {}
    cases = []
    for item in build(include_roles=True).values():
        group = item["group"]
        index = quota.get(group, 0)
        quota[group] = index + 1
        if not first <= index < first + count:
            continue
        offset = 0
        gold = []
        for key, text in item["parts"]:
            end = offset + len(text)
            label = item["roles"][key]
            assert (label in PRIVATE) == (key in item["private"])
            assert (label == "d") == (key in item["date"])
            if label in PRIVATE:
                gold.append(Candidate(offset, end, Role.PRIVATE, PRIVATE[label]))
            elif label in {"p", "u", "d"}:
                gold.append(Candidate(offset, end, Role.DATE if label == "d" else Role.PUBLIC))
            offset = end
        cases.append(Case(
            "".join(text for _, text in item["parts"]),
            tuple(gold), Todo(item["state"], tuple(item["actions"])),
        ))
    assert len(quota) == 16 and len(cases) == 16 * count
    return cases


def main() -> None:
    proposer = DeterministicSpanProposer()
    print(json.dumps(evaluate(
        fixed_subset(), lambda raw: private_only(proposer.propose(raw)), lambda _: None
    ), indent=2))


if __name__ == "__main__":
    main()
