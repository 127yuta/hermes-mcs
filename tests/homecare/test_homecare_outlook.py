"""患者の一覧に並べる日付（#625）: 直近の処方・次回処方の見込み・薬切れ・次の訪問 — 完全合成。"""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

import homecare_modules
import homecare_outlook as outlook
import homecare_records as records
import homecare_visits as visits
import ledger
import mcs_local_chat
import mcs_view
import patient_directory
import pharmacy_notices
import pharmacy_supply
from homecare_testkit import REGISTRY, patient, staff_and_patient
from rx_testkit import historical

TODAY = "2026-12-15"
EXPECTED, RUNOUT, LAST = "pharmacy.rx_expected", "pharmacy.runout", "pharmacy.rx_last"


@pytest.fixture
def world(db, monkeypatch):
    monkeypatch.setattr(visits, "site_today", lambda: TODAY)
    return db, *staff_and_patient(db)


@pytest.fixture
def view(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(900,'合成 部屋のみ','complete')")
    store.close()
    opened = mcs_view.View(ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots")))
    yield opened
    opened.close()


def _issue(db, actor, pid, issued_on, *days, hospital="合成医院"):
    lines = [{"drug_name": f"合成薬{n}", "days": count} for n, count in enumerate(days)]
    return historical(db, {"patient_id": pid, "institution": hospital, "issued_on": issued_on,
                           "prescription_kind": "regular", "lines": lines}, actor=actor)


def _visit(db, actor, pid, day):
    return visits.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": day,
                                        "start_time": "10:00"}, actor=actor)


def _enable_runout(db, value="true"):
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
               "VALUES(?,'pharmacy',?,NULL,1,1)", (pharmacy_notices.SWITCHES[pharmacy_notices.RUNOUT], value))
    db.commit()


def _dates(db, pid, registry=REGISTRY):
    found, unavailable = outlook.for_patients(db, registry, [pid], TODAY)
    assert unavailable == []
    return {row.pop("kind"): row for row in found.get(pid, {}).get("outlook", [])}


def _names(view, db, sort, **options):
    return [row["name"] for row in patient_directory.people(view, None, db, sort=sort, registry=REGISTRY, **options)["items"]]


