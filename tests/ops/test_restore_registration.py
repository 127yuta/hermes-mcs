"""Transfer a synthetic pharmacy registration to a new Mac under the backup consent hold."""
from contextlib import closing
from dataclasses import dataclass
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

import mcs_backup as backup
import mcs_restore as restore
import mcs_tenant
import tenant_enrollment
import mcs_util
import notify_spool
import safe_io
import tenant_database
import tenant_record
from test_backup_restore_consent import held
from test_mcs_backup import KEY, _create, _synthetic_kdf as _synthetic_kdf, world as world
from test_mcs_backup_homecare import _paired_homecare


ACCOUNT = {"mcs_login_id": "synthetic-registration-login", "mcs_account_user_id": 910017654321}
HUMAN = {"confirm_human": True, "actor": "synthetic-owner", "reason": "synthetic replacement reviewed"}


@dataclass
class Transfer:
    data: Path
    proof: Path
    slot: Path
    source: str
    record: dict

    def plan(self):
        return restore.plan(str(self.data), source_sha256=self.source, inherit_registration=str(self.proof))

    def cli_plan(self):
        return restore.main(["plan", "--destination", str(self.data), "--source-sha256", self.source,
                             "--inherit-registration", str(self.proof)])

    def approve(self, plan, **changes):
        args = {**HUMAN, "custody_ref": "synthetic-custody", "delivery_policy": "hold_all",
                "inherit_registration": str(self.proof), **changes}
        return restore.approve(str(self.data), source_sha256=self.source, plan_sha256=plan["plan_sha256"], **args)

    def resume(self, receipt, **changes):
        args = {**HUMAN, "receipt_sha256": receipt["receipt_sha256"],
                "inherit_registration": str(self.proof), **changes}
        return restore.resume(str(self.data), **args)

    def unclaimed(self):
        held(self.data)
        assert not self.slot.parent.exists()
        assert not mcs_tenant.registration_started(self.data.parent)

    def redacted(self, result):
        text = json.dumps(result)
        for private in (str(self.proof), ACCOUNT["mcs_login_id"], str(self.record["account_id"]),
                        str(self.record["account_id"] + 1),
                        self.record["tenant_id"], self.record["login_sha256"]):
            assert private not in text


@pytest.fixture(autouse=True)
def devices(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    for root in (old, new):
        root.mkdir(mode=0o700)
    slots = {old: tmp_path / "old-device", new: tmp_path / "new-device"}
    monkeypatch.setattr(tenant_record, "device_directory", lambda root: slots.get(Path(root)))
    monkeypatch.setattr(mcs_util, "HOME", str(new))
    tenant_enrollment.enroll(old, ACCOUNT)
    return old, new, slots[new] / "installation"


@pytest.fixture
def transfer(devices, world, tmp_path, monkeypatch, request):
    """Mark the source before backup, so even a wrong account or mark has a valid bundle inventory."""
    old, new, slot = devices
    case = getattr(request, "param", "paired")
    proof = tmp_path / "private-registration-copy.json"
    shutil.copyfile(old / tenant_record.NAME, proof)
    proof.chmod(0o600)
    record = tenant_record.read(proof)
    tenant = record["tenant_id"]
    other = "0" * 32 if tenant != "0" * 32 else "1" * 32
    profile = {"sender_id": record["account_id"] + 1 if case == "other_user" else record["account_id"],
               "sender_id_source": "project" if case == "indirect" else "users/self"}
    with closing(sqlite3.connect(world[0])) as db, db:
        tenant_database.bind(db, "ledger", other if case == "other_ledger" else tenant, "pharmacy")
        db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('self_profile_v1',?,1)",
                   (json.dumps(profile),))
    if case != "ledger_only":
        _, paired = _paired_homecare(world, monkeypatch)
        with closing(sqlite3.connect(paired)) as db:
            tenant_database.bind(db, "homecare", other if case == "other_homecare" else tenant, "pharmacy")
    bundle = _create(world)
    data = new / "data"
    backup.restore(bundle["bundle"], bundle["sha256"], world[3], lambda: KEY, destination=str(data))
    return Transfer(data, proof, slot, bundle["sha256"], record)


