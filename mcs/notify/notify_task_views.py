"""担当タスク・未確認カード・患者検索の一覧表示を組み立てる。"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from mcs_contract import project_url
from mcs_queries import JST
from mcs_util import fold_map, search_fold
from stamp_format import stamp_counts
import initial_import_state
import notify_render
from followup_queue import assignee_matches, norm_name
from notify_render import render_source_generation, source_fingerprint
from notify_card_footer import actor_label, card_reaction_lines, card_reactions, today_jst
from notify_card_identity import posted_time_label, inline_text, patient_label, project_display_name, room_url
from notify_patient_summary import _coverage_line


LIST_FETCH = 60            # items handed to the plugin; the rest -> more


SEARCH_HITS = 10




def _limit(items) -> tuple:
    return items[:LIST_FETCH], max(0, len(items) - LIST_FETCH)


ARCHIVED_MARK = "（アーカイブ済み）"


def archived_ids(db, pids) -> set:
    """The archived subset of ``pids`` — listed after active patients."""
    pids = sorted({p for p in pids if p is not None})
    if not pids:
        return set()
    return {r[0] for r in db.execute(
        "SELECT project_id FROM patients WHERE is_archived=1 AND project_id IN ("
        + ",".join("?" * len(pids)) + ")", pids)}


def _in_scope(rows, projects) -> list:
    """Rows inside the plugin's project scope (None = unscoped) — the
    head counts must never include projects the plugin hides."""
    if projects is None:
        return list(rows)
    allowed = set(projects)
    return [r for r in rows if r["project_id"] in allowed]


def my_tasks_view(db, name, now=None, projects=None) -> dict:
    """📋 open/in-progress requests whose assignee is the clicker's
    display name — overdue first, then by due date, undated last.
    ``projects`` limits rows (and counts) to the plugin's scope."""
    today = today_jst(now)
    notes = ["※ 担当者欄が表示名（またはスタッフ一覧の「氏名（事業所）」）と一致するタスク"]
    out = {"title": f"自分のタスク（担当: {inline_text(name, 40) or '不明'}）",
           "head": [], "items": [], "more": 0, "notes": notes,
           "empty": "該当するタスクはありません。"}
    if not norm_name(name):
        out["empty"] = "表示名を取得できないため、担当タスクを特定できません。"
        return out
    rows = [r for r in _in_scope(db.execute(
        "SELECT request_id,project_id,title,assignee,due_date,status "
        "FROM requests WHERE status IN ('open','in_progress') "
        "ORDER BY request_id").fetchall(), projects)
        if assignee_matches(r["assignee"], name)]

    def overdue(r):
        return bool(r["due_date"] and r["due_date"] < today)

    archived = archived_ids(db, (r["project_id"] for r in rows))
    rows.sort(key=lambda r: (r["project_id"] in archived, not overdue(r),
                             r["due_date"] is None, r["due_date"] or "",
                             r["request_id"]))
    out["head"] = [f"未完了 {len(rows)}件（うち期限切れ "
                   f"{sum(map(overdue, rows))}件）"]
    # only the rows handed to the plugin are formatted, and each
    # patient name is looked up once — not once per task
    names: dict = {}
    for r in rows[:LIST_FETCH]:
        pid = r["project_id"]
        if pid not in names:
            names[pid] = patient_label(db, pid) + (ARCHIVED_MARK if pid in archived else "")
        # who it is for, what to do, when — the id last for the CLI
        line = f"・{names[pid]}: {inline_text(r['title'], 60)}"
        if r["due_date"]:
            line += f" — 期限 {r['due_date']}" + (" ⚠期限切れ" if overdue(r) else "")
        if r["status"] == "in_progress":
            line += " — ⏳対応中"
        out["items"].append({"project_id": pid,
                             "text": f"{line} #{r['request_id']}"})
    out["more"] = max(0, len(rows) - LIST_FETCH)
    return out


def _card_link(card) -> str | None:
    return notify_render.presenter(card["transport"]).card_link(card)


UNACKED_WINDOW_S = 7 * 86400


