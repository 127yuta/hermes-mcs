"""患者のいま: 項目ごとの直近の有効値・比較できる前回値・要確認・予定を返す読取り専用の投影。

It only narrows what ``patient_state_occasions`` settled: a conflicting, undated or unconfirmed record is
never made current here, whatever the words say. Nothing is stored, generated or sent."""
from datetime import datetime

from patient_context import DETAIL_LABELS
from patient_state_events import _DENIED, different_doses, sites
from patient_state_items import _CORRECTING, FOLD, ITEMS, names, same_matter
from patient_state_occasions import settle
from site_time import JST

# The screen that reads ``now`` is enabled in a later change. Until then no response has the key.
PATIENT_NOW_ENABLED = False

_STANDING = ("latest", "ongoing", "ended")
_WISHES = ("patient_wish", "family_wish", "unknown_wish")
# In the order they are shown.
REASONS = ("conflicting", "allergy_report", "invalidated", "source_withdrawn", "correction", "order_unknown",
           "time_unknown", "unconfirmed", "insufficient", "partial_extraction")
_INCOMPLETE = ("invalidated", "source_withdrawn", "partial_extraction")
_AXES = {"intake": "摂取量", "fluid": "水分量", "absence": "出ていない期間", "count": "回数", "volume": "量",
         "presence": "有無", "duration": "時間", "awakenings": "覚醒回数", "level": "介助量", "use": "使用"}
_PENDING = {
    "acquisition_incomplete": ("unacquired", "incomplete", "acquisition_incomplete"),
    "awaiting_analysis": ("scan_pending", "audit_pending", "summary_pending", "attachment_extraction_pending",
                          "cloud_extraction_pending"),
    "analysis_held": ("held", "failed", "dependency_gap", "quality_held", "quality_unknown"),
    "analysis_off": ("off",), "analysis_unknown": ("unknown",),
}


def _before(one, other):
    """Whether one is certainly earlier. A day and a clock time of that day have no order."""
    return (one["at"][:10] < other["at"][:10]
            or one["precision"] == other["precision"] == "minute" and one["at"] < other["at"])


def _newest(rows):
    """The rows nothing else is certainly later than."""
    day = max((row["at"][:10] for row in rows), default=None)
    rows = [row for row in rows if row["at"][:10] == day]
    clock = max((row["at"] for row in rows if row["precision"] == "minute"), default=None)
    return [row for row in rows if row["precision"] != "minute" or row["at"] == clock]


def _agree(rows):
    return len({((row["value"] or "").translate(FOLD), row["assertion"] == "denied") for row in rows}) < 2


def _dispute(rows):
    """Mark the reports of one day that say yes and no about using one drug, unless they name different doses.

    Two clock times do not settle it: 「8時30分、飲んでいません」 may be about the dose of eight o'clock. A use that
    was not read counts as a no where its words may deny it (「飲み忘れました」)."""
    def no(row):
        return row["value"] == "使用なし" or row["value"] is None and _DENIED.search(row["report"]["fact"].get("evidence") or "")

    days = {}
    for row in rows:
        if row["axis"] == "use" and row["at"] and (row["value"] in ("使用あり", "使用中") or no(row)):
            days.setdefault((row["subject"], tuple(row["names"]), row["at"][:10]), []).append(row)
    found = []
    for members in days.values():
        pairs = [(row, other) for row in members if no(row) for other in members
                 if not no(other) and row["fact_id"] != other["fact_id"] and not different_doses(row["doses"], other["doses"])]
        disputed = {id(row) for pair in pairs for row in pair}
        if disputed:
            found.append([row for row in members if id(row) in disputed])
            for row in found[-1]:
                row["state"] = "conflicting"
    return found


def _label(row, item_labels):
    base = "・".join(row["names"]) or item_labels.get(row["item"]) or "予定"
    detail = DETAIL_LABELS.get(row["axis"])
    axis = _AXES.get(row["axis"]) or (detail[0] if detail and row["axis"] != "value" else None)
    conditions = "・".join(word for key, word in row["conditions"].items()
                          if key != "unit" and not (key == "site" and word in sites(base)))   # 「腰痛」 says it already
    return base + (f"の{axis}" if axis else "") + (f"（{conditions}）" if conditions else "")


