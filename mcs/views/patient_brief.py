"""訪問時の確認用に、患者コンテキストの画面と未解消のシグナルを1つの読取り結果にまとめる。"""
from __future__ import annotations

from datetime import datetime

import notify_views
from local_chat_vocabulary import ITEM_STATES, STATE_ITEMS, STATE_SOURCES, STATE_SUBJECTS
from mcs_queries import JST
from patient_context import DETAIL_LABELS

# The visit sheet's default order: what to check today, what changed, who the patient is, open contacts.
VISIT_SECTIONS = ("previsit", "changes", "background", "replies")
ITEM_KEYS = ("group", "text", "quotes", "source", "message_id", "posted_at_ts")
# How many rows a card found and how many this page shows.
COUNT_KEYS = ("total", "shown")
# Sections the care board shows and the chat cards do not: notify_views.CONTEXT_SECTIONS also lists
# every card's destinations, so an entry there would change the notifications.
BOARD_SECTIONS = {"states": "患者の状態"}
# 患者の状態 holds no adverse-event records, but the first heading of these keys would call a
# plain symptom, its care or its outcome a side effect.
_STATE_ATTRIBUTES = {**{key: labels[0] for key, labels in DETAIL_LABELS.items()},
                     "symptom": "症状", "response": "対応内容", "outcome": "転帰"}


def prepare_reader():
    """Load source validators when the care board starts, without opening records or running a model."""
    import extract_llm  # noqa: F401
    import intervention_schedule  # noqa: F401
    import mcs_signals  # noqa: F401
    import patient_context_refresh  # noqa: F401


def section(db, project_id, key, *, cfg, now, since=None, role="", page=0, reply_statuses=None,
            evidence=None, talk=None, care=None, state_item=None, since_label="前回の訪問") -> dict:
    """One card view (notify_views projection) reduced to plain, patient-scoped fields; ``evidence``,
    ``talk`` (replies) and ``care`` (care events) are the patient's readings already made from the same
    snapshot."""
    if key in BOARD_SECTIONS:
        _check_page(role, page)
        return _state_card(db, project_id, key, cfg=cfg, now=now, page=page, evidence=evidence, state_item=state_item)
    if evidence is not None or talk is not None or care is not None:
        from patient_context_view import first_changes_baseline
        _check_section(key, role, page)
        baseline = first_changes_baseline(now) if since is None else since
        result = notify_views.patient_context_list(
            db, project_id, key, cfg=cfg, since=baseline, now=now, role=role, page=page,
            first_view=since is None, keep_message_id=True, since_label=since_label, evidence=evidence,
            talk=talk, care=care)
        return _card(project_id, key, result)
    return _sections(db, project_id, (key,), cfg=cfg, now=now, since=since, role=role, page=page,
                     reply_statuses=reply_statuses, since_label=since_label)[0]


def _sections(db, project_id, keys, *, cfg, now, since, since_label, role, page=0, reply_statuses=None):
    from patient_context_view import first_changes_baseline
    for key in keys:
        _check_section(key, role, page)
    baseline = first_changes_baseline(now) if since is None else since
    cards = notify_views.patient_visit_cards(
        db, project_id, keys, cfg=cfg, since=baseline, now=now, role=role, page=page,
        first_view=since is None, keep_message_id=True, since_label=since_label, reply_statuses=reply_statuses)
    return [_card(project_id, key, card) for key, card in zip(keys, cards, strict=True)]


def _card(project_id, key, result):
    # An attachment OCR record links to the post that carries the attachment.
    items = [{**{k: item.get(k) for k in ITEM_KEYS}, "message_id": item.get("message_id") or item.get("parent_message_id")}
             for item in result.get("items") or [] if item.get("project_id", project_id) == project_id]
    return {"key": key, "label": notify_views.CONTEXT_SECTIONS[key],
            **{k: result.get(k) for k in ("title", "head", "empty", "more", "notes", "page", "pages", *COUNT_KEYS)},
            "items": items}


def _check_section(key, role, page):
    if key not in notify_views.CONTEXT_SECTIONS or key == "measurements":
        raise ValueError("unknown_section")
    _check_page(role, page)


