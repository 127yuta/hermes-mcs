"""合成の処方行。登録と既存記録の読み取りを別々に試すためのデータ。"""
from __future__ import annotations

from contextlib import nullcontext
import json

from homecare_store import transaction
import pharmacy_prescriptions
import pharmacy_sources


def line(drug_name="合成薬A", rp_no=1, *, form="1", amount="1", unit="錠", usage="合成用法", code="0X0XXXXXXXXX0000",
         supplements=(), potency="1", single="", portions=(), **fields):
    """A synthetic row. Supply days for an oral course or times for a PRN prescription."""
    kind = {"1": "regular", "2": "prn", "3": "topical", "5": "injection"}.get(form, "other")
    return {"drug_name": drug_name, "rp_no": rp_no, "line_kind": kind, "usage": usage,
            "code_system": "mhlw_material" if form == "6" else "mhlw_medicine",
            "drug_code": "790000001" if form == "6" else "690000001",
            "direction": {"form": form, "form_name": "", "code": code, "edition": "20251101",
                          "supplements": list(supplements)},
            "dosage": {"amount": amount, "unit": unit, "potency": potency, "standard_unit": "", "conversion": "",
                       "portions": list(portions), "single": single}, **fields}


def historical(db, values, *, actor):
    """Seed an existing, pre-0027 ledger for read tests only. No write API can create these rows anymore."""
    assert actor and values["lines"]
    with nullcontext() if db.in_transaction else transaction(db):
        institution, department = values.get("institution", ""), values.get("department", "")
        source = pharmacy_sources.link_or_create_tx(db, institution, department)
        key = db.execute(
            "INSERT INTO pharmacy_prescriptions(patient_id,issued_on,institution,department,source_id,prescriber,note,"
            "prescription_kind,received_at,entry_method,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'manual',1,1)",
            (values["patient_id"], values["issued_on"], institution, department, source, values.get("prescriber", ""),
             values.get("note", ""), values.get("prescription_kind", ""), values.get("received_at"))).lastrowid
        for index, row in enumerate(values["lines"], 1):
            assert not row.get("direction") and not row.get("dosage")
            columns = [name for name in pharmacy_prescriptions.LINE_FIELDS if name in row]
            assert set(row) == set(columns)
            items = [json.dumps(row[name]) if name == "timings" else row[name] for name in columns]
            db.execute(f"INSERT INTO pharmacy_prescription_lines(prescription_id,position,{','.join(columns)}) "
                       f"VALUES(?,?,{','.join('?' * len(columns))})", (key, index, *items))
        assert not values.get("prep_groups") and not values.get("mixes")
        return pharmacy_prescriptions.prescription(db, key)
