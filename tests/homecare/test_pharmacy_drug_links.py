"""「同じ薬の続き」の結び（#1425）: 結ぶ・外す・権限・版・監査と、年表の1行へのまとめ方 — 完全合成。"""
import pytest

import homecare_api
import homecare_records
import homecare_store
import homecare_testkit
import pharmacy_drug_links as drug_links
import pharmacy_drug_timeline as timeline
import pharmacy_prescriptions as prescriptions
from homecare_testkit import REGISTRY
from rx_testkit import historical, line

CODE_A, CODE_B, CODE_C = "690000021", "690000022", "690000023"
KEY_A, KEY_B, KEY_C = (f"code:mhlw_medicine:{code}" for code in (CODE_A, CODE_B, CODE_C))
NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}


@pytest.fixture
def world(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    actor = homecare_testkit.first_staff(db)["staff_id"]
    pid = homecare_testkit.patient(db, actor)["patient_id"]
    yield db, actor, pid
    db.close()


def _rx(db, actor, pid, issued_on, *lines, **extra):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "lines": list(lines), **extra}, actor=actor)


def _drug(name, code, started_on, *, amount="1", days=14, **fields):
    return line(name, amount=amount, days=days, started_on=started_on, drug_code=code, **fields)


def _switch(db, actor, pid):
    """A brand switch: 合成薬A for two courses, then 合成薬B at a new dose."""
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5mg", CODE_A, "2026-09-15"))
    return _rx(db, actor, pid, "2026-09-29", _drug("合成薬B錠5mg", CODE_B, "2026-09-29", amount="2"))


def _members(db, pid, key):
    """The row the screen showed for ``key``: every drug on the effective prescriptions joined with it."""
    if not isinstance(key, str):
        return []
    joined = drug_links.groups(drug_links.live(db, pid))
    root = joined.get(key, key)
    return [other for other in drug_links._effective_drugs(db, pid) if joined.get(other, other) == root]


def _link(db, actor, pid, a, b, **shown):
    values = {"patient_id": pid, "a": a, "b": b, "a_members": _members(db, pid, a), "b_members": _members(db, pid, b),
              **shown}
    return drug_links.create(db, values, actor=actor, registry=REGISTRY)


def _rows(db, pid):
    return timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31", today="2026-12-24")


