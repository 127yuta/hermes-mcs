"""薬歴へ写す要点の文と「薬歴へ写した」の印（#1418・#1417）。完全合成。

範囲外の訪問記録と存在しない番号の応答がそろうことは test_scope_guard_remaining.py と
test_patient_read_scope_matrix.py、段階は test_write_levels.py が持つ。
"""
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_history
import homecare_outputs
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_chart_copy as chart_copy
import pharmacy_records_reports as records_reports
from homecare_store import Conflict

REGISTRY = homecare_catalog.registry(["pharmacy"])
FILLED = {"adherence": "朝の飲み忘れが2回", "leftover": "合成の錠剤が3日分", "patient_specific": "合成の確認結果",
          "points": "次回は合成の点を確かめる"}


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    pharmacist = homecare_records.create(db, "staff", {"name": "合成 一郎", "qualifications": ["pharmacy.pharmacist"]},
                                         actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=pharmacist,
                                  registry=REGISTRY)["patient_id"]
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": pharmacist, "kind": "pharmacy.home_visit",
                                                  "visit_date": "2026-12-01", "start_time": "10:00", "status": "done"},
                                   actor=pharmacist)
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": pid, **FILLED,
                                                "leftover_none": True}, actor=pharmacist)
    yield db, pharmacist, pid, record
    db.close()


def confirm(db, actor, record):
    with homecare_store.transaction(db):
        return records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=record["version"],
                                          actor=actor)


def write(db, actor, op, **body):
    return homecare_api.write(db, f"pharmacy/{op}", {"actor": actor, **body}, registry=REGISTRY, allowed=None)


def read(db, record_id):
    return homecare_api.read(db, "pharmacy/chart-copy", {"id": str(record_id)}, registry=REGISTRY, allowed=None)["record"]


def outputs(db):
    return db.execute("SELECT * FROM output_events").fetchall()


# ---- 要点の文 ----

def test_the_text_lists_every_filled_field_with_its_name_and_no_empty_one(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    shown = read(db, record["record_id"])
    assert shown["mark"] is None and shown["changed"] is False and len(shown["digest"]) == 64
    assert "text" not in shown, "the read never carries the text"
    copied = write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
                   expected_digest=shown["digest"])["record"]
    assert copied["text"] == "\n".join([
        "患者名 合成 花子", "訪問日 2026-12-01　薬剤師 合成 一郎",
        "服用の状況: 朝の飲み忘れが2回", "残薬の状況: 残薬なし　合成の錠剤が3日分",
        "今後の留意点: 次回は合成の点を確かめる", "患者個別の確認結果: 合成の確認結果"])
    # The review shows the very items of the text, from the same read as its digest.
    assert shown["review"] == {"header": [["患者名", "合成 花子"], ["訪問日", "2026-12-01"], ["薬剤師", "合成 一郎"]],
                               "fields": [["服用の状況", "朝の飲み忘れが2回"], ["残薬の状況", "残薬なし　合成の錠剤が3日分"],
                                          ["今後の留意点", "次回は合成の点を確かめる"], ["患者個別の確認結果", "合成の確認結果"]]}
    assert chart_copy.text_digest(copied["text"]) == shown["digest"]
    # Every number and day in the text comes from the record; nothing is shortened or inferred.
    for value in (*FILLED.values(), "2026-12-01"):
        assert value in copied["text"]


def test_a_staff_member_without_a_pharmacist_qualification_is_named_the_visit_staff(world):
    db, pharmacist, pid, _record = world
    clerk = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                                    actor=pharmacist, registry=REGISTRY)["staff_id"]
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": clerk, "kind": "pharmacy.delivery",
                                                  "visit_date": "2026-12-02", "start_time": "11:00", "status": "planned"},
                                   actor=pharmacist)
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": pid,
                                                "patient_specific": "合成の確認結果"}, actor=clerk)
    record = confirm(db, pharmacist, record)
    shown = read(db, record["record_id"])
    assert shown["review"]["header"] == [["患者名", "合成 花子"], ["訪問日", "2026-12-02"], ["担当", "合成 事務"],
                                         ["確定した薬剤師", "合成 一郎"]]
    copied = write(db, pharmacist, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
                   expected_digest=shown["digest"])["record"]
    assert copied["text"].splitlines()[:3] == ["患者名 合成 花子", "訪問日 2026-12-02　担当 合成 事務", "確定した薬剤師 合成 一郎"]


