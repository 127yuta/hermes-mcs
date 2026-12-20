"""Usage presets (#1084 group 2): numbered usages the office keeps, and the candidates a usage field offers.

Fully synthetic: a temporary ledger, made-up staff, patients and drug codes, never a real master or patient.
"""
from datetime import date, timedelta
import json

import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical
import pharmacy_usage
from homecare_records import InvalidFields
from homecare_store import Conflict

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = date(2026, 12, 20)
SEEDED = 22


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def _site_today(monkeypatch):
    """The routes read the site's calendar day: fixed to TODAY, so the synthetic issue dates never age out of the window."""
    import homecare_visits
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY.isoformat())


@pytest.fixture
def presets():
    # Imported here so a missing module fails each test by name instead of the collection.
    import pharmacy_usage_presets
    return pharmacy_usage_presets


def _people(db):
    admin = records.create(db, "staff", {"name": "合成 管理者", "qualifications": []},
                           actor=None, registry=REGISTRY)["staff_id"]

    def one(name, codes):
        return records.create(db, "staff", {"name": name, "qualifications": list(codes)},
                              actor=admin, registry=REGISTRY)["staff_id"]
    return {"admin": admin, "pharmacist": one("合成 薬剤師", ["pharmacy.pharmacist"]),
            "clerk": one("合成 事務", ["core.clerk"]), "other": one("合成 その他", ["core.other"]),
            "none": one("合成 資格なし", [])}


