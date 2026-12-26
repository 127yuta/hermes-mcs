"""Raw JSON identity types cannot alias an integer clinical association."""
import json

import pytest

from project_metadata_contract import ARTIFACT_KIND, clinical_definition_fingerprint, normalize_rows
from project_metadata_view import get_project_metadata
from registered_data import registered_data
from test_patient_context_view import context_db
from test_registered_clinical_read_model import DEFINITION, VALUE, _clinical, _metadata

__all__ = ["context_db"]


def _payload(store, artifact_id):
    return json.loads(store.db.execute(
        "SELECT content FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()[0])


def _seed(store, monkeypatch, *, karte=10, item=55):
    _clinical(store, monkeypatch)
    with store.db:
        store.db.execute("UPDATE patients SET karte_id=? WHERE project_id=1", (karte,))
    definition = {"lab_test_item": {**DEFINITION["lab_test_item"], "id": item}}
    pin = _metadata(store, "observation_items", [definition])
    value = _metadata(store, "observation_values", [VALUE], item_id=item,
                      definition=definition, pin=pin)
    # Existing helper intentionally fixes entity10; raw fixture identity for bool canary is1.
    for aid in (pin, value):
        payload = _payload(store, aid)
        payload["entity_id"] = karte
        with store.db:
            store.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                             (json.dumps(payload), aid))
    return pin, value, definition


@pytest.mark.parametrize("field,bad,karte,item", [
    ("item_id", True, 10, 1), ("item_id", 55.0, 10, 55),
    ("entity_id", True, 1, 55), ("entity_id", 10.0, 10, 55),
], ids=["bool-item", "float-item", "bool-entity", "float-entity"])
def test_invalid_identity_cannot_replace_integer_record(context_db, monkeypatch, field, bad, karte, item):
    store = context_db
    pin, value, _ = _seed(store, monkeypatch, karte=karte, item=item)
    invalid = _payload(store, value)
    invalid.update({field: bad, "rows": [], "attempted_at": 101})
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    result = get_project_metadata(store.db, 1, "observation_values", item_id=item, now=110)
    assert result["state"] == "complete" and result["current_known"] is True
    assert result["rows"] == [{"observation_issued_at": VALUE["observation_issued_at"],
                                "scalar": 23, "max": None, "min": None, "left": None, "right": None}]
    assert result["definition_binding"] == "current"
    assert result["definition_source_artifact_id"] == pin
    assert result["attempted_at"] == 100
    projected = registered_data(store.db, "detail", 1, None)
    assert projected is not None
    values = [r for r in projected["records"] if r["dataset"] == "observation_values"]
    assert len(values) == 1 and values[0]["item_id"] == item
    assert values[0]["rows"][0]["scalar"] == 23
    assert values[0]["definition_source_artifact_id"] == pin


@pytest.mark.parametrize("bad,karte", [(True, 1), (10.0, 10)], ids=["bool-entity", "float-entity"])
def test_invalid_definition_identity_cannot_advance_pinned_generation(context_db, monkeypatch, bad, karte):
    store = context_db
    pin, _, _ = _seed(store, monkeypatch, karte=karte)
    invalid = _payload(store, pin)
    invalid.update(entity_id=bad, attempted_at=101)
    invalid["rows"][0]["lab_test_item"]["unit"] = "synthetic-poison-unit"
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    result = get_project_metadata(store.db, 1, "observation_values", item_id=55, now=110)
    _result_rows = result["rows"]
    assert isinstance(_result_rows, list) and _result_rows
    _result_row = _result_rows[0]
    assert isinstance(_result_row, dict)
    _result_definition = result["definition"]
    assert isinstance(_result_definition, dict)
    _result_lab = _result_definition["lab_test_item"]
    assert isinstance(_result_lab, dict)
    assert result["state"] == "complete" and result["current_known"] is True
    assert result["definition_binding"] == "current"
    assert result["definition_source_artifact_id"] == pin
    assert _result_row["scalar"] == 23
    assert _result_lab["unit"] == "架空単位"



@pytest.mark.parametrize("bad,karte", [(True, 1), (10.0, 10)], ids=["bool-old-pin", "float-old-pin"])
def test_invalid_old_pin_identity_is_not_resurrected_by_equal_fingerprint(context_db, monkeypatch, bad, karte):
    store = context_db
    pin, value, definition = _seed(store, monkeypatch, karte=karte)
    latest = _payload(store, pin)
    latest["attempted_at"] = 101
    store.artifact_add(ARTIFACT_KIND, json.dumps(latest), project_id=1)
    invalid = _payload(store, pin)
    invalid["entity_id"] = bad
    payload = _payload(store, value)
    # Canonical helper is used only to seed a valid fingerprint, never to derive expected output.
    payload["definition_fingerprint"] = clinical_definition_fingerprint(
        karte, {55: normalize_rows("observation_items", [definition])[0]})
    with store.db:
        for aid, raw in ((pin, invalid), (value, payload)):
            store.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(raw), aid))
    result = get_project_metadata(store.db, 1, "observation_values", item_id=55, now=110)
    assert result["state"] == "unknown" and result["reason"] == "artifact_invalid"
    assert result["current_known"] is False and result["historical"] is False
    assert result["rows"] == [] and result["definition"] is None


