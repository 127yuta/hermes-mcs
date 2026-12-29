"""訪問録音 v2 の契約分離・不変報告・診断比較・本番承認境界を検査する。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import homecare_audio_approval as approval
import homecare_inference_contract as contract
import homecare_transcription_engine as engine_v1
from mcs_util import canonical, payload_hash


def _level(**overrides) -> dict:
    base = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 80,
        "maximum": dict.fromkeys(contract.METRICS, 0.05),
        "scoring_version": "v2.0",
        "max_age_days": 30,
    }
    base.update(overrides)
    return base


def _write_criteria(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path


def _make_report(
    level: dict | None,
    *,
    config_digest: str | None = None,
    diarizer_mode: str = "pyannote_local",
    metrics: dict | None = None,
    diagnostic_only: bool = False,
    approval_origin: str | None = None,
    scoring_version: str = "v2.0",
    corpus: str | None = None,
) -> dict:
    cd = config_digest or payload_hash({"candidate": "synth-a"})
    return approval.build_v2_report(
        config_digest=cd,
        diarizer_mode=diarizer_mode,
        corpus=contract.VISIT_SCRIPT if corpus is None else corpus,
        criteria_level=level,
        cases=80,
        metrics=metrics if metrics is not None else dict.fromkeys(contract.METRICS, 0.01),
        seconds=12.5,
        audio_pcm_sha256=payload_hash("synth-pcm-v2"),
        reference_sha256=payload_hash("synth-ref-v2"),
        scoring_version=scoring_version,
        run_conditions_sha256=payload_hash({"os": "15.0", "arch": "arm64", "device": "metal"}),
        output_sha256=payload_hash("synth-out-v2"),
        diagnostic_only=diagnostic_only,
        approval=approval_origin,
    )


def test_reserved_key_collision_and_contract_hook_compatibility():
    approval.assert_no_reserved_key_collision(approval.V2_EXTRA_FIELDS)
    for reserved in ("engine_sha256", "model_sha256", "pcm_sha256", "result_sha256", "model", "metrics"):
        with pytest.raises(ValueError, match="invalid_fields"):
            approval.assert_no_reserved_key_collision({reserved})

    spec = approval.make_v2_contract()
    assert spec.extra_fields == approval.V2_EXTRA_FIELDS
    level = _level()
    report = _make_report(level, approval_origin="owner_manual")
    model = approval.model_identity(report["config_digest"], report["diarizer_mode"])
    assert (
        contract._check(
            report,
            approval.CODE_V2,
            approval.ProtocolV3,
            model,
            level,
            contract=spec,
        )
        == "ready"
    )


def test_v1_approval_remains_readable_and_cannot_be_reused_in_v2(tmp_path, monkeypatch):
    # v1 の承認読取りが壊れていないこと。
    criteria = _write_criteria(
        tmp_path / "criteria.json",
        {
            engine_v1.CODE: {
                "corpus": contract.VISIT_SCRIPT,
                "cases": 80,
                "maximum": dict.fromkeys(contract.METRICS, 0),
            }
        },
    )
    monkeypatch.setattr(contract, "CRITERIA", criteria)
    manifest = {"engine": "a" * 64, "model": "b" * 64}
    tfolder = tmp_path / "data/homecare_transcription"
    tfolder.mkdir(parents=True)
    (tfolder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tfolder / "manifest.json").chmod(0o600)

    v1_level = json.loads(criteria.read_text(encoding="utf-8"))[engine_v1.CODE]
    v1_report = {
        "purpose": engine_v1.CODE,
        "destination": "local",
        "approval": "owner_manual",
        "cases": 80,
        "seconds": 5,
        "metrics": dict.fromkeys(contract.METRICS, 0),
        "model": payload_hash(manifest),
        "contract": engine_v1.Protocol.digest(),
        "engine_sha256": manifest["engine"],
        "model_sha256": manifest["model"],
        "pcm_sha256": payload_hash("v1-pcm"),
        "result_sha256": payload_hash("v1-out"),
        "corpus": contract.VISIT_SCRIPT,
        "criteria": payload_hash(v1_level),
    }
    inf_dir = tmp_path / "data/homecare_inference"
    (inf_dir / "receipts").mkdir(parents=True)
    v1_digest = payload_hash(v1_report)
    (inf_dir / f"{engine_v1.CODE}.json").write_text(json.dumps(v1_report), encoding="utf-8")
    (inf_dir / f"{engine_v1.CODE}.json").chmod(0o600)
    (inf_dir / "receipts" / f"{v1_digest}.json").write_text(
        json.dumps({"report": v1_digest, "reason": payload_hash("旧承認"), "at": 1}),
        encoding="utf-8",
    )
    (inf_dir / "receipts" / f"{v1_digest}.json").chmod(0o600)

    assert engine_v1.approved(tmp_path) == manifest

    # v1 報告を v2 へ転用しようとしても完全に拒否される。
    assert approval.validate_v2_report(v1_report) is False
    with pytest.raises(ValueError):
        approval.accept_v2_approval(
            tmp_path,
            v1_report,
            confirm_human=True,
            reason="旧承認転用テスト",
            criteria_path=criteria,
        )
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria).state == "no_report"


def test_empty_criteria_allows_diagnostic_comparison_but_blocks_production_approval(tmp_path):
    criteria = _write_criteria(tmp_path / "criteria.json", {})
    diag = _make_report(None, diagnostic_only=True)
    digest = approval.save_diagnostic_comparison(tmp_path, diag)
    assert (tmp_path / approval.REPORTS_DIR_REL / f"{digest}.json").exists()
    assert not (tmp_path / approval.RECEIPTS_DIR_REL / f"{digest}.json").exists()
    assert not (tmp_path / approval.ACTIVE_POINTER_REL).exists()

    # 診断比較報告は本番承認に転用不可。
    with pytest.raises(ValueError, match="approval_path_invalid"):
        approval.accept_v2_approval(
            tmp_path,
            diag,
            confirm_human=True,
            reason="診断報告の転用",
            criteria_path=criteria,
        )

    # 基準が空のままでは通常報告でも本番承認不可（仮置き閾値を持たない）。
    normal = _make_report(None, diagnostic_only=False, approval_origin="manual")
    with pytest.raises(ValueError, match="invalid_fields"):
        approval.accept_v2_approval(
            tmp_path,
            normal,
            confirm_human=True,
            reason="空基準で承認試行",
            criteria_path=criteria,
        )

    # 保存済みの診断報告を readiness に渡しても拒否。
    checked = approval.check_v2_readiness(tmp_path, report_digest=digest, criteria_path=criteria)
    assert checked.state == "report_invalid" and checked.reason == "diagnostic_only"


@pytest.mark.parametrize("bad_origin", ["ui_success", "mock", "stub", "score_only", "diagnostic", "auto"])
def test_non_owner_manual_origins_and_missing_human_confirmation_are_rejected(tmp_path, bad_origin):
    level = _level()
    criteria = _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: level})
    rep = _make_report(level, approval_origin=bad_origin)
    with pytest.raises(ValueError, match="approval_path_invalid"):
        approval.accept_v2_approval(tmp_path, rep, confirm_human=True, reason="承認", criteria_path=criteria)

    valid = _make_report(level, approval_origin="manual")
    with pytest.raises(ValueError, match="confirm_human_required"):
        approval.accept_v2_approval(tmp_path, valid, confirm_human=False, reason="承認", criteria_path=criteria)
    with pytest.raises(ValueError, match="reason_required"):
        approval.accept_v2_approval(tmp_path, valid, confirm_human=True, reason="   ", criteria_path=criteria)


def test_diarizer_none_separate_approval_and_no_overwrite_between_candidates(tmp_path):
    level = _level()
    criteria = _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: level})
    cd_a = payload_hash({"candidate": "A"})
    cd_b = payload_hash({"candidate": "B"})

    rep_none = _make_report(level, config_digest=cd_a, diarizer_mode="none", approval_origin="manual")
    rec_none = approval.accept_v2_approval(
        tmp_path, rep_none, confirm_human=True, reason="分離なし承認", criteria_path=criteria, activate=True, now=1000
    )
    assert rec_none.activated is True
    assert approval.check_v2_readiness(
        tmp_path, config_digest=cd_a, diarizer_mode="none", criteria_path=criteria, now=1001
    ).ready is True
    # diarizer=none の承認を diarizer=pyannote_local として流用できない。
    mismatch = approval.check_v2_readiness(
        tmp_path, config_digest=cd_a, diarizer_mode="pyannote_local", criteria_path=criteria, now=1001
    )
    assert not mismatch.ready and mismatch.state == "model_changed"

    # 別候補 B の承認は A の不変報告・現行参照を上書きしない。
    rep_b = _make_report(level, config_digest=cd_b, diarizer_mode="pyannote_local", approval_origin="manual")
    rec_b = approval.accept_v2_approval(
        tmp_path, rep_b, confirm_human=True, reason="候補B承認", criteria_path=criteria, activate=False, now=1002
    )
    assert rec_b.report_digest != rec_none.report_digest
    assert (tmp_path / approval.REPORTS_DIR_REL / f"{rec_none.report_digest}.json").exists()
    assert (tmp_path / approval.REPORTS_DIR_REL / f"{rec_b.report_digest}.json").exists()
    # active.json は引き続き候補 A を指している。
    assert approval.check_v2_readiness(
        tmp_path, config_digest=cd_a, diarizer_mode="none", criteria_path=criteria, now=1003
    ).ready is True

    # 既存の不変報告と同じパスへの再書込（上書き）は O_EXCL / conflict で拒否。
    with pytest.raises(ValueError, match="approval_receipt_conflict"):
        approval.accept_v2_approval(
            tmp_path, rep_none, confirm_human=True, reason="重複上書き", criteria_path=criteria, now=1005
        )
    with pytest.raises(ValueError, match="approval_receipt_conflict"):
        approval.accept_v2_approval(
            tmp_path,
            rep_b,
            confirm_human=True,
            reason="別候補で上書き試行",
            criteria_path=criteria,
            report_filename_digest=rec_none.report_digest,
            now=1006,
        )


def test_threshold_boundary_expiry_single_field_swap_missing_receipt_and_rule_change(tmp_path):
    level = _level(maximum=dict.fromkeys(contract.METRICS, 0.05), max_age_days=10)
    criteria = _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: level})

    # 閾値ちょうどは合格、わずかでも超過や欠測（None）は不合格。
    exact = _make_report(level, metrics=dict.fromkeys(contract.METRICS, 0.05), approval_origin="manual")
    rec = approval.accept_v2_approval(
        tmp_path, exact, confirm_human=True, reason="境界確認", criteria_path=criteria, activate=True, now=1_000_000
    )
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_000 + 10 * 86400 - 1).ready is True
    # 期限切れ境界。
    expired = approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_000 + 10 * 86400)
    assert expired.state == "expired"
    # 未来時刻の受領記録は不正。
    future = approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=999_999)
    assert future.state == "report_invalid"

    over_metrics = dict.fromkeys(contract.METRICS, 0.05)
    over_metrics["error"] = 0.0501
    with pytest.raises(ValueError, match="invalid_fields"):
        approval.accept_v2_approval(
            tmp_path,
            _make_report(level, metrics=over_metrics, approval_origin="manual"),
            confirm_human=True,
            reason="超過",
            criteria_path=criteria,
        )
    missing_metric = dict.fromkeys(contract.METRICS, 0.01)
    missing_metric["omission"] = None
    with pytest.raises(ValueError, match="invalid_fields"):
        approval.accept_v2_approval(
            tmp_path,
            _make_report(level, metrics=missing_metric, approval_origin="manual"),
            confirm_human=True,
            reason="欠測",
            criteria_path=criteria,
        )

    # 1 項目差替えで無効化（scoring_version / reference_sha256 / run_conditions_sha256 / corpus / criteria）。
    _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: {**level, "scoring_version": "v2.1"}})
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_100).state == "below_level"
    _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: {**level, "corpus": payload_hash("別台本")}})
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_100).state == "corpus_changed"
    _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: level})

    # 受領記録の欠損は report_invalid。
    receipt_path = tmp_path / approval.RECEIPTS_DIR_REL / f"{rec.report_digest}.json"
    saved_receipt = receipt_path.read_bytes()
    receipt_path.unlink()
    missing_rec = approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_100)
    assert missing_rec.state == "report_invalid" and missing_rec.reason == "receipt_missing"
    receipt_path.write_bytes(saved_receipt)
    receipt_path.chmod(0o600)

    # 報告ファイルの 1 項目改ざん・symlink 化・0644 権限は拒否。
    report_path = tmp_path / approval.REPORTS_DIR_REL / f"{rec.report_digest}.json"
    report_path.chmod(0o644)
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_100).state == "report_invalid"
    report_path.chmod(0o600)
    tampered = json.loads(report_path.read_text(encoding="utf-8"))
    tampered["audio_pcm_sha256"] = payload_hash("別のPCM")
    report_path.write_bytes(canonical(tampered))
    assert approval.check_v2_readiness(tmp_path, criteria_path=criteria, now=1_000_100).state == "report_invalid"


def test_crash_mid_approval_preserves_existing_active_pointer(tmp_path, monkeypatch):
    level = _level()
    criteria = _write_criteria(tmp_path / "criteria.json", {approval.CODE_V2: level})
    cd_old = payload_hash({"candidate": "old"})
    cd_new = payload_hash({"candidate": "new"})

    old_rec = approval.accept_v2_approval(
        tmp_path,
        _make_report(level, config_digest=cd_old, approval_origin="manual"),
        confirm_human=True,
        reason="旧本番承認",
        criteria_path=criteria,
        activate=True,
        now=5000,
    )
    assert approval.check_v2_readiness(tmp_path, config_digest=cd_old, criteria_path=criteria, now=5001).ready is True

    # 報告保存直後（受領記録の書込時）に途中停止を再現する。
    real_write = approval._write_immutable_json
    writes = []

    def fail_on_receipt(path, payload, **kwargs):
        writes.append(path.parent.name)
        if path.parent.name == "receipts":
            raise OSError("simulated mid-approval crash")
        real_write(path, payload, **kwargs)

    monkeypatch.setattr(approval, "_write_immutable_json", fail_on_receipt)
    with pytest.raises(OSError):
        approval.accept_v2_approval(
            tmp_path,
            _make_report(level, config_digest=cd_new, approval_origin="manual"),
            confirm_human=True,
            reason="新承認途中停止",
            criteria_path=criteria,
            activate=True,
            now=5002,
        )

    assert writes == ["reports", "receipts"]
    # 旧本番の active.json と承認状態は無傷のまま維持される。
    still_old = approval.check_v2_readiness(tmp_path, config_digest=cd_old, criteria_path=criteria, now=5003)
    assert still_old.ready is True and still_old.report_digest == old_rec.report_digest
