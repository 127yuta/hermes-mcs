"""確定した訪問の予定を知らせる宛先の確かめと送出可否の規則（#674 の契約層）。

宛先・同意・停止の台帳は #726。ここはその読取りが返した状態から、
「送れる」かどうかと、連絡の経路の記録の区別を決める。実送信はしない。

決めごと:
- 宛先を初めて使うときは、確かめ（定型の1通と合言葉を電話か対面で確認し、
  職員が「確かめた」と記録）が済むまで使えない。返事の自動取込は作らない。
- 送れるのは、確かめ済み・有効な同意・止める申し出なし・対象者が部屋にいる
  ことを確認できた場合だけ。どれか分からなければ送らず理由を示す。
- 経路の記録は別の事実: 電話で伝えた記録は MCS で送ったことにしない。
  受付を記録しただけでは連絡済みにしない。
- 承認は宛先・本文・予定の版に結ぶ（#942 の基盤）。宛先変更・同室の別患者・
  予定取消・二重押下で旧承認による投稿は0。
- 知らせたあと予定が変わったら「知らせ直しが要る」を出す（自動では送らない）。
- 送信不可でも手動の連絡記録（#655）へ戻れる。
"""

REASONS = {
    "unverified": "宛先の確かめが済んでいません。",
    "no_consent": "有効な同意がありません。",
    "stop_requested": "止める申し出があります。",
    "membership_unknown": "対象者が部屋にいるか確認できていません。到達を推定しません。",
    "cancelled": "予定が取り消されています。",
    "wrong_patient": "同じ部屋の別の患者の宛先です。",
}


def destination_sendable(dest):
    """#726 の読取りの結果から送出可否を決める。送れないときは理由を返す。

    dest: verified（確かめ済み）, consent_valid, stop_requested,
    membership_confirmed（対象者が部屋にいると確認）, visit_cancelled,
    patient_matches（この部屋の患者と一致）。
    """
    for key, reason in (("verified", "unverified"), ("consent_valid", "no_consent"),
                        ("membership_confirmed", "membership_unknown")):
        if not dest.get(key):
            return {"sendable": False, "reason": reason, "message": REASONS[reason]}
    if dest.get("stop_requested"):
        return {"sendable": False, "reason": "stop_requested", "message": REASONS["stop_requested"]}
    if dest.get("visit_cancelled"):
        return {"sendable": False, "reason": "cancelled", "message": REASONS["cancelled"]}
    if dest.get("patient_matches") is False:
        return {"sendable": False, "reason": "wrong_patient", "message": REASONS["wrong_patient"]}
    return {"sendable": True}


def record_contact(log, *, channel, kind, at, actor):
    """連絡の記録は経路ごと別の事実。受付（accepted）は連絡済みにしない。

    kind: accepted（受付）/ handed（中継に渡した）/ phone_done（電話で伝えた）。
    """
    entry = {"channel": channel, "kind": kind, "at": at, "actor": actor}
    log.append(entry)
    return entry


def is_notified(log, *, channel):
    """その経路で伝えたことになるのは handed だけ。受付や他経路は数えない。"""
    return any(e["channel"] == channel and e["kind"] == "handed" for e in log)


def renotification_needed(notified_entries, *, current_version):
    """知らせたあと予定が変わったら知らせ直しが要る。自動では送らない。"""
    stale = [e for e in notified_entries if e.get("schedule_version") != current_version]
    if not stale:
        return {"needed": False}
    return {"needed": True, "entries": stale,
            "note": "前に知らせた予定から変わりました。知らせ直しは人が決めます。"}


def double_submit_guard(existing_receipt, new_receipt):
    """二重押下: 同じ宛先・本文・版の承認が既にあれば新しい投稿を作らない。"""
    if existing_receipt and existing_receipt["approval"] == new_receipt["approval"]:
        return {"duplicate": True, "use": existing_receipt["receipt_id"],
                "note": "同じ案内はもう受け付けています。"}
    return {"duplicate": False}