def _current_unacked(db, rows):
    """Check pending replies once per scoped project, preserving card order."""
    candidates = []
    by_project = {}
    # A click on another card can observe new source material before sweep
    # persists this card's generation. Its older acknowledgement is stale.
    for row in rows:
        pending = set()
        if row["acknowledged"] and render_source_generation(row, source_fingerprint(db, row)) == row["source_generation"]:
            pending = set(json.loads(row["pending_replies"] or "[]"))
            if not pending:
                continue
            by_project.setdefault(row["project_id"], set()).update(pending)
        candidates.append((row, pending))
    quiet = {pid: initial_import_state.quiet_notification_ids(db, pid, ids)
             for pid, ids in by_project.items()}
    return [{**row, "reply_waiting": bool(pending)} for row, pending in candidates
            if not pending or pending - quiet[row["project_id"]]]


def unacked_view(db, transport, now=None, projects=None,
                 member_names=None) -> dict:
    """🗂 delivered thread/signal cards created or content-rendered within the window whose
    current content carries no live acknowledgement or has a Slack reply awaiting its card, grouped by patient
    (oldest card's patient first, archived patients last), oldest first; assigned-but-unconfirmed
    cards are marked. Digest cards span projects and are left out.
    On LINE WORKS the owner mention becomes the ``member_names`` name or
    メンバー (``lineworks_member_names``); on Slack it is the bare user id,
    never the mention syntax."""
    now = time.time() if now is None else now
    rows = db.execute(
        """SELECT c.*, t.owner, EXISTS (
               SELECT 1 FROM notification_acknowledgements a
               JOIN notification_view_manifests m
                 ON m.manifest_id=a.manifest_id
               WHERE a.card_id=c.card_id AND a.withdrawn_at IS NULL
                 AND m.source_generation=c.source_generation
                 AND m.shown=(SELECT shown FROM notification_view_manifests
                              WHERE card_id=c.card_id
                              ORDER BY manifest_id DESC LIMIT 1)) AS acknowledged,
               CASE WHEN c.transport='slack' AND c.kind='thread'
                AND CASE WHEN json_valid(c.anchor_key)
                         THEN json_extract(c.anchor_key,'$.source') END IS NULL
                THEN (SELECT json_group_array(pending.message_id) FROM messages pending
                    WHERE pending.project_id=c.project_id AND pending.parent_id=c.root_message_id
                      AND pending.body_state IS NOT 'deleted'
                      AND COALESCE(pending.notify_age_excluded,0)=0
                      AND NOT EXISTS (SELECT 1 FROM notification_cards reply
                          WHERE reply.card_key=c.card_key || '|reply:' || pending.message_id
                            AND reply.kind='thread' AND reply.transport=c.transport
                            AND reply.project_id=c.project_id AND reply.root_message_id=c.root_message_id
                            AND reply.profile IS c.profile AND reply.application_id IS c.application_id
                            AND reply.team_id IS c.team_id AND reply.channel_id IS c.channel_id
                            AND EXISTS (SELECT 1 FROM notification_renders sent
                                JOIN notification_renders parent ON parent.card_id=c.card_id
                                  AND parent.render_rev=c.applied_render_rev AND parent.state='delivered'
                                WHERE sent.card_id=reply.card_id AND sent.render_rev=reply.applied_render_rev
                                  AND sent.state='delivered' AND sent.route_epoch=parent.route_epoch
                                  AND sent.transport=c.transport AND parent.transport=c.transport
                                  AND sent.profile IS c.profile AND parent.profile IS c.profile
                                  AND sent.application_id IS c.application_id AND parent.application_id IS c.application_id
                                  AND sent.team_id IS c.team_id AND parent.team_id IS c.team_id
                                  AND sent.channel_id IS c.channel_id AND parent.channel_id IS c.channel_id)
                            AND CASE WHEN json_valid(reply.anchor_key)
                                     THEN json_extract(reply.anchor_key,'$.source') END=pending.message_id
                            AND reply.message_id IS NOT NULL AND reply.thread_id=c.thread_id
                            AND reply.thread_state='created'
                            AND reply.delivery_state IN ('delivered','update_failed'))) END AS pending_replies
           FROM notification_cards c
           LEFT JOIN notification_triage t
             ON t.card_id=c.card_id AND t.state='assigned'
           WHERE c.kind IN ('thread','signal') AND c.transport=?
             AND c.message_id IS NOT NULL AND c.project_id IS NOT NULL
             AND c.delivery_state NOT IN ('revoked','message_deleted')
             AND (c.created_at>=? OR EXISTS (
                 SELECT 1 FROM notification_view_manifests recent
                 WHERE recent.card_id=c.card_id AND recent.created_at>=?))
           ORDER BY c.created_at, c.card_id""",
        (transport, now - UNACKED_WINDOW_S, now - UNACKED_WINDOW_S)).fetchall()
    rows = _in_scope(rows, projects)
    rows = _current_unacked(db, rows)
    groups: dict = {}
    for r in rows:
        groups.setdefault(r["project_id"], []).append(r)
    archived = archived_ids(db, groups)
    items = []
    self_reacted = unfetched = 0
    for pid, cards in sorted(groups.items(), key=lambda g: g[0] in archived):
        group = patient_label(db, pid) + (ARCHIVED_MARK if pid in archived else "")
        with_reactions = [(c, card_reactions(db, c)) for c in cards]
        # Stable partition: acknowledgement remains independent of MCS stamps.
        with_reactions.sort(key=lambda pair: any(
            r["self_reacted"] for _, meta in pair[1]
            for r in meta["reactions"] or []))
        self_reacted += sum(1 for _, reactions in with_reactions if any(
            r["self_reacted"] for _, meta in reactions for r in meta["reactions"] or []))
        # archived rooms' stamps are never fetched (same rule as the digest's stamp_states)
        unfetched += pid not in archived and any(
            stamp_counts(meta) is None for _, reactions in with_reactions for _, meta in reactions)
        for c, reactions in with_reactions:
            at = datetime.fromtimestamp(c["created_at"], JST)
            kind = ("🧵 返信（カード準備中）" if c["reply_waiting"] else
                    "🧵 投稿" if c["kind"] == "thread" else "🔔 アラート")
            line = f"・{kind} {at:%m-%d %H:%M}〜"
            if c["owner"]:
                owner = notify_render.presenter(transport).owner_label(
                    actor_label(c['owner']), member_names)
                line += f"（担当中: {owner}）"
            for reaction in card_reaction_lines(reactions):
                line += "\n  " + reaction
            line += f"\n  MCS: {project_url(pid)}"
            link = _card_link(c)
            if link:
                line += f"\n  カード: {link}"
            items.append({"project_id": pid, "group": group, "text": line})
    assigned = sum(1 for r in rows if r["owner"])
    out = {"title": "🗂 未確認一覧（直近7日に更新されたカード）",
           "head": [f"未確認 {len(rows)}件（うち担当者あり {assigned}件）"]
           # an observed zero is omitted; unfetched stamps are said so
           + ([f"MCSで本人反応あり {self_reacted}件"] if self_reacted
              else ["MCSで本人反応: 未取得あり"] if unfetched else []),
           "empty": "未確認のカードはありません。",
           "notes": ["※ 本人反応があるカードは同患者内の末尾に表示します。"]}
    out["items"], out["more"] = _limit(items)
    return out