class _Evidence:
    """The opaque keys a part of the answer cites, with the posts that quote the same record.

    A corrected record is cited by its newest version, the one that gives the value."""

    def __init__(self, occurrences, sources, versions):
        self.sources, self.used, self.quoting, self.versions = sources, {}, {}, versions
        for row in occurrences:
            if row["repeats"]:
                self.quoting.setdefault(row["repeats"], []).append(row["fact_id"])

    def cite(self, *fact_ids):
        return self._use(ref for fid in fact_ids for ref in (self.versions.get(fid, (fid,))[-1], *self.quoting.get(fid, ())))

    def chain(self, *fact_ids):
        """Every version of the corrected ones among the records, from the first to the newest."""
        return self._use(ref for fid in fact_ids for ref in self.versions.get(fid, ()))

    def _use(self, refs):
        refs = list(dict.fromkeys(refs))
        self.used.update((ref, self.sources.get(ref)) for ref in refs)
        return refs


def _observation(rows, evidence):
    exact = all(row["precision"] == "minute" for row in rows)
    return {"text": rows[0]["value"], "observed_at": rows[0]["at"] if exact else rows[0]["at"][:10],
            "precision": "minute" if exact else "day", "refs": evidence.cite(*(row["fact_id"] for row in rows)),
            **({"corrected": True, "correction_refs": chain}
               if (chain := evidence.chain(*(row["fact_id"] for row in rows))) else {})}


def _comparison(last, previous, undecided):
    if not last:
        return "no_current"
    if not previous:
        return "not_comparable" if undecided else "no_previous"
    known = all(row["value"] is not None and not set(row["missing"]) - {"clock"} for row in (*last, *previous))
    return "comparable" if known else "not_comparable"


def _row(rows, *, withheld, corrections, evidence, item_labels):
    """(row or None, reason and records when the newest ones cannot be settled) for one series."""
    def standing_before(row):   # its own words may be what a later, unresolved correction takes back
        at = row["report"]["fact"].get("posted_at_ts") or 0
        return not any((c["fact"].get("posted_at_ts") or 0) >= at and same_matter(row["report"], c) for c in corrections)

    dated = [row for row in rows if row["at"]]
    standing = [row for row in dated if row["state"] in _STANDING]
    earlier = [row for row in dated if row["state"] != "conflicting" and standing_before(row)
               and (row["state"] == "history" or row["report"].get("doubted"))]
    last, unsettled = _newest(standing), None
    earlier += [row for row in standing if row not in last]
    if last and not _agree(last):
        reason = "conflicting" if len({row["at"] for row in last}) == 1 else "order_unknown"
        unsettled, last = (reason, last), []
    elif last and (withheld or any((row["state"] == "conflicting" or row["state"] == "unconfirmed" and not row["report"].get("doubted"))
                                   and not _before(row, last[0]) for row in dated)):
        earlier, last = earlier + last, []
    bound = last or (unsettled[1] if unsettled else [])
    previous = _newest([row for row in earlier if all(_before(row, other) for other in bound)])
    undecided = not _agree(previous)
    if undecided:
        previous = []
    missing = sorted({name for row in (*last, *previous) for name in row["missing"]})
    if last and previous and not {"site", "side"}.isdisjoint(missing):
        previous, undecided = [], True   # a value of what may be another place of the body is not put beside this one
    if not last and not previous:
        return None, unsettled
    shown = (last or previous)[0]
    return {"series": shown["series"], "item": shown["item"], "subject": shown["subject"], "label": _label(shown, item_labels),
            "current": _observation(last, evidence) if last else None,
            "previous": _observation(previous, evidence) if previous else None,
            "comparison": _comparison(last, previous, undecided),
            "missing": missing}, unsettled


def _reason(report, withdrawn):
    fact = report["fact"]
    if report["state"] == "conflicting":
        return "conflicting"
    if fact.get("extraction_partial"):
        return "partial_extraction"
    if fact["id"] in withdrawn:
        return "source_withdrawn"
    if _corrects(fact):
        return "correction"
    return report["state"]


