"""#1588 G2: 旧導線 vs 新導線（change-worklist）比較計測と薬剤師評価採点ハーネスの検証 — 完全合成。"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/development"))
import benchmark_change_worklist as bench  # noqa: E402


def _config(**overrides):
    base = {
        "legacy": "aaaaaaa",
        "change_worklist": "bbbbbbb",
        "device": "desktop",
        "network": "normal",
        "role": "assigned",
        "mode": "human",
        "order": "AB",
        "participants": 5,
        "target_count": 5,
    }
    base.update(overrides)
    return base


def _fill_trial(row, *, resume_ms, source_actions, common_entries=1, round_trips=2, reentries=0,
                correct=5, target=5, safety=None, status="correct"):
    row.update(
        status=status,
        reason=None if status in ("correct", "wrong", "missed") else "other",
        target_id_ms=resume_ms // 2,
        resume_ms=resume_ms,
        source_actions=source_actions,
        common_entries_per_call=common_entries,
        round_trips=round_trips,
        reentries=reentries,
        duplicate_records=0,
        correct_count=correct,
        target_count=target,
        **dict.fromkeys(bench.SAFETY, 0),
    )
    if safety:
        row.update(safety)


def test_automated_g2_benchmark_compares_legacy_and_worklist_without_human_claim():
    report = bench.measure_automated(trials=1)
    assert report["mode"] == "automated_synthetic"
    assert report["human_evaluation_measured"] is False
    assert report["hypothesis"] == "G2_work_resumption_20pct"
    assert report["separate_from"] == "E2_585"
    assert report["safety_passed"] is True
    assert all(v == 0 for v in report["safety"].values())
    legacy = report["pathways"]["legacy"]
    wl = report["pathways"]["change_worklist"]
    assert legacy["inference_starts"] == wl["inference_starts"] == 0
    assert wl["round_trips"] < legacy["round_trips"]
    assert wl["source_actions"] < legacy["source_actions"]
    assert wl["reentries"] == 0 and wl["accuracy"] == 1.0
    assert report["roles"]["clerk"]["denied"] is True
    assert report["roles"]["out_of_scope"]["count"] == 0
    assert report["roles"]["out_of_scope"]["leaked"] is False


def test_unmeasured_sheet_is_blocked_and_cannot_pass():
    sheet = bench.template(_config(participants=2))
    scored = bench.score(sheet)
    assert scored["mode"] == "human"
    assert scored["comparison"]["acceptance_blocked"] is True
    assert scored["comparison"]["meets_provisional_targets"] is False
    assert scored["pathways"]["change_worklist"]["incomplete"] is True


def test_single_safety_defect_triggers_stop_and_rollback():
    sheet = bench.template(_config(participants=5))
    for row in sheet["trials"]:
        if row["pathway"] == "legacy":
            _fill_trial(row, resume_ms=10000, source_actions=4, round_trips=6, reentries=2)
        else:
            _fill_trial(row, resume_ms=6000, source_actions=2, round_trips=2, reentries=0)
    # 1 件でも誤患者があれば採用を止め、撤回必須とする
    target = next(r for r in sheet["trials"] if r["pathway"] == "change_worklist")
    target["wrong_patient"] = 1
    scored = bench.score(sheet)
    wl = scored["pathways"]["change_worklist"]
    assert wl["stop_for_retest"] is True
    assert wl["rollback_required"] is True
    assert scored["comparison"]["acceptance_blocked"] is True
    assert scored["comparison"]["meets_provisional_targets"] is False


def test_small_sample_is_marked_inconclusive_while_full_passing_cohort_meets_targets():
    small = bench.template(_config(participants=2))
    for row in small["trials"]:
        _fill_trial(row, resume_ms=10000 if row["pathway"] == "legacy" else 6000,
                    source_actions=4 if row["pathway"] == "legacy" else 2)
    small_scored = bench.score(small)
    assert small_scored["comparison"]["small_sample_inconclusive"] is True
    assert small_scored["comparison"]["meets_provisional_targets"] is False

    full = bench.template(_config(participants=5))
    for row in full["trials"]:
        _fill_trial(row, resume_ms=10000 if row["pathway"] == "legacy" else 7000,
                    source_actions=4 if row["pathway"] == "legacy" else 2,
                    round_trips=6 if row["pathway"] == "legacy" else 2)
    full_scored = bench.score(full)
    assert full_scored["comparison"]["small_sample_inconclusive"] is False
    assert full_scored["comparison"]["resume_reduction_fraction"] == pytest.approx(0.3)
    assert full_scored["comparison"]["meets_provisional_targets"] is True
