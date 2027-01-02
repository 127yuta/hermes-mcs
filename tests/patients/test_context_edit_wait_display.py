"""Care-board status for a short wait after an edit. Synthetic projection, no worker or network."""
from datetime import datetime
from types import SimpleNamespace

import local_chat_view
import notify_views
import patient_brief
import patient_context_status
import patient_context_view
from site_time import JST


NOW = datetime(2027, 1, 1, 9, 5, 10, tzinfo=JST).timestamp()
WAIT = {"last_edit_at": NOW - 1, "edit_review_at": NOW + 59}


def _fresh(**changes):
    return {"analysis": "summary_pending", "publication": "unavailable", "records_known": True,
            "ingested": NOW - 1, "generated": NOW - 3610, "published": NOW - 3609, "new_input": True,
            "next_generation": {"state": "open", "at": None}, **changes}


def _evidence(pid):
    return {"project_id": pid, "sections": [], "as_of": NOW - 3610,
            "coverage": {"inference": {"status": "summary_pending", "complete": False}}}


def test_wait_is_scoped_to_the_patient_on_the_board_and_does_not_change_notifications(monkeypatch):
    def fresh(db, pid, ev, *, now):
        assert now == NOW and pid == ev["project_id"]
        return _fresh(edit_wait=WAIT) if pid == 1 else _fresh()

    def position(db, pid):
        assert pid == 2  # Waiting for another edit is not a place in the queue.
        return {"state": "known", "ahead_max": 2}

    monkeypatch.setattr(patient_context_status, "freshness", fresh)
    monkeypatch.setattr(patient_context_status, "queue_position", position)
    monkeypatch.setattr(notify_views, "_coverage_line", lambda db, pid: "履歴取得: 完了記録あり")
    monkeypatch.setattr(notify_views, "karte_summary_status", lambda db, pid: {})
    monkeypatch.setattr(notify_views, "patient_label", lambda db, pid: "合成患者")
    monkeypatch.setattr(patient_context_view, "state_items", lambda db, ev: {
        "rows": [], "outdated": False, "published": False, "replaced": False})
    view = SimpleNamespace(db=None, meta={"generated_at": NOW})
    ev = _evidence(1)
    panel = patient_brief.section(None, 1, "states", cfg={}, now=NOW, evidence=ev)
    background = local_chat_view._context(view, 1, ev)
    for lines in (panel["notes"], background["status"]):
        text = " ".join(lines)
        assert "続けて届く訂正" in text and "更新は未完了" in text and text.count("MCSで確認") == 1
        assert "最後に訂正を検知: 01/01 09:05:09" in text
        assert "再判定の目安: 01/01 09:06:09（作成時刻は未定です）" in text
        assert "直近の作成: 01/01 08:05" in text and "解析未完了" in text
        assert "順番待ち" not in text and "次の順番で作成" not in text
    normal = " ".join(local_chat_view._context(view, 2, _evidence(2))["status"])
    assert "次の順番で作成" in normal and "順番待ち" in normal and "再判定" not in normal
    notification = notify_views.context_status_lines(None, 1, ev, now=NOW, freshness=_fresh(edit_wait=WAIT))
    assert not any("再判定" in line or "09:05:09" in line for line in notification)


def test_edit_time_is_not_a_quota_boundary_and_does_not_round_the_review_down():
    wait = {"last_edit_at": NOW - 86400, "edit_review_at": NOW + 59.1}
    fresh = _fresh(edit_wait=wait, next_generation={"state": "interval", "at": NOW + 3600})
    lines = notify_views.context_status_lines(None, 1, _evidence(1), now=NOW, history=False, next_run=True, freshness=fresh)
    assert any("2026/12/31 09:05:10" in line and "01/01 09:06:10" in line for line in lines)
    assert any("01/01 10:06" in line and "作成の間隔" in line for line in lines)


def test_out_of_scope_does_not_show_any_edit_times():
    ev = {"project_id": 1, "coverage": {"inference": {"status": "out_of_scope", "complete": False}}}
    panel = patient_brief.section(None, 1, "states", cfg={}, now=NOW, evidence=ev)
    assert not panel["states"] and "edit_wait" not in panel["freshness"]
    assert panel["notes"] == ["この部屋の閲覧権限をMCSで確認してください。"]
    lines = notify_views.context_status_lines(None, 1, ev, now=NOW, history=False, next_run=True)
    assert "次の作成予定: なし" in lines and not any("訂正" in line or "再判定" in line for line in lines)
