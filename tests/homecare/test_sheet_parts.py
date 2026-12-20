"""Patient sheet stages share visibility and a ledger revision."""
import pytest

import homecare_api as api
import homecare_testkit as kit


@pytest.fixture
def ledger(tmp_path):
    db = kit.connect(tmp_path / "sheet.db")
    try:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.patient(db, actor, profile={"reaction": "unknown"})
        yield db, actor, patient["patient_id"]
    finally:
        db.close()


def _read(ledger, allowed=None, **params):
    db, actor, patient = ledger
    return api.read(db, "sheet", {"patient": str(patient), "actor": str(actor), **params},
                    registry=kit.REGISTRY, allowed=allowed, mcs_patients=list)


def test_parts_cover_full_sheet(ledger, monkeypatch):
    full = _read(ledger)
    details = _read(ledger, part="details")
    assert details.pop("patient") == {key: full["patient"][key] for key in ("patient_id", "version")}
    revision = details.pop("sheet_revision")

    def unexpected(*args, **kwargs):
        pytest.fail("overview read a detail section")

    for module, name in ((api.visits, "done"), (api.visits, "upcoming"), (api.team, "current"),
                         (api.homecare_professionals, "active"), (api.homecare_files, "of_patient")):
        monkeypatch.setattr(module, name, unexpected)
    for module in kit.REGISTRY.modules:
        if getattr(module.api, "sheet", None) is not None:
            monkeypatch.setattr(module.api, "sheet", unexpected)
    overview = _read(ledger, part="overview")
    assert overview.pop("sheet_revision") == revision
    assert set(overview) == {"patient", "profile_sections", "mcs"}
    assert any(item["key"] == "reaction" for section in overview["profile_sections"] for item in section["items"])
    assert overview | details == full
    db, actor, _ = ledger
    kit.patient(db, actor, name="合成 別人")
    assert _read(ledger, part="overview")["sheet_revision"] != revision


@pytest.mark.parametrize("part", ["overview", "details"])
def test_each_part_checks_scope(ledger, part):
    restricted = _read(ledger, allowed=set(), part=part)
    assert restricted == _read(ledger, allowed=set())
    assert restricted["clinical_restricted"] and restricted["patient"] == {"patient_id": ledger[2]}
    with pytest.raises(ValueError, match="bad_scope"):
        _read(ledger, part=part, scope="mine")


def test_unknown_part_is_rejected(ledger):
    with pytest.raises(ValueError, match="bad_request"):
        _read(ledger, part="other")
