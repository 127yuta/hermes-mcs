"""事業所の暦（#1178）: 営業日の数え方、登録と確認、版・権限の拒否、旧台帳からの移行 — 完全合成。"""
import contextlib
import dataclasses
from datetime import date

import pytest

import homecare_api
import homecare_calendar as calendar
import homecare_catalog
import homecare_history
import homecare_records as records
import homecare_store
import homecare_testkit

REGISTRY = homecare_catalog.registry(["pharmacy"])
# 2026-12-31 は木曜日。12/29〜1/3 を年末年始の休み、1/11 を祝日、1/16（土）を臨時営業とする。
NEW_YEAR = {**{date(2026, 12, day): "closed" for day in (29, 30, 31)},
            date(2027, 1, 1): "holiday", date(2027, 1, 2): "closed", date(2027, 1, 3): "closed",
            date(2027, 1, 11): "holiday", date(2027, 1, 16): "open"}


def _calendar(days=NEW_YEAR, confirmed=(2026, 2027), start=date(2026, 11, 1), end=date(2027, 3, 31)):
    return calendar.Calendar(start, end, days, frozenset(confirmed))


@pytest.fixture
def staff(db):
    admin = records.create(db, "staff", {"name": "合成 管理者"}, actor=None, registry=REGISTRY)["staff_id"]
    plain = records.create(db, "staff", {"name": "合成 職員"}, actor=admin, registry=REGISTRY)["staff_id"]
    return admin, plain


def _write(db, op, **body):
    return homecare_api.write(db, f"office-calendar.{op}", body, registry=REGISTRY, allowed=None)["record"]


def _save(db, actor, day, kind="holiday", name="", version: object = 0):
    return _write(db, "save", actor=actor, values={"day": day, "kind": kind, "name": name}, expected_version=version)


def _page(db, year):
    return homecare_api.read(db, "office-calendar", {"year": str(year)}, registry=REGISTRY)


@pytest.mark.parametrize("day, n, expected", [
    (date(2026, 12, 11), 3, date(2026, 12, 8)),   # 平日だけ
    (date(2026, 12, 14), 1, date(2026, 12, 11)),  # 土日をまたぐ
    (date(2027, 1, 5), 1, date(2027, 1, 4)),
    (date(2027, 1, 4), 1, date(2026, 12, 28)),    # 年末年始と月・年をまたぐ
    (date(2027, 1, 5), 3, date(2026, 12, 25)),
    (date(2027, 1, 12), 1, date(2027, 1, 8)),     # 土日と祝日の連休
    (date(2027, 1, 18), 1, date(2027, 1, 16)),    # 臨時営業の土曜
    (date(2027, 1, 17), 2, date(2027, 1, 15)),    # 休みの日から数える
    (date(2027, 3, 2), 2, date(2027, 2, 26)),     # 2月の末をまたぐ
])
def test_business_days_before(day, n, expected):
    assert calendar.business_days_before(day, n, _calendar()) == (expected, False)


@pytest.mark.parametrize("day, expected", [
    (date(2026, 12, 25), date(2026, 12, 28)),
    (date(2026, 12, 28), date(2027, 1, 4)),
    (date(2027, 1, 8), date(2027, 1, 12)),
    (date(2027, 1, 15), date(2027, 1, 16)),
    (date(2027, 1, 16), date(2027, 1, 18)),
])
def test_next_business_day(day, expected):
    assert calendar.next_business_day(day, _calendar()) == (expected, False)


def test_an_unregistered_year_counts_only_weekends_and_says_so():
    empty = _calendar(days={}, confirmed=())
    assert calendar.business_days_before(date(2027, 1, 4), 1, empty) == (date(2027, 1, 1), True)
    half = _calendar(confirmed=(2026,))
    # 数えた日に入った年だけを見る。始まりの日の年は、その年の日を数えていなければ関係しない。
    assert calendar.business_days_before(date(2027, 1, 1), 1, half) == (date(2026, 12, 28), False)
    assert calendar.business_days_before(date(2027, 1, 4), 1, half) == (date(2026, 12, 28), True)
    assert calendar.next_business_day(date(2026, 12, 28), half) == (date(2027, 1, 4), True)


