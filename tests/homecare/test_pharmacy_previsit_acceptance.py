"""#931 D の受入試験: 訪問前の根拠と失敗時の挙動 — 完全合成。

台帳側の責務に絞る。MCS 側の変化・未回答との突合・片側失敗の隔離・共有部屋・閲覧権限失効の
既存検証は tests/views/test_patient_channels.py・tests/views/local_chat_dom/suites/patient_board.js（checkParallelSheetBrief
ほか）にあり、issue #931 の分類記録で対応付ける。"""
from contextlib import contextmanager
import sqlite3

import pytest

import homecare_api
import homecare_carryovers as carryovers
import homecare_catalog
import homecare_links as links
import homecare_records
import homecare_store
import homecare_testkit
import homecare_visits as visits
import pharmacy_previsit as previsit
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def _confirmed_record(db, actor, pid, day, fields, time="10:00"):
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": day, "start_time": time, "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        row = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"], **fields}, actor=actor)
        records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)
    return row


def test_a_draft_only_record_never_becomes_the_carryover(world):
    """前回記録が下書きだけのとき、持ち越しは「確定した訪問の記録がまだありません」。
    下書きの文面は1枚に載らず、下書きがあることと記録がないことは同じ扱いにしない。"""
    db, actor, pid = world
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-20", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"],
                                       "patient_specific": "下書きの合成の留意点"}, actor=actor)
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none" and carry["items"] == [] and carry["evidence"] == []
    assert "下書き" not in str(carry)


def test_a_newer_draft_does_not_shadow_the_older_confirmed_record(world):
    """確定済みの記録のあとに下書きができても、持ち越しは確定済みのほうを使う。"""
    db, actor, pid = world
    confirmed = _confirmed_record(db, actor, pid, "2026-01-10", {"patient_specific": "確定済みの合成の留意点"})
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-20", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"],
                                       "patient_specific": "新しい下書きの文面"}, actor=actor)
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "ok"
    assert carry["evidence"][0]["record_id"] == confirmed["record_id"]
    assert [item["text"] for item in carry["items"]] == ["確定済みの合成の留意点"]


def test_unreadable_older_draft_still_fails_the_sheet_and_only_omits_affected_pages(world):
    db, actor, pid = world
    _confirmed_record(db, actor, pid, "2026-01-20", {"patient_specific": "合成の留意点"})
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        draft = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"]}, actor=actor)
    params = {"patient": str(pid)}

    def register():
        return homecare_api.read(db, "patient", {**params, "register": "1"}, registry=REGISTRY)["register"]

    before = set(register())
    # 持ち越し欄には使わない列でも、読めない TEXT を見逃さない。
    db.execute("UPDATE pharmacy_visit_records SET contact_team=CAST(X'FF' AS TEXT) WHERE record_id=?",
               (draft["record_id"],))
    with pytest.raises(sqlite3.OperationalError):
        homecare_api.read(db, "pharmacy/previsit-sheet", params, registry=REGISTRY)
    # The interactive first page now reads only the chosen confirmed record. The legacy full API
    # and the history page must still report an unreadable draft instead of silently losing it.
    pages = register()
    after = set(pages)
    assert after == before
    assert "pharmacy/visit-records" not in after
    with pytest.raises(sqlite3.OperationalError):
        homecare_api.read(db, "pharmacy/visit-records", {"patient_id": str(pid)}, registry=REGISTRY)
    primary = pages["pharmacy/previsit-sheet"]
    assert primary["params"] == {**params, "part": "primary"}
    assert "expected_next" not in primary["data"]["sheet"]
    assert primary["data"]["sheet"]["carryover"]["items"][0]["text"] == "合成の留意点"
    assert {"visits", "pharmacy/care-plans"} <= after


def test_confirmation_requires_content_so_a_bare_confirmed_record_cannot_exist(world):
    """「確定したが持ち越しが空」の誤解を生む経路はない: 確定には患者への留意点が必須で、
    空のまま確定は入力の不足として拒否される。持ち越しの状態は none(未確定) と ok の区別だけが実際に現れる。"""
    db, actor, pid = world
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        with homecare_store.transaction(db):
            row = records_reports.create_tx(db, {"patient_id": pid, "visit_id": visit["visit_id"]}, actor=actor)
            records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)
    assert refused.value.fields == ["patient_specific"]
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none", "the refused confirmation left no record the sheet would use"


def test_carryover_never_crosses_into_another_patient(world):
    """台帳側の持ち越しは患者で絞られる。ほかの患者の確定記録は混ざらない。"""
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 他人", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    _confirmed_record(db, actor, other, "2026-01-10", {"patient_specific": "他人の合成の留意点"})
    carry = previsit.sheet(db, pid)["carryover"]
    assert carry["state"] == "none" and carry["items"] == []


