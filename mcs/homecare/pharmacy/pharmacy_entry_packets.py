"""同じ処方比較の変更明細に旧包のセット記録を結ぶ。影響の有無や包数は決めない。"""
from collections import defaultdict

from homecare_records import calendar_date
from mcs_util import positive
from pharmacy_entry_summary import _line_pairs
import pharmacy_expected as expected
import pharmacy_home_observations as home
from pharmacy_medication_changes import SLOTS
import pharmacy_pack_review_input as review
from pharmacy_pack_review_scope import timing_span
import pharmacy_packet_evidence as evidence
from pharmacy_staff import require_pharmacist


def _permitted(db, ctx):
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if (session.get("auth_method") != "session" or session.get("active", True) is not True
            or not positive(actor) or actor != ctx.staff_id):
        return False
    try:
        require_pharmacist(db, actor, ctx.registry)
    except ValueError as error:
        if str(error) not in ("actor_required", "auth_required", "pharmacist_required"):
            raise
        return False
    return True


def _ordered_course(db, patient, previous):
    """比較時と同じ現行版に、取消されていない調剤作業の記録がある場合だけ照合する。"""
    key = previous["prescription_id"]
    course = review.load_courses(db, patient, {key}).get(key)
    if not course or course.get("voided_at") or course["version"] != previous["version"]:
        return None
    for order in review._orders(db, patient, {key}):
        if (not order["cancelled"] and order["content_version"] == course["version"]
                and review.matches_course(db, course, order)):
            return dict(course, instruction_version=order["instruction_version"])
    return None


def _index(course, draft, summary):
    """前回の表示順と保存位置を区別する。対応が一意でない薬には記録を付けない。"""
    pairs, _ = _line_pairs(draft["selection"], range(1, len(draft["lines"]) + 1))
    periods = {g["group_key"]: g["effective_period"] for g in summary["grouped_changes"]["groups"]}
    index = defaultdict(list)
    for ref in summary["change_references"]:
        source = ref["previous_source"]
        period = periods.get(ref["group_key"])
        if (ref["match_status"] != "current_line" or not source or period is None
                or source["prescription_id"] != course["prescription_id"] or source["version"] != course["version"]
                or pairs.get(source["position"]) != ref["current_comparison_position"]
                or not 1 <= source["position"] <= len(course["lines"])):
            continue
        line = course["lines"][source["position"] - 1]
        if source.get("stored_position", line["position"]) != line["position"]:
            continue
        member = course["prescription_id"], course["version"], line["position"], course["instruction_version"]
        slots = expected.line_timings(line)
        for timing in ref.get("before_timings") or ref["timings"]:
            if timing in slots:
                index[member, timing].append((ref["reference_id"], period))
    return index


def _overlaps(period, packet, timing):
    return bool(timing_span(packet["starts_on"], packet["ends_on"], period, SLOTS.index(timing)))


def _observations(db, course, index):
    targets = {member for member, _ in index}
    for row in home.history(db, course["patient_id"], prescription=course["prescription_id"], include_packet=True):
        timing, packet = row["timing"], row["packet"]
        if not row["witnessed"] or row["result"] != "set" or timing not in SLOTS or not packet:
            continue
        matched, members, selected = evidence._match_row_targets(row, targets, targets)
        if (not matched or not set(members).issubset(selected)
                or not calendar_date(packet.get("starts_on")) or not calendar_date(packet.get("ends_on"))
                or not row["starts_on"] <= packet["starts_on"] <= packet["ends_on"] <= row["ends_on"]):
            continue
        refs = [name for member in matched for name, period in index.get((member, timing), ())
                if _overlaps(period, packet, timing)]
        if refs:
            yield dict(reference_ids=refs, timing=timing, starts_on=packet["starts_on"], ends_on=packet["ends_on"],
                       observation_id=row["observation_id"], observation_version=row["version"])


def attach(db, ctx, draft, summary):
    """既存の患者範囲・スナップショット内で、依頼があった薬剤師だけに返す。"""
    if not _permitted(db, ctx):
        return
    summary["packet_references"] = []
    previous = draft["selection"]["previous"]
    if not previous or not summary.get("change_references"):
        return
    course = _ordered_course(db, draft["patient_id"], previous)
    if course and (index := _index(course, draft, summary)):
        summary["packet_references"] = list(_observations(db, course, index))
