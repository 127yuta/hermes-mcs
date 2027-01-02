"""予定の変更を MCS の部屋へ知らせる投稿の下書きの規則（#677 の契約層）。

実送信はしない。送るかどうかは人が1件ずつ決め、送出は #942 の基盤と共通契約に従う。

決めごと（issue・聞き取り E3・#672 の経路決定どおり）:
- 下書きは患者ごと・その日の変更を1件に束ねる（1日1回にまとめる）。
- 比べるのは相手へ伝えた時刻（案内済み）と新しい時刻。直前の編集値ではない。
  連絡の根拠が不明なら元の時刻を推測しない。
- 差が解消したら新しい案内は作らない（10時→11時案→10時確定で新規案内0）。
  不要になった旧案は明示するが、別窓口への案内・手編集・結果不明があるものは
  一括で破棄しない。
- 載せるのは日・時間帯・変更の前後・事業所の名前だけ。薬・病名・備考は載せない。
- 承認のあとに予定が変われば差分を示して旧承認を失効させ、変わった分は送らない。
- 施設のグループの部屋へは入居者の名前を並べない。
- 部屋のない患者・結ばれていない患者には電話や紙への導線を出す。
"""

ALLOWED_FACTS = ("day", "time_slot", "before", "after", "office_name")
FORBIDDEN_NOTE = "薬・病名・備考は載せません。"

DRAFT_STATES = ("unsent", "hand_edited", "sent", "unknown", "cancelled")


def diff_against_notified(notified, current):
    """相手に伝えた時刻と新しい時刻の差。根拠が不明なら推測しない（None）。"""
    if notified is None or notified.get("basis_unknown"):
        return None
    if notified.get("time_slot") == current.get("time_slot") and notified.get("day") == current.get("day"):
        return {"changed": False}
    return {"changed": True, "before": notified.get("time_slot"), "after": current.get("time_slot"),
            "day": current.get("day")}


def should_draft(notified, current):
    """差が解消していれば新しい案内は作らない。10→11案→10確定で0。"""
    diff = diff_against_notified(notified, current)
    if diff is None:
        return {"draft": False, "reason": "basis_unknown",
                "note": "相手へ伝えた時刻が分かりません。元の時刻を推測しません。"}
    if not diff["changed"]:
        return {"draft": False, "reason": "no_diff"}
    return {"draft": True, "diff": diff}


def draft_body(diff, *, office_name):
    """本文は許された項目だけ。薬・病名・備考は入らない。"""
    lines = [f"{diff['day']}の訪問についてお知らせします。",
             f"時間が{diff['before']}から{diff['after']}に変わりました。",
             office_name]
    return {"text": "\n".join(lines), "facts": {k: diff.get(k) for k in ALLOWED_FACTS if k in diff or k == "office_name"},
            "note": FORBIDDEN_NOTE}


def wording_is_clean(text):
    """本文に許された項目以外が入っていないかの構造検査（時刻と日と事業所名だけ）。"""
    banned = ("病名", "備考", "mg", "錠", "残薬", "処方")  # 「薬」単体は薬局の名前に含まれるので対象外
    return not any(word in text for word in banned)


def supersede_prior(priors, *, diff_resolved):
    """不要になった旧案の扱い。一括破棄しない。

    priors: 未送信の旧案の列（state, hand_edited, alternate_channel, result_unknown）。
    差が解消したとき、明示はするが手編集・別窓口・結果不明のものは残す。
    """
    kept, obsolete = [], []
    for prior in priors:
        protected = prior.get("hand_edited") or prior.get("alternate_channel") or prior.get("result_unknown")
        if diff_resolved and not protected:
            obsolete.append({**prior, "mark": "不要になった案内です",
                             "note": "差が解消しました。破棄は人が決めます。"})
        else:
            kept.append(prior)
    return {"kept": kept, "obsolete": obsolete,
            "note": "別窓口・手編集・結果不明の案内は一括で破棄しません。"}


def approval_invalidated(draft, current_version):
    """承認後に予定が変わったか。変わっていれば旧承認は失効し、差分を示す。"""
    return draft["schedule_version"] != current_version


def group_room_text(room_kind, resident_names):
    """グループの部屋には入居者の名前を並べない。"""
    if room_kind == "facility_group":
        return {"allowed": bool(not resident_names),
                "note": "共有の部屋へは入居者の名前を並べた知らせを出しません。"}
    return {"allowed": True}


def fallback_channel(has_room):
    """部屋のない患者には紙や電話への導線。"""
    if has_room:
        return None
    return {"channel": "phone_or_paper", "note": "MCS の部屋が結ばれていません。電話や紙で伝えてください。"}
