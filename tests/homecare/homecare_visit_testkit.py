"""Synthetic visit input and prescription catalog shared by the API and visit tests."""
import pytest


@pytest.fixture
def rx_catalog(monkeypatch):
    import drug_catalog
    import pharmacy_drug_search
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})


def visit_values(patient_id, **values):
    return {"patient_id": patient_id, "kind": "pharmacy.home_visit", "visit_date": "2026-11-24", **values}
