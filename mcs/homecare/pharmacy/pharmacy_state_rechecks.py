"""生活の変更が影響する項目だけを元の確認と照合する。予定を実施として扱わない。"""
from collections import defaultdict

import homecare_records as records
from homecare_store import Conflict
import homecare_visits
from mcs_util import payload_hash
from pharmacy_state_comparisons import moment, post_replacements, prior_decisions, replacement, source_identity

_REASONS = {"closed": "通所休業のため持参先を確認", "change": "支援者の変更に伴う役割の確認",
            "absent": "支援者不在時の分担を確認", "away": "外泊先での支援を確認",
            "discharge": "退院後の管理方法を確認", "readmission": "再入院後の管理方法を確認",
            "move": "転居後の管理場所を確認"}


def applies(row, event):
    """A rule names one role at one scene. The observation period, if specified, bounds its use."""
    c = row.get("confirmation")
    if not c or event["kind"] not in _REASONS or not event.get("current") or event["status"] == "cancelled":
        return False
    observed = moment(row)
    end = event.get("ends_at") or ""
    # Timed exceptions end exclusively. An untimed transition applies on its own date.
    through = end[:10] if end[11:] > "00:00" else event["day"]
    if c["starts_on"] and (through < c["starts_on"] or event["day"] > c["ends_on"]):
        return False
    if not observed or observed[:10] > through or end and observed >= end:
        return False
    if event["kind"] in ("discharge", "readmission", "move"):
        return row["item"] in ("medication", "assistance") and c["role"] not in ("unknown", "none")
    if (c["role"] in ("unknown", "none") or c["scene"] == "unknown" or
            (c["role"], c["scene"], c["place"]) != (event["role"], event["scene"], event["place"])):
        return False
    return event["kind"] != "closed" or c["role"] == "carry"


def prior_scopes(items, events):
    """A post edition may contain several drugs. Never spread a check to sibling facts."""
    by_source = defaultdict(dict)
    for event, eligible in prior_decisions(events):
        if event["kind"] == "confirm":
            source, = event["sources"]
            key = (source_identity(source), event["item"])
            by_source[key].setdefault(source["fact_id"], (event, bool(eligible)))
    if not by_source:
        return {}
    single = post_replacements(items)
    result = {}
    for row in items:
        source = row["source"]
        key = (source_identity(source), row["item"])
        prior = by_source.get(key)
        if not prior:
            continue
        event, _ = prior.get(source["fact_id"], (None, False))
        # A correction can change the fact itself. Require an unambiguous replacement on both sides.
        if not event and len(prior) == 1:
            candidate, was_single = next(iter(prior.values()))
            if replacement(candidate["sources"][0], row["item"], single, was_single=was_single) is row:
                event = candidate
        if event and any(event["sources"][0][field] != source[field] for field in ("source_version", "revision")):
            result[row["key"]] = event["scope"]
    return result


def _scopes(items, prior):
    # Use the former scope for detecting pending reasons only. Never put it back in the response.
    for row in items:
        if row["confirmation"]:
            yield row, row
        elif row["needs_review"] and row["key"] in prior:
            yield row, dict(row, confirmation=prior[row["key"]])


def _targets(scopes, event):
    by_scope = defaultdict(list)
    for row, basis in scopes:
        if applies(basis, event):
            c = basis["confirmation"]
            identity = (row["item"], row["subject"], c["target"], c["role"], c["scene"], c["place"])
            by_scope[identity].append((moment(basis), row))
    for candidates in by_scope.values():
        latest = max(stamp for stamp, _ in candidates)
        yield sorted((row for stamp, row in candidates if stamp == latest), key=lambda row: row["key"])


def pending(items, periods, events, prior):
    resolved = {e["subject_key"] for e in events if e["kind"] == "review"}
    today = homecare_visits.site_today()
    checks = []
    scopes = list(_scopes(items, prior)) if periods else []
    for event in periods:
        if event["kind"] not in _REASONS:
            continue
        origin = ("transition_id",) if "transition_id" in event else ("exception_id", "rule_id", "rule_version")
        premise = {k: event[k] for k in (*origin, "version", "kind", "day")}
        for rows in _targets(scopes, event):
            row = rows[0]
            key = payload_hash(["state-review", premise, [(r["key"], r["version"]) for r in rows]])
            if key in resolved:
                continue
            planned = event["status"] == "planned"
            future = event["day"] > today
            stale = event["stale"] or any(r["needs_review"] for r in rows)
            status = "stale" if stale else "future" if future else "planned" if planned else "due"
            checks.append(dict(key=key, version=1, reason=_REASONS[event["kind"]], item=row["item"], label=row["label"],
                               day=event["day"], premise=premise, status=status, planned=planned,
                               rows=[r["key"] for r in rows], sources=[r["source"] for r in rows]))
            if not future:
                for r in rows:
                    r["recheck"] = True
    return sorted(checks, key=lambda check: (check["status"] == "future", check["day"], check["key"]))


def recheck(row, decision, values):
    if decision != "rechecked" or values:
        raise records.InvalidFields(["decision"])
    if row["status"] != "due":
        raise Conflict("version_conflict")
    return row["item"], row["sources"], {"premise": row["premise"], "rows": row["rows"]}
