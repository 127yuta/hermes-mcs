"""MCS の部屋の投稿を文書の根拠として読む（documents B01, #1103）。

患者に結びつく部屋（医療・患者の対と、手で結んだ部屋）の投稿を期間で区切って集め、1件ずつ
homecare_document_context の根拠ピンに固定できるようにする。原本DBは読むだけで、本文は保存しない。

読み手は次の区別を失わない。患者を確認できない共有の部屋・閲覧範囲の外の部屋・保留中の部屋は投稿を
返さずに状態だけを返す。取得が終わっていない部屋と本文は、その旨を付ける。同じ文の別の報告はまとめない。
"""
import datetime
from dataclasses import dataclass

import homecare_links as links
import initial_import_state
import mcs_queries
import patient_channels
import self_identity
from homecare_document_context import ContextError, EvidenceReader, Observation, _check_date, pin_evidence
from mcs_util import valid_hash
from site_time import JST

# 1回に返す投稿の上限。超えた分は新しいものを残し、truncated で示す。
POST_LIMIT = 200

ROOM_READ = "read"                       # 投稿を読んだ
ROOM_SHARED = "patient_unconfirmed"      # 施設の共有の部屋。投稿だけでは誰の話か決まらない
ROOM_UNAVAILABLE = "unavailable"         # 結びつきの確認待ち・保管済み・閲覧できない

ORIGIN_OWN = "own"
ORIGIN_OTHER = "other"
ORIGIN_UNKNOWN = "unknown"

_REVISION = "(SELECT COALESCE(MAX(r.seq),1) FROM message_revisions r WHERE r.message_id=m.message_id)"


@dataclass(frozen=True)
class RoomPosts(EvidenceReader):
    """部屋の投稿の読み手。mcs_db は原本DBの読取り接続、allowed は閲覧できる部屋の集合（None は事業所全体）。

    版は投稿の改訂番号、確認状態は本文の取得状態。部屋が今その患者1人の部屋であることを毎回確かめる。"""
    mcs_db: object
    allowed: frozenset = None
    code = "core.room_post"

    def observe(self, db, row_id):
        row = self.mcs_db.execute(
            f"SELECT m.project_id,m.body_state,m.content_hash,m.posted_at_ts,{_REVISION} AS revision "
            "FROM messages m WHERE m.message_id=?", (row_id,)).fetchone()
        if row is None:
            return None
        if self.allowed is not None and row["project_id"] not in self.allowed:
            raise ContextError("project_not_allowed")
        if row["body_state"] == "deleted":
            return None
        linked = links.current_rows(db, mcs_db=self.mcs_db, project=row["project_id"], allowed=self.allowed)
        if not linked:
            raise ContextError("evidence_room_unavailable")
        if len(linked) != 1 or linked[0]["kind"] != "patient_room":
            raise ContextError("evidence_patient_unconfirmed")
        if not _acquired(row):
            raise ContextError("evidence_not_acquired")
        return Observation(linked[0]["patient_id"], row["revision"], row["body_state"], _day(row["posted_at_ts"]))


@dataclass(frozen=True)
class RoomState:
    """読もうとした部屋1つの状態。complete は、過去の投稿と返信の取得が終わった記録があること。"""
    project_id: int
    state: str
    complete: bool = False


@dataclass(frozen=True)
class RoomPost:
    """投稿1件。acquired が偽なら本文は未取得で text は空。origin は投稿者の所属（自事業所・別の事業所・不明）。"""
    message_id: int
    project_id: int
    parent_id: int
    revision: int
    posted_at_ts: int
    sender_name: str
    profession: str
    organization: str
    origin: str
    acquired: bool
    text: str


@dataclass(frozen=True)
class RoomContext:
    """期間の投稿と、読めなかったもの。hidden_rooms は閲覧範囲の外の部屋の数、undated は投稿日時の
    分からない投稿の数で、どちらも posts に含まれない。"""
    posts: tuple
    rooms: tuple
    hidden_rooms: int
    undated: int
    truncated: bool

    @property
    def complete(self):
        """この期間の投稿を全部読めたと言えるか。偽のとき、無い話を「無かった」と書いてはならない。"""
        return bool(self.rooms and not self.hidden_rooms and not self.undated and not self.truncated
                    and all(room.state == ROOM_READ and room.complete for room in self.rooms)
                    and all(post.acquired for post in self.posts))


def _acquired(row):
    # 照合値の無い旧い行は、あとの編集が改訂番号に残らないため根拠にできない。
    return row["body_state"] == "full" and valid_hash(row["content_hash"])


def _day(timestamp):
    if type(timestamp) is not int or timestamp <= 0:
        return ""
    try:
        return datetime.datetime.fromtimestamp(timestamp, JST).date().isoformat()
    except (OverflowError, ValueError, OSError):
        return ""