@pytest.mark.parametrize("transfer,settings", [
    ("paired", ACCOUNT), ("paired", {"mcs_login_id": ACCOUNT["mcs_login_id"]}), ("ledger_only", None),
], indirect=["transfer"])
def test_only_resume_inherits_registration_and_delivery_stays_held(transfer, settings, capsys):
    t = transfer
    config = t.data.parent / "config.json"
    assert (t.data / "homecare.db").exists() == (settings is not None)
    if settings is not None:
        config.write_text(json.dumps(settings))
        config.chmod(0o600)
    hashes = {p: backup.file_sha256(p) for p in t.data.glob("*.db")}
    plan = t.plan()
    t.redacted(plan)
    assert t.cli_plan() == 0
    output = capsys.readouterr()
    assert not output.err and json.loads(output.out) == {"ok": True, **plan}
    t.unclaimed()
    approval = t.approve(plan)
    stored = (t.data / restore.APPROVAL).read_bytes()
    t.redacted(json.loads(stored))
    with pytest.raises(restore.RestoreConsentError, match="^restore_approval_exists$"):
        t.approve(plan)
    assert (t.data / restore.APPROVAL).read_bytes() == stored
    t.unclaimed()

    result = t.resume(approval)
    assert result == {"writers_resumed": True, "delivery_policy": "hold_all", "command_id": approval["command_id"]}
    t.redacted([approval, result])
    assert tenant_record.read(t.data.parent / tenant_record.NAME) == t.record
    assert t.slot.read_text() == t.record["tenant_id"] == mcs_tenant.tenant_id(t.data.parent)
    assert not (t.data.parent / tenant_record.PENDING).exists()
    assert (json.loads(config.read_bytes()) if config.exists() else None) == settings
    assert {p: backup.file_sha256(p) for p in t.data.glob("*.db")} == hashes
    t.proof.unlink()
    assert t.resume(approval) == result
    assert restore.resume(str(t.data), receipt_sha256=approval["receipt_sha256"], **HUMAN) == result
    assert restore.writers_resumed(str(t.data))
    assert notify_spool.restore_awaiting_consent(str(t.data)) is None
    assert notify_spool.restore_pending(str(t.data)) is not None
    with pytest.raises(ValueError, match="backup_restore_delivery_remains_held"):
        notify_spool.clear_restore_pending(str(t.data))
    for db_path in hashes:
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("PRAGMA user_version=1")
    assert restore.writers_resumed(str(t.data))
    with closing(sqlite3.connect(t.data / "ledger.db")) as db, db:
        db.execute("DELETE FROM artifacts WHERE kind='tenant_binding_v1'")
    held(t.data)


@pytest.mark.parametrize("transfer", ["other_ledger", "other_homecare", "other_user", "indirect"], indirect=True)
def test_valid_backup_inventory_does_not_prove_registration(transfer, capsys):
    with pytest.raises(restore.RestoreConsentError):
        transfer.plan()
    assert transfer.cli_plan() == 1
    output = capsys.readouterr()
    assert not output.err and json.loads(output.out)["ok"] is False
    transfer.redacted(output.out)
    transfer.unclaimed()


@pytest.mark.parametrize("case", ["missing", "exposed", "inside_data", "relative", "unconfirmed", "other_login",
                                  "other_id", "not_final"])
def test_only_a_private_confirmed_registration_at_the_final_destination_is_eligible(transfer, case, monkeypatch):
    t = transfer
    if case == "missing":
        t.proof.unlink()
    elif case == "exposed":
        t.proof.chmod(0o644)
    elif case == "inside_data":
        t.proof = t.proof.rename(t.data / t.proof.name)
    elif case == "relative":
        monkeypatch.chdir(t.proof.parent)
        t.proof = Path(t.proof.name)
    elif case == "unconfirmed":
        t.proof.write_text(json.dumps({**t.record, "account_id": None}))
    elif case == "not_final":
        t.data = t.data.rename(t.data.with_name("staged"))
    else:
        other = {"mcs_login_id": "another-login"} if case == "other_login" else {"mcs_account_user_id": 91002}
        config = t.data.parent / "config.json"
        config.write_text(json.dumps({**ACCOUNT, **other}))
        config.chmod(0o600)
    with pytest.raises(restore.RestoreConsentError):
        t.plan()
    t.unclaimed()


