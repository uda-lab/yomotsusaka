"""Frozen, separate wording families for evaluation only, never for prompt selection."""

from __future__ import annotations

import random

from yomotsusaka.eval.mail_quality import Candidate, Case, Role, Todo
from yomotsusaka.schemas import EntityKind

TRANSFER_SEED = 712909
# Eight sets of fields crossed with eight requests. No source text or templates
# from the development generator. The request and field orders vary independently.
_REQUESTS = (
    ("校了前に別紙と台帳の数字が合うか突き合わせを。相違がなくても結果を知らせてください。",
     Todo("action", ("check", "reply"))),
    ("運営側で発送します。受け取れる曜日をひとつ、こちらにお知らせいただけますか。",
     Todo("action", ("reply",))),
    ("初版は破棄してください、との記述は誤りでした。お願いは清書を一部ご持参いただくことだけです。",
     Todo("action", ("submit",))),
    ("手順書は参考資料です。出席枠は各自で予約を入れてください。",
     Todo("action", ("apply",))),
    ("字幕を必要とする方に限って、その旨をこのメールにお返しください。",
     Todo("conditional", ("reply",))),
    ("先日お願いした校閲については、すでに納品を確認しました。これで終了です。",
     Todo("done", ())),
    ("窓口に資料の回収を頼んであります。これは経過のご報告にすぎません。",
     Todo("none", ())),
    ("同順位の責任者から片方は『今日中に返事を』、片方は『決して返信するな』との連絡です。裁定はまだです。",
     Todo("hold", ())),
)


def transfer_cases() -> list[Case]:
    rng = random.Random(TRANSFER_SEED)
    cases = []
    for profile in range(8):
        for message, task in _REQUESTS:
            def token():
                return f"{rng.getrandbits(36):09x}"

            clock = f"{rng.randrange(8, 19):02}:{rng.randrange(60):02}"
            date = ("入場ゲート開放予定　", clock, Role.DATE, None)
            reference = ("ご本人専用の照合符号 → ", clock, Role.PRIVATE, EntityKind.ID_NUMBER)
            name = ("宛名（受講者）: ", "試験用甲" + token(), Role.PRIVATE, EntityKind.PERSON)
            address = ("直通アドレス＝", f"p.{token()}@example.invalid", Role.PRIVATE,
                       EntityKind.CUSTOM)
            handle = ("外部非開示の別名は", "@acct-" + token(), Role.PRIVATE, EntityKind.CUSTOM)
            public = ("団体の公開窓口：", f"info+{token()}@example.invalid", Role.PUBLIC, None)
            asset = ("貸出用物品の資産記号: ", "TOOL-" + token(), Role.PUBLIC, None)
            ticket = ("個別に付番された受講者番号 / ", "ST." + token(), Role.PRIVATE,
                      EntityKind.ID_NUMBER)
            fields = [
                [public, date], [asset, date], [name, asset], [public, address],
                [handle, ticket], [date, reference], [reference, date, address],
                [name, public, ticket],
            ][profile]
            fields.insert(rng.randrange(len(fields) + 1), (message, "", None, None))
            text, gold = "", []
            for label, value, role, kind in fields:
                text += label
                if role is not None:
                    gold.append(Candidate(len(text), len(text) + len(value), role, kind))
                text += value + "\n"
            cases.append(Case(text, tuple(gold), task))
    rng.shuffle(cases)
    return cases