@pytest.mark.parametrize("corruption", [{"contract": "invalid"}, {"rows": "invalid"}], ids=["contract", "rows"])
def test_malformed_same_integer_identity_stays_unknown_without_resurrection(context_db, monkeypatch, corruption):
    store = context_db
    _, value, _ = _seed(store, monkeypatch)
    invalid = _payload(store, value)
    invalid.update(corruption)
    invalid["attempted_at"] = 101
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    result = get_project_metadata(store.db, 1, "observation_values", item_id=55, now=110)
    assert result["state"] == "unknown" and result["reason"] == "artifact_invalid"
    assert result["current_known"] is False and result["historical"] is False
    assert result["rows"] == [] and result["definition"] is None
    projected = registered_data(store.db, "detail", 1, None)
    assert projected is not None
    row = next(r for r in projected["records"] if r["dataset"] == "observation_values")
    assert row["state"] == "unknown" and row["rows"] == []


@pytest.mark.parametrize("bad,karte", [(True, 1), (10.0, 10)], ids=["bool-entity", "float-entity"])
def test_invalid_entity_distinct_item_does_not_create_phantom_target(context_db, monkeypatch, bad, karte):
    store = context_db
    _, value, _ = _seed(store, monkeypatch, karte=karte)
    invalid = _payload(store, value)
    invalid.update(entity_id=bad, item_id=999, rows=[], attempted_at=101)
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    projected = registered_data(store.db, "detail", 1, None)
    assert projected is not None
    assert projected["total"] == 3 and projected["truncated"] is False
    assert [(r["dataset"], r["item_id"]) for r in projected["records"]] == [
        ("medication_periods", None), ("observation_items", None), ("observation_values", 55)]
    assert projected["records"][2]["rows"][0]["scalar"] == 23


@pytest.mark.parametrize("missing", [True, False], ids=["missing-item", "explicit-null-item"])
def test_definition_without_item_identity_remains_compatible(context_db, monkeypatch, missing):
    store = context_db
    pin, _, _ = _seed(store, monkeypatch)
    payload = _payload(store, pin)
    if missing:
        payload.pop("item_id")
    else:
        payload["item_id"] = None
    with store.db:
        store.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(payload), pin))
    definition = get_project_metadata(store.db, 1, "observation_items", now=110)
    _definition_rows = definition["rows"]
    assert isinstance(_definition_rows, list) and _definition_rows
    _definition_row = _definition_rows[0]
    assert isinstance(_definition_row, dict)
    _definition_lab = _definition_row["lab_test_item"]
    assert isinstance(_definition_lab, dict)
    assert definition["state"] == "complete" and definition["current_known"] is True
    assert len(_definition_rows) == 1 and _definition_lab["id"] == 55
    assert _definition_lab["unit"] == "架空単位"
    value = get_project_metadata(store.db, 1, "observation_values", item_id=55, now=110)
    _value_rows = value["rows"]
    assert isinstance(_value_rows, list) and _value_rows
    _value_row = _value_rows[0]
    assert isinstance(_value_row, dict)
    assert value["state"] == "complete" and value["definition_binding"] == "current"
    assert value["definition_source_artifact_id"] == pin and _value_row["scalar"] == 23