def test_inheritance_requires_its_own_explicit_approval_and_resume(transfer):
    t = transfer
    with pytest.raises(restore.RestoreConsentError):
        restore.plan(str(t.data), source_sha256=t.source)
    plan = t.plan()
    for changes in ({"confirm_human": False}, {"inherit_registration": None}, {"delivery_policy": "replay"}):
        with pytest.raises(restore.RestoreConsentError):
            t.approve(plan, **changes)
        assert not (t.data / restore.APPROVAL).exists()
        t.unclaimed()
    receipt = t.approve(plan)
    for changes in ({"confirm_human": False}, {"inherit_registration": None}, {"actor": "another"},
                    {"receipt_sha256": "b" * 64}):
        with pytest.raises(restore.RestoreConsentError):
            t.resume(receipt, **changes)
        t.unclaimed()
    with (t.data / "run.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            t.resume(receipt)
    t.unclaimed()


def test_approval_rechecks_the_original_proof_even_when_the_contents_match(transfer):
    plan = transfer.plan()
    _replace_copy(transfer.proof)
    with pytest.raises(restore.RestoreConsentError):
        transfer.approve(plan)
    assert not (transfer.data / restore.APPROVAL).exists()
    transfer.unclaimed()


def _replace_copy(path):
    replacement = path.with_suffix(".replaced")
    shutil.copy(path, replacement)
    replacement.replace(path)


def test_registration_option_must_be_explicit(transfer):
    t = transfer
    with pytest.raises(SystemExit) as invalid:
        restore.main(["plan", "--destination", str(t.data), "--source-sha256", t.source,
                      "--inherit-reg", str(t.proof)])
    assert invalid.value.code == 2
    t.unclaimed()


def test_proof_replaced_after_hold_does_not_claim_or_resume(transfer, monkeypatch):
    t = transfer
    receipt = t.approve(t.plan())
    publish = restore._publish

    def replace_at_activation(fd, name, value):
        publish(fd, name, value)
        if name == restore.BLOCKED:
            _replace_copy(t.proof)

    monkeypatch.setattr(restore, "_publish", replace_at_activation)
    with pytest.raises(restore.RestoreConsentError, match="^restore_changed_during_resume$"):
        t.resume(receipt)
    assert (t.data / restore.BLOCKED).exists()
    assert not (t.data / restore.RESUMED).exists()
    with pytest.raises(restore.RestoreConsentError, match="^restore_resume_blocked$"):
        t.resume(receipt)
    t.unclaimed()


def _interrupt_handover(t, monkeypatch, point):
    receipt = t.approve(t.plan())
    pending = t.data.parent / tenant_record.PENDING
    installed = t.data.parent / tenant_record.NAME
    publish = safe_io.publish_new_bytes

    def interrupt(path, raw):
        if point == "directory" and path == t.slot:
            raise OSError
        publish(path, raw)
        if path == {"pending": pending, "slot": t.slot, "record": installed}.get(point):
            raise OSError

    with monkeypatch.context() as fault:
        fault.setattr(safe_io, "publish_new_bytes", interrupt)
        with pytest.raises(restore.RestoreConsentError, match="^restore_tenant_unverified$"):
            t.resume(receipt)
    assert tenant_record.read(pending) == t.record
    assert t.slot.parent.exists() == (point != "pending")
    assert t.slot.exists() == (point in ("slot", "record"))
    assert installed.exists() == (point == "record")
    assert not (t.data / restore.RESUMED).exists()
    t.redacted(json.loads((t.data / restore.BLOCKED).read_bytes()))
    held(t.data)
    return receipt


@pytest.mark.parametrize("point", ["pending", "directory", "slot", "record"])
def test_only_the_same_approved_handover_can_resume_a_partial_claim(transfer, monkeypatch, point):
    t = transfer
    receipt = _interrupt_handover(t, monkeypatch, point)
    installed = t.data.parent / tenant_record.NAME
    original = {p: (p.stat().st_ino, p.read_bytes()) for p in (
        t.slot, installed, t.data / restore.APPROVAL, t.data / "ledger.db", t.data / "homecare.db") if p.exists()}
    with pytest.raises(restore.RestoreConsentError):
        t.plan()
    for changes in ({"confirm_human": False}, {"actor": "another"}, {"reason": "different reason"},
                    {"inherit_registration": None}, {"receipt_sha256": "b" * 64}):
        with pytest.raises(restore.RestoreConsentError):
            t.resume(receipt, **changes)
        held(t.data)
    assert t.resume(receipt) == t.resume(receipt) == {
        "writers_resumed": True, "delivery_policy": "hold_all", "command_id": receipt["command_id"]}
    for p, expected in original.items():
        assert (p.stat().st_ino, p.read_bytes()) == expected
    assert tenant_record.read(installed) == t.record
    assert t.slot.read_text() == t.record["tenant_id"]
    assert not (t.data.parent / tenant_record.PENDING).exists()
    assert not (t.data / restore.BLOCKED).exists()
    assert restore.writers_resumed(str(t.data))
    assert notify_spool.restore_pending(str(t.data)) is not None


def test_setup_cannot_consume_the_intent_of_a_held_handover(transfer, monkeypatch):
    import mcs_setup
    import writer_lock
    from mcs_setup_testkit import _init_env

    t = transfer
    root = t.data.parent
    receipt = _interrupt_handover(t, monkeypatch, "record")
    _init_env(monkeypatch, root, {**ACCOUNT, "notify_target": "local"})
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *_: pytest.fail("credential storage"))
    before = (root / "c.json").read_bytes()
    assert mcs_setup.main(["init", "--yes", "--set", "self_posts=true"]) == 1
    assert (root / "c.json").read_bytes() == before
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(root, ACCOUNT)
    for marker in (writer_lock.UPDATE_MARKER_NAME, "update_state.json"):
        (t.data / marker).touch()
        with pytest.raises(restore.RestoreConsentError, match="^restore_resume_blocked$"):
            t.resume(receipt)
        (t.data / marker).unlink()
    assert tenant_record.read(root / tenant_record.PENDING) == t.record
    held(t.data)
    assert t.resume(receipt)["writers_resumed"]


