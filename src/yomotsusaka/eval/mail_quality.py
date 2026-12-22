"""Count-only, in-memory evaluation of raw synthetic email.

Callbacks see only plain text at their own boundary; they never receive gold,
fixture IDs, case objects, or source coordinates. This is not a release gate.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from yomotsusaka.eval.redaction_quality import (
    _check_placeholder_consistency,
    coordinate_difference,
)
from yomotsusaka.redactor import Span, redact
from yomotsusaka.schemas import EntityKind, PrivateDictEntry


class Role(StrEnum):
    PRIVATE = "private"
    PUBLIC = "public"
    DATE = "date"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Candidate:
    start: int
    end: int
    role: Role
    kind: EntityKind | None = None


@dataclass(frozen=True)
class Todo:
    state: str
    actions: tuple[str, ...]


@dataclass(frozen=True, repr=False)
class Case:
    text: str
    gold: tuple[Candidate, ...]
    todo: Todo


def _validated(candidates: Sequence[Candidate], length: int) -> list[Candidate]:
    if any(
        not isinstance(c, Candidate)
        or type(c.start) is not int
        or type(c.end) is not int
        or not 0 <= c.start < c.end <= length
        or not isinstance(c.role, Role)
        or (c.role is Role.PRIVATE and not isinstance(c.kind, EntityKind))
        or (c.role is not Role.PRIVATE and c.kind is not None)
        for c in candidates
    ):
        raise ValueError("invalid candidate coordinates or roles")
    ordered = sorted(candidates, key=lambda c: (c.start, c.end))
    if any(left.end > right.start for left, right in zip(ordered, ordered[1:], strict=False)):
        raise ValueError("overlapping candidate coordinates")
    return ordered


def _count_candidate_stages(counts: Counter[str], expected, actual) -> None:
    gold = {(c.start, c.end): c for c in expected}
    proposed = {(c.start, c.end): c for c in actual}
    missed, extra = coordinate_difference(gold.keys(), proposed.keys())
    hits = gold.keys() & proposed.keys()
    counts.update(
        expected=len(gold), proposed=len(proposed), exact=len(hits),
        missing=len(missed), extra=len(extra),
        partial=sum(
            any(a < end and start < b for a, b in proposed)
            for start, end in missed
        ),
        private_expected=sum(c.role is Role.PRIVATE for c in expected),
        private_exact=sum(gold[key].role is Role.PRIVATE for key in hits),
        date_expected=sum(c.role is Role.DATE for c in expected),
        date_detected=sum(
            gold[key].role is Role.DATE and proposed[key].role is Role.DATE for key in hits
        ),
        roles_correct=sum(gold[key].role == proposed[key].role for key in hits),
        matched_private=sum(gold[key].role is Role.PRIVATE for key in hits),
        matched_private_kind_correct=sum(
            gold[key].role is Role.PRIVATE and gold[key].kind == proposed[key].kind
            for key in hits
        ),
    )


def _score_masks(expected, actual, counts: Counter[str]) -> tuple[int, int]:
    def covered(candidates, role):
        return {i for c in candidates if c.role is role for i in range(c.start, c.end)}

    wanted = covered(expected, Role.PRIVATE)
    allowed_dates = covered(expected, Role.DATE)
    got = covered(actual, Role.PRIVATE)
    leak, over = len(wanted - got), len(got - wanted - allowed_dates)
    counts.update(
        documents=1, private_chars=len(wanted), missed_private_chars=leak,
        masked_chars=len(got), excess_chars=over,
        documents_with_leak=int(leak > 0), documents_with_excess=int(over > 0),
        dates_masked_chars=len(got & allowed_dates),
    )
    return leak, over


def evaluate(
    cases: Iterable[Case],
    propose: Callable[[str], Iterable[Candidate]],
    extract_todo: Callable[[str], Todo | None],
) -> dict[str, object]:
    """Return structural counts only. Unknown, invalid, and unavailable are not passes."""
    counts = Counter[str](documents=0, held=0, joint_exact=0, joint_ready_exact=0)
    candidates = Counter[str](expected=0, proposed=0, exact=0, missing=0, extra=0, partial=0)
    masks = Counter[str](documents=0, documents_with_leak=0, documents_with_excess=0)
    todo = Counter[str](attempted=0, available=0, held=0, state_exact=0, actions_exact=0, exact=0)
    entries: list[tuple[str, str, Sequence[PrivateDictEntry]]] = []
    for case in cases:
        counts["documents"] += 1
        expected = _validated(case.gold, len(case.text))
        try:
            proposed = list(propose(case.text))
        except Exception:
            # A backend diagnostic can contain its input; never propagate it.
            counts.update(held=1, candidate_unavailable=1)
            _count_candidate_stages(candidates, expected, [])
            continue
        try:
            actual = _validated(proposed, len(case.text))
        except (TypeError, ValueError):
            counts.update(held=1, candidate_invalid=1)
            _count_candidate_stages(candidates, expected, [])
            continue
        _count_candidate_stages(candidates, expected, actual)
        if any(c.role is Role.UNKNOWN for c in actual):
            counts.update(held=1, candidate_unknown=1)
            continue
        spans = [Span(c.start, c.end, c.kind) for c in actual if c.kind is not None]
        redacted, _, private_entries = redact(case.text, spans)
        entries.append((str(counts["documents"]), "synthetic", private_entries))
        leak, over = _score_masks(expected, actual, masks)
        # Never feed a known residual private value into the ToDo stage.
        if leak:
            continue
        todo["attempted"] += 1
        try:
            task = extract_todo(redacted)
        except Exception:
            # Same rule at the redacted-text boundary: fixed counters only.
            todo["unavailable"] += 1
            continue
        if (
            not isinstance(task, Todo)
            or not isinstance(task.state, str)
            or not isinstance(task.actions, tuple)
            or not all(isinstance(action, str) for action in task.actions)
        ):
            todo["unavailable"] += 1
            continue
        todo["available"] += 1
        todo["held"] += int(task.state == "hold")
        state = case.todo.state == task.state
        actions = sorted(case.todo.actions) == sorted(task.actions)
        todo.update(state_exact=int(state), actions_exact=int(actions), exact=int(state and actions))
        # A correct conflict classification is still pending operationally.
        joint = not over and state and actions
        counts["joint_exact"] += int(joint)
        counts["joint_ready_exact"] += int(joint and task.state != "hold")
    consistency, violations = _check_placeholder_consistency(entries)
    return {
        "documents": dict(counts),
        "candidate": dict(candidates),
        "redaction": dict(masks),
        "todo": dict(todo),
        "placeholder_consistency": {
            "rate": consistency, "violations": len(violations),
        },
    }


def private_only(spans: Sequence[Span]) -> list[Candidate]:
    """Use an existing SpanProposer as the private-only baseline."""
    return [
        Candidate(span.start, span.end, Role.PRIVATE, span.kind)
        for span in spans
    ]
