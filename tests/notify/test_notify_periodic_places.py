"""Facility, room and absence shown in the periodic summary, and home-care ledgers it cannot read."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

import mcs_tenant
import notify_flush
import notify_homecare
import notify_periodic_summary as summary
import summary_schedule
from notify_testkit import _patient, led
from periodic_summary_testkit import DAY, ON, T, _events, _post, _records, _text

__all__ = ["led"]


def _homecare_ledger(tmp_path):
    import homecare_modules
    import homecare_store
    db = homecare_store.connect(tmp_path / "homecare.db", [homecare_modules.CORE])
    now = T
    db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('職員',?,?)", (now, now))
    db.execute("INSERT INTO facilities(name,created_at,updated_at) VALUES('光の苑',?,?)", (now, now))
    db.execute("INSERT INTO facility_units(facility_id,name,created_at,updated_at) VALUES(1,'北棟',?,?)", (now, now))
    db.commit()
    return db


def _resident(hc, name, room, *, link=None, kind="patient_room", absence=None):
    hc.execute("INSERT INTO patients(name,created_at,updated_at) VALUES(?,?,?)", (name, T, T))
    patient_id = hc.execute("SELECT max(patient_id) FROM patients").fetchone()[0]
    hc.execute("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,room_label) VALUES(?,1,1,'2026-09-01',?)",
               (patient_id, room))
    if absence:
        hc.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) VALUES(?,?,'2026-10-01',?,?)", (patient_id, absence, T, T))
    hc.commit()
    if link is not None:
        import homecare_links
        homecare_links.link(hc, patient_id, link, actor=1, kind=kind)
    return patient_id


def _places(hc, *projects):
    import homecare_mcs_context
    return homecare_mcs_context.projects(hc, projects, on_date=DAY)


def _issued_line(led):
    return next(row for row in _text(led).split("\n") if row.startswith("💊 "))


def _site(tmp_path, monkeypatch):
    import mcs_util
    root = tmp_path / "site"
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    return root


UNREAD = "施設・居室の情報は読めませんでした"


def _forget(led):
    """Drop the issued record so the same slot is issued again."""
    led.db.execute("DELETE FROM artifacts WHERE kind='periodic_summary'")
    led.db.commit()


def test_facility_resident_lines_carry_place_and_absence_without_storing_ledger_data(led, tmp_path, monkeypatch):
    hc = _homecare_ledger(_site(tmp_path, monkeypatch) / "data")
    try:
        _resident(hc, "台帳 花子", "101", link=11, absence="hospital")
    finally:
        hc.close()
    _patient(led, 11, name="合成 花子")
    _post(led, 100, T - 600, pid=11, facts={"summary": "残薬の確認"})
    for privacy, shown in (("full", "**合成 花子（光の苑 北棟 101・入院中）**"), ("initial", "**合○ 花○（光の苑 北棟・入院中）**")):
        _forget(led)
        assert summary.maybe_issue(led, {**ON, "notify": {"preview_privacy": privacy}}, now=T) == 1
        assert shown in _issued_line(led) and "残薬の確認" in _issued_line(led)
    # The record keeps only MCS ids: nothing read from the home-care ledger is copied into it.
    stored = json.dumps(_records(led)[-1], ensure_ascii=False)
    assert "homecare" not in stored and "光の苑" not in stored and "101" not in stored and "hospital" not in stored
    _forget(led)
    assert summary.maybe_issue(led, {**ON, "notify": {"preview_privacy": "minimal"}}, now=T) == 1
    line = _issued_line(led)
    assert line.startswith("💊 **患者記録**") and "残薬の確認" not in line and "光の苑" not in line and "合成" not in line


def test_a_facility_group_line_is_not_attributed_to_one_resident(led, tmp_path):
    hc = _homecare_ledger(tmp_path)
    try:
        _resident(hc, "台帳 花子", "101", link=13, kind="facility_group")
        _resident(hc, "台帳 太郎", "102", link=13, kind="facility_group")
        _patient(led, 13, name="光の苑")
        _post(led, 100, T - 600, pid=13, facts={"summary": "残薬の確認の相談"})
        record = summary.collect(led.db, ON, T - 3600, T)
        record.update(slot="2026-10-01T12:00:00+09:00", upcoming=None, skipped=0)
        text = summary.render_text(led.db, record, places=_places(hc, 13))
        line = next(row for row in text.split("\n") if row.startswith("💊 "))
        assert "光の苑（施設グループ・入居者2名・入居者未仕分け）" in line
        assert "台帳 花子" not in line and "台帳 太郎" not in line
    finally:
        hc.close()


def test_a_group_room_without_a_ledger_link_is_masked_by_its_mcs_room_type(led):
    led.db.execute("INSERT INTO patients(project_id,project_type,patient_name,group_id,group_name) "
                   "VALUES(13,'group','',7,'見本ホーム')")
    _post(led, 100, T - 600, pid=13, facts={"summary": "残薬の確認の相談"})
    record = summary.collect(led.db, ON, T - 3600, T)
    record.update(slot="2026-10-01T12:00:00+09:00", upcoming=None, skipped=0)
    line = lambda privacy: next(row for row in summary.render_text(led.db, record, privacy=privacy).split("\n")  # noqa: E731
                                if row.startswith("💊 "))
    assert line("initial").startswith("💊 **見本ホーム**")
    assert line("minimal").startswith("💊 **施設グループ**")


def test_the_default_and_an_unknown_privacy_leave_the_text_unchanged_with_or_without_a_ledger(led, tmp_path, monkeypatch):
    _patient(led, 11, name="合成 花子")
    _post(led, 100, T - 600, pid=11, facts={"summary": "残薬の確認"})
    texts = []
    for cfg in (ON, {**ON, "notify": {"preview_privacy": "full"}}, {**ON, "notify": {"preview_privacy": "合成の不明値"}}):
        _forget(led)
        assert summary.maybe_issue(led, cfg, now=T) == 1
        texts.append(_text(led))
    # A ledger in use where this room has no link adds nothing either.
    hc = _homecare_ledger(_site(tmp_path, monkeypatch) / "data")
    _resident(hc, "台帳 花子", "101")
    hc.close()
    _forget(led)
    assert summary.maybe_issue(led, ON, now=T) == 1
    texts.append(_text(led))
    assert len(set(texts)) == 1
    assert "💊 **合成 花子** 11:53　残薬の確認" in texts[0] and UNREAD not in texts[0]


def _ledger_before_group_links(path):
    """A ledger at core migration 0011: the last released shape before link kinds."""
    import dataclasses
    import shutil
    import homecare_modules
    import homecare_store
    folder = path.parent / "migrations-0011"
    folder.mkdir(parents=True)
    for source in sorted(homecare_modules.CORE.migrations.glob("00*.sql"))[:11]:
        shutil.copy(source, folder / source.name)
    db = homecare_store.connect(path, [dataclasses.replace(homecare_modules.CORE, migrations=folder)])
    db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('職員',?,?)", (T, T))
    db.execute("INSERT INTO patients(name,created_at,updated_at) VALUES('台帳 花子',?,?)", (T, T))
    db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,reason,actor_staff_id,at) "
               "VALUES(1,11,'link','',1,?)", (T,))
    return db


def _issue_with_unreadable_ledger(led):
    _patient(led, 11, name="合成 花子")
    _post(led, 100, T - 600, pid=11, facts={"summary": "残薬の確認"})
    started = time.monotonic()
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert time.monotonic() - started < 5
    text = _text(led)
    assert "💊 **合成 花子** 11:53　残薬の確認" in text and UNREAD in text
    assert _records(led)[-1]["homecare_unread"] is True


def test_a_ledger_at_an_older_migration_is_unreadable_and_never_migrated(led, tmp_path, monkeypatch):
    path = _site(tmp_path, monkeypatch) / "data" / "homecare.db"
    _ledger_before_group_links(path).close()
    versions = lambda: sqlite3.connect(path).execute("SELECT count(*) FROM schema_migrations").fetchone()[0]  # noqa: E731
    before = versions()
    _issue_with_unreadable_ledger(led)
    assert versions() == before == 11


def test_a_file_that_is_not_a_ledger_does_not_stop_the_summary(led, tmp_path, monkeypatch):
    path = _site(tmp_path, monkeypatch) / "data" / "homecare.db"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"synthetic, not a database" * 100)
    _issue_with_unreadable_ledger(led)
    assert path.read_bytes() == b"synthetic, not a database" * 100


@pytest.mark.parametrize("binding", ["foreign", "damaged"])
def test_foreign_or_damaged_binding_never_supplies_a_place(led, tmp_path, monkeypatch, binding):
    import tenant_database
    hc = _homecare_ledger(_site(tmp_path, monkeypatch) / "data")
    try:
        _resident(hc, "台帳 花子", "101", link=11, absence="hospital")
        tenant_database.bind(hc, "homecare", "ab" * 16, "pharmacy")
        if binding == "damaged":
            hc.execute("UPDATE homecare_settings SET value_json='{' WHERE module='internal'")
        else:
            monkeypatch.setattr(mcs_tenant, "tenant_id", lambda _root: "cd" * 16)
    finally:
        hc.close()
    assert notify_homecare.open_readonly() == (None, "unreadable")
    _issue_with_unreadable_ledger(led)
    payload = json.loads(_events(led)[-1]["payload"])
    assert payload["render"]["places"] == {}
    assert all(value not in payload["text"] for value in ("台帳 花子", "光の苑", "北棟", "入院中"))


@pytest.mark.parametrize("error", [ValueError, mcs_tenant.TenantError])
def test_open_does_not_hide_unrelated_validation_errors(tmp_path, monkeypatch, error):
    import homecare_store
    path = _site(tmp_path, monkeypatch) / "data" / "homecare.db"
    path.parent.mkdir(parents=True)
    path.touch()

    def invalid(_path):
        raise error("synthetic")

    monkeypatch.setattr(homecare_store, "connect_readonly", invalid)
    with pytest.raises(error, match="synthetic"):
        notify_homecare.open_readonly()


def test_minimal_privacy_shows_no_place_so_an_unreadable_ledger_adds_no_note(led, tmp_path, monkeypatch):
    path = _site(tmp_path, monkeypatch) / "data" / "homecare.db"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"synthetic, not a database" * 100)
    _patient(led, 11, name="合成 花子")
    _post(led, 100, T - 600, pid=11, facts={"summary": "残薬の確認"})
    assert summary.maybe_issue(led, {**ON, "notify": {"preview_privacy": "minimal"}}, now=T) == 1
    assert UNREAD not in _text(led) and _records(led)[-1]["homecare_unread"] is True


def test_a_read_error_does_not_stop_the_summary(led, tmp_path, monkeypatch):
    import homecare_mcs_context
    _homecare_ledger(_site(tmp_path, monkeypatch) / "data").close()

    def broken(*_args, **_kwargs):
        raise RuntimeError("synthetic read failure")
    monkeypatch.setattr(homecare_mcs_context, "projects", broken)
    _issue_with_unreadable_ledger(led)


def test_a_locked_ledger_is_read_without_waiting_or_noted_when_it_cannot_be(led, tmp_path, monkeypatch):
    path = _site(tmp_path, monkeypatch) / "data" / "homecare.db"
    hc = _homecare_ledger(path.parent)
    _resident(hc, "台帳 花子", "101", link=11)
    hc.close()
    writer = sqlite3.connect(path, isolation_level=None)
    try:
        # A writer that holds the ledger (the resident server mid-save) leaves it readable.
        writer.execute("BEGIN IMMEDIATE")
        _patient(led, 11, name="合成 花子")
        _post(led, 100, T - 600, pid=11, facts={"summary": "残薬の確認"})
        started = time.monotonic()
        assert summary.maybe_issue(led, ON, now=T) == 1
        assert time.monotonic() - started < 5
        assert "合成 花子（光の苑 北棟 101）" in _text(led) and UNREAD not in _text(led)
        writer.execute("ROLLBACK")
        # A lock no reader may pass gives the summary without the context after a short wait.
        writer.execute("PRAGMA journal_mode=DELETE")
        writer.execute("BEGIN EXCLUSIVE")
        _forget(led)
        started = time.monotonic()
        assert summary.maybe_issue(led, ON, now=T) == 1
        assert time.monotonic() - started < 5
        assert "光の苑" not in _text(led) and UNREAD in _text(led)
    finally:
        writer.close()


def test_the_flush_reads_an_unreadable_config_once_as_unknown(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{broken")
    monkeypatch.setattr(notify_flush, "CONF_PATH", str(path))
    cfg = notify_flush._config()
    assert cfg == {} and not summary_schedule.turned_off(cfg)
    path.write_text("{}")
    assert summary_schedule.turned_off(notify_flush._config())


def test_unverifiable_provider_settings_still_stop_the_flush(monkeypatch):
    def unverifiable(*_args, **_kwargs):
        raise notify_flush.mcs_util.ProviderSettingsUnreadable("synthetic")
    monkeypatch.setattr(notify_flush.mcs_util, "_load_config", unverifiable)
    with pytest.raises(notify_flush.mcs_util.ProviderSettingsUnreadable):
        notify_flush._config()          # never empty defaults that would turn waiting cards into text
