"""Single-inference and replay controls. These tests require neither git nor Ollama."""

import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from yomotsusaka import local_mail
from yomotsusaka.eval.mail_quality import Candidate, Case, Role
from yomotsusaka.schemas import EntityKind, Todo


@pytest.fixture
def pair(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "experiments/ollama-mail-redaction-todo"))
    import paired_guard
    return paired_guard


def private_case():
    label, code = "参加者番号 / ", "ART-" + str(101)
    return Case(label + code, (
        Candidate(len(label), len(label + code), Role.PRIVATE, EntityKind.ID_NUMBER),
    ), Todo("none", ()))


def refusal(*_):
    raise local_mail.MailHold("private_residual")


def test_both_arms_share_one_prompt_and_one_anonymized_task(pair):
    case = private_case()
    backend = Mock()
    reply = pair.response(pair.quotes(case))
    backend.generate.side_effect = [reply, '{"state":"none","actions":[]}']
    row = pair.measure(case, backend, reference=local_mail)
    assert backend.generate.call_count == 2
    first, second = backend.generate.call_args_list
    normal = Mock()
    normal.generate.return_value = reply
    local_mail.LocalMailProposer(normal).propose(case.text)
    assert first == normal.generate.call_args
    assert "<ID_NUMBER_" in second.args[0]
    assert case.text[case.gold[0].start:] not in second.args[0] + json.dumps(row)
    assert row["group"] == "common" and row["quote_exact"]
    assert row["candidate"] == row["reference"]
    pair.verify(case, row, local_mail)


def test_gained_document_uses_same_response_and_rejects_misaligned_replay(pair):
    case = private_case()
    backend = Mock()
    backend.generate.side_effect = [pair.response(pair.quotes(case)), '{"state":"none","actions":[]}']
    reference = SimpleNamespace(_resolve=refusal, MailHold=local_mail.MailHold)
    row = pair.measure(case, backend, reference=reference)
    assert row["quote_exact"] and row["group"] == "gained"
    assert row["reference"]["candidate_reason"] == "private_residual"
    assert row["candidate"]["score"]["documents"]["joint_ready_exact"] == 1
    assert backend.generate.call_count == 2
    pair.verify(case, row, reference)
    row["group"] = "lost"
    with pytest.raises(ValueError, match="comparison group"):
        pair.verify(case, row, reference)


def test_known_leak_on_reference_is_counted_without_invoking_todo(pair):
    case = private_case()
    backend = Mock()
    backend.generate.return_value = pair.response([])
    reference = SimpleNamespace(_resolve=lambda *_: [], MailHold=local_mail.MailHold)
    row = pair.measure(case, backend, reference=reference)
    assert backend.generate.call_count == 1
    assert row["group"] == "lost" and not row["quote_exact"]
    report = pair.aggregate([case], [row])
    assert report["groups"]["lost"]["reference"]["literal_leaks"] == 1
    assert report["reference"]["redaction"]["documents_with_leak"] == 1
    assert report["reference"]["todo"]["attempted"] == 0


@pytest.mark.parametrize("reply", [
    "unstructured",
    '{"decision":"redact","values":[{"value":"absent","kind":"PERSON"}]}',
    '{"decision":"redact","values":[{"value":"present","kind":"other"}]}',
])
def test_no_free_form_replies_retained(pair, reply):
    backend = Mock()
    backend.generate.return_value = reply
    case = private_case()
    row = pair.measure(case, backend, reference=local_mail)
    assert row["proposal"] is None and not row["quote_exact"]
    assert row["group"] == "both_held"
    pair.verify(case, row, local_mail)
    assert not any(value in json.dumps(row) for value in ("unstructured", "absent", "other"))
    assert backend.generate.call_count == 1


def test_replay_offline_recomputes_groups_controls_positions_and_counts(
    pair, tmp_path, monkeypatch,
):
    import benchmark_raw

    case = private_case()
    backend = Mock(model=pair.MUSE)
    backend.generate.side_effect = [pair.response(pair.quotes(case)), '{"state":"none","actions":[]}']
    monkeypatch.setattr(benchmark_raw, "dataset", lambda _: [case])
    monkeypatch.setattr(pair, "dataset", lambda _: [case])
    monkeypatch.setattr(pair, "baseline", lambda: local_mail)
    monkeypatch.setattr(benchmark_raw, "identity", lambda *_: {
        "model": pair.asdict(pair.MUSE), "split": "dev", "input_sha256": pair.INPUTS["dev"],
    })
    output = tmp_path / "run"
    pair.collect(output, "dev", backend, partial(pair.measure, reference=local_mail),
                 pair.aggregate, {"reference": pair.BASE}, resume=False)
    assert pair.replay(output)["groups"]["common"]["n"] == 1
    assert backend.generate.call_count == 2
    path = output / "case-000.json"
    row = json.loads(path.read_bytes())
    row["candidate"]["spans"][0][0] += 1
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="incorrect spans"):
        pair.replay(output)
