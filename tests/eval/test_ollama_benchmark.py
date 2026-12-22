"""No Ollama service or model is used by these controls."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from yomotsusaka.eval.mail_quality import Candidate, Case, Role
from yomotsusaka.inference_backend import InferenceBackendError
from yomotsusaka.schemas import EntityKind, Todo


@pytest.fixture
def bench(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "experiments/ollama-mail-redaction-todo"))
    import benchmark_raw
    return benchmark_raw


def test_held_out_input_is_distinct(bench):
    dev, independent = bench.dataset("dev"), bench.dataset("independent")
    assert len(dev) == 32 and len(independent) == 192
    assert not {x.text for x in dev}.intersection(x.text for x in independent)


def test_replay_distinguishes_hold_and_failure_and_hides_raw_values(bench):
    case = Case("氏名：sample。", (Candidate(3, 9, Role.PRIVATE, EntityKind.PERSON),),
                Todo("hold", ()))
    answer = '{"decision":"redact","values":[{"kind":"PERSON","value":"sample"}]}'
    backend = Mock()
    backend.generate.side_effect = [
        '{"decision":"hold","values":[]}',
        answer, '{"state":"hold","actions":[]}',
        answer, InferenceBackendError("private diagnostic", reason="ollama_timeout"),
    ]
    rows = [bench.predict(case, backend) for _ in range(3)]
    assert "sample" not in json.dumps(rows)
    assert "private diagnostic" not in json.dumps(rows)
    assert "sample" not in backend.generate.call_args.args[0]
    report = bench.summarize([case] * 3, rows)
    assert report["candidate_reason"] == {"model_hold": 1}
    assert report["todo_reason"] == {"model_hold": 1, "ollama_timeout": 1}
    assert report["documents"]["joint_ready_exact"] == 0
    assert report["documents"]["joint_exact"] == 1
    rows[0]["score"]["documents"]["held"] = 0
    with pytest.raises(ValueError, match="mismatch"):
        bench.summarize([case] * 3, rows)


def test_checkpoint_resume_refuses_changed_config_and_does_not_rerun(bench, tmp_path, monkeypatch):
    cases = bench.dataset("dev")[:2]
    output = tmp_path / "run"
    model = Mock()
    model.model = bench.MUSE
    monkeypatch.setattr(bench, "MeasuredBackend", lambda _: model)
    monkeypatch.setattr(bench, "dataset", lambda _: cases)
    monkeypatch.setattr(bench, "identity", lambda *_: {"test": True})
    hold = '{"decision":"hold","values":[]}'
    model.generate.side_effect = [hold, KeyboardInterrupt(), hold]
    with pytest.raises(KeyboardInterrupt):
        bench.run(output, "dev", "muse", resume=False)
    manifest = output / "manifest.json"
    assert json.loads(manifest.read_bytes())["status"] == "failed"
    with monkeypatch.context() as scoped:
        scoped.setattr(bench, "identity", lambda *_: {"test": False})
        with pytest.raises(ValueError):
            bench.run(output, "dev", "muse", resume=True)
    bench.run(output, "dev", "muse", resume=True)
    assert model.generate.call_count == 3
    assert json.loads(manifest.read_bytes())["status"] == "complete"
    assert len(list(output.glob("case-*.json"))) == 2
    with pytest.raises(ValueError):
        bench.run(output, "dev", "muse", resume=True)
    with pytest.raises(ValueError):
        bench.run(bench.ROOT / "not-allowed", "dev", "muse", resume=False)


def test_transfer_family_is_fixed_disjoint_and_balanced(bench):
    from collections import Counter

    transfer = bench.dataset("transfer")
    assert len(transfer) == len({case.text for case in transfer}) == 64
    assert Counter(c.todo.state for c in transfer) == {
        "action": 32, "conditional": 8, "done": 8, "none": 8, "hold": 8,
    }
    assert sum(not any(s.role is Role.PRIVATE for s in c.gold) for c in transfer) == 16
    for split in ("dev", "independent"):
        assert not {x.text for x in transfer}.intersection(x.text for x in bench.dataset(split))


def test_notice_inputs_and_task_balance_are_fixed_without_scoring(bench):
    from notice_cases import LAYOUTS, REQUESTS

    cases = bench.dataset("notices")
    assert len(LAYOUTS) == 16 and len(REQUESTS) == 6
    assert len(cases) == len({c.text for c in cases}) == 96
    assert [c.todo for c in cases] == [t for _, t in REQUESTS] * len(LAYOUTS)
    assert sum(not any(s.role == Role.PRIVATE for s in c.gold) for c in cases) == 24
    assert sum(
        any(c.text[s.start:s.end] == c.text[t.start:t.end]
            for s in c.gold if s.role == Role.PRIVATE for t in c.gold if t.role == Role.DATE)
        for c in cases
    ) == 24
    for split in ("dev", "independent", "transfer"):
        assert not {c.text for c in cases}.intersection(x.text for x in bench.dataset(split))


def test_paired_denominators_exclude_different_rejections(bench):
    from compare_raw import paired

    from yomotsusaka.eval.mail_quality import evaluate

    case = Case("sample", (Candidate(0, 6, Role.PRIVATE, EntityKind.PERSON),), Todo("none", ()))
    good = evaluate([case], lambda _: case.gold, lambda _: case.todo)
    leak = evaluate([case], lambda _: [], lambda _: case.todo)
    hold = evaluate([case], lambda _: None, lambda _: case.todo)
    report = paired([good, hold, good, leak], [good, leak, hold, good])
    assert report["total"]["n"] == 4
    assert report["both_accepted"]["n"] == 2
    assert report["both_accepted"]["muse"]["leak"] == 1
    assert report["both_accepted"]["gemma"]["leak"] == 0
    assert report["both_todo_attempted"]["n"] == 1
    with pytest.raises(ValueError):
        paired([good], [])


def test_offline_comparison_requires_matched_experiment_identity(bench, tmp_path, monkeypatch):
    import compare_raw

    monkeypatch.setattr(bench, "dataset", lambda _: cases)
    cases = [Case("sample", (), Todo("none", ()))]
    monkeypatch.setattr(compare_raw, "dataset", lambda _: cases)
    model = Mock()
    model.generate.return_value = '{"decision":"hold","values":[]}'
    monkeypatch.setattr(bench, "MeasuredBackend", lambda chosen: model)
    monkeypatch.setattr(bench, "identity", lambda b, split: {
        "model": {"name": b.model.name, "digest": b.model.digest},
        "split": split, "input_sha256": bench.INPUTS[split], "revision": "test",
    })
    for name, choice in bench.MODELS.items():
        model.model = choice
        bench.run(tmp_path / name, "dev", name, resume=False)
    muse, gemma = tmp_path / "muse", tmp_path / "gemma"
    assert compare_raw.compare(muse, gemma)["both_accepted"]["n"] == 0
    path = gemma / "manifest.json"
    data = json.loads(path.read_bytes())
    data["config"]["revision"] = "other"
    bench.write(path, data)
    with pytest.raises(ValueError, match="only differing condition"):
        compare_raw.compare(muse, gemma)


def test_perfect_quote_control_is_offline_and_count_only(bench, monkeypatch):
    from compare_raw import guard_control

    monkeypatch.setattr(bench.OllamaBackend, "generate", Mock(side_effect=AssertionError))
    cases = [
        Case("氏名：人工名。", (Candidate(3, 6, Role.PRIVATE, EntityKind.PERSON),), Todo("none", ())),
        Case("お知らせです。", (), Todo("none", ())),
    ]
    muse = [{}, {"candidate_reason": "uncorroborated_clear"}]
    gemma = [{}, {"candidate_reason": "model_hold"}]
    report = guard_control(cases, muse, gemma)
    assert report["held"] == report["held_no_private"] == 1
    assert report["accepted"] == 1
    assert report["muse_same_hold"] == 1 and report["gemma_same_hold"] == 0
    assert "人工名" not in str(report)
    bench.OllamaBackend.generate.assert_not_called()


@pytest.mark.parametrize(("split", "size", "private", "documents"), [
    ("dev", 32, 40, 25), ("independent", 192, 313, 172), ("transfer", 64, 72, 48),
])
def test_known_correct_and_corrupted_quotes_offline(bench, split, size, private, documents):
    from guard_controls import controls, local_mail

    result = controls(local_mail, bench.dataset(split))
    assert result["correct"] == {"accepted": size}
    for trial in ("omit", "remove_first", "remove_last", "empty"):
        assert sum(result[trial].values()) == (documents if trial == "empty" else private)
        assert result[trial]["accepted"] == 0


def test_guard_control_checks_the_projection_after_quote_resolution(bench):
    from guard_controls import adjudicate

    from yomotsusaka.redactor import Span

    # Simulate a locator that selected just one of two equal occurrences.
    clock = f"{11:02d}:{15:02d}"
    guard = Mock()
    guard._resolve.return_value = [Span(0, len(clock), EntityKind.ID_NUMBER)]
    assert adjudicate(guard, f"{clock} / {clock}", "") == (None, "validator")