def test_a_count_never_leaves_the_loaded_range():
    short = _calendar(start=date(2026, 12, 29), end=date(2027, 1, 3))
    for refused in (lambda: calendar.business_days_before(date(2027, 1, 3), 1, short),
                    lambda: calendar.next_business_day(date(2026, 12, 29), short),
                    lambda: calendar.is_closed(date(2027, 1, 4), short)):
        with pytest.raises(ValueError, match="outside"):
            refused()
    ends = _calendar(days={}, start=date.min, end=date.max)
    with pytest.raises(ValueError, match="outside"):
        calendar.business_days_before(date.min, 1, ends)
    with pytest.raises(ValueError, match="outside"):
        calendar.next_business_day(date.max, ends)
    for n in (0, -1, True, 1.0):
        with pytest.raises(ValueError, match="positive"):
            calendar.business_days_before(date(2027, 1, 5), n, _calendar())


def test_a_day_the_office_is_closed_moves_to_the_nearest_business_day():
    ends = _calendar(confirmed=(2026,))
    move = calendar.on_business_day
    assert move(date(2026, 12, 28), "before", ends) == calendar.Deadline(date(2026, 12, 28), False)  # open: it stays
    assert move(date(2026, 12, 30), "before", ends) == calendar.Deadline(date(2026, 12, 28), False)
    assert move(date(2026, 12, 30), "after", ends) == calendar.Deadline(date(2027, 1, 4), True)  # 2027 is unconfirmed
    assert move(date(2027, 1, 16), "after", ends) == calendar.Deadline(date(2027, 1, 16), True)  # a Saturday, but open
    with pytest.raises(ValueError, match="direction"):
        move(date(2026, 12, 30), "keep", ends)


def test_a_registered_day_is_read_back_loaded_and_audited(db, staff):
    admin, _plain = staff
    saved = _save(db, admin, "2027-01-16", kind="open", name=" 臨時 ")
    assert (saved["name"], saved["version"]) == ("臨時", 1)
    assert _page(db, 2027) == {"year": 2027, "entries": [saved], "revision": 1, "confirmed": False, "version": 0}
    assert _page(db, 2026)["entries"] == []
    loaded = calendar.load(db, date(2027, 1, 1), date(2027, 1, 31))
    assert loaded.days == {date(2027, 1, 16): "open"} and loaded.confirmed_years == frozenset()
    changed = _save(db, admin, "2027-01-16", kind="closed", version=1)
    _write(db, "remove", actor=admin, day="2027-01-16", expected_version=changed["version"])
    assert calendar.load(db, date(2027, 1, 1), date(2027, 1, 31)).days == {}
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'office_calendar.%' ORDER BY event_id")]
    assert kinds == ["office_calendar.save", "office_calendar.save", "office_calendar.remove"]
    labels = {homecare_history.kind_label(f"office_calendar.{kind}")
              for kind in ("save", "remove", "confirm_year", "unconfirm_year")}
    assert len(labels) == 4 and "その他の操作" not in labels


def test_the_audit_list_names_the_day_or_the_year(db, staff):
    admin, _plain = staff
    _save(db, admin, "2027-01-01", name="元日")
    _save(db, admin, "2027-01-01", kind="closed", name="年始", version=1)
    _write(db, "remove", actor=admin, day="2027-01-01", expected_version=2)
    _write(db, "confirm-year", actor=admin, year=2027, confirmed=True, expected_version=0, expected_revision=3)
    rows = homecare_history.audit_log(db, kind="office_calendar.")["items"]
    assert [row["summary"] for row in reversed(rows)] == [
        "日付: 2027-01-01", "日付: 2027-01-01 ／ 変更: 種類・名前", "日付: 2027-01-01", "年: 2027年 ／ 変更: 確認済み"]


def test_a_stale_screen_never_overwrites_a_day(db, staff):
    admin, _plain = staff
    _save(db, admin, "2027-01-01")
    for version in (0, 2, None, "1"):
        with pytest.raises(homecare_store.Conflict):
            _save(db, admin, "2027-01-01", kind="closed", version=version)
    with pytest.raises(homecare_store.Conflict):
        _write(db, "remove", actor=admin, day="2027-01-01", expected_version=2)
    _write(db, "remove", actor=admin, day="2027-01-01", expected_version=1)
    with pytest.raises(ValueError, match="not_found"):
        _write(db, "remove", actor=admin, day="2027-01-01", expected_version=2)
    # 消して登録し直しても版は1に戻らない。消す前の画面からは変えられない。
    assert _save(db, admin, "2027-01-01")["version"] == 3
    with pytest.raises(homecare_store.Conflict):
        _save(db, admin, "2027-01-01", kind="closed", version=1)


