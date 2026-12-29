"""#1206: a write of the pharmacy module never reaches a patient outside the launch scope, and a restricted
launch cannot tell a missing record id from an out-of-scope one, while the whole office (allowed=None) keeps
every existing behavior — fully synthetic."""
from contextlib import closing
import sqlite3

import pytest

import homecare_api
import homecare_registry
from module_testkit import all_modules, route_tables
import homecare_links as links
import homecare_records as records
import homecare_visits as visits
import pharmacy_cooperation as cooperation
import pharmacy_coverages as coverages
import pharmacy_episodes as episodes
import pharmacy_records_reports as records_reports
import pharmacy_supply as supply
from homecare_store import transaction
from rx_testkit import historical, line

REGISTRY = all_modules()

ROOMS = [{"project_id": 11, "patient_name": "合成 中", "project_type": "patient"},
         {"project_id": 12, "patient_name": "合成 外", "project_type": "patient"},
         {"project_id": 13, "patient_name": None, "project_type": "patient"}]

MISSING = 999999  # どの表にもない id


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    inside = records.create(db, "patient", {"name": "合成 中", "kana": "ゴウセイ ナカ", "phone": "0"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    outside = records.create(db, "patient", {"name": "合成 外", "kana": "ゴウセイ ソト", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    unlinked = records.create(db, "patient", {"name": "合成 無", "kana": "ゴウセイ ム", "phone": "0"},
                              actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return db, actor, inside, outside, unlinked


def _write(db, op, body, allowed):
    return homecare_api.write(db, "pharmacy/" + op, body, registry=REGISTRY, allowed=allowed,
                              mcs_patients=lambda: ROOMS)


def _read(db, route, params, allowed):
    return homecare_api.read(db, route, params, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: ROOMS)


def _visit(db, actor, pid):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": "2026-01-10", "start_time": "09:00", "status": "planned"},
                         actor=actor)


@pytest.fixture
def rows(world):
    """One row of every patient-scoped shape for the out-of-scope patient, written by the whole office."""
    db, actor, inside, outside, _ = world
    rx = historical(db, {"patient_id": outside, "issued_on": "2026-01-01",
                         "lines": [{"drug_name": "合成薬", "days": 7, "started_on": "2026-01-02"}]}, actor=actor)
    rx_in = historical(db, {"patient_id": inside, "issued_on": "2026-01-01",
                            "lines": [{"drug_name": "合成薬", "days": 7, "started_on": "2026-01-02"}]}, actor=actor)
    visit = _visit(db, actor, outside)
    episode = episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    item = episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry", "title": "合成"},
                                     actor=actor)
    coverage = coverages.create(db, {"patient_id": outside, "kind": "medical", "started_on": "2026-01-01",
                                     "confirmed_on": "2026-01-01", "confirmed_method": "card"}, actor=actor)
    case = cooperation.create_case(db, {"patient_id": outside, "status": "reported",
                                        "requested_at": "2026-01-04T09:00:00+09:00",
                                        "reported_at": "2026-01-04T11:00:00+09:00",
                                        "service_category": "emergency_1", "time_band": "night",
                                        "physician_requested": True, "physician_name": "合成"}, actor=actor)
    contact = cooperation.save_contact(db, {"patient_id": outside, "received_at": "1月4日 9時",
                                            "caller_kind": "patient", "subject": "合成相談", "response_kind": "advice"},
                                       actor=actor)
    incident = cooperation.save_incident(db, {"patient_id": outside, "incident_kind": "near_miss",
                                              "occurred_at": "1月4日 10時", "scene": "mcs", "summary": "合成の文面"},
                                         actor=actor)
    adjustment = supply.adjust(db, {"patient_id": outside, "kind": "next", "adjusted_on": "2026-01-10",
                                    "reason": "合成の補正", "basis_prescription_id": rx["prescription_id"]},
                               actor=actor, registry=REGISTRY)
    with transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": outside}, actor=actor)
    import pharmacy_care_plans as care_plans
    with transaction(db):
        plan_out = care_plans.create_tx(db, {"patient_id": outside}, actor=actor)
    import pharmacy_change_causes as change_causes
    with transaction(db):
        # The versions as stored now: the rows above may have raised them.
        rx_version, visit_version = (db.execute(f"SELECT version FROM {table} WHERE {key}=?", (ident,)).fetchone()[0]
                                     for table, key, ident in (("pharmacy_prescriptions", "prescription_id",
                                                                rx["prescription_id"]),
                                                               ("visits", "visit_id", visit["visit_id"])))
        cause = change_causes.create_tx(db, {"prescription_id": rx["prescription_id"],
                                             "expected_prescription_version": rx_version,
                                             "visit_id": visit["visit_id"], "expected_target_version": visit_version},
                                        actor=actor, registry=REGISTRY)
    return {"rx": rx, "rx_in": rx_in, "visit": visit, "episode": episode, "item": item, "coverage": coverage,
            "case": case, "contact": contact, "incident": incident, "adjustment": adjustment, "record": record,
            "plan": plan_out, "cause": cause}


def test_every_write_op_carries_a_scope_decision():
    """The fail-closed pin of the write side: every op is either keyed on a patient (directly or through
    a record id in ``_WRITE_ROW_REFS``), office-wide and refused in a restricted launch, or reference data
    with no patient rows at all. Registering a new op fails this test until the decision is made."""
    import pharmacy_api
    direct = {"state.baseline", "state.confirm", "state.resolve", "state.review",
              "discharge.save", "matching.review", "problem.create", "problem.update", "problem.close",
              "problem.reopen", "problem.link", "problem.unlink",
              "building.confirm", "care-plan.create", "count-exception.create", "coverage.create",
              "cooperation/enrollment.save", "cooperation/profile.save", "cooperation/profile.apply-patient",
              "cooperation/case.create", "cooperation/contact.create", "cooperation/incident.create",
              "prescription.preview", "drug-timeline.print", "drug-link.create", "prep-default.save",
              "prescription.scan", "prescription.scan-start"}
    reference = {"checklist.decide", "adopted-drug.add", "adopted-drug.remove", "adopted-drug.preview", "adopted-drug.import",
                 "usage-preset.create", "usage-preset.update", "usage-preset.remove", "usage-preset.restore",
                 "usage-preset.reorder", "usage-preset.preview", "usage-preset.import",
                 # #1429: 取消は自分の撮影の番号だけを捨て、患者の行に触れない
                 "prescription.scan-discard"}
    classified = direct | reference | pharmacy_api._OFFICE_WIDE_WRITES | set(pharmacy_api._WRITE_ROW_REFS)
    assert set(pharmacy_api.WRITES) == classified
    # 表の重複は分類の曖昧さなので許さない（office-wide と参照は indirect 参照を持たない）
    assert not (direct | reference) & set(pharmacy_api._WRITE_ROW_REFS)
    assert not pharmacy_api._OFFICE_WIDE_WRITES & set(pharmacy_api._WRITE_ROW_REFS)


def test_direct_patient_writes_are_refused_outside_the_scope(world):
    db, actor, inside, outside, unlinked = world
    before = db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
    probes = (
        ("prescription.create", {"actor": actor, "values": {"patient_id": outside, "issued_on": "2026-02-01",
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        ("prescription.create", {"actor": actor, "values": {"patient_id": unlinked, "issued_on": "2026-02-01",
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        *((op, {"actor": actor, "patient": outside}) for op in
          ("state.baseline", "state.confirm", "state.resolve", "state.review")),
        ("prep-default.save", {"actor": actor, "patient": outside}),
        ("coverage.create", {"actor": actor, "values": {"patient_id": outside, "kind": "medical",
                                                        "started_on": "2026-02-01", "confirmed_on": "2026-02-01",
                                                        "confirmed_method": "card"}}),
        ("count-exception.create", {"actor": actor, "patient": outside, "values": {"started_on": "2026-02-01"}}),
        ("care-plan.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/enrollment.save", {"actor": actor, "values": {"patient_id": outside, "status": "active"}}),
        ("cooperation/profile.save", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/profile.apply-patient", {"actor": actor, "patient": outside, "expected_version": 1}),
        ("cooperation/case.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/contact.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/incident.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("supply.adjust", {"actor": actor, "patient": outside, "kind": "next", "date": "2026-02-01",
                           "reason": "合成", "basis_prescription": 1}),
        ("drug-link.create", {"actor": actor, "patient": outside, "a": "name:合成薬", "b": "name:合成薬B"}),
        ("building.confirm", {"actor": actor, "patient_a": inside, "patient_b": outside, "same_building": True}),
        ("building.confirm", {"actor": actor, "patient_a": outside, "patient_b": inside, "same_building": True}),
        # #1429: 写真の経路の後半も、範囲の外の患者には片を足さない
        ("prescription.scan", {"actor": actor, "patient_id": outside, "symbols": [], "unreadable": 0}),
        ("prescription.scan-start", {"actor": actor, "patient_id": outside, "read_ids": []}),
        ("prescription.reconcile-preview", {"actor": actor, "patient_id": outside, "expected_patient_version": 1,
                                            "action": "hold", "read_id": "invalid"}),
        ("prescription.reconcile", {"actor": actor, "patient_id": outside, "expected_patient_version": 1,
                                    "action": "hold", "read_id": "invalid", "request_key": "k" * 24,
                                    "expected_digest": "0" * 64}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == before, "拒否された登録は残らない"
    assert not db.execute("SELECT 1 FROM patient_coverages WHERE patient_id=?", (outside,)).fetchone()
    assert not db.execute("SELECT 1 FROM pharmacy_building_confirmations").fetchone()


def test_record_id_writes_are_refused_outside_the_scope(world, rows):
    db, actor, inside, outside, _ = world
    rx = rows["rx"]
    probes = (
        ("prescription.update", {"actor": actor, "id": rx["prescription_id"], "expected_version": 1, "values": {}}),
        ("prescription.void", {"actor": actor, "id": rx["prescription_id"], "kind": "mistake"}),
        ("prescription.restore", {"actor": actor, "id": rx["prescription_id"]}),
        ("prescription.confirm-periods", {"actor": actor, "id": rx["prescription_id"], "expected_version": 1}),
        ("prescription.copy-text", {"actor": actor, "id": rx["prescription_id"], "format": "full",
                                    "expected_digest": "x"}),
        ("coverage.update", {"actor": actor, "id": rows["coverage"]["coverage_id"], "expected_version": 1,
                             "values": {}}),
        ("cooperation/case.update", {"actor": actor, "id": rows["case"]["case_id"], "expected_version": 1,
                                     "values": {}}),
        ("cooperation/contact.update", {"actor": actor, "id": rows["contact"]["contact_id"], "expected_version": 1,
                                        "values": {}}),
        ("cooperation/incident.update", {"actor": actor, "id": rows["incident"]["incident_id"], "expected_version": 1,
                                         "values": {}}),
        ("supply.clear", {"actor": actor, "id": rows["adjustment"]["adjustment_id"]}),
        ("episode.update", {"actor": actor, "id": rows["episode"]["episode_id"], "expected_version": 1,
                            "values": {}}),
        ("work_item.update", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                              "values": {}}),
        ("work_item.assign", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                              "staff_id": actor}),
        ("episode.transition", {"actor": actor, "episode_id": rows["episode"]["episode_id"], "expected_version": 1,
                                "to_phase": "departed"}),
        ("work_item.transition", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                                  "to_status": "in_progress"}),
        ("care-plan.update", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1, "values": {}}),
        ("care-plan.confirm", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1}),
        ("care-plan.revise", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1, "values": {}}),
        ("care-plan-document.issue", {"actor": actor, "patient": outside, "plan_id": rows["plan"]["plan_id"]}),
        ("report.draft", {"actor": actor, "record_id": rows["record"]["record_id"], "recipient_kind": "care_manager"}),
        ("visit-report.prepare", {"actor": actor, "record_id": rows["record"]["record_id"]}),
        ("visit-record.update", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                                 "values": {}}),
        ("visit-record.confirm", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1}),
        ("visit-record.correct", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                                  "values": {}, "reason": "合成"}),
        ("chart-copy.text", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                             "expected_digest": "x"}),
        ("chart-copy.mark", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                             "expected_digest": "x"}),
        ("change-cause.create", {"actor": actor, "prescription_id": rows["rx"]["prescription_id"],
                                 "expected_prescription_version": 1, "visit_id": rows["visit"]["visit_id"],
                                 "expected_target_version": 1}),
        # 範囲内の処方でも、結ぶ先の訪問が範囲外なら拒否
        ("change-cause.create", {"actor": actor, "prescription_id": rows["rx_in"]["prescription_id"],
                                 "expected_prescription_version": 1, "visit_id": rows["visit"]["visit_id"],
                                 "expected_target_version": 1}),
        ("change-cause.remove", {"actor": actor, "id": rows["cause"]["cause_id"], "expected_version": 1}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})