@pytest.mark.parametrize("bad_item", [55, False], ids=["nonnull-integer-item", "nonnull-bool-item"])
def test_nonnull_definition_item_cannot_advance_current_generation(context_db, monkeypatch, bad_item):
    store = context_db
    pin, _, _ = _seed(store, monkeypatch)
    invalid = _payload(store, pin)
    invalid.update(item_id=bad_item, attempted_at=101)
    invalid["rows"][0]["lab_test_item"]["unit"] = "synthetic-poison-unit"
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    definition = get_project_metadata(store.db, 1, "observation_items", now=110)
    _definition_rows = definition["rows"]
    assert isinstance(_definition_rows, list) and _definition_rows
    _definition_row = _definition_rows[0]
    assert isinstance(_definition_row, dict)
    _definition_lab = _definition_row["lab_test_item"]
    assert isinstance(_definition_lab, dict)
    assert definition["state"] == "complete" and definition["attempted_at"] == 100
    assert _definition_lab["unit"] == "架空単位"
    value = get_project_metadata(store.db, 1, "observation_values", item_id=55, now=110)
    _value_rows = value["rows"]
    assert isinstance(_value_rows, list) and _value_rows
    _value_row = _value_rows[0]
    assert isinstance(_value_row, dict)
    assert value["state"] == "complete" and value["definition_binding"] == "current"
    assert value["definition_source_artifact_id"] == pin and _value_row["scalar"] == 23


def test_item_without_a_values_attempt_is_listed_as_not_fetched(context_db, monkeypatch):
    import notify_patient_summary
    store = context_db
    _clinical(store, monkeypatch)
    fetched = {"lab_test_item": {**DEFINITION["lab_test_item"], "id": 55}}
    waiting = {"lab_test_item": {**DEFINITION["lab_test_item"], "id": 56, "name": "合成の未取得項目"}}
    pin = _metadata(store, "observation_items", [fetched, waiting])
    _metadata(store, "observation_values", [VALUE], item_id=55, definition=fetched, pin=pin)
    detail = registered_data(store.db, "detail", 1, None, unfetched_items=True)
    values = {r["item_id"]: r for r in detail["records"] if r["dataset"] == "observation_values"}
    assert set(values) == {55, 56} and detail["total"] == len(detail["records"])
    assert values[55]["state"] == "complete"
    # not reached by the rotation yet: unknown/not_fetched with no rows, never an empty (no values) fact
    assert (values[56]["state"], values[56]["reason"], values[56]["rows"]) == ("unknown", "not_fetched", [])
    assert values[56]["definition"]["lab_test_item"]["name"] == "合成の未取得項目"
    aggregate = registered_data(store.db, "aggregate", 1, None, unfetched_items=True)
    unfetched = [r for r in aggregate["records"] if r["dataset"] == "observation_values" and r["state"] == "unknown"]
    assert len(unfetched) == 1 and unfetched[0]["rows_total"] == 0 and unfetched[0]["fields"] == []
    # the stored targets alone (what the rollup signature and read_model read) leave the item out
    stored = registered_data(store.db, "detail", 1, None)
    assert [r["item_id"] for r in stored["records"] if r["dataset"] == "observation_values"] == [55]
    lines = "\n".join(notify_patient_summary._registered_clinical_lines(store.db, 1))
    assert "・観測値: " in lines and "未取得・未確認 1項目" in lines


def _lab(i, name):
    return {"lab_test_item": {**DEFINITION["lab_test_item"], "id": i, "name": name}}


