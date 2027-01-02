"""同じ観察の訂正と、同じ日の別の時刻の観察を見分けてから、状態を決め直す読取り専用の処理。

``patient_state_items.assess`` settles a day at a time, so it takes two clock times of one day for a
disagreement and a correction for an open question. This only tells the observations apart where the words
themselves do, and then lets the same checks settle what is left. Whatever it cannot tell apart stays as
``assess`` left it, and no order of posting decides between two observations."""
import re

import patient_context_projection
import patient_state_items
from patient_state_events import alike, normalize_occurrences
from patient_state_items import names

_STANDING = ("latest", "ongoing", "ended")
# The attributes read from the quote itself as one amount. A word such as 「あり」 is not one.
_AMOUNTS = ("score", "intake", "fluid", "count", "volume", "duration", "awakenings", "level")
_QUESTION = re.compile(r"[?？]|か[。\s]*$")
# 「本日、安静時の腰痛はNRS 2ですか？」: one clause that gives a single amount only to ask whether it is so.
_LEAD = re.compile(r"(?:(?:本日|今日|今朝|昨日|現在|今)?(?:\d{1,2}時(?:半|\d{1,2}分)?|\d{1,2}:\d{2})?[はの]?[、,])?[^、，,。？?！!\n]*")
_ASKS_AMOUNT = re.compile(r"[ 　]*(?:くらい|ぐらい|程度|ほど)?(?:(?:です|でした|でしょう)か[。\s]*[?？]?|(?:です|でした)?[?？])\s*")
# 「…の訂正、300 mL」 「…に訂正します」 say that the value is the corrected one; 「訂正が必要」 「訂正待ち」 do not.
_CORRECTS = re.compile(r"[、，,]?(?:同じ(?:集計|測定|記録|報告|回|時刻)の|[のをに])?訂正(?:です|(?:いた)?し(?:ます|ました))?"
                       r"(?:[、，,。:： 　]+|$)")
# A single clause about using a drug that only asks, tells someone to, or wishes. Any word that could
# say it was not used keeps the record open to both readings.
_USE = r"(?:飲|服用|内服|使用|使|投与|貼|塗|吸入|点眼)"
_ASKS = re.compile(
    rf"(?!.*(?:忘|拒|嫌|止|やめ|残|副作用|できな|できませ|飲め[なまず]))(?:(?!{_USE}|な[いかくし]|せん|ので|から|たが|ため)[^、，,。?？!！\n])*{_USE}"
    r"(?:[^、，,。?？!！\n飲服使がとけよ]{0,14}(?:か[。\s]*|か?[?？]\s*)"
    r"|(?:む|う|る|する)?よう(?:に|と)?(?:お?伝え|ご?指導|ご?指示|ご?依頼|お?願|お?話|ご?説明|お?声)[^、，,?？!！\n飲服使]{0,14}"
    r"|[んしっい]?[でて](?:ください|下さい|ほしい|欲しい|もらいたい|いただきたい|頂きたい|いただけますか)[^、，,?？!！\n飲服使]{0,8}"
    r"|[みいりし]?たい(?:です|(?:と|との|という)[^、，,?？!！\n飲服使]{0,14})?[。\s]*)")


def _posted(fact):
    return fact.get("posted_at_ts") or 0


def _only_asks(report, body):
    """Whether a drug's undecided record is a question, a request or a wish, and so says nothing of its use."""
    fact = report["fact"]
    quote, before, after = patient_state_items._sentence(fact, body)   # a short quote may leave out 「…が飲んでいない」
    return (fact.get("category") == "medications" and report["state"] in ("unconfirmed", "time_unknown")
            and not fact.get("extraction_partial")
            and _ASKS.fullmatch((before + quote + after).strip()) is not None)


def _only_asks_amount(report, body):
    """Whether a record other than of a drug only asks if an amount is so, and so gives none."""
    fact = report["fact"]
    quote, before, after = patient_state_items._sentence(fact, body)
    text = (before + quote + after).strip()
    if (not _QUESTION.search(text) or fact.get("category") == "medications" or report["state"] == "plan"
            or fact.get("extraction_partial") or patient_state_items._CORRECTING.search(text)):
        return False
    rows = normalize_occurrences([report])
    if len(rows) != 1 or rows[0]["axis"] not in _AMOUNTS or not rows[0]["value"]:
        return False
    lead, found, rest = text.rpartition(rows[0]["value"])
    return bool(found and _LEAD.fullmatch(lead.translate(patient_state_items.FOLD)) and _ASKS_AMOUNT.fullmatch(rest))


