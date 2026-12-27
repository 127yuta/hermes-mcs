"""現物の区画を申告と区別して比較する。別の時間帯や薬に現認を広げない。"""
import pharmacy_home_observations as home
import pharmacy_state_comparisons as comparisons
from pharmacy_usage import TIMING_WORDS
from mcs_util import payload_hash
from snapshot_access import table_exists

_METHOD = {"direct": "現物を確認", "self": "本人申告", "family": "家族申告", "facility": "施設申告", "unknown": "出所不明"}
_RESULT = {"set": "設置", "empty": "空", "unclear": "未確認"}
_TIMES = {**TIMING_WORDS, "prn": "頓用", "unknown": "時間帯不明"}
_PLACES = {"calendar": "カレンダー", "bag": "袋", "box": "箱", "other": "その他"}


def _drug(target):
    dosage = target.get("dosage") or {}
    dose = target.get("dose")
    if not dose and dosage.get("amount") and dosage.get("unit"):
        dose = str(dosage["amount"]) + dosage["unit"]
    return target.get("drug_name"), dose, target.get("usage")


def _target_text(targets, *, require_complete=False):
    drugs = [_drug(t) for t in targets]
    if require_complete and (len(drugs) != 1 or not all(drugs[0])):
        return ""
    return "、".join(" ".join(str(part) for part in drug if part) for drug in drugs)


def description(row):
    drugs = _target_text(row["targets"])
    span = row["starts_on"] + "〜" + row["ends_on"] if row["starts_on"] else "対象日不明"
    return "・".join([row["place"], _PLACES[row["place_kind"]], span, _TIMES[row["timing"]], drugs or "薬を特定できず",
                     _RESULT[row["result"]], _METHOD[row["source"]]])


def original(db, patient, source):
    row = home.current(db, patient, source["source_id"], source["revision"])
    details = [f"訪問 {row['visit_id']}　現物記録 {row['observation_id']}・第{row['version']}版",
               row["observed_at"] or "観察日時不明", row["actor_name"], description(row), row["note"], row["reason"]]
    return {"body_text": "\n".join(filter(None, details))}


def _successors(db, patient, events):
    """Fold each patient's correction chain newest version first. None denotes a cancellation."""
    if not any(s["kind"] == "observation" for e in events for s in e["sources"]):
        return {}
    if not table_exists(db, "pharmacy_home_observations"):
        return {}
    latest = {}
    for row in db.execute(
            "SELECT observation_id,supersedes,cancelled FROM pharmacy_home_observations "
            "WHERE patient_id=? AND supersedes IS NOT NULL ORDER BY version DESC", (patient,)):
        ident = row["observation_id"]
        latest[row["supersedes"]] = None if row["cancelled"] else latest.get(ident, ident)
    return latest


def _published_room(source, rooms, links):
    project = source["row_key"]
    room = rooms.get(project)
    # Automatic registration starts at version zero. An absent room never proves deletion.
    return (room is not None and links.get(project, 0) == source["link"]
            and room.get("analysis") in ("complete", "empty", "excluded")
            and room.get("publication", "published" if room.get("published") else None) == "published")


def cancelled_pairs(db, patient, items, events, *, rooms, links, status):
    """Mark visible counterparts and return only replacements present in the authorized view."""
    events = [event for event in events if event["kind"] == "resolve"]
    if not events:
        return {}
    latest = _successors(db, patient, events)
    current = {row["source"]["source_id"]: row for row in items if "witness" in row}
    successors = {old: current[new] for old, new in latest.items() if new in current}
    by_key = {row["key"]: row for row in items}
    posts = comparisons.post_replacements(items)
    for event in events:
        sources = event["sources"]
        found = [by_key.get(key) or (successors.get(s["source_id"]) if s["kind"] == "observation" else None)
                 for key, s in zip(event["scope"]["rows"], sources, strict=True)]
        missing = [s for row, s in zip(found, sources, strict=True) if not row]
        if len(missing) != 1:
            continue
        source, = missing
        if source["kind"] == "observation" and latest.get(source["source_id"], 0) is None:
            flag = "counterpart_cancelled"
        elif source["kind"] == "post" and status in ("ok", "empty") and _published_room(source, rooms, links):
            replacement = posts.get((comparisons.source_identity(source), event["item"]))
            if replacement and replacement["key"] not in event["scope"]["rows"]:
                continue
            flag = "counterpart_missing"
        else:
            continue
        for row in found:
            if row:
                row[flag] = True
    return successors


def observations(db, patient, rows=None):
    if rows is None:
        if not table_exists(db, "pharmacy_home_observations"):
            return
        rows = home.history(db, patient)
    rows = [r for r in rows if r["patient_id"] == patient and r["current"] and not r["stale"]]
    # A text-only post cannot identify which of several prescription rows with the same
    # display name it concerns. Keep the full identities for comparisons between observations.
    bindings = {}
    for row in rows:
        for target in row["targets"]:
            label = _target_text([target], require_complete=True)
            if label:
                bindings.setdefault(label, set()).add(target["digest"])
    for row in rows:
        label = _target_text(row["targets"], require_complete=True)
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
                       target_text=label if label and len(bindings[label]) == 1 else "", witnessed=row["witnessed"])
        yield dict(item="medication", label="薬の設置", subject="patient", subject_label="本人",
                   state="latest", source_kind=row["source"], source_label=method, text=description(row),
                   observed_day=row["observed_at"][:10], recorded_at=row["created_at"], acquired_at=None,
                   source=source, witness=witness, replaces=row["supersedes"])