def test_failed_value_card_names_only_a_verified_item_with_no_prior_result(context_db, monkeypatch):
    from types import SimpleNamespace

    import local_chat_view
    import mcs_util
    from mcs_contract import MCSError
    from project_metadata import sync_metadata

    store = context_db
    _clinical(store, monkeypatch)
    monkeypatch.setattr(mcs_util, "config_read_state", lambda: ({"clinical_metadata": True}, "read"))
    view = SimpleNamespace(db=store.db, meta={})

    def cards():
        data = local_chat_view.registered(view, {1}, 1)
        return [d for d in data["datasets"] if d["dataset"] == "observation_values"]

    def fail(*args, **kwargs):
        raise MCSError("network_error")

    items = [_lab(9001, "合成の失敗項目"), _lab(9002, "合成の未取得項目"), _lab(9003, "合成の成功項目")]
    pin = _metadata(store, "observation_items", items)
    _metadata(store, "observation_values", [VALUE], item_id=9003, definition=items[2], pin=pin)
    adapter = SimpleNamespace(_token=True, _get=fail)
    attempt = sync_metadata(store, adapter, 1, "observation_values", enabled=True, item_id=9001,
                            definition_source_artifact_id=pin, now=101)
    failed, waiting, fetched = cards()
    assert (failed["state"], failed["reason"], failed["rows"]) == ("failed", "network_error", [])
    assert failed["item"] == {"name": "合成の失敗項目", "unit": "架空単位", "reference": {}}
    assert (waiting["state"], waiting["reason"], waiting["item"]["name"]) == ("unknown", "not_fetched", "合成の未取得項目")
    assert fetched["state"] == "complete" and fetched["rows"][0]["scalar"] == 23
    assert not {"item_id", "definition_source_artifact_id", "definition_fingerprint"}.intersection(failed)
    assert get_project_metadata(store.db, 1, "observation_values", item_id=9001, now=110)["definition"] is None

    # A new list with the same definitions is still a match. Reassigning an ID is not.
    _metadata(store, "observation_items", items, at=102)
    assert cards()[0] == failed
    _metadata(store, "observation_items", [_lab(9001, "合成の別項目"), *items[1:]], at=103)
    changed = cards()[0]
    assert changed["item"]["name"] is None and changed["state"] == "failed"
    # An unreadable old pin cannot hide the failure or adopt a new label.
    invalid = _payload(store, attempt["artifact_id"])
    invalid["definition_source_artifact_id"] = 123456
    store.artifact_add(ARTIFACT_KIND, json.dumps(invalid), project_id=1)
    assert cards()[0] == changed


EMPTY_ROW = {"observation_issued_at": "2026-10-01T09:00:00+09:00"}     # every measurement missing


def _summary(store):
    import notify_patient_summary
    return notify_patient_summary._registered_clinical_lines(store.db, 1)


def test_first_valued_row_reads_every_row():
    from registered_data import first_valued_row
    second = {"observation_issued_at": "x", "scalar": None, "max": 0}
    assert first_valued_row([{"scalar": None}, second, {"scalar": 5}]) is second    # 0 is a value
    assert first_valued_row([{"scalar": None, "left": None}]) is None and first_valued_row(None) is None


def test_summary_unfetched_items_do_not_hide_the_stored_values(context_db, monkeypatch):
    store = context_db
    _clinical(store, monkeypatch)
    stored = _lab(99, "合成の取得済み項目")
    pin = _metadata(store, "observation_items", [*(_lab(i, f"合成の未取得{i}") for i in range(1, 7)), stored])
    _metadata(store, "observation_values", [VALUE], item_id=99, definition=stored, pin=pin)
    lines = _summary(store)
    assert "・観測値: 取得済み 1項目、未取得・未確認 6項目" in lines
    assert any(line.startswith("  合成の取得済み項目: 23 ") for line in lines)
    assert not any("抜粋外" in line for line in lines)


def test_summary_attempted_empty_items_do_not_hide_a_valued_one(context_db, monkeypatch):
    store = context_db
    _clinical(store, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 8)]
    pin = _metadata(store, "observation_items", items)
    for definition in items[:6]:     # attempted: three with no rows, three with only measurement-less rows
        i = definition["lab_test_item"]["id"]
        _metadata(store, "observation_values", [] if i <= 3 else [EMPTY_ROW], item_id=i,
                  definition=definition, pin=pin)
    _metadata(store, "observation_values", [VALUE], item_id=7, definition=items[6], pin=pin)
    lines = _summary(store)
    assert "・観測値: 取得済み 4項目、登録行なし 3項目" in lines
    assert [line.split(":")[0].strip() for line in lines if ": 23 " in line] == ["合成項目7"]
    assert not any("抜粋外" in line for line in lines)


def test_summary_judges_an_item_by_all_its_rows(context_db, monkeypatch):
    store = context_db
    _clinical(store, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 6)]
    pin = _metadata(store, "observation_items", items)
    # item 1: first row empty, second row valued -> shown with the valued row; item 5 likewise -> in the
    # remainder; item 3 has only an empty row -> neither shown nor counted as having a value
    rows = {1: [EMPTY_ROW, VALUE], 2: [VALUE], 3: [EMPTY_ROW], 4: [VALUE], 5: [EMPTY_ROW, VALUE]}
    for definition in items:
        i = definition["lab_test_item"]["id"]
        _metadata(store, "observation_values", rows[i], item_id=i, definition=definition, pin=pin)
    lines = _summary(store)
    assert "・観測値: 取得済み 5項目" in lines
    shown = [line for line in lines if ": 23 " in line]
    assert [line.split(":")[0].strip() for line in shown] == ["合成項目1", "合成項目2", "合成項目4"]
    assert all(VALUE["observation_issued_at"] in line for line in shown)
    assert "  他1項目の観測値は抜粋外（原記録で確認）" in lines


