"""Controlled failures for distinct stages, without any provider."""

from dataclasses import replace
from pathlib import Path

from yomotsusaka.eval.mail_quality import Candidate, Case, Role, evaluate
from yomotsusaka.schemas import EntityKind, Todo

EXPERIMENT = Path(__file__).resolve().parents[2] / "experiments/ollama-mail-redaction-todo"


def example():
    # Identical strings with distinct occurrences: private ID, real date, public value.
    a, b, c = (
        Candidate(0, 4, Role.PRIVATE, EntityKind.ID_NUMBER),
        Candidate(5, 9, Role.DATE),
        Candidate(10, 14, Role.PUBLIC),
    )
    return Case("8:20 8:20 8:20", (a, b, c), Todo("action", ("check",)))


def test_callbacks_receive_only_raw_and_redacted_string():
    case = example()
    seen = []

    def propose(raw):
        assert type(raw) is str and raw == case.text
        return case.gold

    def todo(redacted):
        seen.append(redacted)
        return Todo("action", ("check",))

    result = evaluate([case], propose, todo)
    assert seen[0].startswith("<ID_NUMBER_")
    assert seen[0].count("8:20") == 2
    assert result["documents"]["joint_exact"] == 1
    assert result["candidate"]["roles_correct"] == 3
    assert result["redaction"]["documents_with_leak"] == 0


def test_error_sources_are_counted_separately():
    case = example()
    a, b, c = case.gold

    def refuse_todo(_):
        raise AssertionError("known under-redaction cannot reach ToDo")

    under = evaluate([case], lambda _: [replace(a, end=3), b, c], refuse_todo)
    assert under["candidate"]["missing"] == under["candidate"]["partial"] == 1
    assert under["candidate"]["extra"] == 1
    assert under["redaction"]["missed_private_chars"] == 1
    assert under["todo"]["attempted"] == 0

    wrong_kind = replace(a, kind=EntityKind.PERSON)
    extra = replace(c, role=Role.PRIVATE, kind=EntityKind.ID_NUMBER)
    date = replace(b, role=Role.PRIVATE, kind=EntityKind.DATE)
    out = evaluate([case], lambda _: [wrong_kind, date, extra], lambda _: Todo("done", ()))
    assert out["candidate"]["exact"] == 3
    assert out["candidate"]["roles_correct"] == 1
    assert out["candidate"]["matched_private_kind_correct"] == 0
    assert out["redaction"]["excess_chars"] == 4
    assert out["redaction"]["dates_masked_chars"] == 4
    assert out["todo"]["attempted"] == 1 and out["todo"]["exact"] == 0
    assert out["documents"]["joint_exact"] == 0


def test_invalid_unknown_and_overlap_hold_without_todo():
    case = example()
    a, _, _ = case.gold
    for candidates in ([replace(a, end=99)], [a, a], [replace(a, role=Role.UNKNOWN, kind=None)]):
        def refuse(_):
            raise AssertionError("held text was published")
        report = evaluate([case], lambda _: candidates, refuse)
        assert report["documents"]["held"] == 1
        assert report["documents"]["joint_exact"] == 0
        assert report["redaction"]["documents"] == 0


def test_existing_placeholder_consistency_is_reused():
    case = example()
    calls = iter([case.gold, [replace(case.gold[0], kind=EntityKind.PERSON), *case.gold[1:]]])
    out = evaluate([case, case], lambda _: next(calls), lambda _: case.todo)
    assert out["placeholder_consistency"]["violations"] == 1


def test_fixed_raw_subset_is_stratified_and_reproducible(monkeypatch):
    monkeypatch.syspath_prepend(str(EXPERIMENT))
    from evaluate_raw import fixed_subset

    one = fixed_subset()
    assert one == fixed_subset() and len(one) == 32
    assert any(
        {c.text[s.start:s.end] for s in c.gold if s.role is Role.DATE}
        & {c.text[s.start:s.end] for s in c.gold if s.role is Role.PRIVATE}
        for c in one
    )
    assert any(s.role is Role.PUBLIC for c in one for s in c.gold)


def test_provider_errors_are_private_and_do_not_abort_the_remaining_cases():
    case = example()
    candidates = iter([None, case.gold, case.gold])
    tasks = iter([None, case.todo])

    def propose(raw):
        outcome = next(candidates)
        if outcome is None:
            raise RuntimeError("private candidate diagnostic " + raw)
        return outcome

    def todo(redacted):
        outcome = next(tasks)
        if outcome is None:
            raise RuntimeError("private ToDo diagnostic " + redacted)
        return outcome

    report = evaluate([case, case, case], propose, todo)
    assert report["documents"]["candidate_unavailable"] == 1
    assert report["documents"]["held"] == 1
    assert report["todo"]["unavailable"] == 1
    assert report["documents"]["joint_exact"] == 1
    assert "8:20" not in str(report) and "diagnostic" not in str(report)


def test_malformed_typed_todo_is_counted_without_interrupting_next_case():
    case = example()
    outcomes = iter([Todo("action", ("check", 1)), case.todo])
    report = evaluate([case, case], lambda _: case.gold, lambda _: next(outcomes))
    assert report["todo"]["unavailable"] == 1
    assert report["documents"]["joint_exact"] == 1


def test_correct_abstention_is_distinct_from_completed_extraction():
    case = replace(example(), todo=Todo("hold", ()))
    report = evaluate([case], lambda _: case.gold, lambda _: case.todo)
    assert report["todo"]["held"] == report["todo"]["exact"] == 1
    assert report["documents"]["joint_exact"] == 1
    assert report["documents"]["joint_ready_exact"] == 0


def test_one_shot_candidates_are_not_discarded_after_validation():
    case = example()
    report = evaluate([case], lambda _: iter(case.gold), lambda _: case.todo)
    assert report["candidate"]["exact"] == 3
    assert report["documents"]["joint_ready_exact"] == 1


def test_failure_while_consuming_candidates_holds_only_that_document():
    case = example()

    def interrupted():
        yield case.gold[0]
        raise RuntimeError("private diagnostic")

    predictions = iter((interrupted(), case.gold))
    report = evaluate([case, case], lambda _: next(predictions), lambda _: case.todo)
    assert report["documents"]["held"] == 1
    assert report["documents"]["joint_ready_exact"] == 1
    assert "diagnostic" not in str(report)