def test_nested_id_writes_are_refused_outside_the_scope(world, rows):
    db, actor, inside, outside, _ = world
    probes = (
        ("supply-observation.save", {"actor": actor, "values": {"patient_id": inside, "visit_id": rows["visit"]["visit_id"]}}),
        ("supply-observation.save", {"actor": actor, "values": {
            "patient_id": inside, "basis_prescription_id": rows["rx"]["prescription_id"]}}),
        # values の中の visit・episode・copied_from が範囲外の行を指す書込み
        ("episode.create", {"actor": actor, "values": {"visit_id": rows["visit"]["visit_id"]}}),
        ("work_item.create", {"actor": actor, "values": {"episode_id": rows["episode"]["episode_id"],
                                                         "kind": "entry", "title": "合成"}}),
        ("visit-record.create", {"actor": actor, "values": {"visit_id": rows["visit"]["visit_id"],
                                                            "patient_id": outside}}),
        # 範囲内の患者への登録でも、複写元が範囲外なら内容が漏れ込むので拒否
        ("prescription.create", {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                            "copied_from": rows["rx"]["prescription_id"],
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        # 範囲内の処方の消去でも、引き継ぎ先が範囲外の処方なら拒否
        ("prescription.void", {"actor": actor, "id": rows["rx_in"]["prescription_id"], "kind": "mistake",
                               "superseded_by": rows["rx"]["prescription_id"]}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    # 存在しない id も範囲外の id と同じ応答になる
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "prescription.update", {"actor": actor, "id": MISSING, "expected_version": 1, "values": {}}, {11})


def _answer(call):
    """What the caller can observe: the error's type and code, or the result."""
    try:
        return "ok", call()
    except Exception as error:
        return type(error).__name__, str(error)


def _insert(db, table, **fixed):
    """A bare synthetic row: the scope guard reads only its id and patient, so the other columns are filler."""
    values = {column["name"]: 1 if column["type"].upper() in ("INTEGER", "REAL") else "x"
              for column in db.execute(f"PRAGMA table_info({table})")
              if column["notnull"] and column["dflt_value"] is None and not column["pk"]} | fixed
    return db.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' * len(values))})",
                      tuple(values.values())).lastrowid


@pytest.fixture
def hidden(world):
    """``find(table, column)``: the id of the out-of-scope patient's row that a reference resolves."""
    db, actor, _inside, outside, _ = world
    visit = _visit(db, actor, outside)["visit_id"]
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("PRAGMA ignore_check_constraints=ON")
    db.execute("UPDATE visits SET round_id=77 WHERE visit_id=?", (visit,))
    _insert(db, "visit_batch_items", batch_id=77, item_order=1, visit_id=visit)
    episode = _insert(db, "pharmacy_visit_episodes", patient_id=outside, visit_id=visit)
    document = _insert(db, "documents", patient_id=outside)
    provision = _insert(db, "document_provisions", document_id=document)
    made = {("patients", "patient_id"): outside, ("visits", "visit_id"): visit, ("visits", "round_id"): 77,
            ("visit_batch_items JOIN visits USING(visit_id)", "visit_batch_items.batch_id"): 77,
            ("documents", "document_id"): document,
            ("document_provisions JOIN documents USING(document_id)", "document_provisions.provision_id"): provision,
            ("pharmacy_visit_episodes", "episode_id"): episode}
    rx = _insert(db, "pharmacy_prescriptions", patient_id=outside)
    made["pharmacy_prescriptions", "prescription_id"] = rx
    read_src = _insert(db, "pharmacy_read_sources", patient_id=outside, read_source_kind="techo", released_at=None)
    made["pharmacy_read_sources", "read_source_id"] = read_src
    disp_src = _insert(db, "pharmacy_dispensing_sources", read_source_id=read_src, patient_id=outside,
                       dispensed_on="2026-12-18", state="pending", version=1)
    made["pharmacy_dispensing_sources", "read_source_id"] = disp_src
    links_to = {"visit_id": visit, "episode_id": episode, "prescription_id": rx}

    def find(table, column):
        if (table, column) not in made:
            names = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            assert {column, "patient_id"} <= names, (table, column)
            made[table, column] = _insert(db, table, patient_id=outside,
                                          **{name: value for name, value in links_to.items() if name in names})
            assert db.execute(f"SELECT patient_id FROM {table} WHERE {column}=?", (made[table, column],)).fetchone()[0] == outside
        return made[table, column]

    return find


REFUSED = ("ValueError", "project_not_allowed")


def test_every_indirect_write_answers_a_missing_row_like_an_out_of_scope_one(world, hidden):
    """#1206 item 5: a restricted launch cannot tell from the answer whether a record id exists."""
    db, actor, *_ = world

    def answer(op, key, nested, value, allowed):
        body = {"actor": actor, "values": {key: value}} if nested else {"actor": actor, key: value}
        return _answer(lambda: homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed,
                                                  mcs_patients=lambda: ROOMS))

    tables = {prefix: (homecare_registry.row_references(getattr(api, "WRITES", {})) if prefix
                       else homecare_api._WRITE_ROW_REFS) for prefix, api in route_tables(REGISTRY)}
    assert tables[""]["document.suggest"] == tables[""]["document.generate"]
    for prefix, refs in tables.items():
        for op, keys in refs.items():
            for key, table, column, nested in keys:
                assert answer(prefix + op, key, nested, hidden(table, column), {11}) == REFUSED, (op, key)
                assert answer(prefix + op, key, nested, MISSING, {11}) == REFUSED, (op, key)
                # 事業所全体の起動では、経路自身の応答のまま
                assert answer(prefix + op, key, nested, MISSING, None) != REFUSED, (op, key)


def test_every_indirect_read_answers_a_missing_row_like_an_out_of_scope_one(world, hidden):
    db, *_ = world
    probes = (
        ("pharmacy/dispensing.order", "id", "pharmacy_dispensing_orders", "order_id"),
        ("external-visit-occurrences", "id", "external_visits", "external_id"),
        ("visit-carryovers", "visit", "visits", "visit_id"),
        ("visit-carryovers", "target", "visits", "visit_id"),
        ("history/visit", "id", "visits", "visit_id"),
        ("visit-move-preview", "id", "visits", "visit_id"),
        ("visit-move-slots", "id", "visits", "visit_id"),
        ("visit-batches", "visit", "visits", "visit_id"),
        ("visit-batches", "absence", "patient_absences", "absence_id"),
        ("absence-visits", "absence", "patient_absences", "absence_id"),
        ("pharmacy/report-copy", "id", "documents", "document_id"),
        ("document", "id", "documents", "document_id"),
        ("document-review", "id", "documents", "document_id"),
        ("document-version", "id", "documents", "document_id"),
        ("document-versions", "id", "documents", "document_id"),
        ("document-provisions", "id", "documents", "document_id"),
        ("pharmacy/residual.history", "item_key", "pharmacy_residual_items", "item_key"),
        ("pharmacy/residuals", "visit", "visits", "visit_id"),
        ("pharmacy/conversation-marks", "visit", "visits", "visit_id"),
        ("pharmacy/visit-choices", "visit", "visits", "visit_id"),
        ("audio-status", "visit", "visits", "visit_id"),
        ("transcript", "visit", "visits", "visit_id"),
        ("transcript-segments", "visit", "visits", "visit_id"),
        ("audio-clip", "visit", "visits", "visit_id"),
        ("pharmacy/visit-tasks", "visit", "visits", "visit_id"),
        ("pharmacy/visit-run", "visit", "visits", "visit_id"),
        ("pharmacy/episodes", "visit", "visits", "visit_id"),
        ("pharmacy/work-items", "episode", "pharmacy_visit_episodes", "episode_id"),
        ("pharmacy/visit-candidates", "prescription_id", "pharmacy_prescriptions", "prescription_id"),
        ("pharmacy/inquiries.of-prescription", "prescription", "pharmacy_prescriptions", "prescription_id"),
        ("pharmacy/receipts.of-prescription", "prescription", "pharmacy_prescriptions", "prescription_id"),
        ("pharmacy/prescription-copy", "id", "pharmacy_prescriptions", "prescription_id"),
        ("pharmacy/visit-record-revisions", "id", "pharmacy_visit_records", "record_id"),
        ("pharmacy/visit-report-materials", "record_id", "pharmacy_visit_records", "record_id"),
        ("pharmacy/chart-copy", "id", "pharmacy_visit_records", "record_id"),
        ("pharmacy/report-document", "id", "pharmacy_reports", "report_id"),
        ("pharmacy/care-plan-revisions", "id", "pharmacy_care_plans", "plan_id"),
        ("pharmacy/care-plan-review", "id", "pharmacy_care_plans", "plan_id"),
        ("pharmacy/cooperation/case", "id", "pharmacy_cooperation_cases", "case_id"),
        ("pharmacy/cooperation/template", "case", "pharmacy_cooperation_cases", "case_id"),
        ("pharmacy/cooperation/template", "contact", "pharmacy_cooperation_direct_contacts", "contact_id"),
        ("pharmacy/cooperation/template", "incident", "pharmacy_cooperation_incidents", "incident_id"),
    )

    def answer(route, key, value, allowed):
        params = {key: str(value), **({"kind": "incident_report"} if route.endswith("template") else {})}
        return _answer(lambda: _read(db, route, params, allowed))

    declared = {(prefix + route, key, table, column)
                for prefix, api in route_tables(REGISTRY)
                for route, entry in getattr(api, "READS", {}).items()
                for key, table, column, _ in entry["scope"].row_refs}
    for route, key, table, column in sorted(set(probes) | declared):
        assert answer(route, key, hidden(table, column), {11}) == REFUSED, (route, key)
        assert answer(route, key, MISSING, {11}) == REFUSED, (route, key)
        assert answer(route, key, MISSING, None) != REFUSED, (route, key)
    assert answer("visit-move-preview", "id", MISSING, None) == ("ValueError", "not_found")


def test_handover_reverse_and_notice_ack_do_not_reveal_which_rows_exist(world, hidden):
    """These two resolve their row outside the shared guard and still give one answer."""
    db, actor, inside, outside, _ = world
    handover = _insert(db, "schedule_handovers", recipient_type="patient", recipient_id=outside, month="2026-01")

    def answer(op, allowed, **body):
        return _answer(lambda: homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY,
                                                  allowed=allowed, mcs_patients=lambda: ROOMS))

    for handover_id in (handover, MISSING):
        assert answer("handover.reverse", {11}, id=handover_id) == REFUSED
    assert answer("handover.reverse", None, id=MISSING) == ("ValueError", "not_found")

    def ack(visit_id, allowed):
        return answer("notice.ack", allowed, values={"notice_id": f"core:core.overdue_visit:visit:{visit_id}",
                                                     "until": "2099-12-31"})

    outside_visit = hidden("visits", "visit_id")
    for visit_id in (outside_visit, MISSING):
        assert ack(visit_id, {11}) == REFUSED
    assert not db.execute("SELECT 1 FROM notice_acks").fetchone(), "拒否された確認は残らない"
    assert ack(MISSING, None) == ("ValueError", "not_found")
    # 範囲内のお知らせと、事業所全体の起動では従来どおり確認できる
    assert ack(_visit(db, actor, inside)["visit_id"], {11})[0] == "ok"
    assert ack(outside_visit, None)[0] == "ok"