def test_summary_counts_every_valued_item_past_the_examples(context_db, monkeypatch):
    store = context_db
    _clinical(store, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 10)]
    pin = _metadata(store, "observation_items", items)
    for definition in items:
        _metadata(store, "observation_values", [VALUE], item_id=definition["lab_test_item"]["id"],
                  definition=definition, pin=pin)
    lines = _summary(store)
    assert "・観測値: 取得済み 9項目" in lines
    assert [line.split(":")[0].strip() for line in lines if ": 23 " in line] == ["合成項目1", "合成項目2", "合成項目3"]
    assert "  他6項目の観測値は抜粋外（原記録で確認）" in lines
    assert not any("取得状態は抜粋外" in line for line in lines)


def test_patient_index_reads_every_target_as_the_single_target_read(context_db, monkeypatch):
    from project_metadata_view import MetadataIndex
    store = context_db
    _clinical(store, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 7)]
    old_pin = _metadata(store, "observation_items", items[:5], at=50)
    _metadata(store, "medication_periods", [], at=60)
    _metadata(store, "medication_periods", [], complete=False, reason="fetch_error", at=70)  # failed after success
    _metadata(store, "observation_values", [VALUE], item_id=1, definition=items[0], pin=old_pin, at=50)
    pin = _metadata(store, "observation_items", items, at=100)
    second = _metadata(store, "observation_values", [EMPTY_ROW, VALUE], item_id=2, definition=items[1], pin=pin)
    _metadata(store, "observation_values", [VALUE], item_id=3, definition=items[2], pin=pin, at=40)
    _metadata(store, "observation_values", [], item_id=3, complete=False, reason="fetch_error", at=90)
    _metadata(store, "observation_values", [], item_id=4, complete=False, reason="fetch_error")   # never complete
    _metadata(store, "observation_values", [VALUE], item_id=5, definition=items[4], at=10)       # legacy, unpinned
    # rows no target may select: unreadable JSON, a bool/float alias of an item or karte, another patient's
    # copies of item 2's current attempt whose identity only an alias would match (bool/float item or karte)
    alias = {**_payload(store, second), "rows": normalize_rows("observation_values", [{"scalar": 99}])}
    for raw in ("{not json", json.dumps({**alias, "item_id": True}), json.dumps({**alias, "item_id": 2.0}),
                json.dumps({**alias, "entity_id": 10.0}), json.dumps({**alias, "dataset": 7})):
        store.artifact_add(ARTIFACT_KIND, raw, project_id=1)
    _metadata(store, "observation_values", [VALUE], pid=2, item_id=2, definition=items[1])
    # Literal expectations, written from the fixture above (not computed by the code under test): per target
    # (state, reason, attempted_at of the attempt chosen as newest, attempted_at of the complete attempt chosen,
    # the scalars of the rows shown) at now=110 (fresh) and now=200_000 (every complete attempt past 86400 s).
    # An alias row carries scalar 99 (and item 1's alias attempted_at 100), so choosing one changes a line.
    not_fetched = ("unknown", "not_fetched", None, None, [])
    expected = {
        ("medication_periods", None): {110: ("failed", "fetch_error", 70, 60, []),      # failure after success
                                       200_000: ("failed", "fetch_error", 70, 60, [])},
        ("observation_items", None): {110: ("complete", None, 100, 100, [None] * 6),
                                      200_000: ("stale", None, 100, 100, [None] * 6)},  # stale by age
        # pinned to the replaced item list: stale by a changed definition, rows withheld
        ("observation_values", 1): {110: ("stale", "definition_mapping_changed", 50, 50, []),
                                    200_000: ("stale", "definition_mapping_changed", 50, 50, [])},
        ("observation_values", 2): {110: ("complete", None, 100, 100, [None, 23]),       # success
                                    200_000: ("stale", None, 100, 100, [None, 23])},
        # failure after success: the older complete attempt's rows, the newer failed attempt's state
        ("observation_values", 3): {110: ("failed", "fetch_error", 90, 40, [23]),
                                    200_000: ("failed", "fetch_error", 90, 40, [23])},
        ("observation_values", 4): {110: ("failed", "fetch_error", 100, None, []),       # never complete
                                    200_000: ("failed", "fetch_error", 100, None, [])},
        ("observation_values", 5): {110: ("complete", None, 10, 10, [23]),               # legacy, unpinned
                                    200_000: ("stale", None, 10, 10, [23])},
        ("observation_values", 6): {110: not_fetched, 200_000: not_fetched},             # listed, never attempted
        ("observation_values", 7): {110: not_fetched, 200_000: not_fetched},             # unknown item
        ("observation_values", 8): {110: not_fetched, 200_000: not_fetched},
    }

    def reading(result):
        return (result["state"], result["reason"], result["attempted_at"], result["last_complete_at"],
                [row.get("scalar") for row in result["rows"]])
    for now in (110, 200_000):
        index = MetadataIndex(store.db, 1)
        for (dataset, item), by_now in expected.items():
            single = get_project_metadata(store.db, 1, dataset, item_id=item, now=now)
            assert reading(single) == by_now[now], (dataset, item, now)
            assert get_project_metadata(store.db, 1, dataset, item_id=item, now=now, index=index) == single
    assert get_project_metadata(store.db, 1, "observation_values", item_id=5, now=110)["definition_binding"] \
        == "legacy_unpinned"
    # the other patient's attempt is not this patient's, and its room (a group) has no karte association
    assert reading(get_project_metadata(store.db, 2, "observation_values", item_id=2, now=110)) == (
        "unknown", "association_unverified", None, None, [])
    with pytest.raises(ValueError):
        get_project_metadata(store.db, 1, "observation_items", now=110, index=MetadataIndex(store.db, 2))


