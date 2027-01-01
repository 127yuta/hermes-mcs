"""部屋の投稿者から、関係先・担当者・交代の候補を規則だけで作る（#716）。

入力は participants の読取り結果（投稿者のID・所属の文字・職種・最初と最後の投稿日・削除だけか）と
台帳の関係先（patient_organizations）・担当者（organization_contacts）。このモジュールは推論を呼ばない。
- 自事業所・削除された投稿だけの投稿者・所属が空の投稿者は候補にしない
- 事業所の一致は所属の文字を正規化して比べ、一致の候補を並べるだけ。自動では結ばない
- 交代の候補の採用は新しい担当者を足すだけで、前の担当者を自動で外さない
重複の鍵は 患者＋種類＋投稿者のID。文言は「担当です」「交代しました」と断定しない。"""
from __future__ import annotations

import unicodedata

KINDS = {"org_unknown": "この部屋に投稿している事業所です",
         "contact_unknown": "この部屋に投稿している投稿者です",
         "handover": "同じ事業所の新しい投稿者がいます"}


def normalize_org(name):
    """比較のための正規化。表記のゆれを吸収するが、これで自動に結ぶことはしない。"""
    if not name:
        return ""
    text = unicodedata.normalize("NFKC", str(name)).strip().lower()
    for noise in ("株式会社", "有限会社", "（株）", "(株)", "医療法人", "社会福祉法人"):
        text = text.replace(noise.lower(), "")
    return "".join(text.split())


def _org_matches(org_text, ledger_orgs):
    """所属の文字と台帳の事業所の一致の候補を並べる（人が選ぶまで結ばない）。"""
    target = normalize_org(org_text)
    if not target:
        return []
    return [org for org in ledger_orgs if normalize_org(org.get("name")) == target]


def candidates(participants, patient_orgs, contacts, own_org_names, handover_days=60, today=None):
    """participants: [{poster_id, org, role, first_post_day, last_post_day, deleted_only, patient_id}...]
    patient_orgs: {patient_id: [org dicts]}。contacts: {(patient_id, org_id): [poster的な担当者名...]} ではなく
    組織ごとの担当者名の集合 {org_id: [names]}。返り値は候補の一覧。"""
    own_norm = {normalize_org(n) for n in own_org_names}
    out = []
    seen = set()

    def add(kind, row, extra=None):
        key = (row["patient_id"], kind, row["poster_id"])
        if key in seen:
            return
        seen.add(key)
        out.append({"kind": kind, "wording": KINDS[kind], "patient_id": row["patient_id"],
                    "poster_id": row["poster_id"], "org_text": row.get("org"),
                    "first_post_day": row.get("first_post_day"), "last_post_day": row.get("last_post_day"),
                    **(extra or {})})

    active = [r for r in participants if not r.get("deleted_only")]
    for row in active:
        org_text = row.get("org")
        if not org_text:
            continue  # 所属の分からない投稿者は (a) にしない
        if normalize_org(org_text) in own_norm:
            continue  # 自事業所は候補にしない
        orgs = patient_orgs.get(row["patient_id"], [])
        matches = _org_matches(org_text, orgs)
        if not matches:
            add("org_unknown", row, {"match_candidates": []})
            continue
        org = matches[0]
        names = {unicodedata.normalize("NFKC", n).strip() for n in contacts.get(org.get("organization_id"), [])}
        poster_name = unicodedata.normalize("NFKC", str(row.get("poster_name") or "")).strip()
        if poster_name and poster_name not in names:
            add("contact_unknown", row, {"org_match_candidates": [org["organization_id"]],
                                         "match_candidates": matches})

    if today is not None:
        by_org_role = {}
        for row in active:
            if not row.get("org") or normalize_org(row["org"]) in own_norm:
                continue
            by_org_role.setdefault((row["patient_id"], normalize_org(row["org"]), row.get("role")), []).append(row)
        for group in by_org_role.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda r: str(r.get("last_post_day") or ""))
            latest = group[-1]
            for older in group[:-1]:
                if older["poster_id"] == latest["poster_id"] or not older.get("last_post_day") or not latest.get("first_post_day"):
                    continue
                silent = (today - _as_date(older["last_post_day"])).days if _as_date(older["last_post_day"]) else 0
                if silent >= handover_days and _as_date(latest["first_post_day"]) > _as_date(older["last_post_day"]):
                    add("handover", latest, {"previous_poster_id": older["poster_id"],
                                             "note": "採用は新しい担当者を足すだけです。前の担当者は自動で外れません。"})
    return {"items": out,
            "note": "一致の候補を並べるだけで、自動では結びません。「担当です」「交代しました」とは書きません。"}


def _as_date(value):
    from datetime import date as _date
    if isinstance(value, _date):
        return value
    try:
        y, m, d = str(value).split("-")
        return _date(int(y), int(m), int(d))
    except (ValueError, AttributeError):
        return None
