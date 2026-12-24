"""録音の同意（#1421 の範囲1）: 行は足すだけ、最新の行が効く、外の事業者へ送る同意の項目は持たない。完全合成の台帳だけを使う。"""
import datetime

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_store import Conflict

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    inside = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                            registry=REGISTRY)["patient_id"]
    outside = records.create(db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    yield db, actor, inside, outside
    db.close()


def _today(days=0):
    return (datetime.date.fromisoformat(visits.site_today()) + datetime.timedelta(days=days)).isoformat()


def _write(db, op, body, allowed=None):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed)


def _read(db, patient, allowed=None):
    return homecare_api.read(db, "audio-consent", {"patient": str(patient)}, registry=REGISTRY, allowed=allowed)


def _record(db, actor, patient, expected=0, **values):
    values = {"explained_on": _today(), "recipient": "self", "recording": "agreed", **values}
    return _write(db, "audio-consent.record", {"actor": actor, "patient": patient, "expected_version": expected,
                                               "values": values})["record"]


def test_nothing_is_recorded_until_a_person_records_it(world):
    db, _actor, inside, _ = world
    answer = _read(db, inside)
    assert answer["consent"] is None and answer["history"] == []
    # 録音は既定で無効。選ぶ項目は画面に渡すが、どれも選ばれていない。
    assert answer["recording_enabled"] is False
    assert set(answer["choices"]) == {"recipient", "recording"}


def test_each_record_is_a_new_version_and_nothing_about_sending_outward_is_kept(world):
    db, actor, inside, _ = world
    first = _record(db, actor, inside)
    assert (first["version"], first["recording"], first["revoked_on"]) == (1, "agreed", None)
    assert "cloud_text" not in first
    _record(db, actor, inside, expected=1)
    assert [row["version"] for row in _read(db, inside)["history"]] == [2, 1]
    # 外の事業者へ送る同意は受け付けない（列が無い）
    with pytest.raises(records.InvalidFields) as refused:
        _record(db, actor, inside, expected=2, cloud_text="agreed")
    assert refused.value.fields == ["values"]


@pytest.mark.parametrize("values, field", [
    ({"explained_on": "2026-02-31"}, "explained_on"),
    ({"explained_on": None}, "explained_on"),
    ({"recipient": "合成"}, "recipient"),
    ({"recording": "revoked"}, "recording"),
    ({"recording": None}, "recording"),
    ({"recipient": ["self"]}, "recipient"),
    ({"recording": {"agreed": 1}}, "recording"),
])
def test_invalid_values_are_refused_without_a_row(world, values, field):
    db, actor, inside, _ = world
    with pytest.raises(records.InvalidFields) as refused:
        _record(db, actor, inside, **values)
    assert field in refused.value.fields
    assert _read(db, inside)["history"] == []


def test_a_future_explanation_date_is_refused(world):
    db, actor, inside, _ = world
    with pytest.raises(records.InvalidFields):
        _record(db, actor, inside, explained_on=_today(1))


def test_a_revocation_dated_before_the_explanation_is_refused(world):
    db, actor, inside, _ = world
    _record(db, actor, inside, explained_on=_today())
    with pytest.raises(records.InvalidFields) as refused:
        _write(db, "audio-consent.revoke", {"actor": actor, "patient": inside, "expected_version": 1,
                                            "revoked_on": _today(-1)})
    assert refused.value.fields == ["revoked_on"]
    assert _read(db, inside)["consent"]["recording"] == "agreed"


def test_a_stale_screen_cannot_overwrite_a_newer_decision(world):
    db, actor, inside, _ = world
    _record(db, actor, inside)
    with pytest.raises(Conflict, match="version_conflict"):
        _record(db, actor, inside, expected=0, recording="declined")
    with pytest.raises(Conflict, match="version_conflict"):
        _record(db, actor, inside, expected=None)
    assert _read(db, inside)["consent"]["recording"] == "agreed"


def test_revocation_adds_a_row_and_a_new_consent_is_a_new_generation(world):
    db, actor, inside, _ = world
    _record(db, actor, inside)
    revoked = _write(db, "audio-consent.revoke", {"actor": actor, "patient": inside, "expected_version": 1,
                                                  "revoked_on": _today()})["record"]
    assert (revoked["version"], revoked["recording"], revoked["revoked_on"]) == (2, "revoked", _today())
    # 取り消した後に前の版を指しても、前の同意は戻らない
    with pytest.raises(Conflict):
        _record(db, actor, inside, expected=1)
    again = _record(db, actor, inside, expected=2)
    assert (again["version"], again["recording"]) == (3, "agreed")
    assert [row["recording"] for row in _read(db, inside)["history"]] == ["agreed", "revoked", "agreed"]


def test_only_an_agreed_consent_can_be_revoked(world):
    db, actor, inside, _ = world
    with pytest.raises(Conflict, match="already_ended"):
        _write(db, "audio-consent.revoke", {"actor": actor, "patient": inside, "expected_version": 0,
                                            "revoked_on": _today()})
    _record(db, actor, inside, recording="declined")
    with pytest.raises(Conflict, match="already_ended"):
        _write(db, "audio-consent.revoke", {"actor": actor, "patient": inside, "expected_version": 1,
                                            "revoked_on": _today()})


def test_the_rows_cannot_be_changed_or_deleted(world):
    db, actor, inside, _ = world
    _record(db, actor, inside)
    for sql in ("UPDATE audio_consents SET recording='declined'", "DELETE FROM audio_consents"):
        with pytest.raises(Exception, match="append_only"):
            db.execute(sql)


def test_the_audit_carries_codes_and_never_free_text(world):
    db, actor, inside, _ = world
    _record(db, actor, inside)
    row = db.execute("SELECT after_json FROM audit_events WHERE kind='audio_consent.record'").fetchone()
    assert '"recording": "agreed"' in row["after_json"] and "合成" not in row["after_json"]


def test_a_restricted_launch_reaches_only_its_own_patients(world):
    db, actor, inside, outside = world
    assert _read(db, inside, {11})["consent"] is None
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, outside, {11})
    for op, extra in (("audio-consent.record", {"values": {"explained_on": _today(), "recipient": "self",
                                                           "recording": "agreed"}}),
                      ("audio-consent.revoke", {"revoked_on": _today()})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, {"actor": actor, "patient": outside, "expected_version": 0, **extra}, {11})
    assert db.execute("SELECT count(*) FROM audio_consents").fetchone()[0] == 0


def test_a_missing_patient_is_not_found(world):
    db, actor, *_ = world
    with pytest.raises(ValueError, match="not_found"):
        _record(db, actor, 999999)