def _check_page(role, page):
    if role not in notify_views.CONTEXT_ROLES or type(page) is not int or not 0 <= page <= 100000:
        raise ValueError("bad_arguments")


def _state_source(row, now):
    """When it was observed and recorded, about whom, by whom and how, on one line."""
    def day(text):
        year, month, date = text.split("-")
        return f"{month}/{date}" if int(year) == datetime.fromtimestamp(now, JST).year else f"{year}/{month}/{date}"

    at = row["recorded_at"]
    recorded = day(datetime.fromtimestamp(at, JST).date().isoformat()) if isinstance(at, (int, float)) else "日時未確認"
    if row["observed_text"]:
        observed = f"{row['observed_text']}（日付不明）"
    elif row["observed_day"]:
        observed = (day(row["observed_from"]) + "〜" if row["observed_from"] else "") + day(row["observed_day"])
    else:   # a source record without a published reading has no observation day to state
        observed = "日付不明" if row["state"] else ""
    where = f"#{row['message_id']}" if row["message_id"] else "連携サマリー"
    if row.get("source_revision"):
        where += f"（第{row['source_revision']}版）"
    if row["source"] == "attachment_ocr":
        where = f"添付 #{row['attachment_id']} · {row['page']}ページ" if row.get("page") else "添付資料"
    return " · ".join(part for part in (
        observed and f"{'予定' if row['state'] == 'plan' else '観察'} {observed}", f"記録 {recorded}",
        f"対象 {STATE_SUBJECTS[row['subject']]}", row["profession"], STATE_SOURCES[row["source_kind"]],
        "推定を含む記載" if row["certainty"] == "inferred" else None, where) if part)


def _state_overview(rows):
    """Keep conflicting sources side by side, with a separate entry for each subject and state."""
    counts, selected = {}, {}
    for row in rows:
        item = row["item"]
        counts[item] = counts.get(item, 0) + 1
        identity = (item, row["subject"], row["state"])
        if row["state"] not in ("history", None):
            identity += (row["fact_id"],)
        selected.setdefault(identity, row)
    return [dict(row, history_count=counts[row["item"]]) for row in selected.values()]


def _now(project_id, ev, view, freshness, now):
    """患者のいま for one room, or nothing while it is not enabled or the reading was not asked for it."""
    import patient_state_now

    if "assessed" not in view:
        return {}
    return {"now": patient_state_now.build_now(
        view["assessed"], freshness=freshness, unanalysed=len(ev.get("unanalysed_posts") or ()),
        outdated=bool(view["outdated"]), clinical_at=now, item_labels=STATE_ITEMS)}


