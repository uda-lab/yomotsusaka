"""Controls for the private boundary. Only artificial values are synthesized."""

import json
from unittest.mock import Mock

import pytest

from yomotsusaka.local_mail import LocalMailProposer, MailHold
from yomotsusaka.redactor import redact
from yomotsusaka.schemas import DocumentManifest, EntityKind
from yomotsusaka.validator import Validator


def resolve(text, *values):
    backend = Mock()
    backend.generate.return_value = json.dumps({
        "decision": "redact" if values else "clear",
        "values": [dict(value=value, kind=kind) for value, kind in values],
    })
    return LocalMailProposer(backend).propose(text)


@pytest.mark.parametrize("separator", [" / ", " ／ ", " → ", "⇒", "＝", "は", "："])
def test_whole_private_field_requires_its_own_complete_mask(separator):
    value = "ST." + format(324, "08x")
    text = f"受講者番号{separator}{value}\n共用の窓口はoffice@example.invalid。"
    assert len(resolve(text, (value, "ID_NUMBER"))) == 1
    for args in [(), ((value[3:], "ID_NUMBER"),)]:
        with pytest.raises(MailHold):
            resolve(text, *args)


@pytest.mark.parametrize("field", [
    "物品の資産記号", "貸出用機材の管理番号", "公開の展示品コード",
    "共用備品の分類記号", "機材管理用の備品コード",
])
def test_positive_object_and_code_evidence(field):
    assert resolve(f"{field}：BOX/0123。") == []


@pytest.mark.parametrize("field", [
    "個人の物品番号", "未公開の機材番号", "貸出用物品の担当者番号",
    "備品コードではない", "私用の機材管理番号", "物品の照会番号",
    "公開禁止の展示品記号", "名簿のコード", "非公開：物品の資産記号",
    "担当者：氏名　人工の甲　物品の資産記号", "番号 / 備品番号",
])
def test_neither_public_evidence_elsewhere_nor_an_object_substring_is_enough(field):
    with pytest.raises(MailHold):
        resolve(f"共用窓口はoffice@example.invalid。{field}：BOX/0123。")


@pytest.mark.parametrize("field", [
    "宛名（受講者）：", "姓名 / ", "届出人 ⇒ ", "氏名は", "氏名　",
])
def test_empty_and_partially_quoted_names_cannot_pass_with_another_public_field(field):
    prefix, suffix = "人工の", "甲乙"
    text = f"物品の資産記号：BOX/0123。\n{field}{prefix}{suffix}。"
    for args in [(), ((prefix, "PERSON"),), ((suffix, "PERSON"),)]:
        with pytest.raises(MailHold):
            resolve(text, *args)


@pytest.mark.parametrize("separator", [" / ", " ／ ", " → ", "：", "　", ""])
def test_prior_unmasked_field_cannot_borrow_a_trailing_mask(separator):
    code = "TEST-" + str(45)
    text = f"宛名{separator}人工の甲　受講者番号 / {code}。"
    with pytest.raises(MailHold):
        resolve(text, (code, "ID_NUMBER"))


@pytest.mark.parametrize("private_first", [True, False])
def test_clock_identifier_cannot_hide_behind_another_mask(private_first):
    clock = f"{14:02d}:{25:02d}"
    address = "member" + "@example.invalid"
    fields = [
        f"本人専用の照合符号 → {clock}", f"開場予定　{clock}", f"閉場予定は{clock}",
        f"直通アドレス＝{address}",
    ]
    text = "\n".join(fields if private_first else reversed(fields))
    with pytest.raises(MailHold):
        resolve(text, (address, "CUSTOM"))
    spans = resolve(text, (address, "CUSTOM"), (clock, "ID_NUMBER"))
    assert sum(span.kind is EntityKind.ID_NUMBER for span in spans) == 3
    projection, entities, entries = redact(text, spans)
    Validator().validate(DocumentManifest(
        doc_id="case", source_ref="case", redacted_text=projection, entities=entities,
    ), entries)


@pytest.mark.parametrize("text", [
    "他の連絡先 / second@example.invalid", "照合符号 → 14:00", "受講票＝11/23",
    "本人の照合符号 15時20分", "別名：試験用", "限定共有：公開窓口はoffice@example.invalid",
    "非公開、共用の窓口はoffice@example.invalid", "未公開の物品の資産記号：BOX/0123",
])
def test_unknown_or_restricted_fields_are_not_cleared_by_public_evidence(text):
    with pytest.raises(MailHold):
        resolve(f"一般公開の展示品番号＝BOX/0123。\n{text}。")


@pytest.mark.parametrize("first", [
    "氏名　人工の甲", "氏名 人工の甲", "宛名　人工の甲", "氏名（人工の甲）",
    "本人の番号　12", "受講者番号 / 12", "会員番号は12",
])
def test_suffix_mask_does_not_justify_releasing_the_first_value(first):
    code = "MEM-" + str(45)
    with pytest.raises(MailHold):
        resolve(f"{first} / {code}。", (code, "ID_NUMBER"))


@pytest.mark.parametrize("warning", [
    "未公開、", "社外秘。", "外部非開示\n", "公開しません。", "共有禁止、", "内部限定。",
])
def test_standalone_restriction_survives_field_boundaries(warning):
    with pytest.raises(MailHold):
        resolve(f"{warning}公開の窓口はoffice@example.invalid。")


def test_request_that_mentions_mail_is_not_an_unmasked_assignment():
    assert resolve("共用窓口はoffice@example.invalid。以前の「メールで連絡」は撤回します。") == []