@pytest.mark.parametrize("changed", [
    "pending", "slot", "record", "no_pending", "no_slot", "generic", "hold", "resumed",
    "proof", "ledger.db", "homecare.db", "config",
])
def test_interrupted_handover_never_overwrites_a_conflict_or_clears_another_hold(transfer, monkeypatch, changed):
    t = transfer
    receipt = _interrupt_handover(t, monkeypatch, "record")
    pending = t.data.parent / tenant_record.PENDING
    installed = t.data.parent / tenant_record.NAME
    hold = t.data / restore.BLOCKED
    resumed = t.data / restore.RESUMED
    if changed in ("pending", "record"):
        target = pending if changed == "pending" else installed
        target.write_text(json.dumps({**t.record, "account_id": t.record["account_id"] + 1}))
    elif changed == "slot":
        t.slot.write_text("0" * 32 if t.record["tenant_id"] != "0" * 32 else "1" * 32)
    elif changed in ("no_pending", "no_slot"):
        (pending if changed == "no_pending" else t.slot).unlink()
    elif changed == "generic":
        hold.write_bytes(mcs_util.canonical({"v": 1, "purpose": restore.PURPOSE}))
    elif changed == "hold":
        hold.write_bytes(mcs_util.canonical({**json.loads(hold.read_bytes()), "handover_sha256": "0" * 64}))
    elif changed == "resumed":
        shutil.copy(hold, resumed)
    elif changed == "config":
        config = t.data.parent / "config.json"
        config.write_text(json.dumps({**ACCOUNT, "mcs_login_id": "another-login"}))
        config.chmod(0o600)
    else:
        _replace_copy(t.proof if changed == "proof" else t.data / changed)
    paths = (pending, installed, t.slot, hold, resumed)
    before = [p.read_bytes() if p.exists() else None for p in paths]
    with pytest.raises(restore.RestoreConsentError):
        t.resume(receipt)
    assert [p.read_bytes() if p.exists() else None for p in paths] == before
    held(t.data)


@pytest.mark.parametrize("changed", ["proof", "missing", "digest", "ledger.db", "homecare.db", "receipt", "config"])
def test_resume_rechecks_the_approved_files_before_claiming_the_device(transfer, changed):
    t = transfer
    receipt = t.approve(t.plan())
    if changed == "missing":
        t.proof.unlink()
    elif changed == "digest":
        t.proof.write_bytes(t.proof.read_bytes() + b"\n")
    elif changed == "receipt":
        (t.data / restore.APPROVAL).write_bytes(b"{}")
    elif changed == "config":
        config = t.data.parent / "config.json"
        config.write_text(json.dumps({**ACCOUNT, "mcs_login_id": "another-login"}))
        config.chmod(0o600)
    else:
        _replace_copy(t.proof if changed == "proof" else t.data / changed)
    with pytest.raises(restore.RestoreConsentError):
        t.resume(receipt)
    t.unclaimed()


@pytest.mark.parametrize("occupied", ["installation", "other_user"])
def test_a_registration_cannot_replace_an_occupied_mac(transfer, occupied):
    t = transfer
    receipt = t.approve(t.plan())
    if occupied == "installation":
        tenant_record.save(t.data.parent / tenant_record.NAME, t.record, new=True)
    claimed = t.record if occupied == "installation" else {**t.record, "tenant_id": "e" * 32}
    tenant_record.check_device(t.data.parent, claimed, reserve=True)
    original = tenant_record.read(t.data.parent / tenant_record.NAME)
    with pytest.raises(restore.RestoreConsentError):
        t.plan()
    with pytest.raises(restore.RestoreConsentError):
        t.resume(receipt)
    assert tenant_record.read(t.data.parent / tenant_record.NAME) == original
    assert t.slot.read_text() == claimed["tenant_id"]
    held(t.data)