def test_a_year_is_confirmed_only_against_the_list_that_was_shown(db, staff):
    admin, _plain = staff
    _save(db, admin, "2027-01-01")
    shown = _page(db, 2027)
    _save(db, admin, "2027-01-11")
    body = {"actor": admin, "year": 2027, "confirmed": True, "expected_version": shown["version"]}
    with pytest.raises(homecare_store.Conflict):
        _write(db, "confirm-year", **body, expected_revision=shown["revision"])
    assert _write(db, "confirm-year", **body, expected_revision=2) == {"year": 2027, "confirmed": True, "version": 1}
    assert calendar.load(db, date(2026, 12, 1), date(2027, 1, 31)).confirmed_years == {2027}
    with pytest.raises(homecare_store.Conflict):
        _write(db, "confirm-year", **body, expected_revision=2)
    undone = _write(db, "confirm-year", **{**body, "confirmed": False, "expected_version": 1}, expected_revision=2)
    assert undone == {"year": 2027, "confirmed": False, "version": 2}
    assert calendar.load(db, date(2026, 12, 1), date(2027, 1, 31)).confirmed_years == frozenset()


def test_only_an_administrator_changes_the_calendar(db, staff):
    admin, plain = staff
    _save(db, admin, "2027-01-01")
    refused = (("save", {"values": {"day": "2027-01-02", "kind": "closed", "name": ""}, "expected_version": 0}),
               ("remove", {"day": "2027-01-01", "expected_version": 1}),
               ("confirm-year", {"year": 2027, "confirmed": True, "expected_version": 0, "expected_revision": 1}))
    before = [tuple(row) for row in db.execute("SELECT * FROM audit_events")]
    for op, body in refused:
        with pytest.raises(ValueError, match="admin_required"):
            _write(db, op, actor=plain, **body)
        with pytest.raises(ValueError, match="actor_required"):
            _write(db, op, **body)
    assert [tuple(row) for row in db.execute("SELECT * FROM audit_events")] == before
    assert len(_page(db, 2027)["entries"]) == 1 and not _page(db, 2027)["confirmed"]


@pytest.mark.parametrize("values, fields", [
    ({"day": "2027-02-29", "kind": "closed"}, ["day"]),
    ({"day": "2027-01-01", "kind": "half"}, ["kind"]),
    ({"day": "2027-01-01", "kind": "closed", "name": "あ" * 41}, ["name"]),
    ({"day": "2027-01-01", "kind": "closed", "note": "x"}, ["values"]),
])
def test_a_malformed_day_is_refused_by_field(db, staff, values, fields):
    with pytest.raises(records.InvalidFields) as refusal:
        _write(db, "save", actor=staff[0], values=values, expected_version=0)
    assert refusal.value.fields == fields


@pytest.mark.parametrize("year", [None, "", "0000", "27", "2027-01", "２０２７"])
def test_the_read_needs_a_four_digit_year(db, year):
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.read(db, "office-calendar", {"year": year}, registry=REGISTRY)


def test_a_ledger_before_the_calendar_upgrades_with_its_rows(tmp_path):
    core, pharmacy = REGISTRY.modules[0], homecare_testkit.pharmacy_before_core_coverages(tmp_path)
    entries = homecare_store._compiled_migrations(core.migrations)
    (number,) = [entry[0] for entry in entries if entry[1].endswith("_office_calendar.sql")]
    folder = tmp_path / "before"
    folder.mkdir()
    for _number, name, sql, _digest in entries[:number - 1]:
        (folder / name).write_text(sql, encoding="utf-8")
    path = tmp_path / "homecare.db"
    with contextlib.closing(homecare_store.connect(path, [dataclasses.replace(core, migrations=folder), pharmacy])) as db:
        admin = records.create(db, "staff", {"name": "合成 管理者"}, actor=None, registry=REGISTRY)["staff_id"]
    with contextlib.closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        assert _page(db, 2027)["entries"] == []
        assert _save(db, admin, "2027-01-01")["version"] == 1