def _corrects(fact):
    return bool((fact.get("temporal") or {}).get("corrections") or _CORRECTING.search(fact.get("evidence") or ""))


def _about_patient(subject, item):
    return subject in ("patient", "unknown") or item in _WISHES


def _attention(assessed, occurrences, disputes, unsettled, evidence, item_labels):
    """Every reason on its own, so one never hides another.

    A later settled observation closes an older open one only when both name the same drug or symptom, and
    never a disagreement: what was taken the next day does not tell which of two reports was right."""
    found = {}

    def add(reason, item, label, subject, *fact_ids):
        entry = found.setdefault((reason, item, label, subject),
                                 {"reason": reason, "item": item, "label": label, "subject": subject, "refs": []})
        entry["refs"] += [ref for ref in evidence.cite(*fact_ids) if ref not in entry["refs"]]

    standing = {}
    for report in assessed["reports"]:
        if report["state"] in _STANDING:
            for key in report["keys"]:
                standing.setdefault(key, []).append(report)

    def closed(report):
        posted = (report["fact"].get("temporal") or {}).get("posted_day")
        return posted is not None and report.get("state") != "conflicting" and any(
            known["day"] > posted and names(known["fact"]) & names(report["fact"]) and same_matter(known, report)
            for key in report["keys"] for known in standing.get(key, ()))

    def label(report, item):
        named = sorted({name for row in by_fact.get(report["fact"]["id"], ()) for name in row["names"]})
        return "・".join(named) or item_labels[item]

    by_fact, withdrawn = {}, {r["source_fact_id"] for r in assessed["relations"] if r["type"] == "source_withdrawn"}
    for row in occurrences:
        by_fact.setdefault(row["fact_id"], []).append(row)
    repeated = {row["fact_id"] for row in occurrences if row["repeats"]}
    for rows in disputes:
        report = rows[0]["report"]
        add("conflicting", rows[0]["item"], label(report, rows[0]["item"]), rows[0]["subject"], *(row["fact_id"] for row in rows))
    for report in assessed["reports"]:
        fid, item = report["fact"]["id"], next(iter(report["keys"]), None)
        if report["fact"].get("category") == "allergies" and report["state"] != "plan" and _about_patient(report["subject"], None):
            add("allergy_report", None, "アレルギーの記載", report["subject"], fid)
        elif (item and report["state"] in ("conflicting", "time_unknown", "unconfirmed") and not report.get("doubted")
              and fid not in repeated and _about_patient(report["subject"], item) and not closed(report)):
            add(_reason(report, withdrawn), item, label(report, item), report["subject"], fid)
    for row in occurrences:
        if row["repeats"] or not row["item"] or row["report"]["state"] not in _STANDING or not _about_patient(row["subject"], row["item"]):
            continue
        if row["state"] == "unconfirmed" or row["axis"] == "unread":
            add("unconfirmed" if row["state"] == "unconfirmed" else "insufficient", row["item"],
                _label(row, item_labels), row["subject"], row["fact_id"])
    for reason, rows in unsettled:
        add(reason, rows[0]["item"], _label(rows[0], item_labels), rows[0]["subject"], *(row["fact_id"] for row in rows))
    for report in assessed["lost"]:   # neither its words nor its key leave; only which item lost one
        item = next(iter(report["keys"]), None)
        if item and _about_patient(report["subject"], item) and not closed(report):
            add("invalidated", item, item_labels[item], "unknown")
        elif report["fact"].get("category") == "allergies":
            add("invalidated", None, "アレルギーの記載", "unknown")
    return sorted(found.values(), key=lambda entry: REASONS.index(entry["reason"]))


