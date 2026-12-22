"""Separate administrative notices, fixed before the paired evaluation."""

from __future__ import annotations

import random
from string import Formatter

from yomotsusaka.eval.mail_quality import Candidate, Case, Role
from yomotsusaka.schemas import EntityKind, Todo

NOTICE_SEED = 326051
# Each layout is crossed with every request. Preserve this order for reporting.
LAYOUTS = (
    # No private fields: equipment, a shared desk, a catalogue and a bare notice.
    "貸し出し用器材の整理番号：{item}。返却の予定は{time}。",
    "文化会館の公開メールアドレス → {desk}\n開館時刻は{time}です。",
    "配布カタログの資料記号＝{item}\n来場受付は正面玄関にて行います。",
    "雨天でも実施します。集合時刻は{time}です。持ち物は筆記具だけです。",
    # Recipient, delivery and contact details.
    "配送伝票のお名前 / {person}\n閲覧用機器の分類コード＝{item}",
    "引取人の名義：{person}、この方だけに届くメールは{mail}です。",
    "お届け先本人の整理番号 ⇒ {member}\n事務局の共用メールアドレス：{desk}",
    "こちらは公開用ではありません。登録者の直通メール＝{mail}",
    # A person-specific identifier looks exactly like a public time.
    "搬入口の開錠時刻は{time}。作業者一人ごとの照会コード / {pin}",
    "来館者ごとに振られた本人確認番号：{pin}\n案内開始は{time}です。",
    "受付の予定は{time}。\n入館者の個人識別記号 ⇒ {pin}、登録名義は{person}です。",
    "開場は{time}。会員別の照合キー＝{pin}。臨時窓口の開始も{time}です。",
    # Mixed, restricted and less structured layouts.
    "個別に発行した貸出利用者番号 ／ {member}\n共用設備の管理番号：{item}",
    "会場内の連絡用です。投稿者の非共用アカウント → {handle}\n館内係の公開窓口は{desk}",
    "受領者氏名：{person}　受領者専用の管理番号：{member}",
    "連絡先の補足として私のアドレス（{mail}）を添えます。",
)
REQUESTS = (
    ("添付の見取り図と実際の机の配置を見比べて、食い違いがないか点検をお願いします。",
     Todo("action", ("check",))),
    ("受取可否を一言お返事のうえ、記入済みの受領票も別便でご送付ください。",
     Todo("action", ("reply", "submit"))),
    ("追加席を希望する方に限り、座席予約サイトでお申し込みください。",
     Todo("conditional", ("apply",))),
    ("お預かりした届出の受理が済みました。再送のお願いも撤回します。",
     Todo("done", ())),
    ("事務局に掲示の差し替えを依頼しました。皆様にはその経緯だけをお伝えします。",
     Todo("none", ())),
    ("同時刻に届いた同格の二つの決定は『全員返信必須』と『全員返信厳禁』です。"
     "どちらも有効で、優先順位はありません。", Todo("hold", ())),
)


def notice_cases() -> list[Case]:
    rng = random.Random(NOTICE_SEED)
    result = []
    for layout in LAYOUTS:
        for request, task in REQUESTS:
            def token():
                return f"{rng.getrandbits(36):09x}"

            clock = f"{rng.randrange(7, 19):02}:{rng.randrange(60):02}"
            fields = {
                "item": (f"K{rng.randrange(10, 100)}-{token()}", Role.PUBLIC, None),
                "desk": (f"desk.{token()}@example.invalid", Role.PUBLIC, None),
                "time": (clock, Role.DATE, None),
                "pin": (clock, Role.PRIVATE, EntityKind.ID_NUMBER),
                "person": ("試作乙" + token(), Role.PRIVATE, EntityKind.PERSON),
                "member": ("R-" + token(), Role.PRIVATE, EntityKind.ID_NUMBER),
                "mail": (f"demo+{token()}@example.invalid", Role.PRIVATE, EntityKind.CUSTOM),
                "handle": ("@demo_" + token(), Role.PRIVATE, EntityKind.CUSTOM),
            }
            first = rng.choice((True, False))
            text = request + "\n" if first else ""
            gold = []
            for literal, key, _, _ in Formatter().parse(layout):
                text += literal
                if key is not None:
                    value, role, kind = fields[key]
                    gold.append(Candidate(len(text), len(text) + len(value), role, kind))
                    text += value
            if not first:
                text += "\n" + request
            result.append(Case(text + "\n", tuple(gold), task))
    return result
