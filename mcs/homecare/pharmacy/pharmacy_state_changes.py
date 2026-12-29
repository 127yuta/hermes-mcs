"""普段として選んだ観察より後の独立した報告のみ、同じ条件で比較する。"""
from collections import defaultdict

from mcs_util import payload_hash
from pharmacy_state_baselines import needs_check, within_period
from pharmacy_state_comparisons import comparable, conditions, measured, moment, number


def _difference(basis, row):
    checked = row["confirmation"]
    if "text" in basis:
        if number(checked["value"]) is not None:
            return "not_comparable", "値の種類が違います", None
        if checked["value"] == basis["text"]:
            return "same", "普段と同じ表現", None
        return "changed", "普段と異なる表現", None
    if not measured(row):
        return "not_comparable", "数量と単位を確認してください", None
    value = number(checked["value"])
    low, high = number(basis["low"]), number(basis["high"])
    if low <= value <= high:
        return "same", "普段と同じ値" if low == high else "普段の範囲内", None
    delta = value - (high if value > high else low)
    label = "普段との差" if low == high else "普段の上限との差" if value > high else "普段の下限との差"
    return "changed", label, f"{delta:+f}" + basis["unit"]


def _evaluate(group, basis, latest, complete):
    if not complete:
        return "unconfirmed", "資料の取得・解析が未確認です", None
    if not group["active"]:
        return ("no_baseline" if group["unset"] else "not_comparable"), group["reason"], None
    if not latest:
        return "unconfirmed", "基準より後の観察は未確認です", None
    if needs_check(latest):
        return "unconfirmed", "観察の違いと前提を確認してください", None
    if not comparable(latest):
        return "unconfirmed", "今回の観察は未確認です", None
    scope = group["active"]["scope"]
    if not within_period([latest], scope["starts_on"], scope["ends_on"]):
        return "not_comparable", "対象期間が違います", None
    old, current = basis[0]["confirmation"], latest["confirmation"]
    if conditions(basis[0]) != conditions(latest):
        return "not_comparable", "場面・単位・観察条件が違います", None
    if (old["method"], old["informant"]) != (current["method"], current["informant"]):
        return "not_comparable", "話者・確認方法が違います", None
    if any((r["confirmation"]["starts_on"], r["confirmation"]["ends_on"]) !=
           (current["starts_on"], current["ends_on"]) for r in basis):
        return "not_comparable", "対象期間が違います", None
    return _difference(scope["basis"], latest)


def changes(data):
    index = {row["key"]: row for row in data["items"]}
    unchecked = defaultdict(list)
    for row in data["items"]:
        if not row["confirmation"] and not row.get("witness") and row["source_kind"] != "quoted":
            unchecked[(row["item"], row["subject"])].append(row)
    result = []
    covered = set()
    for group in data["baselines"]:
        event = group["active"]
        basis = [index[ref["key"]] for ref in event["scope"]["observations"]] if event else []
        last = max(map(moment, basis), default="")
        members = [index[key] for key in group["members"]]
        identity = (group["item"], members[0]["subject"])
        covered.add(identity)
        candidates = [r for r in members if moment(r) > last and r["source_kind"] != "quoted"]
        current = max(candidates, key=lambda r: (moment(r), r["key"]), default=None)
        # A minute does not order another observation known only to the day, including a basis that day.
        unordered = event and current and len(moment(current)) > 10 and any(
            r["source_kind"] != "quoted" and moment(r) == moment(current)[:10] for r in members)
        complete = data["available"] and data["status"] == "ok"
        if unordered:
            current = None
        decision, reason, delta = _evaluate(group, basis, current, complete)
        if unordered and complete:
            reason = "同日の観察の順番を確認してください"
        if current and any(row is not current and moment(row) == moment(current) and
                           (row["confirmation"]["value"] != current["confirmation"]["value"] or
                            conditions(row) != conditions(current)) for row in candidates):
            decision, reason, delta = "unconfirmed", "同じ時点に複数の報告があります", None
            current = None
        if current and any(not moment(row) or moment(row)[:10] >= moment(current)[:10]
                           for row in unchecked.get(identity, ())):
            decision, reason, delta = "unconfirmed", "未確認の報告があります", None
        undated = [r for r in members if not moment(r) and r["source_kind"] != "quoted"] if event else []
        if undated:
            current = None
            if complete:
                decision, reason, delta = "unconfirmed", "観察日が不明な報告があります", None
        rows = [*basis, *([current] if current else []), *undated]
        if not rows:
            rows = members[:1]
        refs = [(r["key"], r["version"]) for r in rows]
        key = payload_hash(["state-change", group["key"], group["version"], decision, refs])
        result.append(dict(key=key, version=group["version"], item=group["item"], label=group["label"],
                           group=group["key"], day=moment(current)[:10] if current else "", reason=reason, delta=delta,
                           comparison=decision, current=current["key"] if current else None,
                           sources=[r["source"] for r in rows]))
        if undated:
            result[-1]["undated"] = [r["key"] for r in undated]
    for identity, reports in unchecked.items():
        if identity in covered:
            continue
        # Match the publication index. An unknown date cannot be assumed to precede a dated report.
        row = max(reports, key=lambda r: (not moment(r), moment(r), r["recorded_at"] or 0, r["key"]))
        day = moment(row)[:10]
        reason = "普段の基準は未設定" if day else "観察日が不明な報告があります"
        if not data["available"] or data["status"] != "ok":
            reason = "資料の取得・解析が未確認です"
        change = dict(key=payload_hash(["state-change", "unconfirmed", row["key"], row["version"]]),
                      version=row["version"], item=row["item"], subject=row["subject"], group=None,
                      label=f'{row["label"]}（対象：{row["subject_label"]}）',
                      day=day, reason=reason, delta=None, comparison="unconfirmed",
                      current=row["key"] if day else None, sources=[row["source"]])
        if not day:
            change["undated"] = [row["key"]]
        result.append(change)
    return sorted(result, key=lambda row: (row["comparison"] == "changed", row["day"]), reverse=True)
