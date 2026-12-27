"""現物の区画を申告と区別して比較する。別の時間帯や薬に現認を広げない。"""
import pharmacy_home_observations as home
from pharmacy_usage import TIMING_WORDS
from mcs_util import payload_hash
from snapshot_access import table_exists

_METHOD = {"direct": "現物を確認", "self": "本人申告", "family": "家族申告", "facility": "施設申告", "unknown": "出所不明"}
_RESULT = {"set": "設置", "empty": "空", "unclear": "未確認"}
_TIMES = {**TIMING_WORDS, "prn": "頓用", "unknown": "時間帯不明"}
_PLACES = {"calendar": "カレンダー", "bag": "袋", "box": "箱", "other": "その他"}


def description(row):
    drugs = "、".join(" ".join(str(t[k]) for k in ("drug_name", "dose", "usage") if t.get(k)) for t in row["targets"])
    span = row["starts_on"] + "〜" + row["ends_on"] if row["starts_on"] else "対象日不明"
    return "・".join([row["place"], _PLACES[row["place_kind"]], span, _TIMES[row["timing"]], drugs or "薬を特定できず",
                     _RESULT[row["result"]], _METHOD[row["source"]]])


def original(db, patient, source):
    row = home.current(db, patient, source["source_id"], source["revision"])
    details = [f"訪問 {row['visit_id']}　現物記録 {row['observation_id']}・第{row['version']}版",
               row["observed_at"] or "観察日時不明", row["actor_name"], description(row), row["note"], row["reason"]]
    return {"body_text": "\n".join(filter(None, details))}


def cancelled_pairs(db, patient, items, events):
    """Do not report an inaccessible counterpart. Only explicit cancellations for this patient qualify."""
    used = {source["source_id"] for e in events if e["kind"] == "resolve"
            for source in e["sources"] if source["kind"] == "observation"}
    if not used or not table_exists(db, "pharmacy_home_observations"):
        return
    children = {r["supersedes"]: r for r in db.execute(
        "SELECT observation_id,supersedes,cancelled FROM pharmacy_home_observations "
        "WHERE patient_id=? AND supersedes IS NOT NULL", (patient,))}
    cancelled = set()
    for ident in used:
        current = ident
        while current in children:
            child = children[current]
            if child["cancelled"]:
                cancelled.add(ident)
                break
            current = child["observation_id"]
    by_key = {row["key"]: row for row in items}
    for event in events:
        if event["kind"] == "resolve" and any(s["kind"] == "observation" and s["source_id"] in cancelled
                                                for s in event["sources"]):
            for key in event["scope"]["rows"]:
                if key in by_key:
                    by_key[key]["counterpart_cancelled"] = True


def observations(db, patient, rows=None):
    if rows is None:
        if not table_exists(db, "pharmacy_home_observations"):
            return
        rows = home.history(db, patient)
    for row in rows:
        if row["patient_id"] != patient or not row["current"] or row["stale"]:
            continue
        method = _METHOD[row["source"]]
        if row["source"] == "direct" and not row["witnessed"]:
            method = "現物の範囲未確認"
        targets = sorted(t["digest"] for t in row["targets"])
        fact = payload_hash([row["observation_id"], row["version"], targets])
        source = dict(kind="observation", source_id=row["observation_id"], source_version=str(row["version"]),
                      revision=row["version"], row_key=0, fact_id=fact)
        fields = {k: row[k] for k in ("observed_at", "starts_on", "ends_on", "place")}
        witness = dict(fields, target=payload_hash(targets) if targets else "", scene=row["timing"],
                       role="check", condition=row["place_kind"], value=_RESULT[row["result"]],
                       method=row["source"], informant=row["actor_name"] if row["source"] == "direct" else method,
                       witnessed=row["witnessed"])
        yield dict(item="medication", label="薬の設置", subject="patient", subject_label="本人",
                   state="latest", source_kind=row["source"], source_label=method, text=description(row),
                   observed_day=row["observed_at"][:10], recorded_at=row["created_at"], acquired_at=None,
                   source=source, witness=witness, replaces=row["supersedes"])