def _patient(db, actor, name="合成 花子"):
    return records.create(db, "patient", {"name": name, "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _prescribe(db, actor, patient, lines, days_ago=1):
    return historical(db, {"patient_id": patient, "issued_on": (TODAY - timedelta(days=days_ago)).isoformat(),
                           "lines": lines}, actor=actor)


def _line(usage, code=None, name="合成薬"):
    line = {"drug_name": name, "usage": usage}
    if code:
        line.update(code_system="demo", drug_code=code)
    return line


def _audits(db, kind):
    return [dict(row) for row in db.execute(
        "SELECT kind, entity_id, actor_staff_id FROM audit_events WHERE kind=? ORDER BY event_id", (kind,))]


def _row(db, number):
    return dict(db.execute("SELECT * FROM pharmacy_usage_presets WHERE number=?", (number,)).fetchone())


VALUES = {"number": 101, "text": "合成 1日2回 朝夕", "reading": "ごうせいあさゆう", "line_kind": "regular",
          "timings": ["morning", "evening"], "per_day": 2, "interval_days": None}


# ---- 0025: the table and its first rows ----

def test_the_first_rows_are_general_usages_valid_as_written_and_made_by_no_one(db, presets):
    rows = [dict(row) for row in db.execute("SELECT * FROM pharmacy_usage_presets ORDER BY number")]
    assert len(rows) == SEEDED
    assert [row["number"] for row in rows] == list(range(1, SEEDED + 1))
    assert [row["sort_order"] for row in rows] == [row["number"] for row in rows]
    assert {row["active"] for row in rows} == {1} and {row["version"] for row in rows} == {1}
    assert {row["created_by"] for row in rows} == {None} and {row["updated_by"] for row in rows} == {None}
    assert all(row["created_at"] > 0 and row["updated_at"] > 0 for row in rows)
    # every first row passes the same check a staff member's create goes through, unchanged
    for row in rows:
        values = {field: row[field] for field in ("number", "text", "reading", "line_kind", "per_day", "interval_days")}
        values["timings"] = json.loads(row["timings"])
        cleaned = presets.clean(values)
        assert cleaned == {**values, "timings": row["timings"]}, row["number"]
    assert _audits(db, "pharmacy.usage-preset.create") == []


def test_the_regular_kind_is_named_naifuku_and_its_key_is_unchanged():
    assert pharmacy_usage.LINE_KINDS["regular"] == "内服"
    assert list(pharmacy_usage.LINE_KINDS) == ["regular", "prn", "topical", "injection", "other"]


# ---- 3.13: who may edit ----

def test_admin_pharmacist_and_clerk_may_edit_but_other_and_unqualified_are_refused(db, presets):
    people = _people(db)
    for offset, who in enumerate(("admin", "pharmacist", "clerk")):
        record = presets.create(db, {**VALUES, "number": 200 + offset}, actor=people[who])
        assert record["created_by"] == people[who] and record["updated_by"] == people[who]
    first = _row(db, 1)
    listed = presets.listing(db, today=TODAY)
    for who in ("other", "none"):
        actor = people[who]
        with pytest.raises(ValueError, match="not_qualified"):
            presets.create(db, {**VALUES, "number": 300}, actor=actor)
        with pytest.raises(ValueError, match="not_qualified"):
            presets.update(db, first["preset_id"], {**VALUES, "number": 1}, expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="not_qualified"):
            presets.remove(db, first["preset_id"], expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="not_qualified"):
            presets.restore(db, first["preset_id"], expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="not_qualified"):
            presets.reorder(db, [item["preset_id"] for item in listed["items"]], listed["digest"], actor=actor)
        with pytest.raises(ValueError, match="not_qualified"):
            presets.import_rows(db, [{"number": 300, "text": "合成", "reading": ""}], "0" * 64, actor=actor)
    assert db.execute("SELECT count(*) FROM pharmacy_usage_presets").fetchone()[0] == SEEDED + 3
    assert _row(db, 1) == first


# ---- create / update / remove / restore ----

def test_create_update_remove_restore_check_versions_and_audit_each_step(db, presets):
    actor = _people(db)["clerk"]
    record = presets.create(db, VALUES, actor=actor)
    assert record["number"] == 101 and record["timings"] == ["evening", "morning"] and record["version"] == 1
    assert record["active"] == 1 and record["sort_order"] == SEEDED + 1, "a new preset goes last"
    assert _audits(db, "pharmacy.usage-preset.create") == [
        {"kind": "pharmacy.usage-preset.create", "entity_id": record["preset_id"], "actor_staff_id": actor}]
    changed = presets.update(db, record["preset_id"], {**VALUES, "text": "合成 1日2回 朝夕食後", "per_day": None},
                             expected_version=1, actor=actor)
    assert changed["text"] == "合成 1日2回 朝夕食後" and changed["per_day"] is None and changed["version"] == 2
    with pytest.raises(Conflict, match="version_conflict"):
        presets.update(db, record["preset_id"], VALUES, expected_version=1, actor=actor)
    removed = presets.remove(db, record["preset_id"], expected_version=2, actor=actor)
    assert removed["active"] == 0 and removed["version"] == 3
    with pytest.raises(Conflict, match="version_conflict"):
        presets.remove(db, record["preset_id"], expected_version=3, actor=actor)
    restored = presets.restore(db, record["preset_id"], expected_version=3, actor=actor)
    assert restored["active"] == 1 and restored["version"] == 4
    with pytest.raises(Conflict, match="version_conflict"):
        presets.restore(db, record["preset_id"], expected_version=4, actor=actor)
    assert len(_audits(db, "pharmacy.usage-preset.update")) == 2, "the restore is audited as an update"
    assert len(_audits(db, "pharmacy.usage-preset.remove")) == 1
    assert db.execute("SELECT count(*) FROM pharmacy_usage_presets").fetchone()[0] == SEEDED + 1, "removing keeps the row"


def test_a_number_taken_by_another_preset_even_a_removed_one_is_refused_as_a_field(db, presets):
    actor = _people(db)["pharmacist"]
    with pytest.raises(InvalidFields) as caught:
        presets.create(db, {**VALUES, "number": 1}, actor=actor)
    assert caught.value.fields == ["number"]
    second = _row(db, 2)
    presets.remove(db, second["preset_id"], expected_version=1, actor=actor)
    with pytest.raises(InvalidFields) as caught:
        presets.create(db, {**VALUES, "number": 2}, actor=actor)
    assert caught.value.fields == ["number"]
    record = presets.create(db, VALUES, actor=actor)
    with pytest.raises(InvalidFields) as caught:
        presets.update(db, record["preset_id"], {**VALUES, "number": 3}, expected_version=1, actor=actor)
    assert caught.value.fields == ["number"]
    # keeping its own number is not a clash
    assert presets.update(db, record["preset_id"], VALUES, expected_version=1, actor=actor)["version"] == 2
    assert _audits(db, "pharmacy.usage-preset.create") == [
        {"kind": "pharmacy.usage-preset.create", "entity_id": record["preset_id"], "actor_staff_id": actor}]


@pytest.mark.parametrize("change, field", [
    ({"number": 0}, "number"), ({"number": 1000}, "number"), ({"number": "5"}, "number"), ({"number": True}, "number"),
    ({"text": " "}, "text"), ({"text": "合" * 101}, "text"), ({"reading": "あ" * 41}, "reading"),
    ({"line_kind": "daily"}, "line_kind"), ({"timings": ["dawn"]}, "timings"), ({"timings": "morning"}, "timings"),
    ({"per_day": 25}, "per_day"), ({"interval_days": 32}, "interval_days")])
def test_bad_fields_are_named(db, presets, change, field):
    with pytest.raises(InvalidFields) as caught:
        presets.create(db, {**VALUES, **change}, actor=_people(db)["clerk"])
    assert caught.value.fields == [field]


# ---- the list and its order ----

def test_listing_puts_active_first_in_order_and_counts_ninety_days_of_use(db, presets):
    people = _people(db)
    actor = people["pharmacist"]
    patient = _patient(db, actor)
    _prescribe(db, actor, patient, [_line("1日3回 毎食後"), _line("1日3回毎食後")], days_ago=5)
    _prescribe(db, actor, patient, [_line("１日３回　毎食後")], days_ago=89)
    _prescribe(db, actor, patient, [_line("1日3回 毎食後")], days_ago=90)  # today and the 89 days before are the 90 days
    _prescribe(db, actor, patient, [_line("1日3回 毎食後")], days_ago=91)  # outside the 90 days
    voided = _prescribe(db, actor, patient, [_line("1日3回 毎食後")], days_ago=2)
    prescriptions.void(db, voided["prescription_id"], "entry_error", "合成", expected_version=voided["version"],
                       actor=actor)
    third = _row(db, 3)
    presets.remove(db, third["preset_id"], expected_version=1, actor=people["clerk"])
    listed = presets.listing(db, today=TODAY)
    items = listed["items"]
    assert len(items) == SEEDED and items[-1]["number"] == 3 and items[-1]["active"] == 0, "removed rows stay, last"
    assert [item["sort_order"] for item in items[:-1]] == sorted(item["sort_order"] for item in items[:-1])
    by_number = {item["number"]: item for item in items}
    assert by_number[9]["use_count"] == 2, "spacing and full-width forms are one usage; one count per prescription"
    assert by_number[1]["use_count"] == 0
    assert by_number[3]["updated_by_name"] == "合成 事務" and by_number[1]["updated_by_name"] is None
    assert set(items[0]) == {"preset_id", "number", "text", "reading", "line_kind", "timings", "per_day",
                             "interval_days", "sort_order", "active", "version", "use_count", "updated_at",
                             "updated_by_name"}
    assert isinstance(items[0]["timings"], list)
    assert len(listed["digest"]) == 64 and listed["digest"] == presets.listing(db, today=TODAY)["digest"]


def test_reorder_checks_the_digest_takes_exactly_the_active_rows_and_audits_once(db, presets):
    people = _people(db)
    actor = people["clerk"]
    presets.remove(db, _row(db, 22)["preset_id"], expected_version=1, actor=actor)
    listed = presets.listing(db, today=TODAY)
    active = [item["preset_id"] for item in listed["items"] if item["active"]]
    wanted = [active[1], active[0], *active[2:]]
    for bad in (active[:-1], [*active, active[0]], [*active, _row(db, 22)["preset_id"]], "1,2"):
        with pytest.raises(InvalidFields) as caught:
            presets.reorder(db, bad, listed["digest"], actor=actor)
        assert caught.value.fields == ["ids"]
    with pytest.raises(Conflict, match="version_conflict"):
        presets.reorder(db, wanted, "0" * 64, actor=actor)
    after = presets.reorder(db, wanted, listed["digest"], actor=actor)
    assert [item["preset_id"] for item in after["items"] if item["active"]] == wanted
    assert after["digest"] != listed["digest"]
    assert _audits(db, "pharmacy.usage-preset.reorder") == [
        {"kind": "pharmacy.usage-preset.reorder", "entity_id": 0, "actor_staff_id": actor}]
    # the list the screen showed is now stale: a second reorder from it is refused
    with pytest.raises(Conflict, match="version_conflict"):
        presets.reorder(db, active, listed["digest"], actor=actor)
    # an edit elsewhere also changes the digest
    current = presets.listing(db, today=TODAY)
    presets.update(db, _row(db, 5)["preset_id"], {**VALUES, "number": 5}, expected_version=1, actor=actor)
    with pytest.raises(Conflict, match="version_conflict"):
        presets.reorder(db, wanted, current["digest"], actor=actor)


# ---- candidates for a usage field ----

def _texts(result):
    return [item["text"] for item in result["items"]]


def test_candidates_put_the_patients_previous_then_frequent_then_number_order_without_repeats(db, presets):
    actor = _people(db)["pharmacist"]
    patient, other = _patient(db, actor), _patient(db, actor, "合成 次郎")
    # the office often uses 7 (three prescriptions), then 4 (two); another patient's lines count too
    for _ in range(3):
        _prescribe(db, actor, other, [_line("1日2回 朝夕食後")], days_ago=10)
    for _ in range(2):
        _prescribe(db, actor, other, [_line("1日1回 就寝前")], days_ago=10)
    # this patient's last prescription: the drug D1 was taken 夕食後, the second rp is a free text
    _prescribe(db, actor, patient, [_line("合成の古い用法", code="D1")], days_ago=60)
    _prescribe(db, actor, patient, [_line("1日1回 夕食後", code="D1"), _line("合成 1日1回 昼 食直後", code="D2")],
               days_ago=30)
    result = presets.candidates(db, "", patient_id=patient, code_system="demo", drug_code="D1", rp_index=2,
                                today=TODAY)
    items = result["items"]
    assert [(item["text"], item["source"]) for item in items[:4]] == [
        ("1日1回 夕食後", "previous"), ("合成 1日1回 昼 食直後", "previous"),
        ("1日2回 朝夕食後", "frequent"), ("1日1回 就寝前", "frequent")]
    assert items[0]["preset_id"] == _row(db, 3)["preset_id"] and items[0]["number"] == 3, "a preset's text keeps its row"
    assert items[1]["preset_id"] is None and items[1]["number"] is None, "a usage only the previous one had"
    # the rest follow the number order, and nothing already shown comes again
    rest = [item["number"] for item in items[4:]]
    assert rest == sorted(rest) and not {3, 4, 7} & set(rest)
    assert {item["source"] for item in items[4:]} == {"preset"}
    assert len(items) == 20 and result["more"] == SEEDED + 1 - 20
    assert set(items[0]) == {"preset_id", "number", "text", "line_kind", "timings", "per_day", "interval_days", "source"}
    # without the patient's context only the office order is left
    plain = presets.candidates(db, "", today=TODAY)
    assert [(item["number"], item["source"]) for item in plain["items"][:4]] == [
        (7, "frequent"), (4, "frequent"), (3, "frequent"), (1, "preset")]
    assert plain["more"] == SEEDED - 20


def test_candidates_fill_a_missing_breakdown_from_the_reading_rules(db, presets):
    actor = _people(db)["pharmacist"]
    patient = _patient(db, actor)
    _prescribe(db, actor, patient, [_line("合成 1日2回 朝夕食後に", code="D1")], days_ago=3)
    item = presets.candidates(db, "", patient_id=patient, code_system="demo", drug_code="D1", today=TODAY)["items"][0]
    read = pharmacy_usage.read("", "合成 1日2回 朝夕食後に")
    assert item["source"] == "previous" and item["preset_id"] is None
    assert (item["line_kind"], item["timings"], item["per_day"], item["interval_days"]) == (
        read["line_kind"], sorted(read["timings"]), read["per_day"], read["interval_days"])
    assert item["line_kind"] == "regular" and item["per_day"] == 2


def test_candidates_match_a_number_kana_reading_or_part_of_the_text(db, presets):
    actor = _people(db)["clerk"]
    presets.remove(db, _row(db, 17)["preset_id"], expected_version=1, actor=actor)
    assert [item["number"] for item in presets.candidates(db, "12", today=TODAY)["items"]] == [12]
    assert [item["number"] for item in presets.candidates(db, "１２", today=TODAY)["items"]] == [12]
    assert presets.candidates(db, "17", today=TODAY)["items"] == [], "a removed preset is not offered"
    # kana is the head of the reading, in hiragana or katakana
    assert [item["number"] for item in presets.candidates(db, "ちょう", today=TODAY)["items"]] == [1, 6, 7, 8, 20]
    assert [item["number"] for item in presets.candidates(db, "チョウユウ", today=TODAY)["items"]] == [7, 8]
    assert presets.candidates(db, "しょくご", today=TODAY)["items"] == [], "only the head of the reading"
    # anything else is a part of the text, spacing and width folded
    assert [item["number"] for item in presets.candidates(db, "毎食", today=TODAY)["items"]] == [9, 10, 11, 13]
    assert [item["number"] for item in presets.candidates(db, "朝夕食後", today=TODAY)["items"]] == [7]
    assert [item["number"] for item in presets.candidates(db, "1日2回朝夕", today=TODAY)["items"]] == [7, 8]
    with pytest.raises(ValueError, match="bad_request"):
        presets.candidates(db, "合" * 101, today=TODAY)


def test_a_number_finds_its_preset_even_when_another_number_has_the_same_text(db, presets):
    """Matching comes before folding repeated texts, so the asked number is never hidden behind an earlier one."""
    actor = _people(db)["clerk"]
    for number in (501, 502):
        presets.create(db, {"number": number, "text": "合成 同じ書き方の用法"}, actor=actor)
    assert [item["number"] for item in presets.candidates(db, "502", today=TODAY)["items"]] == [502]
    assert [item["number"] for item in presets.candidates(db, "同じ書き方", today=TODAY)["items"]] == [501], "one text is offered once"


def test_an_explicit_number_uses_the_current_breakdown_even_when_the_patient_used_the_same_text(db, presets):
    actor = _people(db)["pharmacist"]
    patient = _patient(db, actor)
    original = dict(VALUES, text="合成 共通用法", timings=["morning"], per_day=1)
    row = presets.create(db, original, actor=actor)
    _prescribe(db, actor, patient, [dict(_line(original["text"], code="D1"), line_kind="regular",
                                        timings=["morning"], per_day=1)])
    current = presets.update(db, row["preset_id"], dict(original, timings=["evening"], per_day=2),
                             expected_version=row["version"], actor=actor)

    def choices(query):
        params = {"q": query, "patient_id": str(patient), "code_system": "demo", "drug_code": "D1", "rp_index": "1"}
        return pharmacy_api.read(db, "usage-candidates", params, registry=REGISTRY)["items"]

    for query in ("101", "１０１"):
        selected, = choices(query)
        assert selected["preset_id"] == row["preset_id"] and selected["source"] != "previous"
        assert selected["timings"] == ["evening"] and selected["per_day"] == 2
    for query in ("", "共通", "ごうせい"):
        previous = choices(query)[0]
        assert previous["source"] == "previous" and previous["timings"] == ["morning"] and previous["per_day"] == 1
    presets.remove(db, row["preset_id"], expected_version=current["version"], actor=actor)
    assert choices("101") == [] and choices("")[0]["number"] is None


def test_the_frequent_order_is_kept_for_five_minutes(db, presets, monkeypatch):
    actor = _people(db)["pharmacist"]
    patient = _patient(db, actor)
    clock = [1000.0]
    monkeypatch.setattr(presets, "_clock", lambda: clock[0])
    _prescribe(db, actor, patient, [_line("1日1回 起床時")])
    assert _texts(presets.candidates(db, "", today=TODAY))[0] == "1日1回 起床時"
    for _ in range(2):
        _prescribe(db, actor, patient, [_line("疼痛時")])
    assert _texts(presets.candidates(db, "", today=TODAY))[:2] == ["1日1回 起床時", "1日1回 朝食後"]
    clock[0] += 301
    assert _texts(presets.candidates(db, "", today=TODAY))[:2] == ["疼痛時", "1日1回 起床時"]


# ---- CSV import ----

def test_preview_reads_number_usage_reading_and_marks_each_bad_line_without_saving(db, presets):
    lines = ["番号,用法,読み", "101,合成 1日1回 朝,ごうせいあさ", "", "0,合成,", "102", "103, ,", "101,合成 重複,",
             "1,1日1回 朝食後（上書き）,ちょうしょくご", "104,\"合成, 区切りを含む\",ごうせい"]
    before = [dict(row) for row in db.execute("SELECT * FROM pharmacy_usage_presets ORDER BY preset_id")]
    preview = presets.preview(db, lines)
    rows = {row["line"]: row for row in preview["rows"]}
    assert set(rows) == {2, 4, 5, 6, 7, 8, 9}, "the heading and blank lines are skipped but keep their numbers"
    assert rows[2] == {"line": 2, "number": 101, "text": "合成 1日1回 朝", "reading": "ごうせいあさ", "existing": False}
    assert rows[4]["error"] == "number" and rows[5]["error"] == "columns" and rows[6]["error"] == "text"
    assert rows[7]["error"] == "duplicate"
    assert rows[8]["existing"] is True and "error" not in rows[8], "a used number is an overwrite"
    assert rows[9]["text"] == "合成, 区切りを含む"
    assert len(preview["digest"]) == 64 and preview["digest"] == presets.preview(db, lines)["digest"]
    assert [dict(row) for row in db.execute("SELECT * FROM pharmacy_usage_presets ORDER BY preset_id")] == before


@pytest.mark.parametrize("lines", [["1,合成"] * 501, ["1," + "合" * 100], "1,合成", [1], None])
def test_preview_refuses_more_than_500_lines_and_bad_shapes(db, presets, lines):
    with pytest.raises(InvalidFields):
        presets.preview(db, lines)


@pytest.mark.parametrize("field, value", [
    ("text", "\x00合成"), ("text", "合成\ud800"), ("reading", "ご\x00う"), ("reading", "\udfff"),
])
def test_unwritable_text_is_refused_before_preview_or_save(db, presets, field, value):
    actor = _people(db)["clerk"]
    row = presets.create(db, VALUES, actor=actor)
    bad = {**VALUES, field: value}
    with pytest.raises(InvalidFields) as error:
        presets.update(db, row["preset_id"], bad, expected_version=row["version"], actor=actor)
    assert error.value.fields == [field] and presets.get(db, row["preset_id"]) == row
    preview = presets.preview(db, [f"101,{bad['text']},{bad['reading']}", "102,合成𠮷"])
    assert preview["rows"][0]["error"] == field
    json.dumps(preview, ensure_ascii=False).encode("utf-8")
    with pytest.raises(InvalidFields) as invalid:
        presets.import_rows(db, [bad], preview["digest"], actor=actor)
    assert invalid.value.fields == ["rows"]
    result = presets.import_rows(db, preview["rows"][1:], preview["digest"], actor=actor)
    assert result == {"created": 1, "updated": 0, "unchanged": 0}
    assert _row(db, 102)["text"] == "合成𠮷"


def test_import_writes_once_audits_each_row_and_overwrites_a_used_number(db, presets):
    actor = _people(db)["pharmacist"]
    lines = ["101,合成 1日1回 朝食後,ごうせい", "1,1日1回 朝食後（合成）,ちょうしょくご", "2,1日1回 昼食後,ちゅうしょくご"]
    preview = presets.preview(db, lines)
    rows = [{key: row[key] for key in ("number", "text", "reading")} for row in preview["rows"]]
    with pytest.raises(Conflict, match="version_conflict"):
        presets.import_rows(db, rows[:2], preview["digest"], actor=actor)
    # a preset changed after the review: the whole import is refused
    presets.update(db, _row(db, 5)["preset_id"], {**VALUES, "number": 5}, expected_version=1, actor=actor)
    with pytest.raises(Conflict, match="version_conflict"):
        presets.import_rows(db, rows, preview["digest"], actor=actor)
    assert _audits(db, "pharmacy.usage-preset.create") == []
    preview = presets.preview(db, lines)
    result = presets.import_rows(db, rows, preview["digest"], actor=actor)
    assert result == {"created": 1, "updated": 1, "unchanged": 1}
    created = _row(db, 101)
    assert created["created_by"] == actor and created["line_kind"] == "regular" and created["per_day"] == 1
    assert created["timings"] == '["morning"]', "the breakdown is read from the text"
    first = _row(db, 1)
    assert first["text"] == "1日1回 朝食後（合成）" and first["version"] == 2 and first["updated_by"] == actor
    assert _row(db, 2)["version"] == 1, "an identical row is left as it was"
    assert _audits(db, "pharmacy.usage-preset.create") == [
        {"kind": "pharmacy.usage-preset.create", "entity_id": created["preset_id"], "actor_staff_id": actor}]
    assert [row["entity_id"] for row in _audits(db, "pharmacy.usage-preset.update")] == [
        _row(db, 5)["preset_id"], first["preset_id"]]


def test_import_refuses_bad_rows_before_the_digest(db, presets):
    actor = _people(db)["clerk"]
    for rows in ([{"number": 0, "text": "合成", "reading": ""}], [{"number": 101, "text": "合成"}] * 2,
                 [{"number": 101, "text": "合成", "reading": ""}] * 501, "101,合成", [["101", "合成"]]):
        with pytest.raises(InvalidFields) as caught:
            presets.import_rows(db, rows, "0" * 64, actor=actor)
        assert caught.value.fields == ["rows"]


# ---- routes ----

def test_routes_read_and_write_through_the_same_checks(db, presets):
    people = _people(db)
    assert pharmacy_api.READS["usage-presets"]["actor"] == "none"
    assert pharmacy_api.READS["usage-candidates"]["actor"] == "none"
    for op in ("usage-preset.create", "usage-preset.update", "usage-preset.remove", "usage-preset.restore",
               "usage-preset.reorder", "usage-preset.import"):
        assert pharmacy_api.WRITES[op]["actor"] == "required" and pharmacy_api.WRITES[op]["transactional"]
    assert pharmacy_api.WRITES["usage-preset.preview"]["actor"] == "none"
    assert pharmacy_api.WRITES["usage-preset.preview"]["transactional"] is False
    assert pharmacy_api.WRITES["usage-preset.preview"]["idempotent"] is True

    def write(op, body, actor=people["clerk"]):
        return pharmacy_api.write(db, op, body, actor=actor, registry=REGISTRY)
    record = write("usage-preset.create", VALUES)["record"]
    with pytest.raises(ValueError, match="not_qualified"):
        write("usage-preset.create", {**VALUES, "number": 102}, actor=people["other"])
    record = write("usage-preset.update", {"id": record["preset_id"], "expected_version": 1, **VALUES,
                                           "text": "合成 変更"})["record"]
    record = write("usage-preset.remove", {"id": record["preset_id"], "expected_version": 2})["record"]
    record = write("usage-preset.restore", {"id": record["preset_id"], "expected_version": 3})["record"]
    assert record["active"] == 1 and record["version"] == 4
    listed = pharmacy_api.read(db, "usage-presets", {}, registry=REGISTRY)
    ids = [item["preset_id"] for item in listed["items"]]
    reordered = write("usage-preset.reorder", {"ids": ids[::-1], "digest": listed["digest"]})["record"]
    assert [item["preset_id"] for item in reordered["items"]] == ids[::-1]
    preview = write("usage-preset.preview", {"lines": ["102,合成 追加,"]}, actor=None)
    assert [row["number"] for row in preview["rows"]] == [102]
    imported = write("usage-preset.import", {"rows": [{"number": 102, "text": "合成 追加", "reading": ""}],
                                             "digest": preview["digest"]})
    assert imported["record"] == {"created": 1, "updated": 0, "unchanged": 0}
    found = pharmacy_api.read(db, "usage-candidates", {"q": "102"}, registry=REGISTRY)
    assert [item["text"] for item in found["items"]] == ["合成 追加"] and found["more"] == 0
    patient = _patient(db, people["pharmacist"])
    _prescribe(db, people["pharmacist"], patient, [_line("合成 前回の用法", code="D1")])
    found = pharmacy_api.read(db, "usage-candidates", {"q": "", "patient_id": str(patient), "code_system": "demo",
                                                       "drug_code": "D1", "rp_index": "1"}, registry=REGISTRY)
    assert found["items"][0] == {**found["items"][0], "text": "合成 前回の用法", "source": "previous"}
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, "usage-candidates", {"q": "", "rp_index": "x"}, registry=REGISTRY)


def test_master_candidates_do_not_replace_a_local_number(db, presets):
    import local_chat_homecare

    route = "usage-candidates"
    plain = pharmacy_api.read(db, route, {"q": "1"}, registry=REGISTRY)
    params = local_chat_homecare._read_params("pharmacy/usage-candidates", "q=1&master=1")
    both = pharmacy_api.read(db, route, params, registry=REGISTRY)
    official = both.pop("master")
    assert both == {"items": [{"number": 1, "text": "1日1回 朝食後", "reading": "ちょうしょくご"}], "more": 0}
    assert plain["items"][0]["number"] == 1 and plain["items"][0]["line_kind"] == "regular"
    assert official["edition"] == "20251101" and len(official["items"]) == 12
    params["q"] = "1050W10000000000"
    result = pharmacy_api.read(db, route, params, registry=REGISTRY)
    assert not result["items"]
    assert result["master"]["items"][0]["name"] == "必要時　服用"
    assert result["master"]["items"][0]["condition"]
    params = local_chat_homecare._read_params("pharmacy/usage-candidates", "q=101&master=1&form=2")
    assert pharmacy_api.read(db, route, params, registry=REGISTRY)["master"]["items"] == []
    for invalid in ({"form": "1"}, {"form": "7", "master": "1"}, {"form": [], "master": "1"}):
        with pytest.raises(ValueError, match="bad_request"):
            pharmacy_api.read(db, route, invalid, registry=REGISTRY)
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, route, {"q": "1", "master": "2"}, registry=REGISTRY)