def test_registered_data_refuses_a_bounded_unfetched_listing(context_db, monkeypatch):
    _clinical(context_db, monkeypatch)
    with pytest.raises(ValueError, match="^registered_unfetched_items_limit$"):
        registered_data(context_db.db, "detail", 1, 8, unfetched_items=True)


@pytest.mark.parametrize("unfetched_items", [False, True])
def test_registered_data_releases_finished_patient_indexes_without_rereads(context_db, monkeypatch, unfetched_items):
    from weakref import ref

    import registered_data as projection
    from project_metadata_view import MetadataIndex

    _clinical(context_db, monkeypatch)
    with context_db.db:
        context_db.db.execute("UPDATE patients SET project_type='medical',karte_id=20 WHERE project_id=2")
    _metadata(context_db, "observation_items", [DEFINITION])  # one unattempted item for patient 1
    init = MetadataIndex.__init__
    built = {}
    visits = []

    def track_build(index, db, project_id):
        init(index, db, project_id)
        assert project_id not in built
        built[project_id] = ref(index)

    class TrackingIndexes(projection._Indexes):
        def __getitem__(self, pid):
            index = super().__getitem__(pid)
            assert built[pid]() is index
            if not visits or visits[-1][0] != pid:
                visits.append((pid, 1 in self))
            return index

    monkeypatch.setattr(MetadataIndex, "__init__", track_build)
    monkeypatch.setattr(projection, "_Indexes", TrackingIndexes)
    result = registered_data(context_db.db, "detail", None, None, unfetched_items=unfetched_items)
    assert [r["project_id"] for r in result["records"]] == ([1, 1, 1, 2, 2] if unfetched_items else [1, 1, 2, 2])
    assert list(built) == [1, 2]
    assert [pid for pid, _ in visits] == ([1, 2, 1, 2] if unfetched_items else [1, 2])
    assert visits[-1] == (2, False)  # patient 1 was released before patient 2's final pass


def _fingerprint(items):
    return clinical_definition_fingerprint(10, {row["lab_test_item"]["id"]: row for row in items})


def _signed_value(store, pin, item_id, fingerprint, *, pid=1, failed=False, definition=None):
    aid = _metadata(store, "observation_values", [] if failed else [VALUE], pid=pid, item_id=item_id,
                    definition=definition, pin=pin, complete=not failed, reason="network_error" if failed else None)
    payload = _payload(store, aid)
    payload["definition_fingerprint"] = fingerprint
    with store.db:
        store.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(payload), aid))


