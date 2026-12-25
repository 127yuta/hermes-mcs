"""訪問記録で押した選択肢を本文と分け、同じ患者の前回の確定記録から再利用する。"""
import json

from homecare_records import InvalidFields
from homecare_visits import CARE_VISITS

FIELDS = {
    "adherence": {"as_directed": "指示どおり飲めている", "sometimes": "ときどき飲み忘れ",
                  "often": "飲み忘れが多い", "self_adjusted": "自己判断で中止や調整"},
    "storage": {"proper": "適切", "organized": "一包化やカレンダーで管理",
                "hot_humid": "湿気や高温の所", "scattered": "散在している"},
    "support": {"reminder": "声かけ", "calendar": "カレンダーの設置", "family": "家族へ説明"},
    "condition_change": {"unchanged": "変化なし（本人の申告）", "changed": "変化あり"},
}
SINGLE = ("adherence", "condition_change")
REUSABLE = ("adherence", "storage", "support")
CONFLICTS = {"storage": (("proper", "scattered"), ("proper", "hot_humid"))}


def _consistent(key, codes):
    # Old records may contain both. Do not guess which assessment to reuse.
    blocked = {code for pair in CONFLICTS.get(key, ()) if all(item in codes for item in pair) for code in pair}
    return [code for code in codes if code not in blocked]


def save_tx(db, record, choices):
    """The enclosing record write owns authorization, audit and version checks."""
    if not db.in_transaction:
        raise RuntimeError("visit choices outside record transaction")
    if not isinstance(choices, dict):
        raise InvalidFields(["choices"])
    for key, codes in choices.items():
        if (key not in FIELDS or not isinstance(codes, list)
                or len(codes) > (1 if key in SINGLE else len(FIELDS[key]))
                or any(not isinstance(code, str) or code not in FIELDS[key] for code in codes)
                or len(set(codes)) != len(codes) or _consistent(key, codes) != codes):
            raise InvalidFields(["choices"])
    db.execute("INSERT INTO pharmacy_visit_record_choices(record_id,saved_version,choices_json) VALUES(?,?,?)",
               (record["record_id"], record["version"], json.dumps(choices, sort_keys=True)))


def _latest(db, record_id):
    row = db.execute("SELECT choices_json FROM pharmacy_visit_record_choices WHERE record_id=? "
                     "ORDER BY saved_version DESC LIMIT 1", (record_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def for_visit(db, visit):
    """Only earlier dates, or an earlier known start on the same day, establish a previous visit."""
    pid = visit["patient_id"]
    current = db.execute("SELECT record_id, version FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=?",
                         (pid, visit["visit_id"])).fetchone()
    prior = db.execute(
        "SELECT r.record_id,v.visit_date,r.adherence,r.storage,r.support FROM pharmacy_visit_records r "
        f"JOIN {CARE_VISITS} v ON v.visit_id=r.visit_id "
        "WHERE r.patient_id=? AND v.patient_id=? AND r.status='confirmed' AND v.status!='cancelled' "
        "AND (v.visit_date<? OR (v.visit_date=? AND v.start_time<?)) "
        "ORDER BY v.visit_date DESC,v.start_time DESC,v.visit_id DESC LIMIT 1",
        (pid, pid, visit["visit_date"], visit["visit_date"], visit["start_time"])).fetchone()
    previous = None
    if prior:
        saved = _latest(db, prior["record_id"])
        # A correction can change the text without sending choices. Match whole lines as the editor does.
        choices = {}
        for key in REUSABLE:
            lines = (prior[key] or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
            kept = _consistent(key, [code for code in saved.get(key, ()) if FIELDS[key].get(code) in lines])
            if kept:
                choices[key] = kept
        previous = {"record_id": prior["record_id"], "visit_date": prior["visit_date"], "choices": choices}
    return {"patient_id": pid, "visit_id": visit["visit_id"], "visit_version": visit["version"],
            "visit_created_at": visit["created_at"],
            "record_version": current["version"] if current else None,
            "choices": _latest(db, current["record_id"]) if current else {}, "previous": previous,
            "fields": {key: [{"code": code, "label": label} for code, label in options.items()]
                       for key, options in FIELDS.items()}, "single": list(SINGLE), "conflicts": CONFLICTS}
