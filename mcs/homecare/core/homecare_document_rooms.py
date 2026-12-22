"""MCS の部屋の投稿を文書の根拠として読む（documents B01, #1103）。

患者に結びつく部屋（医療・患者の対と、手で結んだ部屋）の投稿を期間で区切って集め、1件ずつ
homecare_document_context の根拠ピンに固定できるようにする。原本DBは読むだけで、本文は保存しない。

読み手は次の区別を失わない。患者を確認できない共有の部屋・閲覧範囲の外の部屋・保留中の部屋は投稿を
返さずに状態だけを返す。取得が終わっていない部屋・本文・添付は、その旨を付ける。同じ文の別の報告はまとめない。
「全部読めた」とは示さない。原本DBには、投稿の無い期間を確かめ終えた記録が無いためである。
"""
import datetime
import hashlib
import json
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
ROOM_UNAVAILABLE = "unavailable"         # 結びつきの確認待ち・保管済み・閲覧できない・ほかの患者の部屋
ROOM_UNLINKED_PAIR = "unlinked_pair"     # 同じカルテのもう一方の部屋で、まだどの患者にも結びついていない

ORIGIN_OWN = "own"
ORIGIN_OTHER = "other"
ORIGIN_UNKNOWN = "unknown"

_ATTACHMENTS = ("(SELECT json_group_array(json_array(a.attachment_id,a.file_id,a.state)) FROM attachments a "
                "WHERE a.message_id=m.message_id AND a.state IS NOT 'withdrawn')")
# history_head の通常の待ちは定期の確認で、欠けではない。止まったもの、既読化や停止の後に届いた投稿を追うもの
# （notify）、見えたのに手元に無い投稿1件を取りに行くもの（message_id）だけが、欠けの記録になる。止まった記録は
# 後の収集で範囲を確かめ直しても残ることがあり、そのときは欠けを多めに示す。
_OPEN_HEAD = ("SELECT 1 FROM fetch_jobs j WHERE j.project_id=? AND j.kind='history_head' AND j.state IS NOT 'done' "
              "AND CASE WHEN j.message_id<>0 "
              "THEN NOT EXISTS (SELECT 1 FROM messages m WHERE m.message_id=j.message_id) "
              "ELSE j.state='failed' OR json_extract(CASE WHEN json_valid(j.payload) THEN j.payload END,'$.notify') "
              "END LIMIT 1")
_REVISION = "(SELECT COALESCE(MAX(r.seq),1) FROM message_revisions r WHERE r.message_id=m.message_id)"


@dataclass(frozen=True)
class RoomPosts(EvidenceReader):
    """部屋の投稿の読み手。mcs_db は原本DBの読取り接続。

    版は投稿の改訂番号、確認状態は本文の取得状態と添付の顔ぶれ（添付の差し替えは改訂番号に残らない）。
    部屋が今その患者1人の部屋で、範囲の中にあることを毎回確かめる。"""
    mcs_db: object
    code = "core.room_post"

    def observe(self, db, row_id, *, allowed=None):
        _require_columns(self.mcs_db)
        row = self.mcs_db.execute(
            f"SELECT m.project_id,m.body_state,m.content_hash,m.posted_at_ts,{_REVISION} AS revision,"
            f"{_ATTACHMENTS} AS attachments "
            "FROM messages m WHERE m.message_id=?", (row_id,)).fetchone()
        if row is None:
            return None
        if allowed is not None and row["project_id"] not in allowed:
            raise ContextError("project_not_allowed")
        if row["body_state"] == "deleted":
            return None
        linked = links.current_rows(db, mcs_db=self.mcs_db, project=row["project_id"], allowed=allowed)
        if not linked:
            raise ContextError("evidence_room_unavailable")
        if len(linked) != 1 or linked[0]["kind"] != "patient_room":
            raise ContextError("evidence_patient_unconfirmed")
        if not _acquired(row):
            raise ContextError("evidence_not_acquired")
        return Observation(linked[0]["patient_id"], row["revision"], _status(row), _day(row["posted_at_ts"]))


@dataclass(frozen=True)
class RoomState:
    """読もうとした部屋1つの状態。gap は取得の欠けが記録に残っていること。verified_until は取得を確かめた
    投稿の時刻の上端（coverage_ts）で、それより後に投稿が無かったことは意味しない。"""
    project_id: int
    state: str
    gap: bool = True
    verified_until: int = 0


@dataclass(frozen=True)
class RoomPost:
    """投稿1件。acquired が偽なら本文は未取得で text は空。origin は投稿者の所属（自事業所・別の事業所・不明）。
    添付は中身を読まず、件数（attachments）と、手元に無いものの件数（attachments_missing）だけを示す。"""
    message_id: int
    project_id: int
    parent_id: int
    revision: int
    status: str
    posted_at_ts: int
    sender_name: str
    profession: str
    organization: str
    origin: str
    acquired: bool
    text: str
    attachments: int
    attachments_missing: int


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
    def has_gaps(self):
        """読めていないものがあると分かっているか。偽でも全部読めた証明ではなく、投稿に無いことを
        「無かった」と書く根拠にはできない。"""
        return bool(not self.rooms or self.hidden_rooms or self.undated or self.truncated
                    or any(room.gap for room in self.rooms)
                    or any(not post.acquired or post.attachments_missing for post in self.posts))