def test_a_choice_field_is_written_with_its_shown_name_and_an_unchosen_one_is_left_out(world):
    db, actor, pid, _record = world
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": "2026-12-03", "start_time": "10:00", "status": "done"},
                                   actor=actor)
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": pid,
                                                "patient_specific": "合成の確認結果", "adverse_event": "yes"},
                                           actor=actor)
    record = confirm(db, actor, record)
    shown = read(db, record["record_id"])
    fields = dict(map(tuple, shown["review"]["fields"]))
    assert fields[records_reports.LABELS["adverse_event"]] == records_reports.RECORD_CHOICES["adverse_event"]["yes"]
    assert records_reports.LABELS["leftover_adjustment"] not in fields, "an unchosen choice is not written"
    copied = write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
                   expected_digest=shown["digest"])["record"]
    assert f'{records_reports.LABELS["adverse_event"]}: あり' in copied["text"].splitlines()
    for code in ("yes", "needed", "not_needed", "unknown"):
        assert code not in copied["text"]


def test_every_record_field_has_a_name_for_the_text():
    assert set(records_reports.RECORD_FIELDS) <= set(records_reports.LABELS)


def test_the_text_is_returned_only_with_its_output_record_and_never_kept(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"], expected_digest=digest)
    [event] = outputs(db)
    assert (event["report"], event["format"], event["fieldset"]) == (chart_copy.REPORT, "print", "chart")
    assert "合成の確認結果" not in event["scope_json"] and "合成 花子" not in event["scope_json"]
    assert not db.execute("SELECT 1 FROM pharmacy_chart_copies").fetchone(), "copying never marks"


def test_a_text_is_refused_for_a_draft_a_changed_record_or_without_a_review(world):
    db, actor, pid, record = world
    with pytest.raises(Conflict, match="not_confirmed"):
        write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
              expected_digest="0" * 64)
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    with pytest.raises(homecare_records.InvalidFields):
        write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"])
    with pytest.raises(Conflict, match="version_conflict"):
        write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"] - 1,
              expected_digest=digest)
    with pytest.raises(Conflict, match="version_conflict"):
        write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
              expected_digest="0" * 64)
    with pytest.raises(ValueError, match="not_found"):
        write(db, actor, "chart-copy.text", id=999999, expected_version=1, expected_digest=digest)
    assert outputs(db) == []


def test_no_text_is_returned_when_its_output_record_cannot_be_written(world, monkeypatch):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(homecare_outputs, "record_output", refuse)
    with pytest.raises(sqlite3.OperationalError):
        write(db, actor, "chart-copy.text", id=record["record_id"], expected_version=record["version"],
              expected_digest=digest)
    assert outputs(db) == [] and not db.in_transaction

# ---- 印 ----

def test_a_mark_is_one_per_record_and_shows_when_the_record_changed_after_it(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    marked = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
                   expected_digest=digest)["record"]
    again = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
                  expected_digest=digest)["record"]
    assert again == marked, "marking the same version twice keeps one mark"
    assert db.execute("SELECT count(*) FROM pharmacy_chart_copies").fetchone()[0] == 1
    shown = read(db, record["record_id"])
    assert shown["mark"] == marked and shown["changed"] is False
    with homecare_store.transaction(db):
        corrected = records_reports.correct_tx(db, record["record_id"], {**FILLED, "points": "合成の訂正"},
                                               reason="合成の理由", expected_version=record["version"], actor=actor)
    after = read(db, record["record_id"])
    assert after["mark"] == marked and after["changed"] is True and after["version"] == corrected["version"]
    assert after["corrected"] is True and after["text_changed"] is True
    # Marking the corrected content replaces what counts as the mark; the earlier row stays.
    fresh = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=corrected["version"],
                  expected_digest=after["digest"])["record"]
    assert read(db, record["record_id"])["mark"] == fresh and read(db, record["record_id"])["changed"] is False
    assert db.execute("SELECT count(*) FROM pharmacy_chart_copies").fetchone()[0] == 2


