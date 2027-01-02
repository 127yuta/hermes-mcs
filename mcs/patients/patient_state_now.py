"""患者のいま: 項目ごとの直近の有効値・比較できる前回値・要確認・予定を返す読取り専用の投影。

It only narrows what ``patient_state_occasions`` settled: a conflicting, undated or unconfirmed record is
never made current here, whatever the words say. Nothing is stored, generated or sent."""
from datetime import datetime
import re

from patient_context import DETAIL_LABELS
from patient_state_events import _CLOCK, _DENIED, DRUG_AMOUNTS, alike, different_doses, normalize_occurrences, sites
from patient_state_items import _CORRECTING, _NOW, _PAST, _WRITTEN_DAY, FOLD, ITEMS, names, same_matter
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
# What a record of one amount says besides the amount, its conditions and its time. Any other word may be an event.
_BESIDE = re.compile(r"便通|午睡|昨夜|飲水|水分|食事|摂取|睡眠|(?:でし|まし|し)た|です|あり|[はがをにでのも、。 　]")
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


def _said(row):
    """The value to compare. An amount of a drug is the same with or without the 「1回」 that its basis tells."""
    value = (row["value"] or "").translate(FOLD)
    return re.sub(r"\s|^1[回日](?=\d)", "", value) if row["axis"] in DRUG_AMOUNTS else value


def _agree(rows):
    return len({(_said(row), row["assertion"] == "denied") for row in rows}) < 2


def _without(rows, taken):
    """The rows that are none of ``taken``, by identity: comparing thousands of them by content is slow."""
    ids = {id(row) for row in taken}
    return [row for row in rows if id(row) not in ids]


def _maybe_one_dose(one, other):
    """Whether two reports of one day about a drug are not shown to be of two doses. Two clock times do not show it."""
    return (one["doses"] is not None and one["at"][:10] == other["at"][:10]
            and not different_doses(one["doses"], other["doses"]))


def _with_repeated(found, rows):
    """``found`` with the other reports of what may be the same dose and say the same: one observation, not two.

    One post that gives two times tells of two. A use that was not read does not differ from one that was;
    ``_dispute`` took out those that may deny it."""
    def same(row, one):
        return _maybe_one_dose(row, one) and (
            _agree((row, one)) or row["axis"] == "use" and {row["value"], one["value"]} == {"使用あり", None})

    def post(row):
        return row["report"]["fact"].get("message_id")

    kinds = {}   # those alike in all that ``same`` reads -> (one of them, their posts)
    for one in found:
        kinds.setdefault((one["at"][:10], one["doses"], one["value"], one["assertion"] == "denied"), (one, set()))[1].add(post(one))
    return [*(row for row in _without(rows, found)
              if any(posts - {post(row)} and same(row, one) for one, posts in kinds.values())), *found]