def test_a_bundled_output_refuses_a_missing_document_like_an_out_of_scope_one(world, hidden):
    """一括の出力は文書の並びを指す。どれか1件が範囲外でも存在しなくても同じ符号で拒み、何も記録しない。"""
    db, actor, *_ = world

    def answer(document_id, allowed):
        entry = {"id": document_id, "confirmed_version": 1, "expected_version": 1, "expected_digest": "0" * 64}
        return _answer(lambda: homecare_api.write(db, "document.output-bundle", {"actor": actor, "documents": [entry]},
                                                  registry=REGISTRY, allowed=allowed, mcs_patients=lambda: ROOMS))

    for document_id in (hidden("documents", "document_id"), MISSING):
        assert answer(document_id, {11}) == REFUSED
    assert answer(MISSING, None) != REFUSED
    assert not db.execute("SELECT 1 FROM output_events").fetchone()


def test_incidents_without_a_patient_are_refused_by_id_in_a_restricted_launch(world):
    db, actor, inside, *_ = world
    incident = cooperation.save_incident(db, {"incident_kind": "near_miss", "scene": "other",
                                              "summary": "合成の患者なし報告"}, actor=actor)
    params = {"kind": "incident_report", "incident": str(incident["incident_id"])}
    change = {"actor": actor, "id": incident["incident_id"], "expected_version": 1, "values": {"response": "合成の対応"}}
    for extra in ({}, {"patient": str(inside)}):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(db, "pharmacy/cooperation/template", {**params, **extra}, {11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "cooperation/incident.update", change, {11})
    assert cooperation.incident(db, incident["incident_id"]) == incident
    # 事業所全体の起動では従来どおり写せて、変えられる
    assert "合成の患者なし報告" in _read(db, "pharmacy/cooperation/template", params, None)["text"]
    assert _write(db, "cooperation/incident.update", change, None)["record"]["response"] == "合成の対応"


def test_performance_counts_only_the_launch_scope_and_withholds_the_draft(world):
    db, actor, inside, outside, _ = world
    month = visits.site_today()[:7]

    def add(patient_id, amount):
        cooperation.save_enrollment(db, {"patient_id": patient_id, "status": "active"}, actor=actor)
        cooperation.save_profile(db, {"patient_id": patient_id, "insurance_type": "medical"}, actor=actor)
        cooperation.create_case(db, {"patient_id": patient_id, "status": "reported",
                                     "requested_at": f"{month}-04T09:00:00+09:00",
                                     "reported_at": f"{month}-04T11:00:00+09:00", "service_category": "emergency_1",
                                     "time_band": "night", "physician_requested": True, "physician_name": "合成",
                                     "base_amount": amount, "transport_amount": 300}, actor=actor)
        cooperation.save_contact(db, {"patient_id": patient_id, "received_at": "合成の時刻", "caller_kind": "patient",
                                      "subject": "合成相談", "response_kind": "advice"}, actor=actor)
        cooperation.save_incident(db, {"patient_id": patient_id, "incident_kind": "near_miss", "scene": "mcs",
                                       "summary": "合成の文面"}, actor=actor)

    def report(allowed):
        return _read(db, "pharmacy/cooperation/performance", {"month": month, "months": "1"}, allowed)

    add(inside, 5000)
    alone = report(None)["record"]
    assert alone["request_count"] == alone["direct_contact_count"] == alone["medical_patients"] == 1
    add(outside, 2000)
    cooperation.save_incident(db, {"incident_kind": "near_miss", "scene": "other", "summary": "合成の患者なし報告"},
                              actor=actor)
    # 範囲外の患者と患者なしの事故報告を足しても、範囲内だけの件数・金額は変わらず、下書きの本文は返さない
    assert report({11}) == {"record": alone, "text": None}
    office = report(None)
    assert office["record"]["request_count"] == office["record"]["active_patients"] == 2
    assert office["record"]["transport_total"] == 600
    assert office["record"]["settlement_total"] > alone["settlement_total"]
    assert office["record"]["incident_counts"]["near_miss"] == 3
    assert "代行依頼件数: 2" in office["text"]
    empty = report({13})
    assert empty["text"] is None
    assert empty["record"]["active_patients"] == empty["record"]["request_count"] == 0
    assert empty["record"]["settlement_total"] == empty["record"]["incident_counts"]["near_miss"] == 0


def test_in_scope_writes_still_work(world, rows):
    db, actor, inside, outside, _ = world
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, {11})
    assert created["record"]["patient_id"] == inside
    coverage = _write(db, "coverage.create",
                      {"actor": actor, "values": {"patient_id": inside, "kind": "medical", "started_on": "2026-02-01",
                                                  "confirmed_on": "2026-02-01", "confirmed_method": "card"}}, {11})
    assert coverage["record"]["patient_id"] == inside
    version = coverage["record"]["version"]
    updated = _write(db, "coverage.update",
                     {"actor": actor, "id": coverage["record"]["coverage_id"], "expected_version": version,
                      "values": {"note": "合成"}}, {11})
    assert updated["record"]["note"] == "合成"
    case = _write(db, "cooperation/case.create",
                  {"actor": actor, "values": {"patient_id": inside, "status": "reported",
                                              "requested_at": "2026-01-04T09:00:00+09:00",
                                              "reported_at": "2026-01-04T11:00:00+09:00",
                                              "service_category": "emergency_1", "time_band": "night",
                                              "physician_requested": True, "physician_name": "合成"}}, {11})
    assert case["record"]["patient_id"] == inside
    # Nested record ids of an in-scope row pass the central guard as well (no false positive).
    visit = _visit(db, actor, inside)
    episode = _write(db, "episode.create", {"actor": actor, "values": {"visit_id": visit["visit_id"]}}, {11})
    assert episode["record"]["visit_id"] == visit["visit_id"]
    item = _write(db, "work_item.create",
                  {"actor": actor, "values": {"episode_id": episode["record"]["episode_id"],
                                              "kind": "entry", "title": "合成"}}, {11})
    assert item["record"]["episode_id"] == episode["record"]["episode_id"]
    record = _write(db, "visit-record.create",
                    {"actor": actor, "values": {"visit_id": visit["visit_id"], "patient_id": inside}}, {11})
    assert record["record"]["patient_id"] == inside


