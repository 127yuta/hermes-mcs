"""未完了タスクの抜粋行・旧世代集約の扱い・予備表示 patient_summary_text の廃止を確かめる。"""
import json

import inference_version as inference
import notify_patient_summary
import notify_views
import rollup
import rollup_builder
from notify_testkit import _add_request, _seed_thread, led  # noqa: F401

__all__ = ["led"]


def test_legacy_patient_summary_text_is_removed():
    assert not hasattr(notify_patient_summary, "patient_summary_text")
    assert not hasattr(notify_views, "patient_summary_text")


def test_open_tasks_mark_overdue_and_keep_upcoming_unmarked(led):
    _seed_thread(led)
    _add_request(led, title="合成の確認", due="2000-01-01")
    _add_request(led, title="合成の予定", due="2999-01-01")
    text = "\n".join(notify_patient_summary._open_task_lines(led.db, 1))
    assert text.startswith("■ 未完了タスク")
    assert "合成の確認 — 期限 2000-01-01 ⚠期限切れ" in text
    assert "合成の予定 — 期限 2999-01-01" in text
    assert "2999-01-01 ⚠" not in text


def test_old_inference_summary_is_not_treated_as_current_medications(led):
    _seed_thread(led)
    raw = json.dumps({"medications": [{"name": "旧版の架空薬"}]})
    meta = json.dumps({inference.VERSION_KEY: inference.LEGACY_VERSION})
    led.artifact_add(rollup_builder.KIND, raw, project_id=1, meta={inference.VERSION_KEY: inference.LEGACY_VERSION})
    cached = rollup.current_cached_refs(led.db, 1, json.loads(raw), meta, cfg={})
    assert "旧版の架空薬" not in json.dumps(cached, ensure_ascii=False)


def test_open_task_lines_count_overflow_and_omit_count_when_complete(led):
    _seed_thread(led)
    _add_request(led, title="合成の確認", due="2999-01-01")
    single = "\n".join(notify_patient_summary._open_task_lines(led.db, 1))
    assert "他" not in single
    for i in range(11):
        _add_request(led, title=f"合成の依頼{i}", due=f"2999-01-{i + 2:02d}")
    text = "\n".join(notify_patient_summary._open_task_lines(led.db, 1))
    assert "  他2件（期限の早い順に10件を表示）" in text and "合成の依頼10" not in text