def test_candidates_leave_out_the_prescription_being_corrected(db, presets):
    """Correcting a prescription never offers its own usage as the patient's previous one."""
    actor = _people(db)["pharmacist"]
    patient = _patient(db, actor)
    _prescribe(db, actor, patient, [_line("合成 前の処方の用法", code="D1")], days_ago=30)
    current = _prescribe(db, actor, patient, [_line("合成 直している処方の用法", code="D1")])["prescription_id"]
    params = {"q": "", "patient_id": str(patient), "code_system": "demo", "drug_code": "D1", "rp_index": "1"}
    texts = [item["text"] for item in pharmacy_api.read(db, "usage-candidates", params, registry=REGISTRY)["items"]
             if item["source"] == "previous"]
    assert texts == ["合成 直している処方の用法"]
    found = pharmacy_api.read(db, "usage-candidates", {**params, "exclude_id": str(current)}, registry=REGISTRY)
    assert [item["text"] for item in found["items"] if item["source"] == "previous"] == ["合成 前の処方の用法"]


def test_usage_candidates_take_only_the_fields_of_a_usage_lookup():
    """The old six fields still work, and the official master is opt-in."""
    import local_chat_homecare
    query = "q=4&patient_id=1&code_system=demo&drug_code=D1&rp_index=1&exclude_id=7"
    assert local_chat_homecare._read_params("pharmacy/usage-candidates", query)["exclude_id"] == "7"
    assert local_chat_homecare._read_params("pharmacy/usage-candidates", query + "&master=1")["master"] == "1"
    with pytest.raises(ValueError):
        local_chat_homecare._read_params("pharmacy/usage-candidates", query + "&mystery=a")


def test_a_prescription_dated_after_today_is_neither_used_nor_previous(db, presets):
    """A future issue date is an entry still to come: it counts toward no usage and is no one's previous."""
    actor = _people(db)["pharmacist"]
    patient = _patient(db, actor)
    _prescribe(db, actor, patient, [_line("合成 前の処方の用法", code="D1")], days_ago=10)
    _prescribe(db, actor, patient, [_line("1日3回 毎食後", code="D1")], days_ago=-3)
    by_number = {item["number"]: item for item in presets.listing(db, today=TODAY)["items"]}
    assert by_number[9]["use_count"] == 0, "a prescription dated after today is not counted"
    found = presets.candidates(db, "", patient_id=patient, code_system="demo", drug_code="D1", rp_index=1, today=TODAY)
    assert [item["text"] for item in found["items"] if item["source"] == "previous"] == ["合成 前の処方の用法"]


def test_preview_refuses_a_line_whose_quote_is_never_closed(db, presets):
    rows = {row["line"]: row for row in presets.preview(db, ['101,"合成用法', '102,"合成, 用法"'])["rows"]}
    assert rows[1]["error"] == "columns", "an unclosed quote is not read as two fields"
    assert rows[2]["text"] == "合成, 用法" and "error" not in rows[2]
