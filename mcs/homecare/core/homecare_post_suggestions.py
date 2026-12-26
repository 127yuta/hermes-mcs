"""MCS の部屋の投稿から、過ぎた予定の訪問を実施・取消にする候補を作る（#706）。

MCS の側と台帳は別の DB なので、部屋の投稿の読取りは呼び出し側が渡す（テストでは合成のスタブ）。
規則を先にし、推論なしでも動く。候補は断定しない文言で、根拠の投稿を必ず付ける。
自動では書き換えない — 採用は人が #631 の経路で行う。
"""
import re
from datetime import date, timedelta

import homecare_links
import homecare_suggestions as suggestions
from homecare_store import transaction
from homecare_visits import CARE_VISITS

_DONE_MARK = "実施"
_CANCEL_MARK = "中止"
_DATE_FULL = re.compile(r"(20\d\d)[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
KIND_DONE = "core.visit_done_from_post"
KIND_CANCEL = "core.visit_cancelled_from_post"


def _dates_in(text):
    return {f"{y}-{int(m):02d}-{int(d):02d}" for y, m, d in _DATE_FULL.findall(text)}


def generate(db, registry, *, upto_day, room_posts, actor=None, patient_ids=None, allowed=None):
    """Build suggestions for past planned visits from room posts.

    room_posts(patient_id, since, until) returns a coverage state and posts with their source project_id.
    Returns counts and the suggestions created. Never writes visits itself.
    """
    made, examined, missing = 0, 0, 0
    with transaction(db):
        # Words in a shared facility room cannot identify the resident who received a visit.
        active = homecare_links.current_rows(db)
        links = homecare_links.personal_channels(active, allowed=allowed)
        shared = {row["patient_id"] for row in active if row["kind"] == "facility_group"}
        # A post reports a care visit; it says nothing about an errand booked for the same day. A kind no post can
        # report (empty words) is not a target either, so its room is never read or counted.
        overdue = [row for row in db.execute(
            f"SELECT * FROM {CARE_VISITS} WHERE status='planned' AND visit_date<? ORDER BY visit_date", (upto_day,))
            if (patient_ids is None or row["patient_id"] in patient_ids)
            and registry.report_words_for(row["kind"]) != ()]
        groups = sum(1 for visit in overdue if visit["patient_id"] in shared)
        no_room = sum(1 for visit in overdue if visit["patient_id"] not in links) - groups
        for visit in overdue:
            pid = visit["patient_id"]
            if pid not in links:
                continue
            examined += 1
            words = registry.report_words_for(visit["kind"])
            day = date.fromisoformat(visit["visit_date"])
            until = (day + timedelta(days=1)).isoformat()
            result = room_posts(pid, visit["visit_date"], until)
            if result.get("state") != "ok":
                missing += 1
                if result.get("state") != "partial":
                    continue
            for post in result.get("posts", []):
                # A legacy single-room reader may omit the source. A dual channel must never guess it.
                project = post.get("project_id", links[pid][0] if len(links[pid]) == 1 else None)
                if type(project) is not int or project not in links[pid]:
                    continue
                text = post.get("text") or ""
                if words is not None and not any(word in text for word in words):
                    continue  # 自分の職種の記載と読めないものは候補にしない
                dates = _dates_in(text)
                matches_date = (visit["visit_date"] in dates) or (not dates and post.get("date") == visit["visit_date"])
                if not matches_date:
                    continue
                if _DONE_MARK in text:
                    kind, op, value = KIND_DONE, "visit.update", {"status": "done"}
                elif _CANCEL_MARK in text:
                    kind, op, value = KIND_CANCEL, "visit.update", {"status": "cancelled"}
                else:
                    continue
                dedupe = f"{kind}:{visit['visit_id']}:{post.get('id')}"
                outcome = suggestions.propose_tx(
                    db, kind, pid,
                    {"op": op, "body": {"id": visit["visit_id"], "values": value,
                                        "expected_version": visit["version"]}},
                    {"post_id": post.get("id"), "post_date": post.get("date"), "visit_id": visit["visit_id"],
                     "project_id": project},
                    dedupe, mechanism="rules", actor=actor)
                if not outcome["reused"]:
                    made += 1
    return {"overdue": len(overdue), "no_room": no_room, "examined": examined, "missing": missing,
            "shared_rooms": groups, "made": made}