def test_diff_evidence_pins_versions_so_a_corrected_record_is_reread(world):
    """根拠のピン留め: 証拠は処方 id と版を持ち、表示後に変わった記録は画面側で読み直しになる。
    （画面側の読み直しは checkParallelSheetBrief 系の DOM 検査が固定。ここでは根拠の形を固定する）"""
    db, actor, pid = world
    with homecare_store.transaction(db):
        prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成病院",
                                     "prescription_kind": "regular",
                                     "lines": [line("合成薬A", days=14)]}, actor=actor)
        second = prescriptions.create_tx(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成病院",
                                              "prescription_kind": "regular",
                                              "lines": [line("合成薬A", days=14)]}, actor=actor)
    sheet = previsit.sheet(db, pid)
    for source in sheet["prescription_diff"]["evidence"]:
        assert source["prescription_id"] and isinstance(source["version"], int) and source["version"] >= 1
    current = sheet["prescription_diff"]["evidence"][0]
    assert current["prescription_id"] == second["prescription_id"]
    updated = prescriptions.update(db, second["prescription_id"],
                                   {"lines": [line("合成薬B", days=7)], "prep_groups": [], "mixes": []},
                                   expected_version=second["version"], actor=actor)
    assert updated["version"] != current["version"], "a corrected prescription no longer matches the pinned evidence"


# --- #927: 訪問前の確認 (V01-V03) ---
def _visit(db, actor, pid, day, status, **values):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "status": status, **values}, actor=actor)


def _mcs(db, pid):
    return homecare_api.sheet(db, pid, registry=REGISTRY, today="2026-01-21",
                              mcs_patients=lambda: [{"project_id": 11, "patient_name": "合成 部屋"}])["mcs"]


def _prescription(db, actor, pid, day, institution, lines, kind="regular"):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": day, "institution": institution,
                                     "prescription_kind": kind, "lines": lines}, actor=actor)


def test_v01_a_first_visit_without_a_room_names_each_reason(world):
    """初回・処方1枚・MCS未連携: 比較できない理由と未連携が分かれ、「変化なし」にならない。"""
    db, actor, pid = world
    _prescription(db, actor, pid, "2026-01-15", "合成A院", [line("合成薬A", days=14)])
    sheet = previsit.sheet(db, pid)
    assert sheet["prescription_diff"]["state"] == "first" and len(sheet["prescription_diff"]["evidence"]) == 1
    assert _mcs(db, pid) == {"project_id": None, "patient_name": None, "since": None, "kind": None}
    links.link(db, pid, 11, actor=actor)
    linked = _mcs(db, pid)
    assert linked["project_id"] == 11 and linked["since"] is None and "since_visit" not in linked


def test_v02_the_baseline_is_a_visit_that_took_place_and_names_its_kind_and_clock(world):
    """取消した予定と先の予定は比較の起点にならない。起点は種別と、実時刻か予定時刻かを持つ。"""
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor)
    guidance = _visit(db, actor, pid, "2026-01-10", "done", start_time="10:00")
    _visit(db, actor, pid, "2026-01-22", "cancelled", start_time="09:00")
    _visit(db, actor, pid, "2026-01-23", "planned", start_time="09:00")
    _visit(db, actor, pid, "2026-01-12", "done", kind="pharmacy.task.collection")
    planned = _mcs(db, pid)
    assert planned["since_visit"] == {"visit_id": guidance["visit_id"], "visit_date": "2026-01-10",
                                      "kind": "pharmacy.home_visit", "start_time": "10:00", "actual_start_time": None}
    # 臨時の配薬も実施済みの訪問なので起点になる。配薬であることは種別で分かる。
    delivery = _visit(db, actor, pid, "2026-01-15", "done", kind="pharmacy.delivery", start_time="14:00",
                      actual_start_time="14:20")
    recorded = _mcs(db, pid)
    assert (recorded["since_visit"]["visit_id"], recorded["since_visit"]["kind"]) == (delivery["visit_id"], "pharmacy.delivery")
    assert recorded["since_visit"]["actual_start_time"] == "14:20"
    assert recorded["since"] - planned["since"] == 5 * 86400 + 4 * 3600 + 20 * 60