def _require_columns(mcs_db):
    # 改訂番号や取得の記録を持たない古い写しでは、編集や欠けを見落とす。推測で補わずに拒む。
    revisions = mcs_db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_revisions'").fetchone()
    columns = {row[1] for row in mcs_db.execute("PRAGMA table_info(patients)")}
    if revisions is None or not {"initial_import", "history_floor", "coverage_ts", "karte_id"} <= columns:
        raise ContextError("source_snapshot_unsupported")


def _status(row):
    """本文の取得状態に、添付があればその顔ぶれの照合値を足す。取得の進み具合（state）は含めない。"""
    files = sorted(item[:2] for item in json.loads(row["attachments"]))
    state = row["body_state"] or "unknown"
    return f"{state}:{hashlib.sha256(json.dumps(files).encode()).hexdigest()[:16]}" if files else state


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


def _has_gap(mcs_db, project, verified_until, end):
    """取得の欠けが記録に残っているか。確かめた範囲より後ろに投稿があれば、その間は抜けているかもしれない。"""
    newest = mcs_db.execute("SELECT COALESCE(MAX(posted_at_ts),0) FROM messages WHERE project_id=?",
                            (project,)).fetchone()[0]
    return bool(verified_until < min(newest, end)
                or mcs_db.execute(_OPEN_HEAD, (project,)).fetchone()
                or not initial_import_state.acquisition_status(mcs_db, project)["complete"]
                or mcs_queries.incomplete_reply_roots(mcs_db, project))


def _room_states(db, source, patient_id, end, allowed):
    """患者に結びつく部屋を、読むもの・読まない理由のあるもの・範囲の外に分ける。"""
    states, hidden, pairs = [], 0, {}
    reserved = {row["project_id"]: row["kind"] for row in links.reserved_rows(db, patient_id=patient_id)}
    usable = {row["project_id"] for row in links.current_rows(
        db, mcs_db=source.mcs_db, patient_id=patient_id, allowed=allowed)}
    for project, kind in reserved.items():
        if allowed is not None and project not in allowed:
            hidden += 1
            continue
        chart = {room["project_id"]: room for room in patient_channels.rooms(source.mcs_db, None, project=project)}
        if kind == "patient_room":
            pairs.update((pid, room) for pid, room in chart.items() if pid not in reserved)
        if project not in usable or project not in chart:
            states.append(RoomState(project, ROOM_UNAVAILABLE))
        elif kind != "patient_room" or len(links.patients_of(db, project)) != 1:
            states.append(RoomState(project, ROOM_SHARED))
        else:
            verified = source.mcs_db.execute("SELECT COALESCE(coverage_ts,0) FROM patients WHERE project_id=?",
                                             (project,)).fetchone()[0]
            states.append(RoomState(project, ROOM_READ, _has_gap(source.mcs_db, project, verified, end), verified))
    for project, room in pairs.items():
        if allowed is not None and project not in allowed:
            hidden += 1
        else:
            closed = patient_channels.inactive(room) or links.reserved_rows(db, project=project)
            states.append(RoomState(project, ROOM_UNAVAILABLE if closed else ROOM_UNLINKED_PAIR))
    return tuple(states), hidden


def read_posts(db, session, source, *, allowed=None, period=None, limit=POST_LIMIT):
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
    _require_columns(source.mcs_db)
    if not links.patient_in_scope(db, session.patient_id, allowed):
        raise ContextError("project_not_allowed")
    rooms, hidden = _room_states(db, source, session.patient_id, end, allowed)
    projects = [room.project_id for room in rooms if room.state == ROOM_READ]
    marks = ",".join("?" for _ in projects)
    live = f"m.project_id IN ({marks}) AND m.body_state IS NOT 'deleted'"
    rows = source.mcs_db.execute(
        f"SELECT m.*,{_REVISION} AS revision,{_ATTACHMENTS} AS attachments FROM messages m "
        f"WHERE {live} AND m.posted_at_ts>=? AND m.posted_at_ts<? "
        "ORDER BY m.posted_at_ts DESC,m.message_id DESC LIMIT ?", (*projects, start, end, limit + 1)).fetchall()
    undated = source.mcs_db.execute(
        f"SELECT COUNT(*) FROM messages m WHERE {live} AND (m.posted_at_ts IS NULL OR m.posted_at_ts<=0)",
        projects).fetchone()[0]
    own = self_identity.own_sender_ids(source.mcs_db)
    posts = tuple(_post(row, _origin(self_identity.is_own_station_message(source.mcs_db, row["sender_id"], own=own)))
                  for row in reversed(rows[:limit]))
    return RoomContext(posts, rooms, hidden, undated, len(rows) > limit)


def _post(row, origin):
    acquired, states = _acquired(row), [item[2] for item in json.loads(row["attachments"])]
    return RoomPost(
        message_id=row["message_id"], project_id=row["project_id"], parent_id=row["parent_id"],
        revision=row["revision"], status=_status(row), posted_at_ts=row["posted_at_ts"],
        sender_name=row["sender_name"] or "", profession=row["profession"] or "",
        organization=row["organization"] or "", origin=origin, acquired=acquired,
        text=(row["body_text"] or "") if acquired else "", attachments=len(states),
        attachments_missing=sum(state != "downloaded" for state in states))


def pin_post(db, session, source, post, *, allowed=None, now=None):
    """読んだ投稿をセッションに固定する。読んだ後に編集されていれば evidence_corrected で拒む。"""
    pinned = pin_evidence(db, session, source, post.message_id, allowed=allowed, now=now)
    if (pinned.pins[-1].version, pinned.pins[-1].status) != (post.revision, post.status):
        raise ContextError("evidence_corrected")
    return pinned
