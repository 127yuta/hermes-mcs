"""Fully synthetic grouped ledger+home-care encrypted backup contracts."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import sqlite3

import pytest

import backup_evidence
import homecare_backup_tables
import homecare_modules
import homecare_store
import homecare_tables
import local_backup
import mcs_backup as backup
import mcs_restore
import pharmacy_module
from test_mcs_backup import (KEY, _cli_args, _create, _read_v3_inner,
                              _rewrite_v3_inner, world as world)


def _paired_homecare(world, monkeypatch):
    """Create a synthetic live home-care DB and its same-day static local backup."""
    snapshot = Path(world[0])
    live = snapshot.parent.parent / "homecare.db"
    homecare_store.connect(live, [homecare_modules.CORE, pharmacy_module.MODULE]).close()
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(live))
    assert local_backup.daily_homecare_backup() is None
    paired = snapshot.parent / "homecare-20261003.db"
    assert paired.is_file()
    return live, paired


def _resumed_grouped_restore(world, tmp_path, name):
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / name
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    plan = mcs_restore.plan(str(target), source_sha256=receipt["sha256"])
    approval = mcs_restore.approve(
        str(target), source_sha256=receipt["sha256"], plan_sha256=plan["plan_sha256"],
        confirm_human=True, actor="synthetic-owner", reason="synthetic recovery reviewed",
        custody_ref="synthetic-custody", delivery_policy="hold_all")
    resumed = mcs_restore.resume(
        str(target), receipt_sha256=approval["receipt_sha256"], confirm_human=True,
        actor="synthetic-owner", reason="synthetic recovery reviewed")
    assert resumed["writers_resumed"] is True
    return target, receipt, approval


def test_grouped_roundtrip_drill_restores_same_generation_homecare(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    snapshot, _source, _attachment, policy = world
    original = backup.file_sha256(paired)
    receipt = _create(world)
    assert backup.file_sha256(paired) == original
    inner = _read_v3_inner(Path(receipt["bundle"]), Path(world[3].scratch_dir))

    assert receipt["format_version"] == 3
    assert inner["group"] == {
        "kind": "local_daily_generation", "generation": "20261003",
        "pairing": "same_generation_date",
        "attachment_payloads_included": True,
        "attachment_payload_scope": "downloaded_current_payloads",
        "homecare_files_included": False,
        "homecare_files_status": "unsupported_format_absent"}
    assert [member["role"] for member in inner["members"]] == ["ledger", "homecare", "attachment"]
    assert inner["members"][1]["sha256"] == receipt["member_sha256"]["homecare"]
    assert receipt["group_generation"] == "20261003"

    target = Path(policy.scratch_dir) / "group-drill"
    report = backup.verify(receipt["bundle"], receipt["sha256"], policy,
                           lambda: KEY, drill_destination=str(target))

    assert report["backup_format"] == 3
    assert report["group"]["generation"] == "20261003"
    assert backup.file_sha256(target / "ledger.db") == backup.file_sha256(snapshot)
    assert backup.file_sha256(target / "homecare.db") == receipt["member_sha256"]["homecare"]
    assert backup_evidence.homecare_inventory_snapshot(target / "homecare.db") == backup_evidence.homecare_inventory_snapshot(paired)
    drill = json.loads((target / "drill.json").read_text())
    assert set(drill) == {"v", "sha256", "plain_sha256", "verified_at", "inventory",
                          "restore_pending", "attachment_payloads_included", "backup_format"}
    evidence = json.loads((target / "bundle_members.json").read_text())
    homecare = evidence["members"][1]
    assert homecare["file"] == "homecare.db"
    assert homecare["inventory"]["migrations"]["core"] >= 1
    assert set(homecare["inventory"]["counts"]) == set(backup_evidence.HOMECARE_COUNT_TABLES)
    assert homecare["inventory"]["counts"]["patients"] == 0


@pytest.mark.parametrize("same_tenant", [True, False])
def test_isolated_group_restore_checks_both_tenants_at_adoption(world, monkeypatch, tmp_path, same_tenant):
    from contextlib import closing
    import mcs_tenant
    import tenant_enrollment
    import mcs_util
    import tenant_database

    root = tmp_path / "synthetic-terminal"
    root.mkdir(mode=0o700)
    tenant_enrollment.enroll(root, {"mcs_login_id": "synthetic", "mcs_account_user_id": 123})
    tenant = mcs_tenant.tenant_id(root)
    other = "1" * 32 if tenant != "1" * 32 else "2" * 32
    _, paired = _paired_homecare(world, monkeypatch)
    snapshot, _, _, policy = world
    with closing(sqlite3.connect(snapshot)) as db:
        tenant_database.bind(db, "ledger", tenant, "pharmacy")
    with closing(sqlite3.connect(paired)) as db:
        tenant_database.bind(db, "homecare", tenant if same_tenant else other, "pharmacy")
    receipt = _create(world)
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    target = root / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy, lambda: KEY, destination=str(target))
    assert (target / "homecare.db").is_file() and (target / mcs_restore.MARKER).is_file()
    if same_tenant:
        assert mcs_restore.plan(str(target), source_sha256=receipt["sha256"])["plan_sha256"]
    else:
        with pytest.raises(mcs_restore.RestoreConsentError, match="^restore_tenant_unverified$"):
            mcs_restore.plan(str(target), source_sha256=receipt["sha256"])
    assert not mcs_restore.writers_resumed(str(target))


def test_grouped_restore_places_homecare_beside_legacy_held_ledger(world, monkeypatch, tmp_path):
    _live, paired = _paired_homecare(world, monkeypatch)
    snapshot, _source, _attachment, policy = world
    receipt = _create(world)
    parent = tmp_path / "new-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"

    report = backup.restore(receipt["bundle"], receipt["sha256"], policy,
                            lambda: KEY, destination=str(target))

    assert report["backup_format"] == 3
    assert backup.file_sha256(target / "ledger.db") == backup.file_sha256(snapshot)
    assert backup.file_sha256(target / "homecare.db") == receipt["member_sha256"]["homecare"]
    assert backup_evidence.homecare_inventory_snapshot(target / "homecare.db") == backup_evidence.homecare_inventory_snapshot(paired)
    restore_report = json.loads((target / "restore.json").read_text())
    assert set(restore_report) == {"v", "sha256", "plain_sha256", "verified_at", "inventory",
                                   "restore_pending", "attachment_payloads_included", "backup_format"}
    evidence = json.loads((target / "bundle_members.json").read_text())
    assert evidence["backup_format"] == 3
    assert evidence["group"]["pairing"] == "same_generation_date"

    plan = mcs_restore.plan(str(target), source_sha256=receipt["sha256"])
    approval = mcs_restore.approve(
        str(target), source_sha256=receipt["sha256"], plan_sha256=plan["plan_sha256"],
        confirm_human=True, actor="synthetic-owner", reason="synthetic recovery reviewed",
        custody_ref="synthetic-custody", delivery_policy="hold_all")
    assert approval["receipt_sha256"]


def test_grouped_writers_resumed_allows_normal_live_database_writes(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    target, _receipt, _approval = _resumed_grouped_restore(world, tmp_path, "live-terminal")
    assert mcs_restore.writers_resumed(str(target)) is True

    with sqlite3.connect(target / "ledger.db") as db:
        db.execute("PRAGMA user_version=1")
    with sqlite3.connect(target / "homecare.db") as db:
        db.execute("PRAGMA user_version=1")
    os.link(target / "attachments" / "1", target / "attachments" / "1.jpg")
    assert mcs_restore.writers_resumed(str(target)) is True
    (target / "attachments" / "1").unlink()

    assert mcs_restore.writers_resumed(str(target)) is True


def test_grouped_writers_resumed_rejects_homecare_delete_or_replace(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    target, _receipt, approval = _resumed_grouped_restore(world, tmp_path, "deleted-homecare")
    original = (target / "homecare.db").read_bytes()
    (target / "homecare.db").unlink()

    assert mcs_restore.writers_resumed(str(target)) is False
    with pytest.raises(mcs_restore.RestoreConsentError, match="restore_member_identity_mismatch"):
        mcs_restore.resume(
            str(target), receipt_sha256=approval["receipt_sha256"], confirm_human=True,
            actor="synthetic-owner", reason="synthetic recovery reviewed")

    replacement = target / "replacement.db"
    replacement.write_bytes(original)
    replacement.chmod(0o600)
    replacement.replace(target / "homecare.db")

    assert mcs_restore.writers_resumed(str(target)) is False
    with pytest.raises(mcs_restore.RestoreConsentError):
        mcs_restore.resume(
            str(target), receipt_sha256=approval["receipt_sha256"], confirm_human=True,
            actor="synthetic-owner", reason="synthetic recovery reviewed")


def test_tampered_grouped_homecare_blocks_restore_plan(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / "tampered-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    with (target / "homecare.db").open("r+b") as db:
        db.write(b"tampered synthetic homecare prefix")

    with pytest.raises(mcs_restore.RestoreConsentError, match="restore_database_hash_mismatch"):
        mcs_restore.plan(str(target), source_sha256=receipt["sha256"])


def test_missing_grouped_homecare_blocks_restore_plan(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / "missing-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    (target / "homecare.db").unlink()

    with pytest.raises(mcs_restore.RestoreConsentError, match="restore_database_hash_mismatch"):
        mcs_restore.plan(str(target), source_sha256=receipt["sha256"])


def test_attachments_intermediate_symlink_blocks_restore_plan(world, tmp_path):
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / "symlink-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    evidence = json.loads((target / "bundle_members.json").read_text())
    attachment = next(member for member in evidence["members"] if member["role"] == "attachment")
    member = target / attachment["file"]
    payload = member.read_bytes()
    member.unlink()
    member.parent.rmdir()
    evil = tmp_path / "evil-attachments"
    evil.mkdir(mode=0o700)
    evil_member = evil / member.name
    evil_member.write_bytes(payload)
    evil_member.chmod(0o600)
    (target / "attachments").symlink_to(evil, target_is_directory=True)

    with pytest.raises(mcs_restore.RestoreConsentError):
        mcs_restore.plan(str(target), source_sha256=receipt["sha256"])


def test_foreign_attachment_payload_blocks_restore_plan(world, tmp_path):
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / "foreign-attachment-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    foreign = target / "attachments" / "999"
    foreign.write_bytes(b"foreign synthetic payload")
    foreign.chmod(0o600)

    with pytest.raises(mcs_restore.RestoreConsentError, match="restore_metadata_mismatch"):
        mcs_restore.plan(str(target), source_sha256=receipt["sha256"])


def test_foreign_homecare_blocks_explicit_snapshot_restore_plan(world, tmp_path):
    policy = world[3]
    receipt = _create(world)
    parent = tmp_path / "foreign-homecare-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy,
                   lambda: KEY, destination=str(target))
    foreign = target / "homecare.db"
    foreign.write_bytes(b"foreign synthetic homecare")
    foreign.chmod(0o600)

    with pytest.raises(mcs_restore.RestoreConsentError, match="restore_metadata_mismatch"):
        mcs_restore.plan(str(target), source_sha256=receipt["sha256"])


@pytest.mark.parametrize("replace_file", [False, True])
def test_post_resume_existing_attachment_tamper_is_rejected(world, monkeypatch, tmp_path, replace_file):
    _paired_homecare(world, monkeypatch)
    target, _receipt, _approval = _resumed_grouped_restore(world, tmp_path, "tampered-attachment")
    attachment = target / "attachments" / "1"
    original = attachment.read_bytes()
    mutated = bytes([original[0] ^ 1]) + original[1:]
    assert len(mutated) == len(original)
    if replace_file:
        attachment.unlink()
        attachment.write_bytes(mutated)
        attachment.chmod(0o600)
    else:
        with attachment.open("r+b") as stream:
            stream.write(mutated)

    assert mcs_restore.writers_resumed(str(target)) is False


def test_restore_publishes_ledger_after_paired_members(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    receipt = _create(world)
    parent = tmp_path / "ordering-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    published = []
    real_link = os.link

    def observing_link(src, dst, *, src_dir_fd=None, dst_dir_fd=None,
                       follow_symlinks=True):
        published.append(Path(dst).name)
        return real_link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
                         follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "link", observing_link)
    backup.restore(receipt["bundle"], receipt["sha256"], world[3],
                   lambda: KEY, destination=str(target))

    assert published[-1] == "ledger.db"
    assert set(published) == {"ledger.db", "homecare.db", "1"}

    published.clear()
    drill = Path(world[3].scratch_dir) / "ordered-drill"
    backup.verify(receipt["bundle"], receipt["sha256"], world[3], lambda: KEY,
                  drill_destination=str(drill))

    assert published[-1] == "ledger.db"
    assert set(published) == {"ledger.db", "homecare.db", "1"}


def test_missing_same_generation_homecare_fails_closed(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    paired.unlink()

    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_pair_required"):
        backup.offsite(str(world[0]), world[3], lambda: KEY)
    assert list(Path(world[3].destination).iterdir()) == []


def test_mismatched_homecare_generation_is_never_silently_paired(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    mismatched = paired.with_name("homecare-20261004.db")
    paired.rename(mismatched)

    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_generation_mismatch"):
        backup.offsite(str(world[0]), world[3], lambda: KEY,
                       homecare_snapshot=str(mismatched))
    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_pair_required"):
        backup.offsite(str(world[0]), world[3], lambda: KEY)
    assert list(Path(world[3].destination).iterdir()) == []


def test_group_size_cap_counts_ledger_and_homecare_together(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    snapshot = Path(world[0])
    too_small = replace(world[3], max_snapshot_bytes=snapshot.stat().st_size + paired.stat().st_size - 1)

    with pytest.raises(backup_evidence.BackupError, match="backup_group_size_exceeded"):
        backup.offsite(str(snapshot), too_small, lambda: KEY)
    assert list(Path(world[3].destination).iterdir()) == []


def test_invalid_homecare_member_fails_before_publication(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    paired.write_bytes(Path(world[0]).read_bytes())

    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_schema_invalid"):
        backup.offsite(str(world[0]), world[3], lambda: KEY)
    assert list(Path(world[3].destination).iterdir()) == []


def _assert_invalid_migration_rejected(world, live, paired):
    with pytest.raises(local_backup.MaintenanceError, match="^backup_verify_failed$"):
        local_backup.daily_homecare_backup()
    assert not paired.exists()

    # Simulate a corrupt snapshot arriving independently of the daily publisher.
    local_backup._copy_backup(str(live), str(paired), None)
    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_schema_invalid"):
        backup.offsite(str(world[0]), world[3], lambda: KEY)
    assert list(Path(world[3].destination).iterdir()) == []


def test_invalid_homecare_migration_identity_is_rejected(world, monkeypatch):
    live, paired = _paired_homecare(world, monkeypatch)
    paired.unlink()
    with sqlite3.connect(live) as db:
        db.execute("INSERT INTO schema_migrations VALUES('bad!',1,'x','x',0)")
    _assert_invalid_migration_rejected(world, live, paired)


def test_gapped_homecare_module_migrations_are_rejected(world, monkeypatch):
    live, paired = _paired_homecare(world, monkeypatch)
    paired.unlink()
    with sqlite3.connect(live) as db:
        db.execute("DELETE FROM schema_migrations WHERE module='pharmacy' AND number=1")
    _assert_invalid_migration_rejected(world, live, paired)


def test_changed_homecare_migration_hash_is_rejected(world, monkeypatch):
    live, paired = _paired_homecare(world, monkeypatch)
    paired.unlink()
    with sqlite3.connect(live) as db:
        db.execute("UPDATE schema_migrations SET sha256='changed' WHERE module='core' AND number=1")
    _assert_invalid_migration_rejected(world, live, paired)


def test_unknown_homecare_migration_module_is_rejected(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    with sqlite3.connect(paired) as db:
        db.execute("INSERT INTO schema_migrations VALUES('future',1,'x','x',0)")

    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_schema_invalid"):
        backup_evidence.homecare_inventory_snapshot(paired)


def test_signed_wrong_homecare_inventory_is_rejected(world, monkeypatch):
    _paired_homecare(world, monkeypatch)
    receipt = _create(world)
    path = Path(receipt["bundle"])
    _rewrite_v3_inner(
        path, Path(world[3].scratch_dir),
        lambda inner: inner["members"][1]["inventory"]["counts"].__setitem__("patients", 1))

    with pytest.raises(backup_evidence.BackupError, match="backup_inventory_mismatch"):
        backup.verify(str(path), backup.file_sha256(path), world[3], lambda: KEY)


def _without_added(inventory):
    return {"migrations": inventory["migrations"],
            "counts": {table: count for table, count in inventory["counts"].items()
                       if table not in backup_evidence.HOMECARE_COUNT_TABLES_ADDED}}


EPISODE_TABLES = ("pharmacy_visit_episodes", "pharmacy_episode_events", "pharmacy_work_items")
USAGE_PRESETS = "pharmacy_usage_presets"
INSTRUCTION_TABLES = (
    "pharmacy_instruction_versions",
    "pharmacy_instructions",
    "pharmacy_instruction_targets",
)
RECORD_INTERVENTION_TABLES = (
    "pharmacy_record_intervention_outcomes",
    "pharmacy_record_intervention_rounds",
)
PAPER_PRESCRIPTION_TABLES = (
    "pharmacy_paper_prescriptions",
)
JOINT_MULTI_TABLES = (
    "pharmacy_joint_multi_confirmations",
)
# Counted tables newer than the oldest shapes restored below: core 0059 and pharmacy 0030.
LATER_TABLES = tuple(table for table, (module, introduced) in homecare_backup_tables.TABLES.items()
                     if introduced > {"core": 59, "pharmacy": 30, "clinic": 0}[module])


def test_homecare_inventory_counts_the_added_pharmacy_tables(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    inventory = backup_evidence.homecare_inventory_snapshot(paired)
    assert len(inventory["counts"]) == 121
    assert {table: inventory["counts"][table] for table in backup_evidence.HOMECARE_COUNT_TABLES_ADDED} == {
        "pharmacy_patient_prep_defaults": 0, "pharmacy_prep_reasons": 0, "pharmacy_rx_entry_stats": 0,
        "pharmacy_prescription_prep_groups": 0, "pharmacy_prescription_prep_members": 0,
        "pharmacy_prescription_mixes": 0, "pharmacy_adopted_drugs": 0, "pharmacy_supply_adjustments": 0,
        "pharmacy_visit_episodes": 0, "pharmacy_episode_events": 0, "pharmacy_work_items": 0, "pharmacy_usage_presets": 28,
        "visit_carryovers": 0, "visit_carryover_marks": 0,
        "document_versions": 0, "document_provisions": 0, "pharmacy_rx_receipts": 0, "pharmacy_inquiries": 0,
        "pharmacy_residual_checks": 0, "pharmacy_residual_items": 0,
        "pharmacy_visit_record_choices": 0,
        "pharmacy_dispensing_orders": 0,
        "pharmacy_dispensing_events": 0,
        "pharmacy_residual_uses": 0,
        "pharmacy_checklist_decisions": 0,
        "pharmacy_drug_links": 0,
        "pharmacy_read_usage_mappings": 0,
        "clinic_requests": None, "clinic_instructions": None, "clinic_order_notices": None, "audio_consents": 0,
        "visit_audio": 0,
        "visit_audio_refusals": 0,
        "meeting_audio_refusals": 0,
        "visit_transcript_meeting_summaries": 0,
        "visit_transcripts": 0,
        "visit_transcript_segments": 0,
        "patient_workflows": 0,
        "patient_workflow_events": 0,
        "received_documents": 0,
        "received_orders": 0,
        "contact_logs": 0,
        "communications": 0,
        "communication_confirmations": 0,
        "tags": 4,
        "patient_tags": 0,
        "visit_staff": 0,
        "patient_coverages": 0,
        "contact_log_visits": 0,
        "patient_team_reviews": 0, "patient_professional_sources": 0,
        "pharmacy_chart_copies": 0, "pharmacy_visit_run_details": 0,
        "pharmacy_change_causes": 0, "pharmacy_supply_observations": 0,
        "pharmacy_discharge_entries": 0, "pharmacy_problems": 0, "pharmacy_problem_links": 0,
        "pharmacy_problem_revisions": 0, "pharmacy_intervention_outcomes": 0,
        "pharmacy_hearing_facts": 0, "pharmacy_state_reviews": 0, "pharmacy_wishes": 0,
        "pharmacy_home_observations": 0, "contact_topic_links": 0,
        "pharmacy_life_rules": 0, "pharmacy_life_exceptions": 0,
        "pharmacy_change_reasons": 0, "pharmacy_onsite_checks": 0,
        "visit_carryover_rechecks": 0, "pharmacy_wish_goals": 0, "pharmacy_goal_reports": 0,
        "pharmacy_hearing_uses": 0, "pharmacy_life_events": 0, "pharmacy_problem_choices": 0,
        "pharmacy_intervention_rounds": 0, "pharmacy_report_copies": 0, "pharmacy_onsite_mark_checks": 0,
        "pharmacy_read_sources": 0, "pharmacy_read_prescriptions": 0,
        "pharmacy_dispensing_sources": 0, "pharmacy_dispensing_source_lines": 0,
        "pharmacy_dispensing_source_versions": 0, "pharmacy_dispensing_source_pairs": 0,
        **dict.fromkeys(INSTRUCTION_TABLES, 0),
        **dict.fromkeys(RECORD_INTERVENTION_TABLES, 0),
        **dict.fromkeys(PAPER_PRESCRIPTION_TABLES, 0),
        "delivered_documents": 0,
        "audio_diarization_consents": 0,
        "visit_transcript_diarizations": 0,
        "visit_transcript_speaker_spans": 0,
        "visit_transcript_jobs": 0,
        "visit_audio_marks": 0,
        "visit_transcript_reviews": 0,
        "visit_transcript_speaker_roles": 0,
        "visit_transcript_segment_speakers": 0,
        "visit_transcript_corrections": 0,
        "pharmacy_transcript_provenance": 0,
        "pharmacy_transcript_claim_resolutions": 0,
        "pharmacy_transcript_night_links": 0,
        "pharmacy_transcript_promise_links": 0,
        "pharmacy_transcript_reconfirmations": 0,
        "pharmacy_transcript_next_questions": 0,
        "pharmacy_transcript_candidate_decisions": 0,
        **dict.fromkeys(JOINT_MULTI_TABLES, 0)}
    assert backup_evidence.homecare_inventory_matches(paired, inventory)
    changed = {**inventory, "counts": {**inventory["counts"], "pharmacy_prescription_mixes": 1}}
    assert not backup_evidence.homecare_inventory_matches(paired, changed)
    for table in (*EPISODE_TABLES, USAGE_PRESETS,
                  *(t for t in LATER_TABLES if homecare_backup_tables.TABLES[t][0] != "clinic")):
        # A clinic table's migration never ran in this pharmacy-only office, so omitting it is valid
        # there; test_inventory_rejects_missing_clinic_tables_after_their_migrations covers its rejection.
        altered = dict(inventory["counts"])
        altered[table] = 1
        assert not backup_evidence.homecare_inventory_matches(paired, {**inventory, "counts": altered})
        del altered[table]
        assert not backup_evidence.homecare_inventory_matches(paired, {**inventory, "counts": altered})


def _through(module, tmp_path, version):
    previous = tmp_path / f"{module.name}-{version}"
    previous.mkdir()
    for number, name, sql in homecare_store.migrations(module.migrations):
        if number <= version:
            (previous / name).write_text(sql, encoding="utf-8")
    return replace(module, migrations=previous)


def _pharmacy_through(tmp_path, version):
    return _through(pharmacy_module.MODULE, tmp_path, version)


def test_migrated_read_sources_roundtrip_with_their_original_prescriptions(world, monkeypatch, tmp_path):
    from contextlib import closing
    from rx_origin_cases import legacy_key, seed_0047

    live = Path(world[0]).parent.parent / "homecare.db"
    with closing(homecare_store.connect(live, [homecare_modules.CORE, _pharmacy_through(tmp_path, 47)])) as db:
        ids = seed_0047(db)
    old = backup_evidence.homecare_inventory_snapshot(live)["counts"]
    assert old["pharmacy_read_sources"] is old["pharmacy_read_prescriptions"] is None
    _live, paired = _paired_homecare(world, monkeypatch)
    inventory = backup_evidence.homecare_inventory_snapshot(paired)
    counts = inventory["counts"]
    assert counts["pharmacy_prescriptions"] == old["pharmacy_prescriptions"] == 3
    assert counts["pharmacy_read_sources"] == counts["pharmacy_read_prescriptions"] == 2
    receipt = _create(world)
    parent = tmp_path / "other-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], world[3], lambda: KEY, destination=str(target))
    restored = target / "homecare.db"
    assert backup_evidence.homecare_inventory_matches(restored, inventory)
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("""
            SELECT p.prescription_id,s.read_key,s.released_at FROM pharmacy_prescriptions p
            JOIN pharmacy_read_prescriptions b USING(prescription_id)
            JOIN pharmacy_read_sources s ON s.read_source_id=b.read_source_id AND s.patient_id=p.patient_id
              AND s.read_key=p.read_key AND s.released_at IS p.voided_at ORDER BY p.prescription_id""").fetchall() == [
                (ids["active"], legacy_key("legacy"), None), (ids["voided"], legacy_key("book"), 1)]


def test_dispensing_source_and_historical_positions_survive_grouped_restore(world, monkeypatch, tmp_path):
    from contextlib import closing
    import pharmacy_dispensing_sources as documents
    import pharmacy_prescriptions as prescriptions
    from rx_testkit import line
    from test_pharmacy_dispensing_sources import saved_example, synthetic_ledger

    def instructions(db):
        return {name: [tuple(row) for row in db.execute(f'SELECT * FROM "{name}"')] for name in INSTRUCTION_TABLES}

    live = Path(world[0]).parent.parent / "homecare.db"
    with closing(homecare_store.connect(live, [homecare_modules.CORE, pharmacy_module.MODULE])) as db:
        with synthetic_ledger(db, monkeypatch) as steps:
            original = saved_example(steps)
            # Exercise the manual registration path independently of the linked dispensing record.
            values = {"patient_id": steps["other"], "issued_on": "2026-12-18",
                      "lines": [line("合成薬A錠５ｍｇ", rp_no=1, days=3)],
                      "instructions": [{"kind": "processing", "origin": {"kind": "manual"}, "status": "unknown",
                                        "targets": [{"scope": "line", "number": 1}]}]}
            preview = prescriptions.draft(db, values)
            manual = prescriptions.create(db, values, actor=steps["actor"], expected_digest=preview["digest"])
            rows = instructions(db)
            assert all(len(items) == 1 for items in rows.values())
    _live, paired = _paired_homecare(world, monkeypatch)
    inventory = backup_evidence.homecare_inventory_snapshot(paired)
    assert [inventory["counts"][table] for table in ("pharmacy_dispensing_sources", "pharmacy_dispensing_source_lines",
            "pharmacy_dispensing_source_versions", "pharmacy_dispensing_source_pairs")] == [1, 4, 2, 5]
    assert [inventory["counts"][table] for table in INSTRUCTION_TABLES] == [1, 1, 1]
    receipt = _create(world)
    parent = tmp_path / "other-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], world[3], lambda: KEY, destination=str(target))
    restored = target / "homecare.db"
    assert backup_evidence.homecare_inventory_matches(restored, inventory)
    with closing(homecare_store.connect_readonly(restored)) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert documents.history(db, original["patient_id"], original["read_source_id"], **steps["access"]) == original
        assert instructions(db) == rows
        assert prescriptions.prescription(db, manual["prescription_id"]) == manual


@pytest.mark.parametrize("pharmacy", [False, True])
@pytest.mark.parametrize(("core_version", "pharmacy_version"), [(66, 48), (80, 51)])
def test_team_table_counts_are_required_only_after_their_migration(tmp_path, pharmacy, core_version, pharmacy_version):
    path = tmp_path / "homecare.db"
    # Both v1.5.2 and the last pre-team migration predate both tables.
    added = ("patient_team_reviews", "patient_professional_sources")
    modules = [_through(homecare_modules.CORE, tmp_path, core_version)]
    if pharmacy:
        modules.append(_pharmacy_through(tmp_path, pharmacy_version))
    homecare_store.connect(path, modules).close()
    previous = backup_evidence.homecare_inventory_snapshot(path)
    for table in added:
        assert previous["counts"].pop(table) is None
    assert backup_evidence.homecare_inventory_matches(path, previous)

    # Even if pharmacy is disabled, the core must provide and count both tables.
    homecare_store.connect(path, [homecare_modules.CORE]).close()
    current = backup_evidence.homecare_inventory_snapshot(path)
    assert backup_evidence.homecare_inventory_matches(path, current)
    for table in added:
        partial = dict(current["counts"])
        assert partial.pop(table) == 0
        assert not backup_evidence.homecare_inventory_matches(path, {**current, "counts": partial})


def _core_before_documents(tmp_path):
    """The core as it was before migration 0060 added the confirmed versions and provisions."""
    return _through(homecare_modules.CORE, tmp_path, 59)


@pytest.mark.parametrize(("version", "omitted", "size"), [
    (24, (*EPISODE_TABLES, USAGE_PRESETS), 18),
    (24, (USAGE_PRESETS,), 21),
    (25, EPISODE_TABLES, 19),
    (30, (), 22),
])
def test_grouped_restore_accepts_complete_older_inventories(world, monkeypatch, tmp_path, version, omitted, size):
    monkeypatch.setattr(pharmacy_module, "MODULE", _pharmacy_through(tmp_path, version))
    monkeypatch.setattr(homecare_modules, "CORE", _core_before_documents(tmp_path))
    _live, paired = _paired_homecare(world, monkeypatch)
    policy = world[3]
    # Create the synthetic bundle with the old writer's table set, then restore with today's reader.
    with monkeypatch.context() as legacy:
        legacy.setattr(backup_evidence, "HOMECARE_COUNT_TABLES", tuple(
            key for key in backup_evidence.HOMECARE_COUNT_TABLES if key not in (*omitted, *LATER_TABLES)))
        receipt = _create(world)
    parent = tmp_path / "legacy-terminal"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], policy, lambda: KEY, destination=str(target))
    assert backup.file_sha256(target / "homecare.db") == backup.file_sha256(paired)
    assert mcs_restore.plan(str(target), source_sha256=receipt["sha256"])["plan_sha256"]
    saved = json.loads((target / "bundle_members.json").read_text())["members"][1]["inventory"]
    assert len(saved["counts"]) == size and saved["migrations"]["pharmacy"] == version
    current = backup_evidence.homecare_inventory_snapshot(paired)
    assert len(current["counts"]) == 121
    assert all(current["counts"][table] is None for table in LATER_TABLES)
    assert current["counts"][USAGE_PRESETS] == {24: None, 25: 22, 30: 28}[version]
    for wrong in ({**saved["counts"], "patients": 1},
                  {key: n for key, n in saved["counts"].items() if key != "pharmacy_supply_adjustments"}):
        assert not backup_evidence.homecare_inventory_matches(paired, {**saved, "counts": wrong})
    if version == 25:
        for wrong in ({**saved["counts"], USAGE_PRESETS: 0},
                      {key: n for key, n in saved["counts"].items() if key != USAGE_PRESETS}):
            assert not backup_evidence.homecare_inventory_matches(paired, {**saved, "counts": wrong})
    elif size == 18:
        extra = {**saved["counts"], USAGE_PRESETS: None}
        assert not backup_evidence.homecare_inventory_matches(paired, {**saved, "counts": extra})
    if size in (18, 19):
        partial = {**saved["counts"], EPISODE_TABLES[0]: 0}
        assert not backup_evidence.homecare_inventory_matches(paired, {**saved, "counts": partial})


@pytest.mark.parametrize("pharmacy", [False, True])
def test_inventory_before_episodes_or_without_pharmacy_accepts_the_old_table_set(tmp_path, pharmacy):
    path = tmp_path / "older.db"
    modules = [_core_before_documents(tmp_path)]
    if pharmacy:
        modules.append(_pharmacy_through(tmp_path, 23))
    homecare_store.connect(path, modules).close()
    inventory = backup_evidence.homecare_inventory_snapshot(path)
    assert all(inventory["counts"][table] is None for table in EPISODE_TABLES)
    old = {key: value for key, value in inventory["counts"].items() if key not in (*EPISODE_TABLES, USAGE_PRESETS, *LATER_TABLES)}
    assert len(old) == 18
    assert backup_evidence.homecare_inventory_matches(path, {**inventory, "counts": old})


@pytest.mark.parametrize("version", [24, 25])
def test_inventory_keeps_episode_counts_when_pharmacy_is_later_disabled(monkeypatch, tmp_path, version):
    import homecare_records
    from homecare_testkit import old_row
    import pharmacy_episodes
    monkeypatch.setattr(homecare_modules, "CORE", _core_before_documents(tmp_path))
    registry = homecare_modules.Registry([_pharmacy_through(tmp_path, version)])
    path = tmp_path / "records.db"
    db = homecare_store.connect(path, registry.modules)
    try:
        actor = homecare_records.create(db, "staff", {"name": "合成", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=registry)["staff_id"]
        patient = old_row(db, "patients", name="合成", phone="0")
        visit = old_row(db, "visits", patient_id=patient, staff_id=actor, kind="pharmacy.home_visit",
                        visit_date="2026-11-24")
        episode = pharmacy_episodes.create_episode(db, {"visit_id": visit}, actor=actor)
        pharmacy_episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry",
                                                "title": "合成"}, actor=actor)
    finally:
        db.close()
    homecare_store.connect(path, [homecare_modules.CORE]).close()
    inventory = backup_evidence.homecare_inventory_snapshot(path)
    assert [inventory["counts"][table] for table in EPISODE_TABLES] == [1, 1, 1]
    omitted = (*EPISODE_TABLES, USAGE_PRESETS) if version == 24 else EPISODE_TABLES
    legacy = {table: n for table, n in inventory["counts"].items() if table not in (*omitted, *LATER_TABLES)}
    assert backup_evidence.homecare_inventory_matches(path, {**inventory, "counts": legacy})


@pytest.mark.parametrize("table", ["pharmacy_prescription_mixes", "pharmacy_adopted_drugs",
                                   "pharmacy_supply_adjustments", "patient_absences", *EPISODE_TABLES, USAGE_PRESETS,
                                   *(table for table in LATER_TABLES
                                     if homecare_backup_tables.TABLES[table][0] != "clinic")])
def test_inventory_rejects_missing_tables_after_their_migrations(world, monkeypatch, table):
    _live, paired = _paired_homecare(world, monkeypatch)
    db = sqlite3.connect(paired)
    try:
        db.execute(f'DROP TABLE "{table}"')
        db.commit()
    finally:
        db.close()
    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_schema_invalid"):
        backup_evidence.homecare_inventory_snapshot(paired)


@pytest.mark.parametrize("table", [table for table in LATER_TABLES
                                   if homecare_backup_tables.TABLES[table][0] == "clinic"])
def test_inventory_rejects_missing_clinic_tables_after_their_migrations(world, monkeypatch, table, tmp_path):
    import clinic_module
    snapshot = Path(world[0])
    live = snapshot.parent.parent / "homecare.db"
    homecare_store.connect(live, [homecare_modules.CORE, pharmacy_module.MODULE, clinic_module.MODULE]).close()
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(live))
    assert local_backup.daily_homecare_backup() is None
    paired = snapshot.parent / "homecare-20261003.db"
    db = sqlite3.connect(paired)
    try:
        db.execute(f'DROP TABLE "{table}"')
        db.commit()
    finally:
        db.close()
    with pytest.raises(backup_evidence.BackupError, match="backup_homecare_schema_invalid"):
        backup_evidence.homecare_inventory_snapshot(paired)


def test_inventory_requires_integer_counts_and_migration_numbers(world, monkeypatch):
    _live, paired = _paired_homecare(world, monkeypatch)
    inventory = backup_evidence.homecare_inventory_snapshot(paired)
    for field, key, value in (("counts", "patients", False), ("counts", "patients", 0.0),
                              ("migrations", "core", float(inventory["migrations"]["core"]))):
        changed = {**inventory, field: {**inventory[field], key: value}}
        assert not backup_evidence.homecare_inventory_matches(paired, changed)


def test_inventory_saved_before_the_added_tables_still_verifies_its_own_backup(world, monkeypatch, tmp_path):
    # #1123: a backup taken before 0020 carries an inventory without the three tables.
    _live, paired = _paired_homecare(world, monkeypatch)
    old = tmp_path / "before-0020.db"
    homecare_store.connect(old, [_core_before_documents(tmp_path), _pharmacy_through(tmp_path, 19)]).close()
    saved = _without_added(backup_evidence.homecare_inventory_snapshot(old))
    assert backup_evidence.homecare_inventory_matches(old, saved)
    # The same old-format inventory does not vouch for a backup that holds the tables.
    assert not backup_evidence.homecare_inventory_matches(paired, _without_added(
        backup_evidence.homecare_inventory_snapshot(paired)))
    # Only the added tables may be omitted; a stripped or extended table set is refused.
    stripped = {**saved, "counts": {k: v for k, v in saved["counts"].items() if k != "patients"}}
    assert not backup_evidence.homecare_inventory_matches(old, stripped)
    extended = {**saved, "counts": {**saved["counts"], "synthetic_unknown_table": 0}}
    assert not backup_evidence.homecare_inventory_matches(old, extended)


def test_readiness_plan_reports_paired_homecare_inventory(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    snapshot, _source, _attachment, policy = world
    owner = tmp_path / "owner"
    owner.mkdir(mode=0o700)
    policy_path = owner / "policy.json"
    policy_path.write_text(json.dumps({**asdict(policy), "scheduled": False}))
    policy_path.chmod(0o600)
    records = tmp_path / "records"
    records.mkdir(mode=0o700)

    report = backup_evidence.plan(policy_path, snapshot=str(snapshot), state_dir=str(records))

    assert report["blockers"] == []
    assert report["inspection_status"] == "complete"
    facts = report["facts"]
    assert facts["group_generation"] == "20261003"
    assert facts["homecare_inventory"]["migrations"]["core"] >= 1
    assert facts["homecare_inventory_complete"] is True
    assert facts["homecare_files_included"] is False
    assert facts["attachment_payloads_included"] is True


def test_periodic_drill_retains_and_records_validated_group(world, monkeypatch, tmp_path):
    _paired_homecare(world, monkeypatch)
    policy = replace(world[3], periodic_drill=backup_evidence.PeriodicDrill(
        interval_seconds=60, max_steps=100_000_000, max_seconds=30,
        max_records=10, retain_plaintext=True))
    receipt = _create((*world[:3], policy))
    root = tmp_path / "records"
    root.mkdir(mode=0o700)
    records = backup_evidence.open_records(str(root), policy)
    with backup_evidence.record_lock(records):
        backup_evidence.record_success(
            records, backup_evidence.read_state(records, policy), "offsite", receipt)
    with backup_evidence.record_lock(records):
        result = backup._periodic_drill(records, policy, KEY, key_source="keychain")

    assert result == {"status": "complete", "due": False}
    slot = Path(policy.scratch_dir) / "periodic-drill"
    assert (slot / "held/ledger.db").is_file()
    assert (slot / "held/homecare.db").is_file()
    assert (slot / "held/bundle_members.json").is_file()
    assert (slot / "work/payload.gz").is_file()
    state = backup_evidence.read_state(records, policy)
    record = records.load(state["periodic_drill_attempt"]["record"])
    assert record["report"]["backup_format"] == 3
    assert record["report"]["group"]["generation"] == "20261003"
    assert "members" not in record["report"]
    members = json.loads((slot / "held/bundle_members.json").read_text())["members"]
    assert members[1]["role"] == "homecare"


def test_readiness_plan_blocks_missing_same_generation_pair(world, monkeypatch, tmp_path):
    _live, paired = _paired_homecare(world, monkeypatch)
    paired.unlink()
    snapshot, _source, _attachment, policy = world
    owner = tmp_path / "owner"
    owner.mkdir(mode=0o700)
    policy_path = owner / "policy.json"
    policy_path.write_text(json.dumps({**asdict(policy), "scheduled": False}))
    policy_path.chmod(0o600)

    report = backup_evidence.plan(policy_path, snapshot=str(snapshot))

    assert report["status"] == "blocked"
    assert "backup_homecare_pair_required" in report["blockers"]
    assert report["inspection_status"] != "complete"


def test_cli_offsite_accepts_explicit_same_generation_pair(world, monkeypatch, tmp_path, capsys):
    _live, paired = _paired_homecare(world, monkeypatch)
    args = _cli_args(world, tmp_path)

    assert backup.main([
        "offsite", *args, "--keychain", "--snapshot", str(world[0]),
        "--homecare-snapshot", str(paired)], keychain_reader=lambda: KEY) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["format_version"] == 3
    assert result["group_generation"] == "20261003"
    state = json.loads((tmp_path / "records/backup_state.json").read_text())
    assert result["member_sha256"]["homecare"]
    assert "member_sha256" not in state["receipt"]


def test_fixed_external_snapshot_fails_closed_when_state_evidences_homecare(world, monkeypatch, tmp_path, capsys):
    """A non-generation fixed source cannot prove a same-day pair when home-care is active."""
    _paired_homecare(world, monkeypatch)
    external = tmp_path / "external-fixed"
    external.mkdir(mode=0o700)
    fixed = external / "fixed-static.db"
    fixed.write_bytes(Path(world[0]).read_bytes())
    fixed.chmod(0o600)
    state_root = Path(world[0]).parent.parent
    args = _cli_args(world, tmp_path)
    args[-1] = str(state_root)
    before = set(Path(world[3].destination).glob("snapshot-*.mcsb"))

    assert backup.main([
        "offsite", *args, "--keychain", "--snapshot", str(fixed)],
        keychain_reader=lambda: KEY) == 1

    assert json.loads(capsys.readouterr().out)["error"] == "backup_homecare_pair_required"
    assert set(Path(world[3].destination).glob("snapshot-*.mcsb")) == before

    owner = tmp_path / "owner-fixed"
    owner.mkdir(mode=0o700)
    policy_path = owner / "policy.json"
    policy_path.write_text(json.dumps({**asdict(world[3]), "scheduled": False}))
    policy_path.chmod(0o600)
    report = backup_evidence.plan(policy_path, snapshot=str(fixed), state_dir=str(state_root))
    assert report["status"] == "blocked"
    assert "backup_homecare_pair_required" in report["blockers"]


def test_offsite_removes_transcript_bytes_and_disables_reprocessing(world, monkeypatch, tmp_path):
    from contextlib import closing
    import homecare_catalog
    import homecare_records as records
    import homecare_visits as visits

    live, paired = _paired_homecare(world, monkeypatch)
    registry = homecare_catalog.registry(["pharmacy"])
    marker = "合成外部除外文字列" * 200
    with closing(homecare_store.connect(live, registry.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=registry)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 患者", "kana": "ゴウセイ カンジャ", "phone": "000-0000-0000"}, actor=actor,
                                 registry=registry)["patient_id"]
        visit = visits.create(db, registry, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                              "visit_date": "2026-10-03", "start_time": "09:00"}, actor=actor)["visit_id"]
        consent = db.execute("INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,actor,"
                             "created_at) VALUES(?,1,'2026-10-03','self','agreed',?,1)", (patient, actor)).lastrowid
        for index, state in enumerate(("ready", "running", "queued", "failed")):
            key = db.execute("INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,"
                             "storage_key,created_at,updated_at,delete_after) VALUES(?,?,?,?,'2026-10-03',?,'sealed',?,1,1,2)",
                             (visit, patient, consent, actor, "a" * 32, f"{index:032x}")).lastrowid
            db.execute("INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,"
                       "updated_at) VALUES(?,1,?,?,?,1,1)", (key, "0" * 64, state, int(index == 0)))
            if index == 0:
                db.execute("INSERT INTO visit_transcript_segments VALUES(?,0,0,16000,?)", (key, marker))
                mark_id = db.execute(
                    "INSERT INTO visit_audio_marks(audio_id,visit_id,patient_id,sample_offset,received_samples,label,operation_id,actor,created_at) "
                    "VALUES(?,?,?,8000,16000,'要確認','op-offsite-mark-0001',?,1)",
                    (key, visit, patient, actor),
                ).lastrowid
                db.execute(
                    "INSERT INTO visit_transcript_reviews(staff_id,patient_id,visit_id,audio_id,transcript_version,"
                    "state,last_segment_n,last_mark_id,version,created_at,updated_at) "
                    "VALUES(?,?,?,?,1,'deferred',0,?,1,1,1)",
                    (actor, patient, visit, key, mark_id),
                )
        # Every new transcript detail table must declare its offsite policy (parent/job/review metadata tables hold no text).
        parents = {
            "visit_transcripts",
            "visit_transcript_diarizations",
            "visit_transcript_jobs",
            "visit_transcript_reviews",
        }
        detail = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if name not in parents and (name.startswith("visit_transcript") or name == "visit_audio_marks" or any(
                      fk[2] == "visit_transcripts" for fk in db.execute(f'PRAGMA foreign_key_list("{name}")')))}
        assert detail == set(homecare_tables.OFFSITE_EXCLUDED)
    paired.unlink()
    assert local_backup.daily_homecare_backup() is None
    original = paired.read_bytes()
    needle = marker[:40].encode()
    assert needle in original
    receipt = _create(world)
    assert paired.read_bytes() == original
    policy = world[3]
    drill = Path(policy.scratch_dir) / "no-transcript"
    report = backup.verify(receipt["bundle"], receipt["sha256"], policy, lambda: KEY, drill_destination=str(drill))
    member = report["members"][1]
    assert member["inventory"]["counts"]["visit_transcript_segments"] == 0
    parent = tmp_path / "offsite-restore"
    parent.mkdir(mode=0o700)
    backup.restore(receipt["bundle"], receipt["sha256"], policy, lambda: KEY, destination=str(parent / "data"))
    for path in (drill / "homecare.db", parent / "data/homecare.db"):
        assert path.stat().st_size == member["size"]
        assert backup.file_sha256(path) == member["sha256"] == receipt["member_sha256"]["homecare"]
        assert needle not in path.read_bytes()
        with closing(sqlite3.connect(path)) as restored:
            assert restored.execute("PRAGMA foreign_key_check").fetchall() == []
            assert restored.execute("SELECT DISTINCT state,segment_count FROM visit_transcripts").fetchall() == [
                ("offsite_excluded", 0)]
            assert restored.execute("SELECT last_mark_id FROM visit_transcript_reviews").fetchall() == [(None,)]
            assert restored.execute("PRAGMA freelist_count").fetchone()[0] == 0


def test_0077_backup_restores_without_the_later_instruction_counts(world, monkeypatch, tmp_path):
    from contextlib import closing

    def contents(path):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            return sorted(db.iterdump())

    # Only the writer uses the older schema and inventory. Restore and plan use today's verifier.
    with monkeypatch.context() as legacy:
        legacy.setattr(pharmacy_module, "MODULE", _pharmacy_through(tmp_path, 77))
        legacy.setattr(backup_evidence, "HOMECARE_COUNT_TABLES", tuple(
            name for name in backup_evidence.HOMECARE_COUNT_TABLES
            if name not in (*INSTRUCTION_TABLES, *RECORD_INTERVENTION_TABLES, *PAPER_PRESCRIPTION_TABLES, *JOINT_MULTI_TABLES,
                            "pharmacy_transcript_provenance",
                            "pharmacy_transcript_claim_resolutions", "pharmacy_transcript_night_links",
                            "pharmacy_transcript_promise_links", "pharmacy_transcript_reconfirmations",
                            "pharmacy_transcript_next_questions", "pharmacy_transcript_candidate_decisions",
                            "clinic_requests", "clinic_instructions", "clinic_order_notices")))
        _, paired = _paired_homecare(world, legacy)
        original = backup.file_sha256(paired)
        receipt = _create(world)
    parent = tmp_path / "before-instructions"
    parent.mkdir(mode=0o700)
    target = parent / "data"
    backup.restore(receipt["bundle"], receipt["sha256"], world[3], lambda: KEY, destination=str(target))
    restored = target / "homecare.db"
    member = json.loads((target / "bundle_members.json").read_text())["members"][1]
    assert member["role"] == "homecare" and member["file"] == restored.name
    # Core 0066+ vacuums the offsite copy. No local-only transcript rows exist in this fixture.
    assert backup.file_sha256(restored) == member["sha256"] == receipt["member_sha256"]["homecare"]
    assert backup.file_sha256(paired) == original
    assert contents(restored) == contents(paired)
    assert mcs_restore.plan(str(target), source_sha256=receipt["sha256"])["plan_sha256"]
    saved = member["inventory"]
    assert saved["migrations"] == {"core": 95, "pharmacy": 77}
    assert len(saved["counts"]) == 104 and not set(INSTRUCTION_TABLES).intersection(saved["counts"])
    current = backup_evidence.homecare_inventory_snapshot(restored)
    assert current["counts"] == {**saved["counts"], **dict.fromkeys((
        *INSTRUCTION_TABLES, *RECORD_INTERVENTION_TABLES, *PAPER_PRESCRIPTION_TABLES, *JOINT_MULTI_TABLES,
        "pharmacy_transcript_provenance",
        "pharmacy_transcript_claim_resolutions", "pharmacy_transcript_night_links",
        "pharmacy_transcript_promise_links", "pharmacy_transcript_reconfirmations",
        "pharmacy_transcript_next_questions", "pharmacy_transcript_candidate_decisions", "clinic_requests",
        "clinic_instructions", "clinic_order_notices"))}
    assert backup_evidence.homecare_inventory_matches(restored, saved)
    for name in INSTRUCTION_TABLES:
        wrong = {**saved, "counts": {**saved["counts"], name: 0}}
        assert not backup_evidence.homecare_inventory_matches(restored, wrong)


@pytest.mark.parametrize("table", INSTRUCTION_TABLES)
def test_an_instruction_table_before_0078_is_rejected(tmp_path, table):
    from contextlib import closing

    path = tmp_path / "before.db"
    modules = [homecare_modules.CORE, _pharmacy_through(tmp_path, 77)]
    with closing(homecare_store.connect(path, modules)) as db:
        assert homecare_store.verified_backup_versions(db) == {"core": 95, "pharmacy": 77}
        db.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)')
        assert homecare_store.verified_backup_versions(db) is None


@pytest.mark.parametrize("version", range(51, 88))
def test_pharmacy_followup_counts_follow_the_saved_schema(tmp_path, version):
    """An older inventory omits future tables. Once introduced, even an empty table must be counted."""
    path = tmp_path / "synthetic.db"
    module = _pharmacy_through(tmp_path, version)
    homecare_store.connect(path, [homecare_modules.CORE, module]).close()
    saved = backup_evidence.homecare_inventory_snapshot(path)
    added = {"pharmacy_discharge_entries": 53, "pharmacy_problems": 54, "pharmacy_problem_links": 54,
             "pharmacy_problem_revisions": 54, "pharmacy_intervention_outcomes": 55,
             "pharmacy_hearing_facts": 57, "pharmacy_state_reviews": 58, "pharmacy_wishes": 59,
             "pharmacy_home_observations": 60, "pharmacy_life_rules": 61, "pharmacy_life_exceptions": 61,
             "pharmacy_change_reasons": 62, "pharmacy_onsite_checks": 63,
             "pharmacy_wish_goals": 65, "pharmacy_goal_reports": 65, "pharmacy_hearing_uses": 66,
             "pharmacy_life_events": 67, "pharmacy_problem_choices": 68, "pharmacy_intervention_rounds": 69,
             "pharmacy_report_copies": 70, "pharmacy_onsite_mark_checks": 74,
             "pharmacy_read_sources": 76, "pharmacy_read_prescriptions": 76,
             "pharmacy_dispensing_sources": 77, "pharmacy_dispensing_source_lines": 77,
             "pharmacy_dispensing_source_versions": 77, "pharmacy_dispensing_source_pairs": 77,
             **dict.fromkeys(INSTRUCTION_TABLES, 78),
             **dict.fromkeys(RECORD_INTERVENTION_TABLES, 79),
             **dict.fromkeys(PAPER_PRESCRIPTION_TABLES, 80),
             **dict.fromkeys(JOINT_MULTI_TABLES, 81),
             "pharmacy_transcript_provenance": 82,
             "pharmacy_transcript_claim_resolutions": 83,
             "pharmacy_transcript_night_links": 83,
             "pharmacy_transcript_promise_links": 84,
             "pharmacy_transcript_reconfirmations": 84,
             "pharmacy_transcript_next_questions": 84,
             "pharmacy_transcript_candidate_decisions": 85}
    if version == 78:
        for name in INSTRUCTION_TABLES:
            wrong = {**saved, "counts": {**saved["counts"], name: None}}
            assert not backup_evidence.homecare_inventory_matches(path, wrong)
        old_shape = {name: count for name, count in saved["counts"].items() if name not in INSTRUCTION_TABLES}
        assert not backup_evidence.homecare_inventory_matches(path, {**saved, "counts": old_shape})
    assert "pharmacy_brief_digests" not in saved["counts"]
    assert "pharmacy_hearing_indexes" not in saved["counts"]
    for table, introduced in added.items():
        if version < introduced:
            assert saved["counts"].pop(table) is None
        else:
            assert saved["counts"][table] == 0
            missing = dict(saved["counts"])
            missing.pop(table)
            assert not backup_evidence.homecare_inventory_matches(path, {**saved, "counts": missing})
    assert backup_evidence.homecare_inventory_matches(path, saved)


@pytest.mark.parametrize(("core", "pharmacy"), [
    (66, 48), (80, 51), (82, 55), (82, 56), (83, 60), (83, 64), (84, 65), (84, 68), (84, 69),
    (84, 70), (84, 71), (84, 72), (84, 73), (84, 74), (84, 75), (84, 76), (84, 77), (84, 78), (84, 79), (84, 80),
    (90, 82), (90, 83), (90, 84), (90, 85), (90, 86), (90, 87), (90, 88),
])
def test_followup_upgrade_keeps_the_original_backup_verifiable(tmp_path, core, pharmacy):
    prior, updated = tmp_path / "before.db", tmp_path / "updated.db"
    modules = [_through(homecare_modules.CORE, tmp_path, core), _pharmacy_through(tmp_path, pharmacy)]
    homecare_store.connect(prior, modules).close()
    saved = backup_evidence.homecare_inventory_snapshot(prior)
    assert saved["migrations"] == {"core": core, "pharmacy": pharmacy}
    updated.touch(mode=0o600)
    updated.write_bytes(prior.read_bytes())
    for _ in range(2):
        db = homecare_store.connect(updated, [homecare_modules.CORE, pharmacy_module.MODULE])
        try:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert "review_on" in {row[1] for row in db.execute("PRAGMA table_info(pharmacy_intervention_outcomes)")}
            for table, column in (("pharmacy_inquiries", "sent_prescription_version"),
                                  ("pharmacy_life_rules", "external_pattern"),
                                  ("pharmacy_home_observations", "recorded_visit_date"),
                                  ("pharmacy_home_observations", "packet"),
                                  ("pharmacy_prescriptions", "medication_changes")):
                assert column in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        finally:
            db.close()
    current = backup_evidence.homecare_inventory_snapshot(updated)
    assert current["migrations"] == {"core": 95, "pharmacy": 88}
    assert len(current["counts"]) == 121
    if pharmacy >= 55:
        assert saved["counts"]["schema_migrations"] == core + pharmacy
        assert current["counts"] == {**saved["counts"], "schema_migrations": 95 + 88, "pharmacy_hearing_facts": 0,
                                     "meeting_audio_refusals": 0,
                                     "visit_transcript_meeting_summaries": 0,
                                     "audio_diarization_consents": 0,
                                     "visit_transcript_diarizations": 0,
                                     "visit_transcript_speaker_spans": 0,
                                     "visit_transcript_jobs": 0,
                                     "visit_audio_marks": 0,
                                     "visit_transcript_reviews": 0,
                                     "visit_transcript_speaker_roles": 0,
                                     "visit_transcript_segment_speakers": 0,
                                     "visit_transcript_corrections": 0,
                                     "pharmacy_transcript_provenance": 0,
                                     "pharmacy_transcript_claim_resolutions": 0,
                                     "pharmacy_transcript_night_links": 0,
                                     "pharmacy_transcript_promise_links": 0,
                                     "pharmacy_transcript_reconfirmations": 0,
                                     "pharmacy_transcript_next_questions": 0,
                                     "pharmacy_transcript_candidate_decisions": 0,
                                     "pharmacy_state_reviews": 0, "pharmacy_wishes": 0,
                                     "pharmacy_home_observations": 0, "contact_topic_links": 0,
                                     "pharmacy_life_rules": 0, "pharmacy_life_exceptions": 0,
                                     "pharmacy_change_reasons": 0, "pharmacy_onsite_checks": 0,
                                     "visit_carryover_rechecks": 0, "pharmacy_wish_goals": 0,
                                     "pharmacy_goal_reports": 0, "pharmacy_hearing_uses": 0,
                                     "pharmacy_life_events": 0, "pharmacy_problem_choices": 0,
                                     "pharmacy_intervention_rounds": 0, "pharmacy_report_copies": 0,
                                     "pharmacy_onsite_mark_checks": 0,
                                     "pharmacy_read_sources": 0, "pharmacy_read_prescriptions": 0,
                                     "pharmacy_dispensing_sources": 0, "pharmacy_dispensing_source_lines": 0,
                                     "pharmacy_dispensing_source_versions": 0, "pharmacy_dispensing_source_pairs": 0,
                                     **dict.fromkeys(INSTRUCTION_TABLES, 0),
                                     **dict.fromkeys(RECORD_INTERVENTION_TABLES, 0),
                                     **dict.fromkeys(PAPER_PRESCRIPTION_TABLES, 0),
                                     "delivered_documents": 0,
                                     **dict.fromkeys(JOINT_MULTI_TABLES, 0)}
    assert backup_evidence.homecare_inventory_matches(prior, saved)
    assert backup_evidence.homecare_inventory_matches(updated, current)
    assert not backup_evidence.homecare_inventory_matches(updated, saved)
    assert not backup_evidence.homecare_inventory_matches(prior, current)
