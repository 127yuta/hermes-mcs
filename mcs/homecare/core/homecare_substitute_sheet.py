"""代わりに訪問する職員のための1枚の組立て（#659 の契約層）。

初めて行く人向けに、行き方・注意・連絡先・今回届けるもの・直近の変化を並べる。
既にある読取りを並べるだけで新しい記録は作らない。

決めごと:
- 並べる順は固定: 変更点と今回の未解決を先に、道順や写真は後（必要時だけ開く）。
- 印刷の既定では写真と「訪問票だけ」の印の付いた注意（鍵の場所など）を外す。
  この帳票は住所と電話が目的なので #650/#569 の既定とは逆に入れる——帳票ごとの
  既定として mark し、紙を持ち出す運用は所有者の決定を待つ。
- 未取得の資料は空欄にせず「未取得」と時点を示す。古い概要には時点を付ける。
- 代行の担当にだけ出し、同行（#1188）だけでは主担当向けの権限を付けない。
  個人の閲覧済み・私的な入力は引き継がない。
- 同名の別患者の区別は呼出し側の患者解決に委ね、ここでは patient_id をそのまま使う。
"""
ORDER = ("changes", "pending", "access", "cautions", "contacts", "delivery", "recent")

NOT_FETCHED = "未取得です"
STALE = "時点が古い記載です"

# 印刷の既定で外す注意の印（#645 の「訪問票だけ」）
SHEET_ONLY_TAG = "sheet_only"


def assemble(*, visit, patient, access_note, caution_note, tags, contacts,
             delivery_lines, recent_changes, pending_items, photos,
             substitutions, fetched_at=None):
    """代行の1枚を組み立てる。すべて読取りの結果を受け取り、DBは触らない。

    visit: 訪問行（visit_id, patient_id, visit_date, assignee）。substitutions は
    #701 の担当確定（代行なら1件）。photos は行き方の写真の参照（未取得は None）。
    """
    sheet = {"visit_id": visit["visit_id"], "patient_id": visit["patient_id"],
             "substitute": bool(substitutions), "sections": {}, "notes": []}
    if not substitutions:
        sheet["notes"].append("代行ではない訪問には出しません。")
    sections = {}
    sections["changes"] = {
        "items": [s for s in substitutions],
        "note": "今回だけ違うことを先に示します。普段どおりなら空です。",
    }
    sections["pending"] = {"items": list(pending_items or []),
                           "note": "未回答・当日の変更だけ。解決済みは並べません。"}
    access = {"address": patient.get("address"), "access_note": access_note,
              "photos": list(photos or [])}
    if photos is None:
        access["photos_note"] = NOT_FETCHED
    sections["access"] = access
    sections["cautions"] = {"caution_note": caution_note, "tags": list(tags or [])}
    sections["contacts"] = {"items": sorted(contacts or [], key=lambda c: not c.get("preferred"))}
    sections["delivery"] = {"lines": list(delivery_lines or []),
                            "note": "届ける薬と処方の違いだけ。普段どおりなら空です。"}
    sections["recent"] = {"items": list(recent_changes or []),
                          "fetched_at": fetched_at}
    if fetched_at is None:
        sections["recent"]["note"] = NOT_FETCHED
    sheet["sections"] = sections
    sheet["order"] = list(ORDER)
    return sheet


def print_variant(sheet):
    """印刷用の既定: 写真と「訪問票だけ」の注意を外す。住所・電話は残す（この帳票の既定）。"""
    variant = {"visit_id": sheet["visit_id"], "patient_id": sheet["patient_id"],
               "order": list(sheet["order"]), "sections": {}}
    for key, section in sheet["sections"].items():
        section = dict(section)
        if key == "access":
            section.pop("photos", None)
            section["photos_note"] = "印刷には写真を入れません。"
        if key == "cautions":
            tags = [t for t in section.get("tags", []) if t != SHEET_ONLY_TAG]
            section["tags"] = tags
            section["note"] = "印刷には、訪問票だけに留める注意（鍵の場所など）を入れません。"
        variant["sections"][key] = section
    variant["default_note"] = ("この帳票は行き方と連絡先が目的なので住所と電話を入れます。"
                              "紙を持ち出す運用は事業所の決めに従ってください。")
    return variant


def revoked_response():
    """代行の解除・担当の復帰のあとに古い応答へ返す形。本文・写真・住所を再表示しない。"""
    return {"stale": True, "message": "担当が変わりました。もう一度開き直してください。",
            "sections": {}}