def _corrected_reading(report):
    """The one amount a correcting record gives for the observation it corrects, or None.

    The quoted old words and the word 訂正 are taken out first. What is left must be settled on its own."""
    fact = report["fact"]
    temporal, quote = fact.get("temporal") or {}, fact.get("evidence") or ""
    offset = (fact.get("evidence_span") or [0])[0]
    for ref in temporal.get("corrections", ()):
        left, right = (at - offset for at in ref["span"])
        quote = quote[:left] + "。" * (right - left) + quote[right:]
    if not temporal.get("corrections"):
        quote, count = _CORRECTS.subn(lambda m: "　" * len(m.group()), quote)
        if count != 1:
            return None
    if patient_state_items._CORRECTING.search(quote) or _QUESTION.search(quote) or fact.get("extraction_partial"):
        return None
    fact = {**fact, "evidence": quote, "evidence_span": [0, len(quote)]}
    temporal = patient_context_projection.annotate(fact, patient_state_items._masked(quote, patient_state_items._SCORE))
    fact["temporal"] = temporal
    if (temporal["unknown"] or temporal["period"] not in ("current", "past") or temporal["subject"] != report["subject"]
            or patient_state_items.past_reference(fact) is not None):
        return None
    rows = normalize_occurrences([{**report, "fact": fact, "past": None, "day": temporal["event_day"], "state": "unconfirmed"}])
    return rows[0] if len(rows) == 1 and _one_amount(rows) else None


def _one_amount(rows):
    return len(rows) == 1 and rows[0]["axis"] in _AMOUNTS and rows[0]["value"] is not None and not rows[0]["unclear"]


def _same_observation(row, reading):
    """Whether nothing the correction states is different from the observation: what it leaves out is no difference."""
    def same(kind, word):
        return (row["conditions"].get(kind) or "").casefold() == word.casefold()

    return (all(row[key] == reading[key] for key in ("item", "axis", "subject"))
            and (not reading["names"] or reading["names"] == row["names"])
            and all(same(kind, word) for kind, word in reading["conditions"].items())
            and (not reading["extent"] or reading["extent"] == row["extent"])
            and (row["at"] is None or reading["at"] is None
                 or (reading["at"] == row["at"] if reading["precision"] == "minute" else reading["at"][:10] == row["at"][:10])))


