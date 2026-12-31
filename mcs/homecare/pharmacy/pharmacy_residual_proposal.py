"""残薬の錠数から今回の依頼日数の案と、服用期間・今回分の日付を求める。読み取りだけで、何も保存しない。"""
from decimal import Decimal
import re

from homecare_records import InvalidFields
from homecare_store import Conflict
from pharmacy_dose_schedule import expand_drug_schedule, fits_calendar_days
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals

# _plan が断る理由を、画面へ返せる固定の符号に移す。
_PLAN_REASONS = {"bad_transition": "item_unavailable", "residual_duplicate": "already_used",
                 "residual_recounted": "recounted"}


_DAILY = {"status": "confirmed", "value": {"pattern": "daily"}}
# 用法や備考の文を、連日の服用と読み取れなかったときの理由。
_UNREAD = {"usage_daily_unconfirmed", "free_text_daily_unconfirmed"}
# 時点も数字もない備考は共通の照合が連絡事項として読み飛ばすため、不定期の明記だけをここで拾う。
_IRREGULAR = re.compile("不定期|不規則")


def daily_usage(line, days):
    """用法と備考の記載から ``days`` 日間の連日服用と確かめられるか。開始日や終了日がない行も判定する。"""
    text = "".join(f"{line.get('usage') or ''} {line.get('comment') or ''}".split())
    if _IRREGULAR.search(text) or not line.get("usage") and not line.get("timings"):
        return False
    if not line.get("started_on"):
        # 日付は保存も返却もしない。記載の照合に開始日が必要なため仮に置く。
        line = dict(line, started_on="2000-01-01", ended_on=None)
    return (not _UNREAD.intersection(expand_drug_schedule(line).get("unresolved_reasons") or ())
            and fits_calendar_days(line, [_DAILY], expected.line_timings(line), days))


def daily_course(rx, position, supply):
    """元の期間と今回分の期間の両方で連日の定期か。期間の候補と分離案の保存で同じ条件を使う。"""
    line = rx["lines"][position - 1]
    moved = dict(line, **supply)
    lines = [moved if n == position else row for n, row in enumerate(rx["lines"], 1)]
    return (not residuals.day_reasons(rx)[position - 1]
            and not residuals.day_reasons(dict(rx, lines=lines))[position - 1]
            and daily_usage(line, line.get("days")) and daily_usage(moved, supply["days"]))


def regular_oral(line):
    """定期の内服の行。頓用や外用は日数の案と期間の対象にしない。"""
    return line.get("line_kind") == "regular" and (line.get("direction") or {}).get("form") in (None, "", "1")


def already_reduced(course, line):
    """照会の回答で今回の日数がすでに減っていれば、もう一度引かない。"""
    days = line.get("days")
    return {course.effective.get("days"), course.effective.get("original_days", days)} != {days}


def proposal(db, rx, item, position, *, courses):
    """保存済みの定期内服錠1行について、残薬で足りる全日分を引いた依頼日数の案を返す。

    ``rx`` は権限・版・患者を確かめた現行の処方、``item`` は ``related_items`` の1件、``position`` は
    1始まりの表示順、``courses`` は ``conversion_courses`` に ``check_holds`` を済ませたもの。
    使えないときは ``status="review"`` と理由の符号を返し、日数は決めない。
    """
    result = dict.fromkeys(("reason", "unit", "daily_quantity", "remaining_quantity", "on_hand_days",
                            "remainder_quantity", "original_days", "requested_days"))

    def review(reason):
        return dict(result, status="review", reason=reason)

    if type(position) is not int or not 1 <= position <= len(rx["lines"]):
        return review("position")
    line = rx["lines"][position - 1]
    course = courses[position - 1]
    unit, daily, days = line.get("quantity_unit"), line.get("daily_quantity"), line.get("days")
    result.update(unit=unit or None, daily_quantity=daily, original_days=days)
    if not item["drug_code"]:
        return review("name_only")
    matched = residuals.matching_lines(item, rx)
    if position not in matched:
        return review("product_mismatch")
    if len(matched) != 1:
        return review("duplicate_lines")
    if not regular_oral(line):
        return review("not_regular_oral")
    if unit != "錠" or item["unit"] != unit:
        return review("unit")
    if not daily or type(days) is not int or days < 1:
        return review("quantity_unknown")
    remaining = residuals._remaining(item, item["uses"])
    if remaining is None:
        return review("balance_unknown")
    result["remaining_quantity"] = float(remaining)
    if remaining <= 0:
        return review("no_remaining")
    try:
        residuals._plan(db, item, rx, {"line_no": position, "used_quantity": float(remaining)}, item["uses"],
                        courses=courses)
    except Conflict as error:
        return review(_PLAN_REASONS[str(error)])
    except InvalidFields:
        return review("quantity_unknown")
    per_day = Decimal(str(daily))
    on_hand = int(remaining // per_day)
    requested = max(days - on_hand, 0)
    reason = course.day_reason() or next((found for found in map(course.day_reason, (on_hand, requested))
                                          if found), "") or ("" if daily_usage(line, days) else "unconfirmed")
    if reason:
        # 中止・減量・照会の反映は、先に付いた理由をそのまま返す。
        return review(course.reasons[0] if course.reasons else reason)
    if already_reduced(course, line):
        return review("days_adjusted")
    result.update(on_hand_days=on_hand, remainder_quantity=float(remaining - per_day * on_hand),
                  requested_days=requested)
    return dict(result, status="proposed")


def periods(started_on, ended_on, original_days, requested_days):
    """指定の開始日で、残薬を先に使う場合と服用期間を短くする場合の日付を返す。どちらかは薬剤師が選ぶ。

    ``course`` は服用全体、``supply`` は今回の処方分。終了日の指定は、原日数の終了と一致するか空欄のときだけ扱う。
    日数が減らない案、今回分が0日の案、日付が合わない入力は空の辞書。
    """
    if type(original_days) is not int or type(requested_days) is not int or not 0 < requested_days < original_days:
        return {}
    end = prescriptions.period_end(started_on, original_days)
    if end is None or ended_on not in (None, "", end):
        return {}

    def span(start, last, days):
        return {"started_on": start, "ended_on": last, "days": days}

    # 残薬を先に使う: 終了日は変えず、今回分は手持ちを使い切った翌日から。
    supply_start = prescriptions.period_end(started_on, original_days - requested_days + 1)
    short_end = prescriptions.period_end(started_on, requested_days)
    return {"residual_first": {"course": span(started_on, end, original_days),
                               "supply": span(supply_start, end, requested_days)},
            "shorten": {"course": span(started_on, short_end, requested_days),
                        "supply": span(started_on, short_end, requested_days)}}
