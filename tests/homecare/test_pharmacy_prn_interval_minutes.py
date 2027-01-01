"""#1732: 頓用の最短間隔を分でも保持し、時間指定と区別して比較・旧クライアント保護する合成試験。"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import sqlite3

import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_comparison as comparison
import pharmacy_drug_timeline as drug_timeline
import pharmacy_instruction_diff as instruction_diff
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


@pytest.fixture
def env(tmp_path):
    with closing(connect(tmp_path / "prn_minutes.db")) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor, birth_date="1950-04-01")["patient_id"]
        yield {"db": db, "actor": actor, "patient": pid}


def _prn_line():
    return line("合成頓用F錠", 1, form="2", amount="1", unit="錠", times=5)


def _prn_values(patient_id, *insts, issued_on="2026-12-20", **extra):
    return {
        "patient_id": patient_id,
        "issued_on": issued_on,
        "prescription_kind": "regular",
        "institution": "合成病院",
        "department": "内科",
        "lines": [_prn_line()],
        "prep_groups": [],
        "mixes": [],
        "instructions": list(insts),
        **extra,
    }


def _prn_item(**extra):
    return {
        "kind": "schedule",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": 1}],
        "value": {"pattern": "prn_conditional", "condition": "突出痛時", **extra},
    }


def _seed_minute_prescription(db, actor, patient_id, *, minutes=60, issued_on="2026-12-20"):
    """DB 移行なしで pharmacy_instruction_store へ分指定入りの版を封じる。"""
    base = _prn_values(patient_id, issued_on=issued_on)
    base.pop("instructions")
    created = prescriptions.create(db, base, actor=actor)
    item = _prn_item(min_interval_minutes=minutes, max_per_day=4)
    cleaned = instructions.clean(
        db, [item], patient_id, created["lines"], [], [], allow_prn_interval_minutes=True,
    )
    with transaction(db):
        instruction_store.append_tx(db, "prescription", created["prescription_id"], 1, patient_id, actor, cleaned)
    return prescriptions.prescription(db, created["prescription_id"])


def test_default_flag_blocks_minute_writes_and_keeps_hour_shape_unchanged(env):
    db, pid = env["db"], env["patient"]
    assert instructions.PRN_INTERVAL_MINUTES_ENABLED is False
    lines = [_prn_line()]

    # 既定では分指定の新規書込みを拒否（未対応値の新規送信 0）。
    with pytest.raises(InvalidFields) as err:
        instructions.clean(db, [_prn_item(min_interval_minutes=60)], pid, lines, [], [])
    assert err.value.fields == ["instructions.1.min_interval_minutes"]

    # 旧時間のみの公開形と指紋は完全に維持。
    hour_only = instructions.clean(db, [_prn_item(min_interval_hours=1, max_per_day=4)], pid, lines, [], [])
    assert hour_only == [_prn_item(min_interval_hours=1, max_per_day=4)]
    assert "min_interval_minutes" not in hour_only[0]["value"]


def test_entry_requires_both_capabilities_even_when_dropping_the_last_minute_value(env, monkeypatch):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    seeded = _seed_minute_prescription(db, actor, pid)
    rid = seeded["prescription_id"]
    params = {"patient": pid, "purpose": "entry"}
    assert "prn_interval_minutes" not in pharmacy_api.read(db, "sources", params)
    ack = {"prn_interval_minutes": True}
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.draft(db, _prn_values(pid, _prn_item(min_interval_minutes=30), **ack))
    monkeypatch.setattr(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True)
    assert pharmacy_api.read(db, "sources", params)["prn_interval_minutes"] is True
    assert "prn_interval_minutes" not in pharmacy_api.read(db, "sources", {"patient": pid})
    for marker in (1, False, "true", None):
        with pytest.raises(ValueError, match="^stale_client$"):
            prescriptions.draft(db, _prn_values(pid, _prn_item(min_interval_minutes=30), prn_interval_minutes=marker))
    with pytest.raises(InvalidFields) as err:
        prescriptions.create(db, _prn_values(pid, _prn_item(min_interval_minutes=30)), actor=actor)
    assert err.value.fields == ["instructions.1.min_interval_minutes"]
    with pytest.raises(InvalidFields):
        instructions.clean(db, [_prn_item(min_interval_minutes=30)], pid, [_prn_line()], [], [])
    for changed in ([], [_prn_item()], [_prn_item(min_interval_hours=1)], seeded["instructions"]):
        with pytest.raises(ValueError, match="^stale_client$"):
            prescriptions.update(db, rid, {"instructions": changed}, expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="^stale_client$"):
            prescriptions.draft(db, _prn_values(pid, *changed, copied_from=rid), expected_source_version=1)
    empty_copy = _prn_values(pid, copied_from=rid, issued_on="2026-12-24", **ack)
    with pytest.raises(InvalidFields) as err:
        prescriptions.draft(db, empty_copy)
    assert err.value.fields == ["expected_source_version"]
    with pytest.raises(InvalidFields) as err:
        prescriptions.create(db, empty_copy, expected_source_version=1, actor=actor)
    assert err.value.fields == ["expected_digest"]
    shown = prescriptions.draft(db, empty_copy, expected_source_version=1)
    cleared = prescriptions.create(db, empty_copy, expected_source_version=1, actor=actor, expected_digest=shown["digest"])
    assert not cleared.get("instructions")
    assert prescriptions.prescription(db, rid)["instructions"] == seeded["instructions"]


def test_review_copy_correct_separate_and_restore_without_converting_intervals(env, monkeypatch, tmp_path):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    ack = {"prn_interval_minutes": True}

    def submit(values, **options):
        body = {"values": values, **options}
        preview = pharmacy_api.write(db, "prescription.preview", body, actor=None, registry=REGISTRY)
        op = "prescription.update" if "id" in body else "prescription.create"
        body["expected_digest"] = preview["digest"]
        saved = pharmacy_api.write(db, op, body, actor=actor, registry=REGISTRY)["record"]
        assert preview["instructions"] == saved["instructions"]
        assert "prn_interval_minutes" not in saved and "prn_interval_minutes" not in preview["header"]
        return saved, preview

    hour, _ = submit(_prn_values(pid, _prn_item(min_interval_hours=1)))
    monkeypatch.setattr(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True)
    current, shown = submit(_prn_values(pid, _prn_item(min_interval_minutes=30), issued_on="2026-12-21", **ack))
    entry, = shown["instruction_comparison"]["items"]
    assert entry["status"] == "uncomparable"
    assert entry["prn_intervals"] == {"before": {"min_interval_hours": 1}, "after": {"min_interval_minutes": 30}}
    rid = current["prescription_id"]
    source = prescriptions.prescription(db, rid)["instructions"][0]
    copied_item = {**source, "origin": {"kind": "prescription", "id": rid, "version": 1}}
    copied, _ = submit(_prn_values(pid, copied_item, issued_on="2026-12-22", copied_from=rid, **ack),
                       expected_source_version=1)
    assert copied["instructions"][0]["value"] == source["value"]
    correction = {"instructions": [_prn_item(min_interval_minutes=90)], **ack}
    fixed, _ = submit(correction, id=copied["prescription_id"], expected_version=1)
    with pytest.raises(Conflict):
        prescriptions.update(db, fixed["prescription_id"], correction, actor=actor, expected_version=1)
    with pytest.raises(Conflict):
        prescriptions.draft(db, _prn_values(pid, copied_item, copied_from=fixed["prescription_id"], **ack),
                            expected_source_version=1)
    separate = _prn_values(pid, _prn_item(min_interval_minutes=59), issued_on="2026-12-22", **ack)
    reg = pharmacy_api.write(db, "prescription.preview", {"values": separate}, actor=None, registry=REGISTRY)["registration"]
    other = pharmacy_api.write(db, "prescription.create", {
        "values": separate, "expected_digest": reg["digests"]["additional"],
        "registration_choice": {"action": "separate", "reason": "additional", "review": reg["review"]},
    }, actor=actor, registry=REGISTRY)["record"]
    assert other["prescription_id"] != fixed["prescription_id"]
    converted, _ = submit({"instructions": [_prn_item(min_interval_minutes=60)], **ack},
                          id=hour["prescription_id"], expected_version=1)
    assert converted["instructions"] == [_prn_item(min_interval_minutes=60)]
    reverted, _ = submit({"instructions": hour["instructions"], **ack}, id=hour["prescription_id"], expected_version=2)
    assert reverted["version"] == 3 and reverted["instructions"] == hour["instructions"]
    monkeypatch.setattr(instructions, "PRN_INTERVAL_MINUTES_ENABLED", False)
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.update(db, rid, correction, actor=actor, expected_version=1)
    with closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
        db.backup(backup)
        with closing(sqlite3.connect(tmp_path / "restored.db")) as target:
            backup.backup(target)
    with closing(connect(tmp_path / "restored.db")) as restored:
        for saved in (reverted, current, fixed, other):
            assert prescriptions.prescription(restored, saved["prescription_id"])["instructions"] == saved["instructions"]


def test_notebook_projects_only_the_paired_intervals_and_never_reads_supplements(env):
    paper = {"instructions": [_prn_item(min_interval_minutes=60)], "lines": [_prn_line()]}
    book = {"instructions": [_prn_item(min_interval_hours=1)], "lines": [_prn_line()], "supplements": ["合成補足30分"]}

    def review(pairs):
        return comparison.instruction_summary(comparison.compare_instructions(env["db"], paper, book, pairs))

    pairs = [{"prescription_position": 1, "source_position": 1}]
    entry, = review(pairs)["items"]
    assert entry["axes"]["prn"]["reason"] == "different_time_unit"
    assert entry["prn_intervals"] == {"before": {"min_interval_minutes": 60}, "after": {"min_interval_hours": 1}}
    assert "突出痛時" not in str(entry) and "合成補足" not in str(entry)
    assert all("prn_intervals" not in item for item in review([])["items"])
    book["instructions"] = []
    assert all("prn_intervals" not in item for item in review(pairs)["items"])
    assert paper["instructions"] == [_prn_item(min_interval_minutes=60)]


@pytest.mark.parametrize("minutes", [1, 30, 59, 60, 90, 43200])
def test_minute_interval_valid_values_when_enabled(env, minutes):
    db, pid = env["db"], env["patient"]
    cleaned = instructions.clean(
        db, [_prn_item(min_interval_minutes=minutes)], pid, [_prn_line()], [], [],
        allow_prn_interval_minutes=True,
    )
    assert cleaned[0]["value"]["min_interval_minutes"] == minutes
    assert "min_interval_hours" not in cleaned[0]["value"]


@pytest.mark.parametrize("bad_value", [0, -1, -60, 43201, 1.5, True, False, "60", None])
def test_minute_interval_rejects_invalid_types_and_bounds(env, bad_value):
    db, pid = env["db"], env["patient"]
    with pytest.raises(InvalidFields) as err:
        instructions.clean(
            db, [_prn_item(min_interval_minutes=bad_value)], pid, [_prn_line()], [], [],
            allow_prn_interval_minutes=True,
        )
    assert err.value.fields == ["instructions.1.min_interval_minutes"]


def test_minute_interval_exclusive_with_hours_and_rejected_on_non_prn_patterns(env):
    db, pid = env["db"], env["patient"]
    lines = [_prn_line()]

    # 時間と分の両指定は排他違反で拒否。
    with pytest.raises(InvalidFields) as err:
        instructions.clean(
            db, [_prn_item(min_interval_hours=1, min_interval_minutes=60)], pid, lines, [], [],
            allow_prn_interval_minutes=True,
        )
    assert err.value.fields == ["instructions.1.min_interval_minutes"]

    # prn_conditional 以外のパターンでは拒否。
    non_prn = {
        "kind": "schedule",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": 1}],
        "value": {"pattern": "daily", "min_interval_minutes": 60},
    }
    with pytest.raises(InvalidFields) as err_pat:
        instructions.clean(db, [non_prn], pid, lines, [], [], allow_prn_interval_minutes=True)
    assert err_pat.value.fields == ["instructions.1.value"]


@pytest.mark.parametrize(
    ("max_per_day", "minutes", "accepted"),
    [
        (1, 43200, True),    # (1-1)*43200 = 0 < 1440
        (2, 1439, True),     # 1*1439 = 1439 (直前)
        (2, 1440, False),    # 1*1440 = 1440 (一致)
        (2, 1441, False),    # 1*1441 = 1441 (直後)
        (4, 479, True),      # 3*479 = 1437 < 1440
        (4, 480, False),     # 3*480 = 1440 (一致)
        (4, 481, False),     # 3*481 = 1443 > 1440
        (24, 62, True),      # 23*62 = 1426 < 1440
        (24, 63, False),     # 23*63 = 1449 >= 1440
    ],
)
def test_minute_interval_max_per_day_boundary_1440(env, max_per_day, minutes, accepted):
    db, pid = env["db"], env["patient"]
    raw = [_prn_item(max_per_day=max_per_day, min_interval_minutes=minutes)]
    if accepted:
        cleaned = instructions.clean(db, raw, pid, [_prn_line()], [], [], allow_prn_interval_minutes=True)
        assert cleaned[0]["value"]["max_per_day"] == max_per_day
        assert cleaned[0]["value"]["min_interval_minutes"] == minutes
    else:
        with pytest.raises(InvalidFields) as err:
            instructions.clean(db, raw, pid, [_prn_line()], [], [], allow_prn_interval_minutes=True)
        assert err.value.fields == ["instructions.1.min_interval_minutes"]


def test_prn_comparison_distinguishes_hours_vs_minutes_and_missing_without_rewriting():
    hour_1 = _prn_item(min_interval_hours=1)
    min_60 = _prn_item(min_interval_minutes=60)
    min_90 = _prn_item(min_interval_minutes=90)
    no_interval = _prn_item()

    # 1時間 vs 60分: 原表記を黙って書き換えず比較不能（変更なし禁止）。
    res_h_vs_m = instruction_diff.compare_instructions([hour_1], [min_60])
    assert res_h_vs_m["status"] == "uncomparable"
    assert res_h_vs_m["items"][0]["axes"]["prn"]["status"] == "uncomparable"
    assert res_h_vs_m["items"][0]["axes"]["prn"]["reason"] == "different_time_unit"
    assert res_h_vs_m["items"][0]["axes"]["prn"]["prescribed"] == {"condition": "突出痛時", "min_interval_hours": 1}
    assert res_h_vs_m["items"][0]["axes"]["prn"]["dispensed"] == {"condition": "突出痛時", "min_interval_minutes": 60}

    # 1時間 vs 90分: 単位違いは暗黙換算せず比較不能（different_time_unit）。
    res_h_vs_m90 = instruction_diff.compare_instructions([hour_1], [min_90])
    assert res_h_vs_m90["status"] == "uncomparable"
    assert res_h_vs_m90["items"][0]["axes"]["prn"]["status"] == "uncomparable"
    assert res_h_vs_m90["items"][0]["axes"]["prn"]["reason"] == "different_time_unit"

    # 60分 vs 60分: 一致。
    res_same = instruction_diff.compare_instructions([min_60], [deepcopy(min_60)])
    assert res_same["status"] == "same"
    assert res_same["items"][0]["axes"]["prn"]["status"] == "same"

    # 60分 vs 90分: 明確に差あり（要約にも変更軸が反映される）。
    res_diff = instruction_diff.compare_instructions([min_60], [min_90])
    assert res_diff["status"] == "different"
    assert res_diff["items"][0]["changed_axes"] == ["prn"]
    assert res_diff["items"][0]["axes"]["prn"]["reason"] == "value_mismatch"
    summary_diff = instruction_diff.summarize_instruction_changes([min_60], [min_90])
    assert summary_diff["has_changes"] is True
    assert summary_diff["dispensing_board"]["items"][0]["changed_axes"] == ["prn"]
    assert summary_diff["drug_timeline"]["items"][0]["changed_axes"] == ["prn"]
    assert summary_diff["diff"]["items"][0]["changed_axes"] == ["prn"]

    # 分指定 vs 未記載（欠落・None 値）: 左右どちらでも変更なしにせず比較不能（not_recorded）。
    none_interval = _prn_item(min_interval_minutes=None)
    for left, right in ((min_60, no_interval), (no_interval, min_60), (none_interval, min_60)):
        res_missing = instruction_diff.compare_instructions([left], [right])
        assert res_missing["status"] == "uncomparable"
        assert res_missing["items"][0]["axes"]["prn"]["status"] == "uncomparable"
        assert res_missing["items"][0]["axes"]["prn"]["reason"] == "not_recorded"

    # 前回比較（compare_prior_instructions）でも 1時間 vs 60分・60分 vs 90分・欠落が保たれる。
    def _rx(inst):
        return {"lines": [_prn_line()], "prep_groups": [], "mixes": [], "instructions": [inst]}

    prior_h_m = instruction_diff.compare_prior_instructions(_rx(hour_1), _rx(min_60), {1: 1})
    assert prior_h_m["status"] == "uncomparable"
    assert prior_h_m["items"][0]["uncomparable_axes"] == ["prn"]

    prior_m_diff = instruction_diff.compare_prior_instructions(_rx(min_60), _rx(min_90), {1: 1})
    assert prior_m_diff["status"] == "different"
    assert prior_m_diff["items"][0]["changed_axes"] == ["prn"]

    prior_missing = instruction_diff.compare_prior_instructions(_rx(min_60), _rx(no_interval), {1: 1})
    assert prior_missing["status"] == "uncomparable"
    assert prior_missing["items"][0]["uncomparable_axes"] == ["prn"]
    assert prior_missing["items"][0]["prn_intervals"] == {"before": {"min_interval_minutes": 60}, "after": {}}

    # bool(True) と 1 の誤一致を防ぐ。
    bool_item = _prn_item(min_interval_minutes=True)
    res_bool = instruction_diff.compare_instructions([_prn_item(min_interval_minutes=1)], [bool_item])
    assert res_bool["status"] == "uncomparable"
    assert res_bool["items"][0]["axes"]["prn"]["reason"] == "invalid_number"


def test_pca_lockout_and_injection_interval_remain_unchanged():
    pca_a = {
        "kind": "narcotic_pca",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": 1}],
        "value": {
            "route": "continuous_iv",
            "narcotic_status": "narcotic",
            "pca_status": "enabled",
            "applied_at": "2026-12-20T10:00",
            "device_kind": "合成ポンプ",
            "basal_rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
            "concentration": {
                "numerator_amount": "1", "numerator_unit": "mg",
                "denominator_amount": "1", "denominator_unit": "mL",
            },
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "lockout_minutes": 15,
            "delivery_form": {
                "container": "tamper_evident_pump",
                "recipient": "patient_or_family",
                "tamper_evident_checked": True,
                "flow_lock_checked": True,
            },
            "confirmation": {
                "status": "confirmed", "confirmed_by": 1,
                "evidence_version": "v1", "evidence_date": "2026-12-20",
            },
        },
    }
    pca_b = deepcopy(pca_a)
    pca_b["value"]["lockout_minutes"] = 30
    res_pca = instruction_diff.compare_instructions([pca_a], [pca_b])
    assert res_pca["status"] == "different"
    assert res_pca["items"][0]["changed_axes"] == ["lockout_minutes"]
    assert res_pca["items"][0]["uncomparable_axes"] == []

    inj_a = {
        "kind": "injection",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": 1}],
        "value": {"route": "subcutaneous", "technique": "single", "interval": {"pattern": "every_n_hours", "every": 6}},
    }
    inj_b = deepcopy(inj_a)
    inj_b["value"]["interval"]["every"] = 8
    res_inj = instruction_diff.compare_instructions([inj_a], [inj_b])
    assert res_inj["status"] == "different"
    assert res_inj["items"][0]["changed_axes"] == ["interval"]


def test_store_timeline_legacy_client_protection_and_conflict(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    seeded = _seed_minute_prescription(db, actor, pid, minutes=90)
    assert seeded["instructions"][0]["value"]["min_interval_minutes"] == 90
    digest_before = dispensing.content_digest(seeded)

    # 薬歴タイムライン取出しでも min_interval_minutes が落ちずに保持される。
    tl = drug_timeline.timeline(db, pid, today="2026-12-20")
    schedules = [
        entry
        for row in tl["rows"]
        for item in row["items"]
        for entry in item.get("schedules", ())
    ]
    assert any(entry.get("min_interval_minutes") == 90 for entry in schedules)

    # 旧クライアントが分指定を落とした instructions で再保存 → stale_client で拒否。
    dropped = _prn_values(pid, _prn_item(max_per_day=4))
    dropped.pop("patient_id")
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.draft(db, dropped, prescription_id=seeded["prescription_id"], expected_version=1)
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.update(db, seeded["prescription_id"], dropped, expected_version=1, actor=actor)

    # 旧クライアントが instructions 省略で lines のみ部分更新 → stale_client で拒否。
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.update(
            db, seeded["prescription_id"],
            {"lines": [_prn_line()], "prep_groups": [], "mixes": []},
            expected_version=1, actor=actor,
        )

    # 旧クライアントによる前回 Do（copied_from）→ stale_client で拒否。
    do_values = _prn_values(pid, _prn_item(max_per_day=4), copied_from=seeded["prescription_id"], issued_on="2026-12-27")
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.draft(db, do_values, expected_source_version=1)
    with pytest.raises(ValueError, match="^stale_client$"):
        prescriptions.create(db, do_values, actor=actor, expected_source_version=1)

    # 無関係なヘッダ（note のみ）更新は既存の分指定を無傷で引き継ぐ。
    noted = prescriptions.update(db, seeded["prescription_id"], {"note": "申し送りのみ"}, expected_version=1, actor=actor)
    assert noted["version"] == 2
    assert noted["instructions"][0]["value"]["min_interval_minutes"] == 90
    assert dispensing.content_digest(noted) == digest_before

    # 古い版指定の競合は Conflict になり、保存済み分指定を壊さない。
    with pytest.raises(Conflict):
        prescriptions.update(db, seeded["prescription_id"], {"note": "競合更新"}, expected_version=1, actor=actor)
    reloaded = prescriptions.prescription(db, seeded["prescription_id"])
    assert reloaded["version"] == 2
    assert reloaded["instructions"][0]["value"]["min_interval_minutes"] == 90