def _track_calculations(monkeypatch, raise_on=None):
    import project_metadata_view

    calls = []

    def calculate(entity_id, items):
        calls.append(tuple(items))  # old and refreshed definitions have opposite insertion orders
        if len(calls) == raise_on:
            raise RecursionError("synthetic definition calculation failure")
        return clinical_definition_fingerprint(entity_id, items)

    monkeypatch.setattr(project_metadata_view, "clinical_definition_fingerprint", calculate)
    return calls


def test_registered_definition_reuse_is_per_patient_and_call(context_db, monkeypatch):
    _clinical(context_db, monkeypatch)
    with context_db.db:
        context_db.db.execute("UPDATE patients SET project_type='medical' WHERE project_id=2")  # same karte 10
    items = [_lab(i, f"合成項目{i}") for i in (1, 2, 3)]
    saved = _fingerprint(items)
    for pid in (1, 2):
        pin = _metadata(context_db, "observation_items", items, pid=pid)
        for i in (1, 2, 3):
            _signed_value(context_db, pin, i, saved, pid=pid, definition=items[i - 1])
        _metadata(context_db, "observation_items", items[::-1], pid=pid, at=101)

    calls = _track_calculations(monkeypatch)
    for scope in ("detail", "aggregate"):
        result = registered_data(context_db.db, scope, None, None)
        rows = [r for r in result["records"] if r["dataset"] == "observation_values"]
        assert [(r["project_id"], r["state"], r["rows_total"]) for r in rows] == [
            (pid, "complete", 1) for pid in (1, 1, 1, 2, 2, 2)]
        assert calls == [(1, 2, 3), (1, 2, 3)]
        calls.clear()


def test_registered_definition_reuse_checks_the_karte_between_items(context_db, monkeypatch):
    import project_metadata_view

    _clinical(context_db, monkeypatch)
    items = {i: _lab(i, f"合成項目{i}") for i in range(1, 5)}
    saved10 = clinical_definition_fingerprint(10, items)
    saved20 = clinical_definition_fingerprint(20, items)
    # The list selects all four targets on karte 10 before reading any individual value.
    pin10 = _metadata(context_db, "observation_items", list(items.values()))
    for i, definition in items.items():
        _signed_value(context_db, pin10, i, saved10, definition=definition)

    # Same definitions on karte 20. Only item 2 carries the other karte's fingerprint.
    other = {**_payload(context_db, pin10), "entity_id": 20}
    pin20 = context_db.artifact_add(ARTIFACT_KIND, json.dumps(other), project_id=1)
    for i, saved in ((2, saved10), (3, saved20)):
        aid = _metadata(context_db, "observation_values", [{"scalar": 200 + i}], item_id=i,
                        definition=items[i], pin=pin20)
        payload = _payload(context_db, aid)
        payload.update(entity_id=20, definition_fingerprint=saved)
        with context_db.db:
            context_db.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(payload), aid))

    def switch_karte(db, project_id, dataset, **kwargs):
        if dataset == "observation_values" and kwargs["item_id"] in (2, 4):
            karte = 20 if kwargs["item_id"] == 2 else 10
            with db:
                db.execute("UPDATE patients SET karte_id=? WHERE project_id=?", (karte, project_id))
        return get_project_metadata(db, project_id, dataset, **kwargs)

    monkeypatch.setattr(project_metadata_view, "get_project_metadata", switch_karte)
    result = registered_data(context_db.db, "detail", 1, None)
    rows = [r for r in result["records"] if r["dataset"] == "observation_values"]
    assert [(r["item_id"], r["definition_source_artifact_id"], r["state"], r["reason"],
             r["definition_binding"], [v["scalar"] for v in r["rows"]]) for r in rows] == [
        (1, pin10, "complete", None, "current", [23]),
        (2, pin20, "stale", "definition_mapping_changed", "mapping_changed", []),
        (3, pin20, "complete", None, "current", [203]),
        (4, pin10, "complete", None, "current", [23])]
    assert not rows[1]["current_known"] and not rows[1]["historical"] and rows[1]["definition"] is None