def _plans(occurrences, evidence, item_labels, clinical_at):
    """Arrangements and conditions as written. Reaching the time never makes one done."""
    now, found = datetime.fromtimestamp(clinical_at, JST).isoformat(), {}
    for row in occurrences:
        if row["state"] != "plan" or row["repeats"] or not _about_patient(row["subject"], row["item"]):
            continue
        fact = row["report"]["fact"]
        kind = ("conditional" if (fact.get("temporal") or {}).get("period") == "conditional" else
                "visit" if any(word in (fact.get("evidence") or "") for word in ("訪問", "往診", "受診", "診察", "来局")) else "other")
        label = "訪問・受診" if kind == "visit" else "・".join(row["names"]) or item_labels.get(row["item"]) or "予定"
        entry = found.setdefault((kind, label, row["at"] or row["fact_id"]), {
            "kind": kind, "item": row["item"], "label": label, "at": row["at"], "precision": row["precision"],
            "passed": None if row["at"] is None else row["at"] < now[:len(row["at"])], "refs": []})
        entry["refs"] += [ref for ref in evidence.cite(row["fact_id"]) if ref not in entry["refs"]]
    return sorted(found.values(), key=lambda entry: (entry["at"] is None, entry["at"] or ""))


def _pending(freshness, unanalysed, published):
    """What is not reflected yet, each reason on its own. A count is given only where it was counted."""
    found = {}
    if not published or freshness["publication"] == "unpublished" or freshness["new_input"]:
        found["awaiting_publication"] = None
    if unanalysed:
        found["awaiting_analysis"] = unanalysed
    for reason, states in _PENDING.items():
        if freshness["analysis"] in states:
            found.setdefault(reason, None)
    if freshness["next_generation"]["state"] == "paused":
        found["generation_paused"] = None
    return [{"reason": reason, "count": count} for reason, count in found.items()]


def build_now(assessed, *, freshness, unanalysed, outdated, clinical_at, item_labels) -> dict:
    """``panel.now`` from one patient room's already checked reading (``state_items(..., reports=True)``).

    A ``text`` of None is a record whose value could not be read: ``missing`` then has ``value``, it is never
    ``comparable``, and only its original says what was observed.

    ``assessed`` is None without a published reading. Then, and while the published reading is out of
    date, nothing is stated as current."""
    pending = _pending(freshness, unanalysed, assessed is not None)
    result = {"version": 1, "basis": "previous_observation", "status": "unavailable", "rows": [], "attention": [],
              "pending": pending, "plans": [], "sources": {}}
    gone = {"reason": "invalidated", "item": None, "label": "編集・削除された記録", "subject": "unknown", "refs": []}
    if assessed is None:
        return {**result, "attention": [gone] if outdated else []}
    assessed, occurrences, versions = settle(assessed)
    evidence = _Evidence(occurrences, assessed["sources"], versions)
    bound = {r["source_fact_id"] for r in assessed["relations"] if r["type"] in ("corrects", "retracts")}
    corrections = [r for r in (*assessed["reports"], *assessed["lost"]) if r["fact"]["id"] not in bound and _corrects(r["fact"])]
    read = []
    for row in occurrences:
        asks = row["report"]["apart"] and row["state"] != "history"   # it says nothing of the value
        if row["item"] and row["state"] != "plan" and not asks and row["axis"] != "unread" and not row["repeats"] and _about_patient(row["subject"], row["item"]):
            read.append(row)
    disputes, series = _dispute(read), {}
    for row in read:
        series.setdefault(row["series"], []).append(row)
    rows, unsettled = [], []
    for members in series.values():
        row, open_ = _row(members, withheld=outdated or freshness["publication"] == "unpublished",
                          corrections=corrections, evidence=evidence, item_labels=item_labels)
        rows += [row] if row else []
        unsettled += [open_] if open_ else []
    order = list(ITEMS)
    rows.sort(key=lambda row: (order.index(row["item"]), row["label"]))
    attention = _attention(assessed, occurrences, disputes, unsettled, evidence, item_labels)
    if outdated and not any(entry["reason"] == "invalidated" for entry in attention):
        attention.append(gone)
    plans = _plans(occurrences, evidence, item_labels, clinical_at)
    partial = pending or any(entry["reason"] in _INCOMPLETE for entry in attention)
    return {**result, "status": "partial" if partial else "ok" if rows or attention or plans else "empty",
            "rows": rows, "attention": attention, "plans": plans, "sources": evidence.used}
