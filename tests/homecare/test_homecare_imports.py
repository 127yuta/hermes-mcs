"""外のシステムのファイルを受ける取込口（#632）— 完全合成、一時台帳。"""
import pytest

import homecare_external_ids as ext
import homecare_imports as imports
import homecare_testkit
from homecare_store import Conflict

SOURCE = "nsips:本店"


def parse_lines(content):
    """Synthetic parser: one record per line, key|number|name."""
    rows = []
    for line in content.decode("utf-8").splitlines():
        if not line.strip():
            continue
        key, number, name = (line.split("|") + ["", "", ""])[:3]
        rows.append({"record_key": key, "external_number": number, "name": name})
    return rows


def parse_broken(content):
    raise ValueError("合成の parse 失敗")


@pytest.fixture
def world(db):
    admin = homecare_testkit.first_staff(db, admin=1)["staff_id"]
    return db, admin


def test_same_file_three_times_is_one_batch(world):
    db, admin = world
    content = "R1|X-100|合成 花子\nR2|X-101|合成 太郎".encode()
    first = imports.intake_file(db, SOURCE, "a.txt", content, parse_lines, actor=admin)
    for _ in range(2):
        again = imports.intake_file(db, SOURCE, "a.txt", content, parse_lines, actor=admin)
        assert again["batch_id"] == first["batch_id"]
    assert db.execute("SELECT count(*) FROM import_batches").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM import_records").fetchone()[0] == 2


def test_broken_and_oversized_files_change_nothing_but_the_hold(world):
    db, admin = world
    broken = imports.intake_file(db, SOURCE, "bad.txt", b"xxx", parse_broken, actor=admin)
    assert broken["state"] == "invalid" and broken["hold_reason"] == "unparseable"
    big = imports.intake_file(db, SOURCE, "big.txt", b"0" * 100, parse_lines, actor=admin,
                              limits={"max_bytes": 10})
    assert big["state"] == "held" and big["hold_reason"] == "too_large"
    assert db.execute("SELECT count(*) FROM import_records").fetchone()[0] == 0
    # the ledger's patients are untouched
    assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == 0
    # the holds are visible in the office status
    status = imports.status(db)
    assert status["sources"][0]["invalid_batches"] == 1
    assert status["sources"][0]["held_batches"] == 1


def test_same_name_different_content_is_a_separate_batch(world):
    db, admin = world
    one = imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    two = imports.intake_file(db, SOURCE, "a.txt", "R9|X-999|別 誰か".encode(), parse_lines, actor=admin)
    assert two["batch_id"] != one["batch_id"]
    assert db.execute("SELECT count(*) FROM import_batches").fetchone()[0] == 2


def test_same_key_in_another_file_is_never_duplicated(world):
    db, admin = world
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    second = imports.intake_file(db, SOURCE, "b.txt", "R1|X-100|合成 花子\nR2|X-101|合成 太郎".encode(),
                                 parse_lines, actor=admin)
    assert second["duplicate_count"] == 1
    rows = db.execute("SELECT record_key FROM import_records ORDER BY record_key").fetchall()
    assert [row[0] for row in rows] == ["R1", "R2"]


def test_torn_write_is_invalid_and_never_partial(world):
    db, admin = world
    # half of a multi-line file: the parser sees only complete lines here, so simulate a torn read by a
    # parser that raises on truncated content
    def strict_parse(content):
        if not content.endswith(b"\n"):
            raise ValueError("truncated")
        return parse_lines(content)
    torn = imports.intake_file(db, SOURCE, "torn.txt", "R1|X-100|合成 花".encode(), strict_parse, actor=admin)
    assert torn["state"] == "invalid"
    assert db.execute("SELECT count(*) FROM import_records").fetchone()[0] == 0
    # the complete file arriving later is accepted on its own
    full = imports.intake_file(db, SOURCE, "torn.txt", "R1|X-100|合成 花子\n".encode(), strict_parse, actor=admin)
    assert full["state"] == "parsed"
    assert db.execute("SELECT count(*) FROM import_records").fetchone()[0] == 1


def test_unmatched_records_become_ready_when_bound(world):
    db, admin = world
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    row = db.execute("SELECT * FROM import_records").fetchone()
    assert row["state"] == "unmatched"
    pid = homecare_testkit.patient(db, admin, name="合成 花子", kana="ゴウセイ ハナコ", birth_date="1950-01-02")["patient_id"]
    intake = ext.record_intake(db, {"source": SOURCE, "external_number": "X-100", "payload_key": "p1",
                                    "name": "合成 花子"}, actor=admin)
    ext.confirm(db, intake["intake_id"], pid, expected_version=1, actor=admin)
    row = db.execute("SELECT * FROM import_records").fetchone()
    assert row["state"] == "ready" and row["patient_id"] == pid


def test_bound_number_is_ready_from_the_start(world):
    db, admin = world
    pid = homecare_testkit.patient(db, admin, name="合成 花子")["patient_id"]
    intake = ext.record_intake(db, {"source": SOURCE, "external_number": "X-100", "payload_key": "p1",
                                    "name": "合成 花子"}, actor=admin)
    ext.confirm(db, intake["intake_id"], pid, expected_version=1, actor=admin)
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    row = db.execute("SELECT * FROM import_records").fetchone()
    assert row["state"] == "ready" and row["patient_id"] == pid


def test_reflection_transition_is_one_way(world):
    db, admin = world
    pid = homecare_testkit.patient(db, admin, name="合成 花子")["patient_id"]
    intake = ext.record_intake(db, {"source": SOURCE, "external_number": "X-100", "payload_key": "p1",
                                    "name": "合成 花子"}, actor=admin)
    ext.confirm(db, intake["intake_id"], pid, expected_version=1, actor=admin)
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    record = db.execute("SELECT * FROM import_records").fetchone()
    reflected = imports.transition(db, record["record_id"], "reflected", actor=admin)
    assert reflected["state"] == "reflected"
    with pytest.raises(Conflict):
        imports.transition(db, record["record_id"], "unimportable", actor=admin)
    due = imports.due(db)
    assert due == []


def test_unlink_does_not_reopen_reflection(world):
    db, admin = world
    pid = homecare_testkit.patient(db, admin, name="合成 花子")["patient_id"]
    intake = ext.record_intake(db, {"source": SOURCE, "external_number": "X-100", "payload_key": "p1",
                                    "name": "合成 花子"}, actor=admin)
    ext.confirm(db, intake["intake_id"], pid, expected_version=1, actor=admin)
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子".encode(), parse_lines, actor=admin)
    record = dict(db.execute("SELECT * FROM import_records").fetchone())
    imports.transition(db, record["record_id"], "reflected", actor=admin)
    ext.unlink(db, pid, SOURCE, "X-100", actor=admin, reason="結び間違い")
    row = db.execute("SELECT * FROM import_records").fetchone()
    assert row["state"] == "reflected", "a reflected record never moves backwards"


def test_status_counts(world):
    db, admin = world
    imports.intake_file(db, SOURCE, "a.txt", "R1|X-100|合成 花子\nR2|X-101|合成 太郎".encode(),
                        parse_lines, actor=admin)
    status = imports.status(db)
    assert status["unmatched_total"] == 2
    assert status["sources"][0]["records"]["unmatched"] == 2
    assert status["sources"][0]["batches"] == 1
    assert status["sources"][0]["last_received"] is not None