class _Versions:
    """The observations whose amount was explicitly corrected, each with its versions from old to new."""

    def __init__(self, assessed):
        reports = [*assessed["reports"], *assessed["taken_back"]]
        correcting = [r for r in reports if patient_state_items._CORRECTING.search(r["fact"].get("evidence") or "")]
        withdrawn = {r["source_fact_id"] for r in assessed["relations"] if r["type"] == "source_withdrawn"}
        self.found = {}   # id of the first record -> {"ids", "copies", "value", "report"}
        if not correcting:
            return
        self.lost = assessed["lost"]
        targets = {}
        for relation in assessed["relations"]:
            if relation["type"] in ("corrects", "retracts"):
                targets.setdefault(relation["source_fact_id"], []).append(relation)
        corrects, categories = {r["fact"]["id"] for r in correcting}, {r["fact"].get("category") for r in correcting}
        observed = [r for r in reports if r["fact"].get("category") in categories and r["fact"]["id"] not in corrects]
        self.rows, self.first, self.quoting = {}, {}, {}   # first: id of a record -> the first record of its observation
        same = {}
        for row in normalize_occurrences(observed, bodies=assessed["bodies"]):
            if row["repeats"]:
                self.quoting.setdefault(row["repeats"], set()).add(row["fact_id"])
                continue
            self.rows.setdefault(row["fact_id"], []).append(row)
        for fid, rows in self.rows.items():   # two extractors may have read one sentence
            key = tuple((row["evidence_id"], row["series"], row["value"]) for row in rows)
            self.first[fid] = same.setdefault(key, fid)
        self.refused, seen = set(), {}
        for report in sorted(correcting, key=lambda r: (_posted(r["fact"]), r["fact"]["id"])):
            if report["fact"]["id"] not in withdrawn:
                self._take(report, targets.get(report["fact"]["id"]), seen)
        for first in self.refused:
            self.found.pop(first, None)

    def _take(self, report, relations, seen):
        fact, fid = report["fact"], report["fact"]["id"]
        if relations:
            firsts = {self.first.get(r["target_fact_id"]) for r in relations}
            known = {first for first in firsts if first is not None}
            first = next(iter(known)) if len(firsts) == len(known) == 1 else None
            reading = _corrected_reading(report) if all(r["type"] == "corrects" for r in relations) else None
            if not first or not reading or not _one_amount(self.rows[first]) or not _same_observation(self.rows[first][0], reading):
                self.refused |= known   # the words it takes back must not stay, and nothing replaces them
                return
        elif (fact.get("temporal") or {}).get("corrections"):
            return   # it names a record that was not found
        else:
            reading = _corrected_reading(report)
            first = self._only_target(report, reading) if reading else None
            if not first:
                return
        row = self.rows[first][0]
        if row["at"] is None:
            self.refused.add(first)
            return
        entry = self.found.setdefault(first, {"ids": [first], "copies": set(), "value": None, "report": row["report"]})
        source = patient_context_projection.dependency_assertion(fact) or fid
        if source in seen:   # the other extractor's copy of one correction
            entry["copies"].add(fid)
            if seen[source] != (first, reading["value"]):
                self.refused.add(first)
        else:
            entry["ids"].append(fid)
            entry["value"] = reading["value"]
            seen[source] = first, reading["value"]
        self.first[fid] = first

    def _only_target(self, report, reading):
        """The only earlier observation that a correction without a quote can be about, or None."""
        posted = _posted(report["fact"])
        if any(reading["item"] in lost["keys"] and lost["subject"] in (report["subject"], "unknown") for lost in self.lost):
            return None   # it may be about the record that is gone
        firsts = {self.first[fid] for fid, rows in self.rows.items()
                  if _posted(rows[0]["report"]["fact"]) < posted and rows[0]["report"]["state"] != "plan"
                  and any(_same_observation(row, reading) for row in rows)}
        first = next(iter(firsts)) if len(firsts) == 1 else None
        return first if first and _one_amount(self.rows[first]) else None

    def readings(self):
        """(facts read differently, ids that are no observation of their own) for ``reassess``."""
        changed, omitted = {}, set()
        members = {}
        for fid, first in self.first.items() if self.found else ():
            members.setdefault(first, set()).add(fid)
        for first, entry in self.found.items():
            fact = entry["report"]["fact"]
            changed[first] = {**fact, "details": [{**d, "value": entry["value"]} if d.get("key") == "value" else d
                                                  for d in fact.get("details") or ()]}
            omitted |= (members[first] | entry["copies"] | self.quoting.get(first, set())) - {first}
        return changed, omitted

    def strip(self, read, omitted):
        """The omitted records stay known as what another correction may name, but correct nothing themselves."""
        return {fact["id"]: {**fact, "temporal": {**(fact.get("temporal") or {}), "corrections": []}}
                for fact in read["facts"] if fact["id"] in omitted}


def _alone(fact, losses):
    """Whether the record is settled when nothing but the lost sources is known."""
    groups = patient_context_projection.project([fact], dependency_losses=losses)["groups"]
    return bool(groups["current"] or groups["history"]) and not fact.get("extraction_partial")


