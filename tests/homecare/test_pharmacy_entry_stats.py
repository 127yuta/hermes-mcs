"""処方入力の集計は登録時に一度だけ。測定対象を特定する列を持たない。"""
from contextlib import closing
import time

import pytest

from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_api
from rx_separate_testkit import separate_decision
from rx_testkit import line


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    import drug_catalog
    import pharmacy_drug_search
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: None)
    with closing(connect(tmp_path / "homecare.db")) as db:
        admin = first_staff(db)["staff_id"]
        yield db, admin, patient(db, admin)["patient_id"]


def test_only_aggregates_of_successful_registrations(ledger):
    db, admin, pid = ledger
    sample = {"origin": "blank", "mode": "", "seconds": 47, "keys": 8}
    body = {"values": {"patient_id": pid, "issued_on": "2020-01-01", "institution": "合成",
                       "lines": [line(days=7, per_day=1, timings=["morning"])], "prep_groups": [], "mixes": []},
            "entry_stats": sample, "request_key": f"{int(time.time() * 1000)}-synthetickey0001"}

    def register(request):
        return pharmacy_api.write(db, "prescription.create", request, actor=admin, staff_id=admin,
                                  registry=REGISTRY)["record"]

    def read():
        return pharmacy_api.read(db, "entry-stats", {"actor": admin})["items"]

    with pytest.raises(ValueError):
        register({**body, "values": {}})
    assert read() == []
    first = register(body)
    assert register({**body, "entry_stats": {**sample, "seconds": 9}}) == first
    assert "entry_stats" not in first
    assert read() == [{"label": "空から", "count": 1, "seconds": None, "keys": None}]
    body.pop("request_key")
    def separate():
        return separate_decision(pharmacy_api.prescriptions.draft(db, body["values"]))

    for bad in ({"seconds": True}, {"keys": -1}, {"patient": pid}, {"mode": "other"}, {"origin": []}):
        register({**body, **separate(), "entry_stats": {**sample, **bad}})
    assert read()[0]["count"] == 1
    for seconds, keys in [(2, 18), (2, 9), (72, 0), (24, 6), (28, 8)]:
        register({**body, **separate(), "entry_stats": {**sample, "seconds": seconds, "keys": keys}})
    assert read() == [{"label": "空から", "count": 6, "seconds": 26, "keys": 8}]
    columns = {row[1] for row in db.execute("PRAGMA table_info(pharmacy_rx_entry_stats)")}
    assert columns == {"origin", "mode", "metric", "amount", "frequency"}
    assert db.execute("SELECT max(frequency) FROM pharmacy_rx_entry_stats").fetchone()[0] == 2


def test_admin_and_whole_office_required(ledger):
    db, admin, _ = ledger
    other = staff(db, admin)["staff_id"]
    with pytest.raises(ValueError, match="admin_required"):
        pharmacy_api.read(db, "entry-stats", {"actor": other})
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "entry-stats", {"actor": admin}, allowed={11})