def test_scope_check_holds_the_write_lock_until_the_write(world, tmp_path, monkeypatch):
    """範囲の確認と書込みを1つのトランザクションで行い、その間に連携解除などの別の書込みを挟ませない。"""
    db, actor, inside, outside, _ = world
    raced = []
    checked = links.require_params_in_scope

    def check_then_race(db_, allowed, params):
        checked(db_, allowed, params)
        # 確認の直後に別の接続が連携を変えようとする。確認がまだ書込みのロックを持っていれば割り込めない。
        with closing(sqlite3.connect(tmp_path / "homecare.db", timeout=0)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                raced.append("interleaved")
            except sqlite3.OperationalError:
                raced.append("blocked")

    monkeypatch.setattr(links, "require_params_in_scope", check_then_race)
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, {11})
    assert created["record"]["patient_id"] == inside
    assert raced and set(raced) == {"blocked"}
    assert not db.in_transaction


def test_office_wide_writes_are_refused_in_a_restricted_launch(world, rows):
    """A source merge or backfill rewrites prescriptions of every patient; a restricted launch cannot
    run them at all, while the whole office keeps them."""
    db, actor, inside, outside, _ = world
    rx_out = rows["rx"]
    other = historical(db, {"patient_id": inside, "issued_on": "2026-01-02", "institution": "合成B医院",
                            "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    for op, body in (("source.merge", {"actor": actor, "from": rx_out["source_id"], "into": other["source_id"],
                                       "expected_version": 1}),
                     ("source.unmerge", {"actor": actor, "id": rx_out["source_id"], "expected_version": 1}),
                     ("source.backfill", {"actor": actor}),
                     # #1429: the office's usage mappings come from every patient's codes
                     ("read-mapping.remove", {"actor": actor, "id": 1, "expected_version": 1})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    # 事業所全体の起動では従来どおり動く
    answer = _write(db, "source.backfill", {"actor": actor}, None)
    assert answer is not None


def test_reference_writes_are_not_refused(world):
    """Drug adoption and usage presets carry no patient rows: a restricted launch keeps them."""
    db, actor, inside, outside, _ = world
    for op in ("usage-preset.create", "usage-preset.reorder", "adopted-drug.add", "adopted-drug.preview",
               "usage-preset.preview"):
        try:
            _write(db, op, {"actor": actor, "lines": [], "rows": [], "ids": []}, {11})
        except ValueError as error:
            assert "project_not_allowed" not in str(error), op


def test_the_whole_office_is_never_refused(world, rows):
    db, actor, inside, outside, _ = world
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": outside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, None)
    assert created["record"]["patient_id"] == outside
    updated = _write(db, "cooperation/case.update",
                     {"actor": actor, "id": rows["case"]["case_id"], "expected_version": 1, "values": {}}, None)
    assert updated is not None
