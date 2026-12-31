"""Acceptance of the copy specification (#931 item C, refs #684 #453): the review read names patient and
scope before any output, the void mark is in every format, the audit record holds neither the patient name
nor the copied text, and generation / device copy / provision stay separate facts — fully synthetic data."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits
import pharmacy_api
from rx_testkit import line as rx_line
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 写し花子"):
    return records.create(db, "patient", {"name": name, "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _rx(db, patient, actor, issued_on="2026-11-20", lines=None, institution="合成病院"):
    return prescriptions.create(db, {"patient_id": patient, "issued_on": issued_on, "institution": institution,
                                     "lines": lines or [rx_line("合成写し専用錠", amount="3", single="1", per_day=3,
                                                               usage="1日3回 朝昼夕食後", days=14)]},
                                actor=actor)


def _review(db, key, fmt, position=None):
    params = {"id": str(key), "format": fmt}
    if position is not None:
        params["position"] = str(position)
    return pharmacy_api.read(db, "prescription-copy", params)


def _output(db, key, fmt, info, actor, position=None):
    return pharmacy_api.write(db, "prescription.copy-text", {
        "id": key, "format": fmt, "position": position, "expected_digest": info["digest"]},
        actor=actor, registry=REGISTRY)["record"]


def _events(db):
    return db.execute("SELECT * FROM output_events WHERE report='pharmacy.prescription.copy-text' "
                      "ORDER BY output_id").fetchall()


def test_review_names_patient_and_output_scope_before_output_in_every_format(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    older = _rx(db, patient, actor, "2026-10-31")
    rx = _rx(db, patient, actor, lines=[rx_line("合成写し専用錠", amount="3", single="1", usage="1日3回 朝昼夕食後", per_day=3, days=14),
                                        rx_line("合成補助錠", 2, days=7, drug_code="690000002")])
    key = rx["prescription_id"]

    for fmt, position in (("full", None), ("diff", None), ("line", 2)):
        info = _review(db, key, fmt, position)
        # no formatted output leaves the review read: identity and comparison metadata only
        assert "text" not in info and "lines" not in info
        # the target patient is knowable before the output operation, in every format
        assert info["patient"]["patient_id"] == patient and info["patient"]["name"] == "合成 写し花子"
        assert info["prescription_id"] == key and info["version"] == rx["version"] and info["digest"]
        record = _output(db, key, fmt, info, actor, position)
        assert record["text"].startswith("患者名 合成 写し花子\n")
    assert len(_events(db)) == 3

    # the diff review names the comparison partner — identity only, never drug text or notes
    changes_before = db.total_changes
    info = _review(db, key, "diff")
    assert info["comparison_state"] == "ok"
    assert info["previous"]["prescription_id"] == older["prescription_id"]
    assert set(info["previous"]) == {"prescription_id", "issued_on", "institution", "department", "version"}
    assert db.total_changes == changes_before  # the review read itself writes nothing

    # a line outside the prescription cannot even be reviewed: the choice is validated before any output
    with pytest.raises(ValueError, match="not_found"):
        _review(db, key, "line", 3)

    # the digest binds the format and the position: each combination mints a different one ...
    digests = {(fmt, pos): _review(db, key, fmt, pos)["digest"]
               for fmt, pos in (("full", None), ("diff", None), ("line", 1), ("line", 2))}
    assert len(set(digests.values())) == 4
    # ... and no digest is accepted outside the exact format and position it was reviewed for
    before = len(_events(db))
    for (fmt, pos), wrong in ((("full", None), digests[("diff", None)]),
                              (("diff", None), digests[("line", 1)]),
                              (("line", 1), digests[("line", 2)]),
                              (("line", 2), digests[("full", None)])):
        with pytest.raises(homecare_store.Conflict):
            pharmacy_api.write(db, "prescription.copy-text",
                               {"id": key, "format": fmt, "position": pos, "expected_digest": wrong},
                               actor=actor, registry=REGISTRY)
    assert len(_events(db)) == before


def test_the_void_mark_is_in_the_text_of_every_format(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _rx(db, patient, actor, "2026-10-31")  # a comparison partner exists, so the diff text is a real comparison
    rx = _rx(db, patient, actor, lines=[rx_line("合成写し専用錠", days=14), rx_line("合成補助錠", 2, days=7, drug_code="690000002")])
    key = rx["prescription_id"]
    prescriptions.void(db, key, "wrong_patient", "別の患者に入れた", expected_version=rx["version"], actor=actor)

    def copy(fmt, position=None):
        info = _review(db, key, fmt, position)
        return _output(db, key, fmt, info, actor, position)["text"]

    mark = "取消し済み（患者の取り違え）"
    # after the patient-name line, the void mark heads the text of every format
    assert copy("full").split("\n")[1] == mark
    assert copy("diff").split("\n")[1] == mark
    line = copy("line", 2)
    assert line.split("\n")[1] == mark and line.split("\n")[2].startswith("合成補助錠")


def test_an_output_record_that_cannot_be_written_withholds_the_text(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    key = rx["prescription_id"]
    info = _review(db, key, "full")
    db.execute("CREATE TRIGGER block_output_record BEFORE INSERT ON output_events "
               "BEGIN SELECT RAISE(ABORT, 'output_record_failed'); END")
    # output-record failure: the write raises and no text comes back — the copy never leaves the server unrecorded
    with pytest.raises(sqlite3.IntegrityError, match="output_record_failed"):
        pharmacy_api.write(db, "prescription.copy-text",
                           {"id": key, "format": "full", "expected_digest": info["digest"]},
                           actor=actor, registry=REGISTRY)
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 0
    db.execute("DROP TRIGGER block_output_record")
    # the other direction holds too: a copy that cannot be generated writes no output record
    with pytest.raises(ValueError, match="not_found"):
        copying.copy_text(db, key, "line", 2, actor=actor)  # the prescription has one line only
    with pytest.raises(homecare_store.Conflict):
        copying.copy_text(db, key, "full", actor=actor, expected_digest="0" * 64)
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 0
    # once the record can be written again, the same review outputs the text — exactly one event for it
    assert _output(db, key, "full", _review(db, key, "full"), actor)["text"]
    assert len(_events(db)) == 1


def test_the_server_refuses_a_copy_without_the_review_digest(db):
    # Patient data leaving the ledger only ever follows the operator's own review: the API write
    # route refuses a digestless copy as missing input, and a wrong digest is a conflict (#931).
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    with pytest.raises(records.InvalidFields):
        pharmacy_api.write(db, "prescription.copy-text", {"id": rx["prescription_id"], "format": "full"},
                           actor=actor, registry=REGISTRY)
    with pytest.raises(records.InvalidFields):
        pharmacy_api.write(db, "prescription.copy-text",
                           {"id": rx["prescription_id"], "format": "full", "expected_digest": ""},
                           actor=actor, registry=REGISTRY)
    info = _review(db, rx["prescription_id"], "full")
    with pytest.raises(homecare_store.Conflict):
        pharmacy_api.write(db, "prescription.copy-text",
                           {"id": rx["prescription_id"], "format": "full", "expected_digest": "0" * 64},
                           actor=actor, registry=REGISTRY)
    out = pharmacy_api.write(db, "prescription.copy-text",
                             {"id": rx["prescription_id"], "format": "full", "expected_digest": info["digest"]},
                             actor=actor, registry=REGISTRY)
    assert out["record"]["text"].startswith("患者名 合成 写し花子\n")
    assert len(_events(db)) == 1, "refusals write no output record; the reviewed copy writes exactly one"


def test_the_review_answer_echoes_the_output_scope_it_binds(db):
    # The review names the format and line position its digest binds, so the operator's scope
    # is confirmed in the answer itself, not only in the client's own request parameters.
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor, lines=[rx_line("合成薬A", days=7), rx_line("合成薬B", 2, days=7, drug_code="690000002")])
    full = _review(db, rx["prescription_id"], "full")
    assert full["format"] == "full" and full["position"] is None
    line = _review(db, rx["prescription_id"], "line", "2")
    assert line["format"] == "line" and line["position"] == 2
    diff = _review(db, rx["prescription_id"], "diff")
    assert diff["format"] == "diff"


def test_switching_or_renaming_the_patient_invalidates_the_reviewed_output(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    other = _patient(db, actor, "合成 写し次郎")
    rx = _rx(db, patient, actor)
    stray = _rx(db, other, actor)
    key = rx["prescription_id"]

    # a review minted for one patient's prescription never outputs another patient's prescription
    info = _review(db, key, "full")
    with pytest.raises(homecare_store.Conflict):
        pharmacy_api.write(db, "prescription.copy-text",
                           {"id": stray["prescription_id"], "format": "full", "expected_digest": info["digest"]},
                           actor=actor, registry=REGISTRY)
    # a rename after the review is a patient change: the reviewed output stops
    records.update(db, "patient", patient, {"name": "合成 写し改名"}, expected_version=info["patient"]["version"],
                   actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        _output(db, key, "full", info, actor)
    # a fresh review carries the new name, and the copy names the patient as re-read at output time
    renamed = _review(db, key, "full")
    assert renamed["patient"]["name"] == "合成 写し改名"
    assert _output(db, key, "full", renamed, actor)["text"].startswith("患者名 合成 写し改名\n")
    # the other patient's copy names its own patient — never the patient first opened
    other_info = _review(db, stray["prescription_id"], "full")
    assert other_info["patient"]["patient_id"] == other
    assert _output(db, stray["prescription_id"], "full", other_info, actor)["text"].startswith("患者名 合成 写し次郎\n")


def test_the_output_record_holds_neither_the_patient_name_nor_the_copied_text(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor, lines=[rx_line("合成写し専用錠", amount="3", single="1", usage="1日3回 朝昼夕食後", per_day=3, days=14),
                                        rx_line("合成補助錠", 2, days=7, drug_code="690000002")])
    key = rx["prescription_id"]
    audits_before = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]

    texts = {}
    for fmt, position in (("full", None), ("diff", None), ("line", 2)):
        info = _review(db, key, fmt, position)
        texts[fmt] = _output(db, key, fmt, info, actor, position)["text"]

    events = _events(db)
    assert len(events) == 3
    for row in events:
        fmt = row["fieldset"]
        # the record says who output what, in which copy format, when — by ids only
        assert row["actor_staff_id"] == actor and row["format"] == "print" and row["row_count"] == 2 and row["at"] > 0
        scope = json.loads(row["scope_json"])
        assert scope == {"patient_id": patient, "prescription_id": key, "copy_format": fmt}
        # never the patient name, never the copied characters themselves
        assert "写し花子" not in row["scope_json"] and "合成写し専用錠" not in row["scope_json"]
        assert texts[fmt] not in row["scope_json"]
    assert {row["fieldset"] for row in events} == {"full", "diff", "line"}
    # the copy's only record is the output event: no ledger audit rows at all
    assert db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == audits_before


def test_generation_is_the_one_recorded_event_clipboard_and_provision_are_not_part_of_it(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    key = rx["prescription_id"]
    audits_before = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]

    # the output event has no column that could hold a device-copy result, a recipient or a provision date
    columns = [row["name"] for row in db.execute("PRAGMA table_info(output_events)")]
    assert columns == ["output_id", "at", "actor_staff_id", "report", "scope_json", "format", "fieldset", "row_count"]

    # the answer to the copy op is the generated text plus identity — no clipboard state, no provision state
    record = _output(db, key, "full", _review(db, key, "full"), actor)
    assert set(record) == {"text", "format", "prescription_id"}
    # the generation event is already stored when the text returns, before any device copies it ...
    assert len(_events(db)) == 1
    # ... and repeating the same copy is a new independent generation event, never a status update of the first
    again = _output(db, key, "full", _review(db, key, "full"), actor)
    assert again["text"] == record["text"]
    events = _events(db)
    assert len(events) == 2 and events[0]["output_id"] != events[1]["output_id"]
    assert events[0]["scope_json"] == events[1]["scope_json"]
    # the server records nothing about the device or a recipient: no device event, no audit row, no report row
    assert db.execute("SELECT COUNT(*) FROM staff_device_events").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM pharmacy_reports").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == audits_before


def test_a_print_like_copy_output_never_counts_as_providing_the_report(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    key = rx["prescription_id"]
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": "2026-12-10", "start_time": "10:00", "status": "done"},
                                   actor=actor)
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": patient,
                                             "patient_specific": "合成の確認"}, actor=actor)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=actor)
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager",
                                                 recipient="合成 ケアマネ", actor=actor)
        report = records_reports.confirm_report_tx(db, REGISTRY, report["report_id"],
                                                   expected_version=report["version"], actor=actor)

    # copying the prescription in every format — each one a print-equivalent output record ...
    for fmt, position in (("full", None), ("diff", None), ("line", 1)):
        info = _review(db, key, fmt, position)
        _output(db, key, fmt, info, actor, position)
    assert len(_events(db)) == 3

    # ... never provides the report: provision stays empty while copies are output
    # (the ledger marks an unprovided report with an empty provided_on and no method)
    saved = records_reports.reports_of_patient(db, patient)[0]
    assert saved["provided_on"] == "" and saved["provided_method"] is None
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='report.provided'").fetchone()[0] == 0

    # provision is its own human-recorded fact on the report row — the copy events stay untouched by it
    with homecare_store.transaction(db):
        records_reports.record_provided_tx(db, report["report_id"],
                                           {"provided_method": "fax", "provided_on": homecare_visits.site_today()},
                                           expected_version=report["version"], actor=actor)
    saved = records_reports.reports_of_patient(db, patient)[0]
    assert saved["provided_method"] == "fax"
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='report.provided'").fetchone()[0] == 1
    assert len(_events(db)) == 3


def test_the_copy_panels_guidance_and_clipboard_fallback_match_the_recorded_behavior():
    # The device copy itself is DOM behavior outside pytest; this pins the panel's static contract
    # (the same static-read pattern as test_homecare_modules) so drift in either direction is caught.
    views = Path(__file__).resolve().parents[2] / "mcs/views/local_chat"
    script = (views / "pharmacy_history.js").read_text(encoding="utf-8")
    shared = (views / "homecare.js").read_text(encoding="utf-8")
    registry = (views / "homecare_registry.js").read_text(encoding="utf-8")
    # the review read happens before the output write, the write carries the reviewed digest,
    # and the pre-output confirmation names the patient and the output scope
    assert 'api("hc/pharmacy/prescription-copy", params)' in script
    assert "expected_digest: info.digest" in script
    assert "patientRef(info.patient)" in script
    # the guidance matches the implementation: every format carries the patient name, output is recorded
    assert "どの書式にも患者名が入ります" in script
    assert "出力したことは記録に残ります" in script
    # a clipboard failure falls back to a selectable read-only field, and the message says the output
    # is already recorded — no retraction and no second event, matching the server-side atomicity. The fallback
    # is the shared hcNav.copyOrSelect (re-exported via copyOrSelect in homecare_registry.js),
    # which the visit record's chart copy uses too (#1418).
    assert "copyOrSelect(record.text" in script
    assert "クリップボードに入れられませんでした" in script and "出力は記録済みです" in script
    assert "function copyOrSelect(...args) {return hcNav.copyOrSelect(...args);}" in registry
    fallback = shared[shared.index("hcNav.copyOrSelect = async function("):]
    fallback = fallback[:fallback.index("\n}\n")]
    assert "navigator.clipboard.writeText" in fallback
    assert "readOnly: true" in fallback and "field.select()" in fallback


@pytest.mark.parametrize("kind", ["regular", "temporary"])
def test_opening_the_outlook_after_a_copy_output_adds_no_record(db, kind):
    actor = _staff(db)
    patient = _patient(db, actor)
    drug = {"amount": "1", "days": 14, "timings": ["morning"], "per_day": 1}
    rx = _rx(db, patient, actor, "2026-12-22", lines=[rx_line("合成写し専用錠", started_on="2026-12-22", **drug)])
    _output(db, rx["prescription_id"], "full", _review(db, rx["prescription_id"], "full"), actor)
    values = {"patient_id": patient, "issued_on": "2027-01-05", "institution": "合成病院", "prescription_kind": kind,
              "lines": [rx_line("合成写し専用錠", started_on="2027-01-05", **drug)]}
    draft, stored = deepcopy(values), list(db.iterdump())

    def preview(**opened):
        return pharmacy_api.write(db, "prescription.preview", {"values": values, **opened},
                                  actor=actor, registry=REGISTRY)

    plain = preview()
    assert "next_regular_outlook" not in plain
    for _ in range(2):
        shown = preview(next_regular_outlook=True)
        outlook = shown.pop("next_regular_outlook")
        assert shown == plain
        row, = outlook["current"]
        assert (row["position"], row["drug_name"], row["timing"]) == (1, "合成写し専用錠", "morning")
        if kind == "regular":
            assert (outlook["status"], outlook["expanded"]) == ("ready", True)
            assert row["text"] == "今回の朝は包装指定なし。次回は同じ構成なら包装指定なしが候補"
            detail, = outlook["details"]
            assert (detail["drug_name"], detail["label"], detail["period_confirmed"]) == (
                "合成写し専用錠", "次回に照合する", False)
        else:
            assert (outlook["status"], outlook["expanded"], outlook["details"]) == ("temporary_only", False, None)
            assert row["text"] == "今回の朝は臨時・包装指定なし。次回の見通しは未判定"
    # 写しの出力記録も処方も増えず、下書きも変わらない。
    assert values == draft and list(db.iterdump()) == stored
    assert len(_events(db)) == 1