def _match_span(text, term):
    """Map the first normalized match back to its original spelling and whitespace."""
    folded, starts, ends = fold_map(text, casefold=True)
    needle = search_fold(term)
    hit = folded.find(needle) if needle else -1
    if hit < 0:
        return None
    return starts[hit], ends[hit + len(needle) - 1]


def _snippet_parts(text, term, width=40, *, original_span=None):
    """The snippet window plus its split at the true body hit: ``(snippet, [pre, hit, post])``.

    The hit is the match the window itself is built around, so re-searching the displayed
    string cannot mistake the decorative … of a truncated edge for it. ``hit`` is empty
    when the term does not match the flattened body at all."""
    flat = " ".join(str(text or "").split())
    span = original_span if text == flat else None
    hit = span or _match_span(flat, term)
    at, last = hit or (0, len(term))
    length = last - at
    start = max(0, at - width // 2)
    end = start + width + length
    lead = "…" if start else ""
    tail = "…" if end < len(flat) else ""
    window = flat[start:end]
    shown = inline_text(window, end - start + 1)
    snippet = lead + shown + tail
    if hit is None:
        return snippet, [snippet, "", ""]
    # inline_text drops whitespace at the window's edge; the split follows the shown text.
    offset = start + len(window) - len(window.lstrip())
    first, one_past = max(0, at - offset), max(0, last - offset)
    return snippet, [lead + shown[:first], shown[first:one_past], shown[one_past:] + tail]


def _snippet(text, term, width=40, *, original_span=None) -> str:
    """A window of the body around the first hit of ``term``, found by
    the search's own fold (NFKC + casefold, whitespace-insensitive) and
    mapped back to the displayed text."""
    return _snippet_parts(text, term, width, original_span=original_span)[0]


# A bounded reading of a question as a source search: 「最後に残薬について報告されたのは
# いつ？」 → 「残薬」. Only the phrasing around the subject is dropped; an unreadable
# question is searched literally and the reader is asked for a search term.
_QUESTION_LEAD = re.compile(r"^(?:最後に|最後の|最新の|直近の|最近の|一番新しい)")


_QUESTION_SUBJECT_END = re.compile(
    r"について|に関する|に関して|に触れた|に言及した|の変化|の推移|の経過|の様子|の状況")


_QUESTION_TAIL = re.compile(
    r"(?:は|が|を)?(?:報告|記載|言及|連絡|相談|記録|投稿)?(?:され|し|あっ)?(?:た|て)?"
    r"(?:の|もの|投稿|記録)?(?:は|が)?(?:いつ|どれ|何|なに|どこ|ある)?(?:ですか|でしょうか|か)?[？?。]?$")


_QUESTION_WORD = re.compile(r"いつ|どれ|何|なに|どこ|どう|誰|だれ")


def _question_term(query):
    """(term, latest) for a question like 「〜について/〜の変化/最後の〜？」, else None;
    ("", latest) when no searchable subject remains."""
    text = str(query or "").strip()
    if (not text or len(text.split()) > 1
            or not (re.search(r"[？?]$", text) or _QUESTION_SUBJECT_END.search(text)
                    or _QUESTION_LEAD.match(text))):
        return None
    latest = bool(_QUESTION_LEAD.match(text))
    subject = _QUESTION_SUBJECT_END.split(_QUESTION_LEAD.sub("", text), maxsplit=1)
    # A marker like 「について」 already ends the subject, so a noun ending in 記録/投稿 stays whole;
    # only a question without one has its trailing phrasing dropped.
    term = (subject[0] if len(subject) > 1 else _QUESTION_TAIL.sub("", subject[0], count=1)).strip()
    if not term or _QUESTION_WORD.search(term) or not search_fold(term):
        return "", latest
    return term, latest


# Why a room's originals were not searched or opened (patient_search raises patient_scope_unavailable).
_SCOPE_CLOSED = "この患者はアーカイブ済みか閲覧権限がないため、"


SEARCH_SCOPE_UNAVAILABLE = _SCOPE_CLOSED + "原資料を検索していません。"


SOURCE_SCOPE_UNAVAILABLE = _SCOPE_CLOSED + "原資料を表示していません。"


# The settings that enable attachment OCR could not be read: whether OCR text exists is not known.
OCR_SEARCH_SETTINGS_UNREADABLE = "設定を読み取れないため、添付OCRの文字記録を検索できるか確認できません。"


# A widened search reads both rooms of the channel: the pair labels of patient_channel_view.
_CHANNEL_ROOM_LABELS = {"medical": "医療者側", "patient": "患者側"}


def _coverage_notes(db, project_id, channel_projects) -> list:
    """The history note of the searched scope. A channel search covers every room it reads:
    the primary room's completion record never stands in for a secondary room's, so each room
    is labeled like the paired views (両室とも when both rooms share the exact same state)."""
    if len(channel_projects or ()) < 2:
        return [_coverage_line(db, project_id)]
    lines = []
    for pid in channel_projects:
        row = db.execute("SELECT project_type FROM patients WHERE project_id=?", (pid,)).fetchone()
        label = _CHANNEL_ROOM_LABELS.get(row["project_type"] if row else None, f"room {pid}")
        lines.append((label, _coverage_line(db, pid)))
    if all(line == lines[0][1] for _, line in lines):
        return ["両室とも　" + lines[0][1]]
    return [f"{label}　{line}" for label, line in lines]


def patient_search_view(db, project_id, query, *, cfg=None, cursor=None, keep_message_id=False,
                        room_link=True, settings_unreadable=False, channel_projects=()) -> dict:
    """Search all terms across patient originals with resumable, source-bound pages.

    ``settings_unreadable`` (a config.json that exists but cannot be read) searches the posts only and says
    the OCR side is unknown, instead of reading as OCR disabled.

    ``keep_message_id`` adds the post to open (the post itself, or the post carrying the attachment),
    the source kind, the OCR page and the display parts of the same line for local readers.
    Chat cards leave them out.
    The head line carries the room's MCS address only for a patient room (``room_url``);
    ``room_link=False`` leaves it out for every room."""
    import patient_search
    terms, _ = patient_search.parse_query(query)
    question = _question_term(query)
    search_query = question[0] if question and question[0] else query
    result = patient_search.search(db, project_id, search_query, cfg=cfg, cursor=cursor, include_facts=False,
                                   **({"channel_projects": channel_projects} if channel_projects else {}))
    if search_query != query:
        terms, _ = patient_search.parse_query(search_query)
    name = inline_text(project_display_name(db, project_id), 30) or f"project {project_id}"
    items = []
    for row in result["items"]:
        label = (f"投稿#{row['message_id']}" if row['source'] == 'chat'
                 else f"投稿#{row['message_id']}の添付OCR {row['page']}ページ")
        prefix = '' if row['source'] == 'chat' else '添付元 '
        availability = '' if row['original_available'] else '（原本ファイルはローカル未保存）'
        when = posted_time_label(row['posted_at'])
        profession = inline_text(row['profession'], 20) or '職種不明'
        # Only a local reader reopens an occurrence. The display excerpt flattens
        # whitespace, so its offsets cannot address the original post or OCR page.
        span = _match_span(row['body_text'], terms[0]) if keep_message_id else None
        excerpt, excerpt_parts = _snippet_parts(row['body_text'], terms[0], width=160, original_span=span)
        item = {"project_id": row.get("project_id", project_id), "source_ref": row['source_ref'],
                "text": f"・{prefix}{when} {label}{availability} {profession}: {excerpt}"}
        if keep_message_id:
            item.update(message_id=row['message_id'], source=row['source'], page=row['page'],
                        byline=f"{prefix}{when} · {profession} · 投稿 {row['message_id']}",
                        original_available=row['original_available'], excerpt=excerpt_parts,
                        source_span=span)
        items.append(item)
    partial = cursor is not None or result['next_cursor'] is not None
    count = ("この範囲で" if partial else "") + f"{len(items)}件"
    if result['next_cursor']:
        count += "（続きあり）"
    searched = "この範囲" if partial else "調べた範囲"
    link = room_url(db, project_id) if room_link else None
    head = [f"{count}（取得済み原資料・新しい投稿順）" + (f"— MCS: {link}" if link else "")]
    if question and question[0]:
        head.insert(0, f"「{inline_text(question[0], 40)}」を含む原資料を検索しました"
                    + ("（新しい投稿から順に確認）" if question[1] else ""))
    elif question:
        head.insert(0, "質問を検索語に置き換えられませんでした。調べたい語（例: 残薬）を入力してください")
    notes = _coverage_notes(db, project_id, channel_projects)
    if result['next_cursor']:
        notes.append('まだ調べていない範囲があります。「続きを検索」で進めます。')
    if result['pending']:
        notes.append(f"この範囲にOCR未完了・確認不能の添付が{result['pending']}件あります。")
    if result['unavailable']:
        notes.append(f"この範囲に本文未取得・確認不能の原資料が{result['unavailable']}件あります。")
    if result['unclassified']:
        notes.append(f"解析未完了のため分類を判定できない原資料が{result['unclassified']}件あります。")
    if settings_unreadable:
        notes.append(OCR_SEARCH_SETTINGS_UNREADABLE)
    elif not result['ocr_available']:
        notes.append('添付OCRは設定で無効、または利用を確認できないため検索していません。')
    return {"title": f"🔎 {name} — 「{inline_text(query, 40)}」の検索結果",
            "head": head, "items": items, "more": 0,
            **({"query_note": head[0] if question else None} if keep_message_id else {}),
            "next_cursor": result['next_cursor'], "range_complete": result['range_complete'],
            # this range's unsearched counts, for a reader that adds them up across 「続きを検索」 ranges;
            # attachments left unexamined (OCR off, or the settings unreadable) have no count (None), not 0
            "skipped": {"ocr_pending": result['pending'] if result['ocr_available'] else None,
                        "body_unavailable": result['unavailable'],
                        "unclassified": result['unclassified']},
            # no match says what was searched: an unsearched, unfetched or unanalysed source is not no record
            "empty": (f"{searched}の解析済みの原資料には、この分類で一致する記載は見つかりませんでした。"
                      if result['unclassified'] else
                      f"{searched}の取得済み原資料には、一致する記載は見つかりませんでした。"),
            "notes": notes}