def test_the_three_dates_of_one_prescription_carry_no_drug_and_no_hospital(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-10", 7, 28)
    assert _dates(db, pid) == {EXPECTED: {"date": "2027-01-07"}, RUNOUT: {"date": "2026-12-17"},
                               LAST: {"date": "2026-12-10", "recorded": True}}
    found, _ = outlook.for_patients(db, REGISTRY, [pid], TODAY)
    assert "合成" not in json.dumps(found, ensure_ascii=False)


def test_several_sources_show_the_nearest_date_and_how_many_others_count(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-11-01", 14, hospital="終わった合成医院")  # 新しい処方の前に終わった
    _issue(db, actor, pid, "2026-12-01", 21)                               # 12/22
    _issue(db, actor, pid, "2026-12-10", 28, hospital="別の合成医院")       # 1/7
    assert _dates(db, pid) == {EXPECTED: {"date": "2026-12-22", "more": 1}, RUNOUT: {"date": "2026-12-22", "more": 1},
                               LAST: {"date": "2026-12-10", "recorded": True}}


def test_a_pharmacists_correction_leads_and_a_voided_prescription_gives_no_date(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2026-12-10", 14)["prescription_id"]
    for kind, day in (("next", "2026-12-28"), ("runout", "2026-12-20")):
        pharmacy_supply.adjust(db, {"patient_id": pid, "basis_prescription_id": rx, "kind": kind, "adjusted_on": day,
                                    "reason": "残薬があった"}, actor=actor, registry=REGISTRY)
    found = _dates(db, pid)
    assert found[EXPECTED] == {"date": "2026-12-28", "adjusted": "薬剤師が補正"}
    assert found[RUNOUT] == {"date": "2026-12-20", "adjusted": "薬剤師が補正"}
    db.execute("UPDATE pharmacy_prescriptions SET voided_at=1 WHERE prescription_id=?", (rx,))
    db.commit()
    assert _dates(db, pid) == {}


def test_a_corrected_source_is_not_counted_again_as_another_one(world):
    """補正は処方元の最新の処方に付き、計算の基は同じ処方元の最も長い処方になる。"""
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-10", 28)
    newest = _issue(db, actor, pid, "2026-12-10", 7)["prescription_id"]
    pharmacy_supply.adjust(db, {"patient_id": pid, "basis_prescription_id": newest, "kind": "next",
                                "adjusted_on": "2026-12-28", "reason": "残薬があった"}, actor=actor, registry=REGISTRY)
    assert _dates(db, pid)[EXPECTED] == {"date": "2026-12-28", "adjusted": "薬剤師が補正"}
    _issue(db, actor, pid, "2026-12-10", 14, hospital="別の合成医院")
    assert _dates(db, pid)[EXPECTED] == {"date": "2026-12-28", "more": 1, "adjusted": "薬剤師が補正"}


def _adjust(db, actor, pid, rx, kind, day):
    pharmacy_supply.adjust(db, {"patient_id": pid, "basis_prescription_id": rx["prescription_id"], "kind": kind,
                                "adjusted_on": day, "reason": "残薬があった"}, actor=actor, registry=REGISTRY)


def test_a_corrected_runout_never_hides_the_earlier_one_of_another_source(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-09", 14, hospital="別の合成医院")  # 12/23
    corrected = _issue(db, actor, pid, "2026-12-10", 28)               # 1/7
    _adjust(db, actor, pid, corrected, "runout", "2027-01-20")
    _visit(db, actor, pid, "2027-01-25")
    assert _dates(db, pid)[RUNOUT] == {"date": "2026-12-23", "more": 1}
    _enable_runout(db)
    assert _dates(db, pid)[RUNOUT] == {"date": "2026-12-23", "more": 1, "mark": "次の訪問より前"}


def test_a_corrected_date_stays_after_another_source_followed_it(world):
    db, actor, pid = world
    followed = _issue(db, actor, pid, "2026-12-01", 7, hospital="別の合成医院")  # 12/8
    _adjust(db, actor, pid, followed, "runout", "2026-12-09")
    _issue(db, actor, pid, "2026-12-10", 28)
    assert _dates(db, pid)[RUNOUT] == {"date": "2026-12-09", "more": 1, "adjusted": "薬剤師が補正"}


@pytest.mark.parametrize("line", [{"line_kind": "topical", "days": 7}, {"line_kind": "prn"}, {"days": None}])
def test_a_newer_prescription_without_a_date_does_not_hide_the_supply_of_another_source(world, line):
    db, actor, pid = world
    first = _issue(db, actor, pid, "2026-12-09", 28)  # 1/6
    historical(db, {"patient_id": pid, "institution": "別の合成医院", "issued_on": "2026-12-14",
                    "prescription_kind": "regular", "lines": [{"drug_name": "合成薬", **line}]}, actor=actor)
    assert _dates(db, pid) == {EXPECTED: {"date": "2027-01-06"}, RUNOUT: {"date": "2027-01-06"},
                               LAST: {"date": "2026-12-14", "recorded": True}}
    _adjust(db, actor, pid, first, "next", "2027-01-10")
    found = _dates(db, pid)
    assert found[EXPECTED] == {"date": "2027-01-10", "adjusted": "薬剤師が補正"}
    assert found[RUNOUT] == {"date": "2027-01-06"}


def test_a_corrected_runout_shows_even_where_nothing_else_of_the_source_can_be_counted(world):
    db, actor, pid = world
    historical(db, {"patient_id": pid, "institution": "合成医院", "issued_on": "2026-12-10", "prescription_kind": "regular",
                    "lines": [{"drug_name": "合成薬", "days": 14, "started_on": "9999-12-30"}]}, actor=actor)
    newest = _issue(db, actor, pid, "2026-12-10", 14)
    assert _dates(db, pid) == {LAST: {"date": "2026-12-10", "recorded": True}}
    _adjust(db, actor, pid, newest, "runout", "2026-12-26")
    _enable_runout(db)  # 次回処方の見込み日がない処方元があっても、お知らせの計算は続く
    assert _dates(db, pid) == {RUNOUT: {"date": "2026-12-26", "adjusted": "薬剤師が補正"},
                               LAST: {"date": "2026-12-10", "recorded": True}}


def test_the_mark_comes_from_the_notice_rule_and_only_while_it_is_enabled(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-08", 14)  # 薬切れの見込み 12/22
    _visit(db, actor, pid, "2026-12-24")
    assert "mark" not in _dates(db, pid)[RUNOUT]
    _enable_runout(db)
    assert _dates(db, pid)[RUNOUT] == {"date": "2026-12-22", "mark": "次の訪問より前"}


def test_a_marked_date_is_never_later_than_the_date_the_notice_names(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-01", 7)                           # 薬切れの見込み 12/8。次の処方より前
    _issue(db, actor, pid, "2026-12-10", 28, hospital="別の合成医院")
    _visit(db, actor, pid, "2026-12-20")
    assert _dates(db, pid)[RUNOUT] == {"date": "2027-01-07"}
    _enable_runout(db)
    assert _dates(db, pid)[RUNOUT] == {"date": "2026-12-08", "more": 1, "mark": "次の訪問より前"}


def test_every_order_keeps_every_person_and_puts_the_undated_last(world, view):
    db, actor, first = world
    names = {}
    for key in ("遠い", "近い", "日付なし", "終了"):
        names[key] = patient(db, actor, name=f"合成 {key}")["patient_id"]
    _issue(db, actor, names["遠い"], "2026-12-10", 28)
    _issue(db, actor, names["近い"], "2026-12-10", 7)
    _issue(db, actor, names["終了"], "2026-12-10", 3)
    _visit(db, actor, names["遠い"], "2026-12-16")
    _visit(db, actor, names["近い"], "2026-12-18")
    db.execute("UPDATE patients SET status='ended' WHERE patient_id=?", (names["終了"],))
    db.commit()
    everyone = _names(view, db, "name")
    assert len(everyone) == 6
    orders = {sort: _names(view, db, sort) for sort in patient_directory.DATE_SORTS}
    assert all(sorted(order) == sorted(everyone) for order in orders.values())
    assert orders["outlook"][:2] == ["合成 近い", "合成 遠い"]
    assert orders["next_visit"][:2] == ["合成 遠い", "合成 近い"]
    # 終了した患者とMCSの部屋だけの人は「次の訪問がない」に数えない
    assert set(orders["no_visit"][:2]) == {"合成 日付なし", records.get(db, "patient", first)["name"]}


def test_a_patient_outside_the_scope_gets_no_date_in_any_order(world, view):
    db, actor, inside = world
    outside = patient(db, actor, name="合成 範囲外")["patient_id"]
    for pid in (inside, outside):
        _issue(db, actor, pid, "2026-12-10", 7)
        _visit(db, actor, pid, "2026-12-18")
    for sort in ("name", *patient_directory.DATE_SORTS):
        rows = {row["patient_id"]: row for row in patient_directory.people(
            view, None, db, sort=sort, schedule_patients={inside}, registry=REGISTRY)["items"]}
        assert rows[inside]["outlook"] and rows[inside]["next_visit"]
        assert "outlook" not in rows[outside] and "next_visit" not in rows[outside]


def test_without_modules_the_answer_is_what_it_was(world, view):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-10", 7)
    _visit(db, actor, pid, "2026-12-18")
    page = patient_directory.people(view, None, db, registry=homecare_modules.Registry([]))
    assert set(page) == {"snapshot", "items", "counts"}
    row = next(row for row in page["items"] if row["patient_id"] == pid)
    assert set(row) == {"key", "patient_id", "linked_project_id", "link_kind", "name", "kana", "status", "ledger",
                        "mcs", "mcs_state", "project_id", "fetch_state", "next_visit"}
    assert row["next_visit"] == {"visit_date": "2026-12-18"}


def test_the_number_of_queries_does_not_grow_with_the_patients(world, view):
    db, actor, _pid = world
    _enable_runout(db)

    def add(count):
        for n in range(count):
            pid = patient(db, actor, name=f"合成 {n}")["patient_id"]
            _issue(db, actor, pid, "2026-12-01", 21)
            _visit(db, actor, pid, "2026-12-24")

    def asked():
        seen = []
        db.set_trace_callback(seen.append)
        try:
            page = patient_directory.people(view, None, db, sort="outlook", registry=REGISTRY)
        finally:
            db.set_trace_callback(None)
        return len(seen), sum("outlook" in row for row in page["items"])

    add(50)
    small, few = asked()
    add(250)
    large, many = asked()
    assert (few, many) == (50, 300) and small == large


def test_an_unreadable_module_is_named_and_the_list_still_answers(world, view):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-10", 7)
    _enable_runout(db, '"broken"')
    page = patient_directory.people(view, None, db, sort="outlook", registry=REGISTRY)
    assert page["outlook_unavailable"] == ["薬局"] and len(page["items"]) == 2
    assert all("outlook" not in row for row in page["items"])


def test_the_core_takes_only_declared_kinds_of_the_patients_it_asked_about(world):
    db, _actor, pid = world
    good = {"patient_id": pid, "kind": "nursing.order_expiry", "date": "2026-12-20"}
    bad = [{**good, "kind": "nursing.unknown"}, {**good, "patient_id": pid + 1}, {**good, "date": "2026-02-31"},
           {**good, "more": -1}, {**good, "kind": []}, None]
    module = homecare_modules.Module("nursing", "訪問看護", outlook_kinds={"nursing.order_expiry": "指示書の期限"},
                                     api=SimpleNamespace(outlook=lambda *_args: [good, *bad]))
    found, unavailable = outlook.for_patients(db, homecare_modules.Registry([module]), [pid], TODAY)
    assert found[pid]["outlook"] == [{"kind": "nursing.order_expiry", "date": "2026-12-20"}]
    assert unavailable == ["訪問看護"]
    silent = replace(module, api=SimpleNamespace())
    assert outlook.for_patients(db, homecare_modules.Registry([silent]), [pid], TODAY) == ({}, [])


def test_the_handler_answers_with_the_dates_over_its_read_only_connection(world, view, tmp_path):
    db, actor, pid = world
    _issue(db, actor, pid, "2026-12-08", 14)
    _visit(db, actor, pid, "2026-12-24")
    _enable_runout(db)
    handler = mcs_local_chat.ChatHandler.__new__(mcs_local_chat.ChatHandler)
    handler.server = SimpleNamespace(snapshot=view.path, allowed=None, homecare=tmp_path / "homecare.db",
                                     homecare_registry=REGISTRY)
    handler.user, handler._recorded = None, lambda *_args, **_options: True
    sent = []
    handler._json = lambda *args: sent.append(args)
    handler._mcs("people", "sort=outlook")
    [(status, page)] = sent
    assert status == 200 and "outlook_unavailable" not in page
    row = page["items"][0]
    assert row["patient_id"] == pid and {item["kind"] for item in row["outlook"]} == {EXPECTED, RUNOUT, LAST}
    assert next(item for item in row["outlook"] if item["kind"] == RUNOUT)["mark"] == "次の訪問より前"


def test_the_room_list_refuses_the_orders_of_the_ledger(world, view, tmp_path):
    for sort in patient_directory.DATE_SORTS:
        with pytest.raises(ValueError, match="bad_arguments"):
            mcs_local_chat.response(view.path, None, "patients", f"sort={sort}")
        assert mcs_local_chat.response(view.path, None, "people", f"sort={sort}", homecare_path=tmp_path / "homecare.db",
                                       homecare_registry=REGISTRY)["items"]
