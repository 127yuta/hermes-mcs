"""処方のプレビューで照合済みの行と期間を、調剤・服用の要約に渡す（#1876）。"""

from pharmacy_change_summary import summarize_change_comparison
from pharmacy_regular_continuation import _roles


def _same_source(previous, key, version):
    return bool(previous and previous["prescription_id"] == key and previous["version"] == version)


def _offered(starts, previous):
    """参考日だけでは継続にしない。登録時と同じ照合を通った候補だけを使う。"""
    offer = starts.get("carryover")
    if not offer or not _same_source(previous, offer["prescription_id"], offer["version"]):
        return {}
    return {item["target"]["number"]: item["on"] for item in offer["targets"]}


def _accepted(period, line, previous):
    basis = period.get("basis") or {}
    return (period.get("origin") == "auto" and period.get("started_on") == line.get("started_on")
            and period.get("ended_on") == line.get("ended_on")
            and _same_source(previous, basis.get("previous_prescription_id"), basis.get("previous_version")))


def summarize(draft, shown, *, unpaired=None):
    """新しい取得を行わず、比較・採用済みの開始日・未採用の案を同じ入力順で集計する。"""
    comparison = draft["selection"]
    previous = comparison["previous"]
    starts, review = shown.get("regular_starts", {}), shown.get("period_review", {})
    periods = review.get("periods") or ()
    unpaired = unpaired or {}
    offered = _offered(starts, previous)
    proposed = {row["position"]: row for row in starts.get("lines", ())}
    allowed = not review or review["can_register"]
    roles = _roles(draft)
    lines, decisions = [], []
    for n, (line, rp_no) in enumerate(zip(draft["lines"], draft["rp_numbers"], strict=True), 1):
        period = periods[n - 1] if n <= len(periods) else unpaired.get(n) or {}
        accepted = _accepted(period, line, previous)
        pending = n in unpaired and period.get("origin") == "auto" and not accepted
        offer = {} if pending else proposed.get(n, {})
        origin = period.get("origin")
        day = line.get("started_on")
        automatic = None
        if allowed and day and accepted:
            automatic = day
        elif (allowed and not day and not line.get("ended_on") and origin in (None, "unknown_draft")
              and offer.get("decision") == "auto_initial" and offer.get("reference_started_on") == offered.get(n)):
            automatic = offered.get(n)
        manual = not (automatic or pending) and (day or line.get("ended_on") or origin in (
            "manual", "manual_retype_auto", "cleared", "batch_reference"))
        lines.append(dict(line, position=n, rp_no=rp_no, role=roles.get(n), manual_override=bool(manual)))
        if automatic or offer:
            decisions.append(dict(position=n, decision="auto_initial" if automatic else "reference_only",
                                  auto_started_on=automatic, reasons=offer.get("reasons", ())))
        else:
            decisions.append(dict(position=n, decision="reference_only", reasons=["period_unknown"]))
    return summarize_change_comparison(dict(draft, lines=lines), patient_id=draft["patient_id"],
                                       comparison=comparison, continuation={"lines": decisions})
