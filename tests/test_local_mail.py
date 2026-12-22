"""Offline controls for the raw local candidate and redacted task boundaries."""

import json
from unittest.mock import Mock

import pytest

from yomotsusaka.inference_backend import InferenceBackendError
from yomotsusaka.local_mail import LocalMailProposer, MailHold, extract_todo
from yomotsusaka.ollama_backend import OllamaBackend
from yomotsusaka.schemas import EntityKind


def candidates(text, decision, *values):
    backend = Mock()
    backend.generate.return_value = json.dumps({
        "decision": decision, "values": [{"value": s, "kind": k} for s, k in values],
    })
    spans = LocalMailProposer(backend).propose(text)
    assert backend.generate.call_count == 1
    assert "decision" in backend.generate.call_args.kwargs["schema"]["required"]
    return spans


def test_clear_needs_positive_public_evidence():
    assert candidates("公開連絡先はdesk@example.invalid。", "clear") == []
    for text in (
        "", "資料を確認。", "ID: 14:00", "非公開のメール：desk@example.invalid",
        "公開連絡先はdesk@example.invalid。学籍番号：14:00",
        "公開連絡先はdesk@example.invalid。別の連絡はtest@example.invalid",
    ):
        with pytest.raises(MailHold):
            candidates(text, "clear")


def test_mask_every_occurrence_including_time_with_same_spelling():
    text = "開始は14:00。会員番号：14:00。"
    spans = candidates(text, "redact", ("14:00", "ID_NUMBER"))
    assert len(spans) == 2
    assert all(s.kind is EntityKind.ID_NUMBER for s in spans)
    assert spans[0].start == text.index("14:00")
    assert spans[1].start == text.rindex("14:00")


@pytest.mark.parametrize(("decision", "items", "reason"), [
    ("clear", [("alpha", "PERSON")], "invalid_decision"),
    ("redact", [], "invalid_decision"),
    ("hold", [], "model_hold"),
    ("redact", [("alpha", "DATE")], "invalid_record"),
    ("redact", [("alpha", "PERSON")], "partial_quote"),
    ("redact", [("unknown", "PERSON")], "unmatched_quote"),
    ("redact", [("sample-alpha", "PERSON")] * 2, "overlap"),
])
def test_refuse_inconsistent_or_incomplete_quotes(decision, items, reason):
    with pytest.raises(MailHold) as caught:
        candidates("氏名：sample-alpha。", decision, *items)
    assert caught.value.reason == reason
    assert "alpha" not in str(caught.value)


def test_duplicate_keys_do_not_override_a_hold():
    backend = Mock()
    backend.generate.return_value = '{"decision":"hold","decision":"clear","values":[]}'
    with pytest.raises(MailHold, match="invalid_json"):
        LocalMailProposer(backend).propose("公開連絡先はdesk@example.invalid。")


@pytest.mark.parametrize("response", [
    '{"state":"done","actions":["check"]}', '{"state":"action","actions":[]}',
    '{"state":"action","actions":["check","check"]}', '{"state":"none","actions":[{}]}',
    '{"state":"done","actions":[],"text":"unsafe"}',
])
def test_todo_rejects_unsupported_content_and_conflicts(response):
    backend = Mock()
    backend.generate.return_value = response
    with pytest.raises(MailHold):
        extract_todo(backend, "送付不要")
    assert "actions" in backend.generate.call_args.kwargs["schema"]["required"]


def test_context_guard_and_nonstop_are_holds(monkeypatch):
    backend = OllamaBackend()
    call = Mock()
    monkeypatch.setattr(backend, "_json", call)
    with pytest.raises(InferenceBackendError) as caught:
        backend.generate("長" * 4000)
    assert caught.value.reason == "ollama_context_limit"
    call.assert_not_called()
    monkeypatch.setattr(backend, "_require_model", lambda: None)
    call.return_value = {"done_reason": "length"}
    with pytest.raises(InferenceBackendError) as caught:
        backend.generate("文", schema={"type": "object"})
    assert caught.value.reason == "ollama_truncated"
    assert json.loads(call.call_args.kwargs["body"])["format"] == {"type": "object"}


def test_distinct_fields_require_both_values_to_be_removed():
    text = "氏名：人工の甲、社員番号：DEMO-001。"
    spans = candidates(text, "redact", ("人工の甲", "PERSON"), ("DEMO-001", "ID_NUMBER"))
    assert [s.kind for s in spans] == [EntityKind.PERSON, EntityKind.ID_NUMBER]