def _dispute(rows):
    """Mark the reports of one day that differ about one drug, unless they name different doses.

    They differ in whether it was used or in an amount of the same basis. Two clock times do not settle it:
    「8時30分、飲んでいません」 may be about the dose of eight o'clock. A use that was not read counts as a no where
    its words may deny it (「飲み忘れました」), and as a yes beside an amount that was taken (「1錠服用」)."""
    def no(row):
        return row["value"] == "使用なし" or row["value"] is None and bool(_DENIED.search(row["report"]["fact"].get("evidence") or ""))

    def says(row):
        """What is compared, or None where the row states nothing to compare."""
        if row["axis"] == "use":
            return "no" if no(row) else "yes" if row["value"] in ("使用あり", "使用中") or row["fact_id"] in taken else None
        open_ = row["value"] is None or "basis" in row["unclear"] or _corrects(row["report"]["fact"])
        return None if open_ or row["axis"] not in DRUG_AMOUNTS else _said(row)

    taken = {row["fact_id"] for row in rows if row["axis"] == "actual_dose" and row["value"] is not None}
    days = {}
    for row in rows:
        if row["at"] and (said := says(row)):
            key = (row["axis"], row["conditions"].get("basis"), row["subject"], tuple(row["known_as"]), row["at"][:10])
            days.setdefault(key, []).append((row, said))
    found = []
    for (axis, *_), members in days.items():
        kinds = {}   # those alike in word and dose -> (one of them, their records)
        for row, said in members:
            kinds.setdefault((said, row["doses"]), (row, set()))[1].add(row["fact_id"])
        disputed = [row for row, said in members
                    if any(said != word and facts - {row["fact_id"]} and _maybe_one_dose(row, other)
                           for (word, _), (other, facts) in kinds.items())]
        if axis == "use":   # an amount cannot stand where the use itself is open
            uses = {(row["fact_id"], row["at"]) for row in disputed}
            disputed += [row for row in rows if row["axis"] == "actual_dose" and (row["fact_id"], row["at"]) in uses]
        if disputed:
            found.append(disputed)
    for row in (row for disputed in found for row in disputed):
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
    exact = all(row["precision"] == "minute" for row in rows) and len({row["at"] for row in rows}) == 1
    return {"text": next((row["value"] for row in rows if row["value"] is not None), None),
            "observed_at": rows[0]["at"] if exact else rows[0]["at"][:10],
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
        return not any((c["fact"].get("posted_at_ts") or 0) >= at
                       and (same_matter(row["report"], c) or same_matter(alike(row["report"], (row,)), named)) for c, named in corrections)

    dated = [row for row in rows if row["at"]]
    standing = [row for row in dated if row["state"] in _STANDING]
    earlier = [row for row in dated if row["state"] != "conflicting" and standing_before(row)
               and (row["state"] == "history" or row["report"].get("doubted"))]
    last, unsettled = _newest(standing), None
    earlier += _without(standing, last)
    if last and not _agree(last):
        reason = "conflicting" if len({row["at"] for row in last}) == 1 else "order_unknown"
        unsettled, last = (reason, last), []
    elif last and (withheld or any((row["state"] == "conflicting" or row["state"] == "unconfirmed" and not row["report"].get("doubted"))
                                   and not _before(row, last[0]) for row in dated)):
        earlier, last = earlier + last, []
    last = _with_repeated(last, earlier)
    earlier = _without(earlier, last)
    bound = last or (unsettled[1] if unsettled else [])
    previous = _newest([row for row in earlier if all(_before(row, other) for other in bound)])
    undecided = not _agree(previous)
    if undecided:
        previous = []
    previous = _with_repeated(previous, earlier)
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
    if fact["id"] in withdrawn:
        return "source_withdrawn"
    if report["state"] == "conflicting":
        return "conflicting"
    if fact.get("extraction_partial"):
        return "partial_extraction"
    if _corrects(fact):
        return "correction"
    return report["state"]


def _corrects(fact):
    return bool((fact.get("temporal") or {}).get("corrections") or _CORRECTING.search(fact.get("evidence") or ""))


def _measured(rows):
    """What the records measured and under which conditions, one for each row that leaves neither open."""
    return {(row["item"], row["axis"], row["extent"], frozenset(row["conditions"].items())) for row in rows
            if row["value"] is not None and not set(row["missing"]) - {"clock", "day", "window"}}


def _only_measures(rows):
    """Whether a record says nothing but what ``_measured`` has: in 「排便1回、血便あり」 the blood is not in it."""
    text = (rows[0]["report"]["fact"].get("evidence") or "").translate(FOLD)
    for pattern in (_PAST, _WRITTEN_DAY, _NOW, _CLOCK):
        text = pattern.sub("", text)
    for word in {word for row in rows for word in (row["value"], *row["conditions"].values()) if word}:
        text = text.replace(word.translate(FOLD), "")
    return all(_measured([row]) for row in rows) and not _BESIDE.sub("", text)


def _about_patient(subject, item):
    return subject in ("patient", "unknown") or item in _WISHES


def _withdrawn(assessed):
    return {r["source_fact_id"] for r in assessed["relations"] if r["type"] == "source_withdrawn"}


def _attention(assessed, occurrences, disputes, unsettled, evidence, item_labels):
    """Every reason on its own, so one never hides another.

    A later settled observation closes an older open one only when both name the same drug or symptom, a pain
    of the same place and side, or when neither names any, the item is no drug and no pain, and the later one
    measured the same under the same conditions: a walk does not tell of a fall. It never closes a disagreement: what was taken the next day does not tell which of two reports was right."""
    found = {}

    def add(reason, item, label, subject, *fact_ids):
        entry = found.setdefault((reason, item, label, subject),
                                 {"reason": reason, "item": item, "label": label, "subject": subject, "refs": []})
        entry["refs"] += [ref for ref in evidence.cite(*fact_ids) if ref not in entry["refs"]]

    standing, read = {}, {}
    for report in assessed["reports"]:
        if report["state"] in _STANDING:
            for key in report["keys"]:
                standing.setdefault(key, []).append(report)

    def compared(report):
        """The report under the names it is compared by, its observations, and where its pain is: None where the words leave it open."""
        fid = report["fact"]["id"]
        if fid not in read:
            rows = by_fact.get(fid) or normalize_occurrences([{"state": "time_unknown", "day": None, **report}])
            open_ = any({"site", "side"} & set(row["unclear"]) for row in rows)
            read[fid] = alike(report, rows), rows, None if open_ else {(row["conditions"].get("site"), row["conditions"].get("side")) for row in rows}
        return read[fid]

    def closes(known, report, key):
        (known, settled, there), (report, rows, here) = compared(known), compared(report)
        if key == "pain" and (here is None or there is None or not here <= there):
            return False
        named = names(known["fact"]), names(report["fact"])
        if not any(named) and (key in ("medication", "pain") or not _only_measures(rows)
                               or not _measured(rows) <= _measured(row for row in settled if row["state"] in _STANDING)):
            return False
        return (bool(named[0] & named[1]) or not any(named)) and same_matter(known, report)

    def closed(report):
        posted = (report["fact"].get("temporal") or {}).get("posted_day")
        return posted is not None and report.get("state") != "conflicting" and any(
            known["day"] > posted and closes(known, report, key) for key in report["keys"] for known in standing.get(key, ()))

    def label(report, item):
        named = sorted({name for row in by_fact.get(report["fact"]["id"], ()) for name in row["names"]})
        return "・".join(named) or item_labels[item]

    by_fact, withdrawn = {}, _withdrawn(assessed)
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
    corrections = [(r, alike(r, [row for row in occurrences if row["fact_id"] == r["fact"]["id"]]))
                   for r in (*assessed["reports"], *assessed["lost"]) if r["fact"]["id"] not in bound and _corrects(r["fact"])]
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
    withdrawn = _withdrawn(assessed)   # ``assess`` leaves a plan whose source was taken back a plan
    plans = _plans([row for row in occurrences if row["fact_id"] not in withdrawn], evidence, item_labels, clinical_at)
    partial = pending or any(entry["reason"] in _INCOMPLETE for entry in attention)
    return {**result, "status": "partial" if partial else "ok" if rows or attention or plans else "empty",
            "rows": rows, "attention": attention, "plans": plans, "sources": evidence.used}
