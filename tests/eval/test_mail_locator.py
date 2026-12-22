"""Deterministic comparison of occurrence scoring and the literal-value vault rule."""

from unittest.mock import Mock

import pytest

from yomotsusaka.eval.mail_quality import Candidate, Case, Role, Todo, evaluate, private_only
from yomotsusaka.local_mail import LocalMailProposer, MailHold
from yomotsusaka.redactor import Span, redact
from yomotsusaka.schemas import DocumentManifest, EntityKind
from yomotsusaka.validator import ValidationError, Validator


def locate(text: str, prefix: str, value: str, suffix: str) -> list[Span]:
    """Experimental locator: one exact context match, never the first of many."""
    quote = prefix + value + suffix
    offset = text.find(quote)
    if (
        not value.strip() or not prefix.strip() or offset < 0
        or text.find(quote, offset + 1) >= 0
    ):
        raise MailHold("ambiguous_locator")
    start = offset + len(prefix)
    return [Span(start, start + len(value), EntityKind.ID_NUMBER)]


def validate(text: str, spans: list[Span]) -> None:
    projection, entities, entries = redact(text, spans)
    manifest = DocumentManifest(
        doc_id="case", source_ref="case", redacted_text=projection, entities=entities
    )
    Validator().validate(manifest, entries)


@pytest.mark.parametrize("private_first", [False, True])
def test_context_selects_only_private_occurrence_but_literal_validator_blocks_it(private_first):
    blocks = ["開始予定は14:00。", "会員番号は14:00。"]
    text = "".join(reversed(blocks) if private_first else blocks)
    private = text.index("会員番号は") + len("会員番号は")
    public = text.index("開始予定は") + len("開始予定は")
    case = Case(text, (
        Candidate(private, private + 5, Role.PRIVATE, EntityKind.ID_NUMBER),
        Candidate(public, public + 5, Role.DATE),
    ), Todo("none", ()))
    # The locator comes from a simulated quotation, never from the gold coordinates.
    precise = locate(text, "会員番号は", "14:00", "。")
    assert [(s.start, s.end) for s in precise] == [(private, private + 5)]
    engine = Mock()
    engine.generate.return_value = (
        '{"decision":"redact","values":[{"value":"14:00","kind":"ID_NUMBER"}]}'
    )
    conservative = LocalMailProposer(engine).propose(text)
    for spans, date_chars in ((precise, 0), (conservative, 5)):
        report = evaluate([case], lambda _: private_only(spans), lambda _: case.todo)
        assert report["redaction"]["documents_with_leak"] == 0
        assert report["redaction"]["documents_with_excess"] == 0
        assert report["redaction"]["dates_masked_chars"] == date_chars
    with pytest.raises(ValidationError, match="raw private value"):
        validate(text, precise)
    validate(text, conservative)


@pytest.mark.parametrize("prefix", ["", "番号は", "未記載の欄："])
def test_missing_or_nonunique_context_holds(prefix):
    with pytest.raises(MailHold, match="ambiguous_locator"):
        locate("番号は14:00。番号は14:00。", prefix, "14:00", "。")


def test_clear_and_partial_quote_controls_share_one_public_field():
    engine = Mock()
    engine.generate.return_value = '{"decision":"clear","values":[]}'
    proposer = LocalMailProposer(engine)
    public = "共用窓口はdesk@example.invalid。"
    assert proposer.propose(public) == []
    text = public + "姓名：試験用サンプルABCD。"
    with pytest.raises(MailHold, match="private_residual"):
        proposer.propose(text)
    engine.generate.return_value = (
        '{"decision":"redact","values":[{"value":"ABCD","kind":"ID_NUMBER"}]}'
    )
    with pytest.raises(MailHold, match="private_residual"):
        proposer.propose(text)