def _bounds(session, period):
    period = session.period if period is None else period
    if (not isinstance(period, tuple) or len(period) != 2 or not all(_check_date(day) for day in period)
            or period[0] > period[1]):
        raise ContextError("invalid_period")
    if session.period is not None and not session.period[0] <= period[0] <= period[1] <= session.period[1]:
        raise ContextError("evidence_outside_period")
    start, end = (datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time(), JST).timestamp()
                  for day in period)
    return int(start), int(end) + 86400


def _origin(own):
    return ORIGIN_UNKNOWN if own is None else ORIGIN_OWN if own else ORIGIN_OTHER


def _room_states(db, source, patient_id):
    """患者に結びつく部屋を、読むもの・読まない理由のあるもの・範囲の外に分ける。"""
    allowed, states, hidden = source.allowed, [], 0
    reserved = {row["project_id"]: row["kind"] for row in links.reserved_rows(db, patient_id=patient_id)}
    usable = {row["project_id"] for row in links.current_rows(
        db, mcs_db=source.mcs_db, patient_id=patient_id, allowed=allowed)}
    for project, kind in reserved.items():
        if allowed is not None and project not in allowed:
            hidden += 1
        elif project not in usable or not any(
                room["project_id"] == project
                for room in patient_channels.rooms(source.mcs_db, allowed, project=project)):
            states.append(RoomState(project, ROOM_UNAVAILABLE))
        elif kind != "patient_room" or len(links.patients_of(db, project)) != 1:
            states.append(RoomState(project, ROOM_SHARED))
        else:
            states.append(RoomState(project, ROOM_READ, complete=(
                initial_import_state.acquisition_status(source.mcs_db, project)["complete"]
                and not mcs_queries.incomplete_reply_roots(source.mcs_db, project))))
    return tuple(states), hidden


def read_posts(db, session, source, *, period=None, limit=POST_LIMIT):
    """セッションの患者の部屋から、期間の投稿を古い順に返す。

    期間の文書はその期間、それ以外は period（ISO 日付の両端）を必ず渡す。区切りのない読取りはしない。
    原本DBは呼び出し側の読取りトランザクションの中で読む（取得の記録と投稿を同じ時点で見るため）。
    """
    if session.closed_at:
        raise ContextError("session_closed")
    if not isinstance(source, RoomPosts):
        raise ContextError("invalid_evidence_source", type(source).__name__)
    if type(limit) is not int or not 0 < limit <= POST_LIMIT:
        raise ContextError("invalid_context", "limit")
    start, end = _bounds(session, period)
    if not links.patient_in_scope(db, session.patient_id, source.allowed):
        raise ContextError("project_not_allowed")
    rooms, hidden = _room_states(db, source, session.patient_id)
    projects = [room.project_id for room in rooms if room.state == ROOM_READ]
    marks = ",".join("?" for _ in projects)
    live = f"m.project_id IN ({marks}) AND m.body_state IS NOT 'deleted'"
    rows = source.mcs_db.execute(
        f"SELECT m.*,{_REVISION} AS revision FROM messages m WHERE {live} AND m.posted_at_ts>=? AND m.posted_at_ts<? "
        "ORDER BY m.posted_at_ts DESC,m.message_id DESC LIMIT ?", (*projects, start, end, limit + 1)).fetchall()
    undated = source.mcs_db.execute(
        f"SELECT COUNT(*) FROM messages m WHERE {live} AND (m.posted_at_ts IS NULL OR m.posted_at_ts<=0)",
        projects).fetchone()[0]
    own = self_identity.own_sender_ids(source.mcs_db)
    posts = tuple(RoomPost(
        message_id=row["message_id"], project_id=row["project_id"], parent_id=row["parent_id"],
        revision=row["revision"], posted_at_ts=row["posted_at_ts"], sender_name=row["sender_name"] or "",
        profession=row["profession"] or "", organization=row["organization"] or "",
        origin=_origin(self_identity.is_own_station_message(source.mcs_db, row["sender_id"], own=own)),
        acquired=_acquired(row), text=(row["body_text"] or "") if _acquired(row) else "")
        for row in reversed(rows[:limit]))
    return RoomContext(posts, rooms, hidden, undated, len(rows) > limit)


def pin_post(db, session, source, post, *, now=None):
    """読んだ投稿をセッションに固定する。読んだ後に編集されていれば evidence_corrected で拒む。"""
    pinned = pin_evidence(db, session, source, post.message_id, allowed=source.allowed, now=now)
    if pinned.pins[-1].version != post.revision:
        raise ContextError("evidence_corrected")
    return pinned