def test_previsit_guidance_is_an_optional_verified_start(world):
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor)

    @contextmanager
    def reader(projects):
        assert projects == [11]
        yield [{"project_id": 11, "patient_name": "合成 部屋"}], lambda link, **_: {"snapshot": {}, "since": link["since"]}

    def read(compare="visit", allowed=None, **params):
        return homecare_api.read(db, "sheet-brief", {"patient": str(pid), "project": "11", "compare": compare, **params},
                                 registry=REGISTRY, sheet_reader=reader, allowed=allowed)

    assert "guidance_key" not in read()["mcs"]
    guidance = _confirmed_record(db, actor, pid, "2026-01-10", {"patient_specific": "合成", "guidance": "合成の指導"})
    initial = read()["mcs"]
    assert "guidance_key" not in initial
    _confirmed_record(db, actor, pid, "2026-01-11", {"patient_specific": "合成", "guidance": "　\n"})
    draft = _visit(db, actor, pid, "2026-01-12", "done")
    with homecare_store.transaction(db):
        records_reports.create_tx(db, {"patient_id": pid, "visit_id": draft["visit_id"], "guidance": "下書き"}, actor=actor)
    delivery = _visit(db, actor, pid, "2026-01-15", "done", kind="pharmacy.delivery", actual_start_time="14:20")
    default = read()["mcs"]
    assert default["since_visit"]["visit_id"] == delivery["visit_id"] and "from_guidance" not in default
    key = default["guidance_key"]
    result = read(key, allowed={11})
    assert result["mcs"]["from_guidance"] and result["data"]["since"] == initial["since"]
    assert result["mcs"]["since_visit"]["visit_id"] == guidance["visit_id"]
    assert "合成の指導" not in str(result)
    with pytest.raises(ValueError, match="project_not_allowed"):
        read(key, allowed={12})
    with pytest.raises(homecare_store.Conflict):
        read(str(initial["since"]))
    links.unlink(db, pid, 11, actor=actor)
    links.link(db, pid, 11, actor=actor)
    with pytest.raises(homecare_store.Conflict):
        read(key, section="changes", page="1")
    renewed = read()["mcs"]["guidance_key"]
    with homecare_store.transaction(db):
        records_reports.correct_tx(db, guidance["record_id"], {"patient_specific": "合成", "guidance": "訂正済み"},
                                   reason="合成の訂正", expected_version=guidance["version"] + 1, actor=actor)
    with pytest.raises(homecare_store.Conflict):
        read(renewed, section="changes", page="1")
    current = read()["mcs"]["guidance_key"]
    _visit(db, actor, pid, "2026-01-16", "done", kind="pharmacy.delivery")
    with pytest.raises(homecare_store.Conflict):
        read(current)


def test_v02_both_requests_stay_until_a_visit_closes_them(world):
    """電話済みで返答待ちの依頼も、印が付くまで持越しに残る。取り消した訪問では閉じられない。"""
    db, actor, pid = world
    last = _visit(db, actor, pid, "2026-01-10", "done")
    for body in ("合成の依頼1", "合成の依頼2（電話済み・返答待ち）"):
        carryovers.add(db, last["visit_id"], {"body": body}, actor=actor)
    _visit(db, actor, pid, "2026-01-15", "done", kind="pharmacy.delivery")
    cancelled = _visit(db, actor, pid, "2026-01-22", "cancelled")
    items = carryovers.for_patient(db, pid)
    assert [(item["body"], item["state"]) for item in items] == [
        ("合成の依頼1", "open"), ("合成の依頼2（電話済み・返答待ち）", "open")]
    with pytest.raises(ValueError, match="visit_cancelled"):
        carryovers.mark(db, items[0]["carryover_id"], cancelled["visit_id"], {"action": "checked"}, actor=actor)


def test_v03_a_line_missing_from_the_newer_prescription_is_not_called_stopped(world):
    """A院→B院→A院: A院どうしを比べ、欠けた行を中止の確定にしない。臨時の処方は比較に入らない。"""
    db, actor, pid = world
    first = _prescription(db, actor, pid, "2026-01-01", "合成A院", [line("合成薬A", days=14), line("合成薬B", days=14)])
    _prescription(db, actor, pid, "2026-01-08", "合成B院", [line("合成薬C", days=7)])
    last = _prescription(db, actor, pid, "2026-01-15", "合成A院", [line("合成薬A", days=14)])
    _prescription(db, actor, pid, "2026-01-18", "合成A院", [line("合成薬D", days=3)], kind="temporary")
    diff = previsit.sheet(db, pid)["prescription_diff"]
    assert [row["prescription_id"] for row in diff["evidence"]] == [last["prescription_id"], first["prescription_id"]]
    missing = [item for item in diff["items"] if "合成薬B" in item]
    assert len(missing) == 1 and "中止" not in missing[0]
    assert not any("合成薬C" in item or "合成薬D" in item for item in diff["items"])