def _state_card(db, project_id, key, *, cfg, now, page, evidence=None, state_item=None):
    """患者の状態: each item's records with their own time, person and state."""
    import patient_context_status
    import patient_context_view
    import patient_state_now
    from patient_state_items import EXPECTED
    from snapshot_access import snapshot_meta

    if state_item not in (None, "overview") and state_item not in STATE_ITEMS:
        raise ValueError("bad_arguments")
    ev = patient_context_view.evidence(db, project_id, cfg=cfg) if evidence is None else evidence
    if ev["project_id"] != project_id:
        raise ValueError("bad_arguments")
    if evidence is not None and ev.get("snapshot") and ev["snapshot"] != snapshot_meta(db):
        raise ValueError("patient_context_read_changed")
    if (ev["coverage"].get("inference") or {}).get("status") == "out_of_scope":
        return {"key": key, "label": BOARD_SECTIONS[key], "title": BOARD_SECTIONS[key],
                "head": [], "items": [], "states": [], "more": None, "page": 0, "pages": 1,
                "freshness": patient_context_status.freshness(db, project_id, ev, now=now),
                "notes": ["この部屋の閲覧権限をMCSで確認してください。"],
                "empty": "現在の閲覧範囲では記録を表示できません。"}
    # The whole-patient views only. One item's history is already the detail behind a row of ``now``.
    wanted = patient_state_now.PATIENT_NOW_ENABLED is True and state_item in (None, "overview")
    view, read = patient_context_view.state_items(db, ev, reports=wanted), ev
    if view["outdated"]:
        # The aggregate and its counts came from the old evidence set. Keep only checked rows.
        ev = {"project_id": project_id, "coverage": {}}
    fresh = patient_context_status.freshness(db, project_id, ev, now=now)
    if view["outdated"]:
        fresh["analysis"] = "invalidated"
        fresh["publication"] = "unavailable"
    rows, incomplete = view["rows"], notify_views.analysis_incomplete(ev) or bool(view["outdated"])
    head, notes = [], []
    if rows and not view["published"]:
        head.append("状態のまとめを表示できないため、元の記録を新しい順に表示しています。")
    absent = "、".join(STATE_ITEMS[item] for item in EXPECTED if all(row["item"] != item for row in rows))
    if state_item == "overview":
        rows = _state_overview(rows)
    elif state_item:
        rows = sorted((row for row in rows if row["item"] == state_item),
                      key=lambda row: (row["observed_day"] or "", row["recorded_at"] or 0), reverse=True)
        head.append(f"{STATE_ITEMS[state_item]}の経過（観察日の新しい順、日付不明は末尾）")
    if rows and absent and state_item in (None, "overview"):
        head.append(("記載の有無が未確認の項目: " if incomplete else "記載が見つからない項目: ") + absent)
    if view["replaced"]:
        notes.append("訂正・撤回された記録は除いています。")
    if view["outdated"]:
        notes.append("編集・削除された投稿の記録は除いています。最新の原文をMCSで確認してください。")
    elif fresh["next_generation"]["state"] == "paused":
        notes.append("解析の再開について管理者に確認してください。")
    elif fresh["analysis"] in ("held", "failed", "dependency_gap", "quality_held", "quality_unknown"):
        notes.append("解析の状況を管理者に確認してください。急ぐ場合はMCSで原文を確認してください。")
    elif fresh["analysis"] in ("unacquired", "incomplete", "acquisition_incomplete", "off"):
        notes.append("取得できた記録だけを表示しています。必要な原文はMCSで確認してください。")
    elif fresh["publication"] == "unpublished":
        notes.append("最新のまとめは未公開です。急ぐ場合はMCSで原文を確認してください。")
    elif not fresh.get("edit_wait") and (fresh["new_input"] or fresh["analysis"] in (
            "scan_pending", "audit_pending", "summary_pending", "attachment_extraction_pending", "cloud_extraction_pending")):
        notes.append("反映を待つか、急ぐ場合はMCSで原文を確認してください。")
    if state_item:
        notes.append("公開した資料の時点: " + datetime.fromtimestamp(now, JST).strftime("%Y/%m/%d %H:%M"))
        if not ev.get("as_of"):
            notes.append("状態の反映時点は未確認です。各項目の原資料を確認してください。")
    size = notify_views.CONTEXT_PAGE_SIZE
    pages = max(1, -(-len(rows) // size))
    page = min(page, pages - 1)
    states = []
    for row in rows[page * size:(page + 1) * size]:
        values = [f"{_STATE_ATTRIBUTES[value['key']]} {value['value']}{' ' + value['unit'] if value['unit'] else ''}"
                  for value in row["values"] if value["key"] in _STATE_ATTRIBUTES]
        states.append({**row, "group": STATE_ITEMS[row["item"]], "state_label": ITEM_STATES.get(row["state"]),
                       "attributes": values, "quotes": [row["text"]], "source": _state_source(row, now),
                       "message_id": row["message_id"] or row.get("parent_message_id")})
    if pages > 1:
        head.append(f"全{len(rows)}件中 {page * size + 1}〜{page * size + len(states)}件目")
    label = BOARD_SECTIONS[key]
    # ``items`` is the plain form every panel has; ``states`` keeps the fields apart.
    items = [{**{k: row.get(k) for k in ITEM_KEYS},
              "group": " · ".join(part for part in (row["group"], row["state_label"]) if part)} for row in states]
    return {"key": key, "label": label, "title": f"{notify_views.patient_label(db, project_id)} — {label}",
            "head": head, "items": items, "states": states, "more": None,
            "freshness": fresh, **_now(project_id, read, view, fresh, now),
            "notes": notes + notify_views.context_status_lines(db, project_id, ev, now=now, next_run=True, freshness=fresh),
            "empty": ("解析が完了していないため、該当する記録の有無は未確認です" if incomplete
                      else "この範囲で該当する記録は見つかりません"), "page": page, "pages": pages}


def open_signals(db, project_id, *, limit=50, page=0) -> dict:
    """Page one room's open candidates in detection order, without reading the cited posts."""
    import mcs_signals
    from notify_signal_text import signal_evidence_id, signal_label

    _check_page("", page)
    if type(limit) is not int or limit < 1:
        raise ValueError("bad_arguments")
    # current_open already orders and counts the current states before applying its limit.
    found = mcs_signals.current_open(db, project_id=project_id, limit=(page + 1) * limit)
    total = found.get("total")
    pages = max(1, -(-(total or 0) // limit))
    page = min(page, pages - 1)
    start = page * limit
    items = []
    for signal in found["items"][start:start + limit]:
        message_id = signal_evidence_id(signal)
        at = signal.get("detected_at")
        items.append({"group": signal_label(signal)[1:-1], "text": signal.get("note") or "",
                      "quotes": None, "message_id": message_id,
                      "source": datetime.fromtimestamp(at, JST).strftime("%m/%d %H:%M 検出")
                      if isinstance(at, (int, float)) else "検出時刻未取得"})
    notes = []
    # Without a completed run (or with unreadable states) an empty list is not proof that nothing is open.
    unconfirmed = found["pipeline_last_run_at"] is None or bool(found["errors"])
    if found["pipeline_last_run_at"] is None:
        notes.append("判定完了は未確認です。判定済みの分を表示しています。" if items else "判定完了は未確認です。")
    if not page and found["truncated"]:
        notes.append(f"新しい順に{found['returned']}件を表示（全{found['total']}件）。")
    if found["errors"]:
        notes.append("一部のシグナルの状態を読み取れません。")
    return {"key": "signals", "label": "未解消のシグナル", "title": "未解消のシグナル", "head": [],
            "items": items, "notes": notes, "total": total, "shown": len(items),
            "page": page, "pages": pages, "more": total - start - len(items) if total is not None else None,
            "empty": "確認できた範囲では該当なし。" if unconfirmed else "未解消シグナルなし。"}


def _visit_now(db, project_id, *, cfg, now):
    """The same ``now`` as the 患者の状態 panel, in the same published snapshot as the visit sections.

    The sections do not keep what they read, so this reads the evidence and its states once more."""
    import patient_context_status
    import patient_context_view
    import patient_state_now

    if patient_state_now.PATIENT_NOW_ENABLED is not True:
        return {}
    ev = patient_context_view.evidence(db, project_id, cfg=cfg)
    fresh = patient_context_status.freshness(db, project_id, ev, now=now)
    if fresh["analysis"] == "out_of_scope":
        return {}
    return _now(project_id, ev, patient_context_view.state_items(db, ev, reports=True), fresh, now)


def visit_brief(view, project_id, *, cfg, since=None, role="", sections=VISIT_SECTIONS, since_label="前回の訪問") -> dict:
    """Everything a visit sheet reads from MCS for one patient, from one published snapshot.

    ``since_label`` names the verified visit or guidance time in ``since``. Without a known
    time the 7-day first-view baseline applies."""
    if type(project_id) is not int or project_id <= 0:
        raise ValueError("bad_project")
    if since is not None and (isinstance(since, bool) or not isinstance(since, (int, float)) or since < 0):
        raise ValueError("bad_since")
    if view.db.execute("SELECT 1 FROM patients WHERE project_id=?", (project_id,)).fetchone() is None:
        raise ValueError("unknown_project")
    for key in sections:
        _check_section(key, role, 0)
    now = view.meta["generated_at"]
    return {"project_id": project_id, "snapshot": view.meta, "read_only": True,
            "since": since, "sections": _sections(view.db, project_id, tuple(sections), cfg=cfg, now=now,
                                                  since=since, since_label=since_label, role=role),
            "signals": open_signals(view.db, project_id),
            **_visit_now(view.db, project_id, cfg=cfg, now=now)}