def _audit(db):
    return [row["kind"] for row in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.drug-link%' ORDER BY rowid")]


def test_brands_stay_apart_until_joined_and_split_again_when_removed(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    assert sorted(row["name"] for row in _rows(db, pid)["rows"]) == ["合成薬A錠5mg", "合成薬B錠5mg"]
    link = _link(db, actor, pid, KEY_B, KEY_A)
    # Stored in key order, whatever order the screen sent.
    assert (link["a_code"], link["b_code"]) == (CODE_A, CODE_B) and link["created_by"] == actor
    joined = _rows(db, pid)
    (row,) = joined["rows"]
    assert row["name"] == "合成薬B錠5mg" and row["members"] == [KEY_A, KEY_B]
    first, second, third = sorted(row["items"], key=lambda item: item["start"])
    assert first["switched_from"] is None and second["switched_from"] is None
    assert third["switched_from"] == {"key": KEY_A, "name": "合成薬A錠5mg"}
    # The switch is named once and the dose is compared as one drug.
    assert third["comparison"] == "ok" and third["changes"][0] == "薬 合成薬A錠5mg → 合成薬B錠5mg"
    assert any("→" in text and "1日量" in text for text in third["changes"][1:])
    assert not third["added"]
    assert joined["links"] == [{"link_id": link["link_id"], "version": 1, "created_by": actor,
                                "created_at": link["created_at"],
                                "a": {"key": KEY_A, "name": "合成薬A錠5mg", "found": True},
                                "b": {"key": KEY_B, "name": "合成薬B錠5mg", "found": True}}]
    removed = drug_links.remove(db, link["link_id"], link["version"], actor=actor, registry=REGISTRY)
    assert removed["cancelled_by"] == actor and removed["cancelled_at"] is not None and removed["version"] == 2
    after = _rows(db, pid)
    assert len(after["rows"]) == 2 and after["links"] == []
    assert after["history_revision"] != joined["history_revision"]
    assert _audit(db) == ["pharmacy.drug-link.create", "pharmacy.drug-link.remove"]
    assert db.execute("SELECT COUNT(*) FROM pharmacy_drug_links").fetchone()[0] == 1, "removing keeps the row"


def test_a_chain_of_joins_and_a_return_to_the_first_drug_read_as_one_row(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    _rx(db, actor, pid, "2026-10-13", _drug("合成薬C錠5mg", CODE_C, "2026-10-13", amount="2"))
    _rx(db, actor, pid, "2026-10-27", _drug("合成薬A錠5mg", CODE_A, "2026-10-27", amount="2"))
    _link(db, actor, pid, KEY_A, KEY_B)
    _link(db, actor, pid, KEY_C, KEY_B)
    (row,) = _rows(db, pid)["rows"]
    marks = [(item["drug_key"], (item["switched_from"] or {}).get("key"))
             for item in sorted(row["items"], key=lambda item: item["start"])]
    assert marks == [(KEY_A, None), (KEY_A, None), (KEY_B, KEY_A), (KEY_C, KEY_B), (KEY_A, KEY_C)]
    # Already one row through the chain: a third join of the ends is refused.
    with pytest.raises(homecare_store.Conflict, match="drug_already_linked"):
        _link(db, actor, pid, KEY_A, KEY_C)


def test_two_joined_strengths_prescribed_together_are_no_switch(world):
    db, actor, pid = world
    for issued in ("2026-09-01", "2026-09-15"):
        _rx(db, actor, pid, issued, _drug("合成薬A錠5mg", CODE_A, issued),
            _drug("合成薬A錠10mg", CODE_B, issued, rp_no=2))
    _link(db, actor, pid, KEY_A, KEY_B)
    (row,) = _rows(db, pid)["rows"]
    assert len(row["items"]) == 4 and all(item["switched_from"] is None for item in row["items"])


def test_a_twice_joined_pair_and_a_twice_removed_join_are_refused(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    link = _link(db, actor, pid, KEY_A, KEY_B)
    with pytest.raises(homecare_store.Conflict, match="drug_already_linked"):
        _link(db, actor, pid, KEY_B, KEY_A)
    drug_links.remove(db, link["link_id"], 1, actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict, match="already_cancelled"):
        drug_links.remove(db, link["link_id"], 2, actor=actor, registry=REGISTRY)
    again = _link(db, actor, pid, KEY_A, KEY_B)
    assert again["link_id"] != link["link_id"], "a removed pair can be joined again as a new row"


@pytest.mark.parametrize("shown", [None, 0, 2, "1"])
def test_removing_needs_the_version_the_screen_showed(world, shown):
    db, actor, pid = world
    _switch(db, actor, pid)
    link = _link(db, actor, pid, KEY_A, KEY_B)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        drug_links.remove(db, link["link_id"], shown, actor=actor, registry=REGISTRY)
    assert drug_links.get_link(db, link["link_id"])["cancelled_at"] is None


@pytest.mark.parametrize(("a", "b", "field"), [
    (KEY_A, KEY_A, "b"),                        # the same drug
    (KEY_A, KEY_C, "b"),                        # not on any effective prescription of the patient
    ("name:合成薬A錠5mg", KEY_B, "a"),           # a coded drug is never named by its spelling
    (None, KEY_B, "a"), (KEY_A, ["x"], "b"),
])
def test_both_drugs_must_be_on_the_patients_effective_prescriptions(world, a, b, field):
    db, actor, pid = world
    _switch(db, actor, pid)
    with pytest.raises(homecare_records.InvalidFields) as caught:
        _link(db, actor, pid, a, b)
    assert caught.value.fields == [field]
    assert db.execute("SELECT COUNT(*) FROM pharmacy_drug_links").fetchone()[0] == 0


def test_another_patients_drug_cannot_be_joined(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    other = homecare_testkit.patient(db, actor, name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
    _rx(db, actor, other, "2026-09-01", _drug("合成薬C錠5mg", CODE_C, "2026-09-01"))
    with pytest.raises(homecare_records.InvalidFields):
        _link(db, actor, pid, KEY_A, KEY_C)
    with pytest.raises(homecare_records.InvalidFields):
        _link(db, actor, other, KEY_A, KEY_C)


def test_a_join_whose_drug_left_by_correction_stays_listed_and_can_be_removed(world):
    db, actor, pid = world
    rx = _switch(db, actor, pid)
    link = _link(db, actor, pid, KEY_A, KEY_B)
    prescriptions.void(db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"], actor=actor)
    shown = _rows(db, pid)
    assert [(side["key"], side["found"]) for side in (shown["links"][0]["a"], shown["links"][0]["b"])] == [
        (KEY_A, True), (KEY_B, False)]
    assert [row["name"] for row in shown["rows"]] == ["合成薬A錠5mg"]
    drug_links.remove(db, link["link_id"], link["version"], actor=actor, registry=REGISTRY)
    assert _rows(db, pid)["links"] == []


def test_only_a_pharmacist_joins_or_removes(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    clerk = homecare_testkit.staff(db, actor)["staff_id"]
    with pytest.raises(ValueError, match="^pharmacist_required$"):
        _link(db, clerk, pid, KEY_A, KEY_B)
    link = _link(db, actor, pid, KEY_A, KEY_B)
    with pytest.raises(ValueError, match="^pharmacist_required$"):
        drug_links.remove(db, link["link_id"], 1, actor=clerk, registry=REGISTRY)
    assert _audit(db) == ["pharmacy.drug-link.create"]


def test_the_write_route_needs_a_signed_in_session(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    body = {"actor": actor, "patient": str(pid), "a": KEY_A, "b": KEY_B, "a_members": [KEY_A], "b_members": [KEY_B]}
    with pytest.raises(ValueError, match="^auth_required$"):
        homecare_api.write(db, "pharmacy/drug-link.create", body, registry=REGISTRY, allowed=None,
                           actor_context=NORMAL)
    signed = {"staff_id": actor, "resident": True, "auth_method": "session"}
    link = homecare_api.write(db, "pharmacy/drug-link.create", body, registry=REGISTRY, allowed=None,
                              actor_context=signed)["record"]
    removing = {"actor": actor, "id": link["link_id"], "expected_version": link["version"]}
    with pytest.raises(ValueError, match="^auth_required$"):
        homecare_api.write(db, "pharmacy/drug-link.remove", removing, registry=REGISTRY, allowed=None,
                           actor_context=NORMAL)
    removed = homecare_api.write(db, "pharmacy/drug-link.remove", removing, registry=REGISTRY, allowed=None,
                                 actor_context=signed)["record"]
    assert removed["cancelled_at"] is not None


def test_uncoded_legacy_lines_are_joined_by_name(world):
    db, actor, pid = world
    historical(db, {"patient_id": pid, "issued_on": "2026-09-01", "institution": "合成医院",
                    "lines": [{"drug_name": "合成薬A錠5mg", "days": 14, "started_on": "2026-09-01"}]}, actor=actor)
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬B錠5mg", CODE_B, "2026-09-15"))
    link = _link(db, actor, pid, KEY_B, "name:合成薬A錠5mg")
    assert (link["b_name"], link["b_code"]) == ("合成薬A錠5mg", "")
    (row,) = _rows(db, pid)["rows"]
    assert row["members"] == [KEY_B, "name:合成薬A錠5mg"]


def test_a_drug_added_beside_a_joined_one_is_a_new_drug_not_a_switch(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5mg", CODE_A, "2026-09-15"),
        _drug("合成薬A錠10mg", CODE_B, "2026-09-15", rp_no=2))
    _link(db, actor, pid, KEY_A, KEY_B)
    (row,) = _rows(db, pid)["rows"]
    added = next(item for item in row["items"] if item["drug_key"] == KEY_B)
    assert added["switched_from"] is None and added["added"] and added["changes"] == []
    assert all(item["switched_from"] is None for item in row["items"])


def test_a_row_changed_since_it_was_confirmed_is_refused(world):
    """Another device joined B and C while A and B were being confirmed: saving would gather three drugs."""
    db, actor, pid = world
    _switch(db, actor, pid)
    _rx(db, actor, pid, "2026-10-13", _drug("合成薬C錠5mg", CODE_C, "2026-10-13"))
    confirmed = {"a_members": [KEY_A], "b_members": [KEY_B]}
    _link(db, actor, pid, KEY_B, KEY_C)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _link(db, actor, pid, KEY_A, KEY_B, **confirmed)
    for missing in ({"a_members": None}, {"b_members": "x"}):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            _link(db, actor, pid, KEY_A, KEY_B, **missing)
    assert len(drug_links.live(db, pid)) == 1


# --- second review (#1425): a switch is named only when its drug is the one dropped ------------------------------

def test_dropped_joined_drug_is_listed_on_the_prescription_only(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"),
        _drug("合成薬B錠5mg", CODE_B, "2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5mg", CODE_A, "2026-09-15"))
    _link(db, actor, pid, KEY_A, KEY_B)
    data = _rows(db, pid)
    assert data["rows"][0]["items"][-1]["changes"] == []
    missing, = data["prescriptions"][-1]["course_changes"]
    assert missing.startswith("合成薬B錠5mg：今回の処方に記載なし")


def test_two_dropped_drugs_are_listed_separately_from_the_new_drug(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"),
        _drug("合成薬B錠5mg", CODE_B, "2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬C錠5mg", CODE_C, "2026-09-15"))
    _link(db, actor, pid, KEY_A, KEY_B)
    _link(db, actor, pid, KEY_A, KEY_C)
    data = _rows(db, pid)
    (row,) = data["rows"]
    late = next(item for item in row["items"] if item["drug_key"] == KEY_C)
    assert late["switched_from"] is None and late["added"]
    assert late["changes"] == []
    a, b = data["prescriptions"][-1]["course_changes"]
    assert a.startswith("合成薬A錠5mg：今回の処方に記載なし")
    assert b.startswith("合成薬B錠5mg：今回の処方に記載なし")


def test_the_switch_and_its_comparison_name_the_same_earlier_drug(world):
    """A from this source, B from another, then C from this source again: C is compared with A, so it
    switched from A; B is the first of its source and switches from nothing."""
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"))
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-09-15", "institution": "合成クリニック",
                              "lines": [_drug("合成薬B錠5mg", CODE_B, "2026-09-15")]}, actor=actor)
    _rx(db, actor, pid, "2026-09-29", _drug("合成薬C錠5mg", CODE_C, "2026-09-29", amount="2"))
    _link(db, actor, pid, KEY_A, KEY_B)
    _link(db, actor, pid, KEY_B, KEY_C)
    (row,) = _rows(db, pid)["rows"]
    by_key = {item["drug_key"]: item for item in row["items"]}
    assert by_key[KEY_B]["switched_from"] is None
    assert by_key[KEY_C]["switched_from"] == {"key": KEY_A, "name": "合成薬A錠5mg"}
    assert by_key[KEY_C]["changes"][0] == "薬 合成薬A錠5mg → 合成薬C錠5mg"


def test_members_of_another_type_are_refused_as_a_changed_row_not_a_failure(world):
    db, actor, pid = world
    _switch(db, actor, pid)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _link(db, actor, pid, KEY_A, KEY_B, a_members=[KEY_A, 1])


# --- third review (#1425): a change reaches only the line it is about ---------------------------------------------

def test_a_switch_of_one_joined_drug_never_marks_the_one_that_stayed(world):
    """A and B, then A and C, all three joined: only C carries the switch; A stayed the same and is not marked."""
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"),
        _drug("合成薬B錠5mg", CODE_B, "2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5mg", CODE_A, "2026-09-15"),
        _drug("合成薬C錠5mg", CODE_C, "2026-09-15", rp_no=2))
    _link(db, actor, pid, KEY_A, KEY_B)
    _link(db, actor, pid, KEY_B, KEY_C)
    (row,) = _rows(db, pid)["rows"]
    late = {item["drug_key"]: item for item in row["items"] if item["issued_on"] == "2026-09-15"}
    assert late[KEY_A]["changes"] == [] and late[KEY_A]["switched_from"] is None
    assert late[KEY_C]["changes"] == ["薬 合成薬B錠5mg → 合成薬C錠5mg"]
    assert late[KEY_C]["switched_from"] == {"key": KEY_B, "name": "合成薬B錠5mg"}


# --- fifth review (#1425): multi-line switches and dropped preparation names -------------------------------------

def test_switching_a_two_line_drug_marks_every_line_of_the_new_drug(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01",
        _drug("合成薬A錠5mg", CODE_A, "2026-09-01", usage="合成用法朝"),
        _drug("合成薬A錠5mg", CODE_A, "2026-09-01", usage="合成用法夕", rp_no=2))
    _rx(db, actor, pid, "2026-09-15",
        _drug("合成薬B錠5mg", CODE_B, "2026-09-15", usage="合成用法朝"),
        _drug("合成薬B錠5mg", CODE_B, "2026-09-15", usage="合成用法夕", rp_no=2))
    _link(db, actor, pid, KEY_A, KEY_B)
    data = _rows(db, pid)
    (row,) = data["rows"]
    late = [item for item in row["items"] if item["issued_on"] == "2026-09-15"]
    assert len(late) == 2
    assert all(item["switched_from"] == {"key": KEY_A, "name": "合成薬A錠5mg"} for item in late)
    assert all(item["changes"] == ["薬 合成薬A錠5mg → 合成薬B錠5mg"] for item in late)
    assert all(not item["added"] for item in late)
    assert data["prescriptions"][-1]["course_changes"] == []


def test_dropped_group_on_a_switched_course_keeps_the_previous_drug_name(world):
    db, actor, pid = world
    group = {"group_no": 1, "kind": "one_pack", "label": "", "timings": [], "note": "", "positions": [1, 2]}
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, "2026-09-01"),
        _drug("合成薬C錠5mg", CODE_C, "2026-09-01", rp_no=2), prep_groups=[group], mixes=[])
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬B錠5mg", CODE_B, "2026-09-15"),
        _drug("合成薬C錠5mg", CODE_C, "2026-09-15", rp_no=2), prep_groups=[], mixes=[])
    _link(db, actor, pid, KEY_A, KEY_B)
    (group_text,) = _rows(db, pid)["prescriptions"][-1]["course_changes"]
    assert "1行目 合成薬A錠5mg・2行目 合成薬C錠5mg" in group_text
    assert "合成薬B錠5mg" not in group_text


def test_dropped_mix_on_a_switched_course_keeps_the_previous_drug_name(world):
    db, actor, pid = world

    def ointment(name, code, day, rp_no, mix_no=None):
        return line(name, rp_no, form="3", unit="g", mix_no=mix_no, usage="塗布", drug_code=code, started_on=day)

    _rx(db, actor, pid, "2026-09-01", ointment("合成軟膏A", CODE_A, "2026-09-01", 1, 1),
        ointment("合成軟膏C", CODE_C, "2026-09-01", 1, 1),
        prep_groups=[], mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1", "note": ""}])
    _rx(db, actor, pid, "2026-09-15", ointment("合成軟膏B", CODE_B, "2026-09-15", 1),
        ointment("合成軟膏C", CODE_C, "2026-09-15", 2), prep_groups=[], mixes=[])
    _link(db, actor, pid, KEY_A, KEY_B)
    (mix_text,) = _rows(db, pid)["prescriptions"][-1]["course_changes"]
    assert "1行目 合成軟膏A＋2行目 合成軟膏C" in mix_text
    assert "合成軟膏B" not in mix_text
