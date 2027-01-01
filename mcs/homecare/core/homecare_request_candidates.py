"""新しい依頼の候補を、取れている構造から規則だけで作る（#725）。

出どころは3つ: (a) 新しく認識した部屋、(b) 取れている出来事（退院前の調整・契約の開始・介入の開始）、
(c) 書類の紹介元と文書作成日。新しい抽出の世代は作らない。推論はこのモジュールでは呼ばない。
- 同じ患者に進行中の依頼の記録があるときは出さない。採用・不採用の済んだ根拠からはもう一度出さない
- 読み取れない項目は空のまま。候補がないことを「依頼がない」とは書かない
- 部屋の投稿が未取得の期間は「未取得」と分けて出す
- 患者の登録はここでは作らない。依頼元は #716 の仕組みへ渡し、事業所の候補を2か所で作らない"""
from __future__ import annotations

_EVENT_KINDS = {"pre_discharge_coordination": "退院前の調整",
                "contract_start": "契約の開始",
                "intervention_start": "介入の開始"}


def candidates(new_rooms, events, documents, ongoing_patient_keys, decided_evidence_keys,
               org_lookup=None, missing_periods=()):
    """new_rooms: [{room_id, created_day, patient_key}]。
    events: [{kind, day, post_id, patient_key, org_text}]。documents: [{doc_id, written_day, source_org, patient_key}]。
    ongoing_patient_keys: 進行中の依頼がある患者の鍵の集合。
    decided_evidence_keys: 採用・不採用の済んだ根拠の鍵（kind, 根拠ID, patient_key）の集合。
    org_lookup: 依頼元の文字を #716 の照合へ渡すための関数（省略可）。返り値は候補の一覧。"""
    out = []

    def _add(source_kind, patient_key, evidence_id, day, org_text=None, extra=None):
        if patient_key in ongoing_patient_keys:
            return  # 進行中の依頼がある患者には出さない
        ekey = (source_kind, evidence_id, patient_key)
        if ekey in decided_evidence_keys:
            return  # 採用・不採用の済んだ根拠からはもう一度出さない
        item = {"stage": "相談", "patient_key": patient_key, "evidence_key": ekey,
                "requested_day_candidate": day,  # 読み取れない項目は空のまま
                "source_kind": source_kind, "org_text": org_text,
                "org_candidates": org_lookup(org_text) if org_lookup and org_text else None,
                "wording": "新しい依頼の記載があります"}
        if item["org_candidates"] == []:
            item["new_org_candidate"] = True  # 合うものがなければ #716 へ渡す印（2か所で作らない）
        out.append({**item, **(extra or {})})

    for room in new_rooms:
        _add("new_room", room["patient_key"], room["room_id"], room.get("created_day"))
    for event in events:
        if event.get("kind") not in _EVENT_KINDS:
            continue
        _add("event", event["patient_key"], event["post_id"], event.get("day"),
             org_text=event.get("org_text"), extra={"event_label": _EVENT_KINDS[event["kind"]]})
    for doc in documents:
        _add("document", doc["patient_key"], doc["doc_id"], doc.get("written_day"),
             org_text=doc.get("source_org"))

    return {"items": out,
            "missing_note": "未取得の期間があります" if missing_periods else None,
            "note": "候補がないことを「依頼がない」とは書きません。患者の登録はここでは作らず、"
                    "部屋のない依頼は手で入れる流れを残します。"}