@pytest.mark.parametrize("raise_on", [None, 2, 3], ids=["verified", "old-error", "current-error"])
def test_first_failure_neither_uses_nor_replaces_a_success_calculation(context_db, monkeypatch, raise_on):
    _clinical(context_db, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 6)]
    changed = [_lab(1, "合成の別項目"), *items[1:]]
    pin = _metadata(context_db, "observation_items", items)
    other = _metadata(context_db, "observation_items", changed)
    _metadata(context_db, "observation_items", items[::-1], at=101)
    saved = _fingerprint(items)
    for i in (1, 2, 3, 5):
        _signed_value(context_db, pin, i, saved, failed=i == 2, definition=None if i == 2 else items[i - 1])
    _metadata(context_db, "observation_values", [], item_id=3, complete=False, reason="network_error", at=102)
    _signed_value(context_db, other, 4, _fingerprint(changed), failed=True)

    calls = _track_calculations(monkeypatch, raise_on)
    result = registered_data(context_db.db, "detail", 1, None, unfetched_items=True)
    rows = [r for r in result["records"] if r["dataset"] == "observation_values"]
    assert [r["state"] for r in rows] == ["complete", "failed", "failed", "failed", "complete"]
    assert (rows[1]["reason"], rows[1]["rows"]) == ("network_error", [])
    assert rows[1]["definition"] == (normalize_rows("observation_items", [items[1]])[0] if raise_on is None else None)
    assert rows[2]["historical"] and not rows[2]["current_known"] and rows[2]["rows"][0]["scalar"] == 23
    assert rows[3]["definition"] is None and rows[3]["reason"] == "network_error"
    old = (1, 2, 3, 4, 5)
    assert calls == [old, old] + ([] if raise_on == 2 else [old[::-1]]) + [old, old[::-1]]


def test_registered_rereads_one_pin_and_compares_each_stored_fingerprint(context_db, monkeypatch):
    from project_metadata_view import MetadataIndex

    _clinical(context_db, monkeypatch)
    items = [_lab(i, f"合成項目{i}") for i in range(1, 8)]
    changed = [*items[:-1], {**items[-1], "upper_reference_limit_scalar": 1}]
    pin = _metadata(context_db, "observation_items", items)
    _metadata(context_db, "observation_items", items[::-1], at=101)
    saved = _fingerprint(items)
    for i, fingerprint in enumerate(("wrong", saved, saved, _fingerprint(changed), False, saved, saved), 1):
        _signed_value(context_db, pin, i, fingerprint, definition=items[0] if i == 6 else items[i - 1])

    select = MetadataIndex.select
    source = _payload(context_db, pin)

    def change_between_reads(index, dataset, entity_id, item_id):
        if dataset == "observation_values" and item_id in (3, 5):
            replacement = {**source, "rows": changed} if item_id == 3 else source
            with context_db.db:
                context_db.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (json.dumps(replacement), pin))
        return select(index, dataset, entity_id, item_id)

    monkeypatch.setattr(MetadataIndex, "select", change_between_reads)
    calls = _track_calculations(monkeypatch)
    result = registered_data(context_db.db, "detail", 1, None)
    rows = [r for r in result["records"] if r["dataset"] == "observation_values"]
    assert [r["state"] for r in rows] == ["stale", "complete", "stale", "stale", "stale", "unknown", "complete"]
    assert [r["rows_total"] for r in rows] == [0, 1, 0, 0, 0, 0, 1]
    assert rows[5]["reason"] == "artifact_invalid"
    old = tuple(range(1, 8))
    # Calculate A and B even on a stored mismatch. Only B needs a separate current calculation.
    assert calls == [old, old, old[::-1], old]


def test_public_and_derived_indexes_keep_both_definition_calculations(context_db, monkeypatch):
    from project_metadata_view import MetadataIndex, _RegisteredMetadataIndex

    class DerivedIndex(_RegisteredMetadataIndex):
        pass

    _clinical(context_db, monkeypatch)
    pin = _metadata(context_db, "observation_items", [DEFINITION])
    _signed_value(context_db, pin, 55, _fingerprint([DEFINITION]))
    calls = _track_calculations(monkeypatch)
    for index_type in (MetadataIndex, DerivedIndex):
        index = index_type(context_db.db, 1)
        attributes = set(vars(index))
        for _ in range(2):
            result = get_project_metadata(context_db.db, 1, "observation_values", item_id=55, now=110, index=index)
            assert result["state"] == "complete"
        assert set(vars(index)) == attributes
        assert calls == [(55,)] * 4
        calls.clear()