def test_a_mark_needs_the_reviewed_text_and_a_confirmed_record(world):
    db, actor, pid, record = world
    with pytest.raises(Conflict, match="not_confirmed"):
        write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
              expected_digest="0" * 64)
    record = confirm(db, actor, record)
    with pytest.raises(Conflict, match="version_conflict"):
        write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
              expected_digest="0" * 64)
    with pytest.raises(homecare_records.InvalidFields):
        write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
              expected_digest="")
    assert not db.execute("SELECT 1 FROM pharmacy_chart_copies").fetchone()


def test_a_mark_is_reversed_once_and_a_reversal_is_never_reversed(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    marked = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
                   expected_digest=digest)["record"]
    undone = write(db, actor, "chart-copy.reverse", id=marked["copy_id"])["record"]
    assert undone["reverses"] == marked["copy_id"]
    assert read(db, record["record_id"])["mark"] is None
    with pytest.raises(Conflict, match="already_reversed"):
        write(db, actor, "chart-copy.reverse", id=marked["copy_id"])
    with pytest.raises(Conflict, match="not_reversible"):
        write(db, actor, "chart-copy.reverse", id=undone["copy_id"])
    with pytest.raises(ValueError, match="not_found"):
        write(db, actor, "chart-copy.reverse", id=999999)
    with pytest.raises(Exception, match="append_only"):
        db.execute("UPDATE pharmacy_chart_copies SET record_version=9")
    actions = [row["kind"] for row in db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.chart-copy.%' ORDER BY event_id")]
    assert actions == ["pharmacy.chart-copy.mark", "pharmacy.chart-copy.reverse"]
    assert all(homecare_history.KIND_LABELS[action] for action in actions)


def test_a_write_without_a_staff_member_is_refused(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    with pytest.raises(ValueError, match="actor_required"):
        write(db, None, "chart-copy.text", id=record["record_id"], expected_version=record["version"], expected_digest=digest)
    assert outputs(db) == []


def test_a_correction_and_a_changed_name_are_told_apart(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    digest = read(db, record["record_id"])["digest"]
    write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"], expected_digest=digest)
    # The patient's name changes; the record keeps its version, the text does not.
    homecare_records.update(db, "patient", pid, {"name": "合成 春子"}, expected_version=1, actor=actor, registry=REGISTRY)
    moved = read(db, record["record_id"])
    assert moved["review"]["header"][0] == ["患者名", "合成 春子"]
    assert (moved["corrected"], moved["text_changed"], moved["changed"]) == (False, True, True)
    # A copy marked before the change is refused: the pharmacist copies the new text again.
    with pytest.raises(Conflict, match="version_conflict"):
        write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
              expected_digest=digest)
    homecare_records.update(db, "patient", pid, {"name": "合成 花子"}, expected_version=2, actor=actor, registry=REGISTRY)
    # A correction that comes back to the same text still says the record was corrected.
    with homecare_store.transaction(db):
        changed = records_reports.correct_tx(db, record["record_id"],
                                             {**FILLED, "leftover_none": True, "points": "合成の訂正"},
                                             reason="合成の理由", expected_version=record["version"], actor=actor)
    with homecare_store.transaction(db):
        records_reports.correct_tx(db, record["record_id"], {**FILLED, "leftover_none": True}, reason="合成の理由",
                                   expected_version=changed["version"], actor=actor)
    back = read(db, record["record_id"])
    assert (back["corrected"], back["text_changed"], back["changed"]) == (True, False, True)


def test_reversing_the_latest_mark_brings_back_the_one_before(world):
    db, actor, pid, record = world
    record = confirm(db, actor, record)
    first = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=record["version"],
                  expected_digest=read(db, record["record_id"])["digest"])["record"]
    with homecare_store.transaction(db):
        corrected = records_reports.correct_tx(db, record["record_id"], {**FILLED, "points": "合成の訂正"},
                                               reason="合成の理由", expected_version=record["version"], actor=actor)
    latest = write(db, actor, "chart-copy.mark", id=record["record_id"], expected_version=corrected["version"],
                   expected_digest=read(db, record["record_id"])["digest"])["record"]
    write(db, actor, "chart-copy.reverse", id=latest["copy_id"])
    shown = read(db, record["record_id"])
    assert shown["mark"] == first and shown["corrected"] is True