def _occasions(assessed, occurrences):
    """Same-day reports of one thing that all state their own clock time: [{"earlier": ids, "last": ids}].

    One report without a clock time, over a span, or under another condition leaves the whole day alone."""
    days, rows = {}, {}
    for row in occurrences:
        rows.setdefault(row["fact_id"], []).append(row)
    for report in assessed["reports"]:
        if report["day"] and not report["apart"] and report["state"] != "plan" and report["keys"]:
            key = (report["fact"].get("category"), report["matter"], report["subject"], report["day"])
            days.setdefault(key, []).append(report)
    found = []
    for reports in days.values():
        if len(reports) < 2 or not any(r["state"] in ("conflicting", "unconfirmed") for r in reports):
            continue
        own = {r["fact"]["id"]: rows.get(r["fact"]["id"], ()) for r in reports}
        if (any(not mine or len({row["at"] for row in mine}) > 1 for mine in own.values())
                or any(row["precision"] != "minute" or row["value"] is None or row["unclear"] or row["extent"] or row["early"]
                       for mine in own.values() for row in mine)
                or len({frozenset(row["series"] for row in mine) for mine in own.values()}) > 1
                or any(patient_state_items._CORRECTING.search(r["fact"].get("evidence") or "") for r in reports)):
            continue
        last = max(mine[0]["at"] for mine in own.values())
        earlier = {fid for fid, mine in own.items() if mine[0]["at"] < last}
        if earlier and all(_alone(r["fact"], assessed["read"]["dependency_losses"]) for r in reports):
            found.append({"earlier": earlier, "last": set(own) - earlier})
    return found


def _join(judged, occurrences):
    """(judged, occurrences), with the reports settled again where one drug or pain was written under several names.

    ``assess`` compares the names as written, so a newer or an open record under another spelling left the
    older one standing. The same checks decide here, only under the name both are known by."""
    rows, groups = {}, {}
    for row in occurrences:
        rows.setdefault(row["fact_id"], []).append(row)
    reports = [{**report} for report in judged["reports"]]
    for report in reports:
        mine = rows.get(report["fact"]["id"], ())
        known = {tuple(row["known_as"]) for row in mine}
        if len(known) == 1 and not report["apart"] and next(iter(known)):
            groups.setdefault(next(iter(known)), []).append((report, alike(report, mine)))
    bound = {r["source_fact_id"] for r in judged["relations"] if r["type"] in ("corrects", "retracts")}
    respelled = {known: pairs for known, pairs in groups.items() if len({frozenset(names(report["fact"])) for report, _ in pairs}) > 1}
    if not respelled:
        return judged, occurrences
    for known, pairs in respelled.items():
        for _, other in pairs:
            other["matter"] = known
        others = [other for _, other in pairs]
        patient_state_items._settle(others, bound)
        patient_state_items._doubt(others, (), symptoms=judged["read"]["symptoms"])
        for report, other in pairs:
            report.update({key: other[key] for key in ("state", "doubted") if key in other})
    return {**judged, "reports": reports}, normalize_occurrences(reports, bodies=judged["bodies"])


def settle(assessed) -> tuple:
    """(assessed, occurrences, {id of a corrected record: its versions' ids from old to new})."""
    versions = _Versions(assessed)
    changed, omitted = versions.readings()
    changed.update(versions.strip(assessed["read"], omitted))
    bodies = assessed["bodies"]
    asks = {}
    for report in assessed["reports"]:
        body = bodies.get(report["fact"].get("message_id"))
        if _only_asks(report, body):
            asks[report["fact"]["id"]] = report["state"]
        elif _only_asks_amount(report, body):
            asks[report["fact"]["id"]] = "time_unknown" if report["state"] == "time_unknown" else "unconfirmed"

    def judge(earlier=()):
        apart = {**asks, **dict.fromkeys(earlier, "history")}
        judged = assessed if not (changed or apart) else {
            **assessed, **patient_state_items.reassess(assessed, changed=changed, omitted=omitted, apart=apart)}
        judged, occurrences = _join(judged, normalize_occurrences(judged["reports"], bodies=bodies))
        for row in occurrences:
            if row["fact_id"] in versions.found:
                row["value"] = versions.found[row["fact_id"]]["value"]
        return judged, occurrences

    judged, occurrences = judge()
    days = _occasions(judged, occurrences)
    while days:
        later, read = judge(fid for day in days for fid in day["earlier"])
        # A later day makes the last one history, which settles it as well.
        states = {r["fact"]["id"]: r["state"] in (*_STANDING, "history") or r.get("doubted") for r in later["reports"]}
        kept = [day for day in days if all(states[fid] for fid in day["last"])]
        if len(kept) == len(days):
            judged, occurrences = later, read
            break
        days = kept   # where the last time is still open, the day stays as it was
    return judged, occurrences, {first: entry["ids"] for first, entry in versions.found.items()}