def test_preparation_keeps_the_guidance_before_delivery_and_excludes_the_target(world):
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor)

    @contextmanager
    def reader(projects):
        assert projects == [11]
        yield [{"project_id": 11, "patient_name": "合成 部屋"}], lambda link, **_: {"snapshot": {}, "since": link["since"]}

    def read(compare="guidance", **params):
        return homecare_api.read(db, "sheet-brief", {"patient": str(pid), "project": "11", "compare": compare, **params},
                                 registry=REGISTRY, sheet_reader=reader, allowed={11})["mcs"]

    assert read()["since"] is None
    delivery = _visit(db, actor, pid, "2026-01-15", "done", kind="pharmacy.delivery", actual_start_time="14:20")
    missing = read()
    assert missing["guidance_missing"] and missing["since"] is None and "since_visit" not in missing
    assert read("visit")["since_visit"]["visit_id"] == delivery["visit_id"]
    earlier = _confirmed_record(db, actor, pid, "2026-01-10", {"patient_specific": "合成", "guidance": "合成の指導"})
    chosen = read()
    assert chosen["since_visit"]["visit_id"] == earlier["visit_id"]
    assert chosen["since"] == visits.started_at(chosen["since_visit"]) and chosen["from_guidance"]
    assert chosen["since"] + 2 * 86400 < read("visit")["since"]
    target = _confirmed_record(db, actor, pid, "2026-01-16", {"patient_specific": "合成", "guidance": "今回の指導"})
    _confirmed_record(db, actor, pid, "2026-01-16", {"patient_specific": "合成", "guidance": "合成の午後"}, time="13:00")
    target_id = str(target["visit_id"])
    pinned = read(visit=target_id)
    assert pinned["since"] == chosen["since"] and pinned["comparison_visit"]["visit_id"] == target["visit_id"]
    assert read(pinned["comparison_key"], visit=target_id, section="changes", page="1")["since"] == pinned["since"]
    with pytest.raises(homecare_store.Conflict):
        read(pinned["comparison_key"], section="changes", page="1")
    cancelled = _visit(db, actor, pid, "2026-01-18", "cancelled")
    with pytest.raises(ValueError, match="not_found"):
        read(visit=str(cancelled["visit_id"]))


def test_afternoon_check_only_marks_the_selected_item_even_if_the_confirmed_record_says_the_same(world):
    db, actor, pid = world
    common = dict(patient_id=pid, staff_id=actor, kind="pharmacy.home_visit", visit_date="2026-01-20")
    morning = visits.create(db, REGISTRY, dict(common, start_time="09:00", status="done", actual_start_time="09:00",
                                             actual_end_time="10:00"), actor=actor)["visit_id"]
    later = visits.create(db, REGISTRY, dict(common, start_time="14:00"), actor=actor)["visit_id"]
    text = "合成の食事量を確認"
    with homecare_store.transaction(db):
        row = records_reports.create_tx(db, dict(patient_id=pid, visit_id=morning, patient_specific=text), actor=actor)
        records_reports.confirm_tx(db, REGISTRY, row["record_id"], expected_version=row["version"], actor=actor)

    def write(op, **body):
        return homecare_api.write(db, "visit_carryover." + op, dict(body, actor=actor), registry=REGISTRY, allowed=None)

    first, second = [write("add", visit=morning, body=text)["carryover"]["carryover_id"] for _ in range(2)]
    changes = db.total_changes
    record = previsit.sheet(db, pid)["carryover"]
    assert record["evidence"][0]["record_id"] == row["record_id"]
    assert [item["text"] for item in record["items"]] == [text]
    assert [item["state"] for item in carryovers.for_patient(db, pid)] == ["open", "open"]
    assert db.total_changes == changes
    decision = dict(carryover=first, visit=later, action="checked", expected_version=1, expected_source_version=1)
    with pytest.raises(homecare_records.InvalidFields):
        write("mark", **decision, expected_visit_version=1)
    assert db.total_changes == changes
    completed = visits.update(db, REGISTRY, later, dict(status="done", actual_start_time="14:00",
                              actual_end_time="14:30"), expected_version=1, actor=actor)
    write("mark", **decision, expected_visit_version=completed["version"])
    remaining, done = carryovers.for_patient(db, pid)
    assert (remaining["carryover_id"], remaining["state"], remaining["marks"]) == (second, "open", [])
    assert (done["carryover_id"], done["state"], len(done["marks"])) == (first, "checked", 1)
    assert done["marks"][0]["visit_id"] == later
    assert previsit.sheet(db, pid)["carryover"] == record
    with pytest.raises(homecare_store.Conflict):
        write("mark", carryover=first, visit=later, action="checked", expected_version=1)
