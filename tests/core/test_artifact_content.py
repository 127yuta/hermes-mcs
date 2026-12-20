"""Compressed analysis-result storage: exact round trips, refusals, SQL bounds and the migration (fully synthetic)."""
import json
import sqlite3
import zlib

import pytest

import artifact_content
from common_testkit import make_ledger

KIND = "semantic_facts"


def _text(rows=40):
    # Compressible synthetic JSON; its zlib stream contains NUL bytes.
    return json.dumps({"facts": [{"statement": f"合成の事実 {i} 🙂", "kind": "medication_event",
                                  "quote": f"合成薬{i}mg"} for i in range(rows)]}, ensure_ascii=False)


def _blob(raw: bytes, declared=None, body=None):
    declared = len(raw) if declared is None else declared
    return artifact_content.MAGIC + b"%010d" % declared + (zlib.compress(raw) if body is None else body)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))


def test_round_trip_is_exact_for_unicode_and_large_json(enabled):
    for text in (_text(), _text(4000), "あ" * 5000 + "\U0001F600" * 300):
        stored = artifact_content.encode(KIND, text)
        assert artifact_content.is_encoded(stored) and len(stored) < len(text.encode("utf-8"))
        assert artifact_content.text(stored) == text
        assert artifact_content.decode(stored) == text
    assert b"\x00" in artifact_content.encode(KIND, _text())


def test_small_incompressible_nul_and_other_kinds_stay_text(enabled):
    small = "x" * (artifact_content.MIN_TEXT_BYTES - 1)
    random_like = "".join(chr(0x4E00 + (i * 7919) % 20000) for i in range(2000))
    for kind, text in ((KIND, small), (KIND, "\x00" + _text()), ("semantic_assess", _text()),
                       (KIND, None), (KIND, 7)):
        assert artifact_content.encode(kind, text) is text
    stored = artifact_content.encode(KIND, random_like)
    assert stored is random_like or artifact_content.decode(stored) == random_like


def test_nothing_is_compressed_while_no_kind_is_enabled(monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
    assert artifact_content.encode(KIND, _text()) == _text()


@pytest.mark.parametrize("value", [None, "", "{}", _text(), b"{\"a\": 1}", b""])
def test_plain_values_pass_through_unchanged(value):
    assert artifact_content.text(value) is value


def test_malformed_values_are_refused():
    raw = _text().encode("utf-8")
    good = _blob(raw)
    malformed = {
        "header_not_digits": artifact_content.MAGIC + b"00000x0001" + zlib.compress(raw),
        "header_short": artifact_content.MAGIC + b"12",
        "length_mismatch": _blob(raw, declared=len(raw) - 1),
        "length_longer": _blob(raw, declared=len(raw) + 1),
        "truncated": good[:-5],
        "trailing_data": good + b"tail",
        "not_zlib": _blob(raw, body=b"not a zlib stream"),
        "invalid_utf8": _blob(b"\xff\xfe" * 600),
        "embedded_nul": _blob(("a" * 600 + "\x00" + "b" * 600).encode()),
    }
    for name, value in malformed.items():
        with pytest.raises(artifact_content.ContentError):
            artifact_content.decode(value)
        assert artifact_content.text(value) is None, name
        assert artifact_content.json_text(value) == "", name


def test_decompression_bomb_is_refused_before_and_while_inflating():
    bomb = zlib.compress(b"a" * (8 * 1024 * 1024))
    assert len(bomb) < 64 * 1024
    # The declared length is checked before inflating anything.
    with pytest.raises(artifact_content.ContentError, match="oversize"):
        artifact_content.decode(_blob(b"", declared=8 * 1024 * 1024, body=bomb), max_bytes=1024 * 1024)
    # A stream longer than its declared length stops one byte past it.
    with pytest.raises(artifact_content.ContentError, match="corrupt"):
        artifact_content.decode(_blob(b"", declared=1000, body=bomb))
    assert artifact_content.text(_blob(b"", declared=10**9, body=bomb)) is None


def _sql_value(db, expression, value):
    return db.execute(f"SELECT {expression} FROM (SELECT ? AS c)", (value,)).fetchone()[0]


@pytest.mark.parametrize("encoding", ["UTF-8", "UTF-16le", "UTF-16be"])
def test_sql_bounds_count_the_declared_length_of_compressed_values(enabled, encoding):
    db = sqlite3.connect(":memory:")
    db.execute(f"PRAGMA encoding='{encoding}'")
    db.execute("CREATE TABLE sample(value TEXT)")
    text = _text()
    plain_bytes = len(text.encode(encoding))
    stored = artifact_content.encode(KIND, text)
    declared = len(text.encode("utf-8"))
    assert _sql_value(db, artifact_content.stored_bytes_sql("c"), stored) == declared
    assert _sql_value(db, artifact_content.stored_bytes_sql("c"), text) == plain_bytes
    assert _sql_value(db, artifact_content.encoded_sql("c"), stored) == 1
    assert _sql_value(db, artifact_content.encoded_sql("c"), text) == 0
    unsafe = artifact_content.unsafe_sql
    # zlib output holds NUL bytes; only the declared length decides.
    assert _sql_value(db, unsafe("c", declared), stored) == 0
    assert _sql_value(db, unsafe("c", declared - 1), stored) == 1
    assert _sql_value(db, unsafe("c", 10**9), stored[:4] + b"00000x0001" + stored[14:]) == 1
    # TEXT keeps the byte-length and embedded NUL checks.
    assert _sql_value(db, unsafe("c", plain_bytes), text) == 0
    assert _sql_value(db, unsafe("c", plain_bytes - 1), text) == 1
    assert _sql_value(db, unsafe("c", 10**9), "a\x00b") == 1
    assert _sql_value(db, unsafe("c", 10**9), b"\x00plain") == 1
    assert _sql_value(db, unsafe("c", 10), None) == 0


def test_ledger_writes_compressed_only_for_enabled_kinds(tmp_path, monkeypatch):
    led = make_ledger(tmp_path)
    try:
        text = _text()
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
        plain = led.artifact_add(KIND, text, project_id=1)
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
        packed = led.artifact_add(KIND, text, project_id=1)
        other = led.artifact_add("semantic_assess", text, project_id=1)
        types = dict(led.db.execute("SELECT artifact_id,typeof(content) FROM artifacts").fetchall())
        assert types == {plain: "text", packed: "blob", other: "text"}
        for artifact_id in (plain, packed, other):
            raw = led.db.execute("SELECT content FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()[0]
            assert artifact_content.text(raw) == text
    finally:
        led.close()


def _rows(led):
    return {row[0]: (row[1], row[2]) for row in led.db.execute(
        "SELECT artifact_id,typeof(content),content FROM artifacts ORDER BY artifact_id")}


def test_migration_plans_rewrites_resumes_and_decodes_exactly(tmp_path, monkeypatch, enabled):
    led = make_ledger(tmp_path)
    try:
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
        texts = [_text(20 + i) for i in range(5)]
        ids = [led.artifact_add(KIND, text, project_id=1) for text in texts]
        small = led.artifact_add(KIND, "{}", project_id=1)
        other = led.artifact_add("semantic_assess", texts[0], project_id=1)
        led.db.commit()
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
        plan = artifact_content.migration_plan(led.db, [KIND])
        assert plan == {KIND: {"rows": 5, "bytes": sum(len(t.encode("utf-8")) for t in texts)}}
        assert all(kind == "text" for kind, _ in _rows(led).values())

        first = artifact_content.migrate_batch(led.db, [KIND], max_rows=2)
        assert first["rewritten"] == 2 and not first["done"] and first["next_after_id"] == ids[1]
        rest = artifact_content.migrate_batch(led.db, [KIND], after_id=first["next_after_id"])
        assert rest["rewritten"] == 3 and rest["kept"] == 1 and rest["done"]
        rows = _rows(led)
        assert [rows[i][0] for i in ids] == ["blob"] * 5
        assert rows[small] == ("text", "{}") and rows[other] == ("text", texts[0])
        assert [artifact_content.text(rows[i][1]) for i in ids] == texts
        assert artifact_content.migrate_batch(led.db, [KIND])["rewritten"] == 0  # idempotent

        assert artifact_content.migration_plan(led.db, [KIND], decode_rows=True)[KIND]["rows"] == 5
        back = artifact_content.migrate_batch(led.db, [KIND], decode_rows=True)
        assert back["rewritten"] == 5 and back["done"]
        rows = _rows(led)
        assert [rows[i] for i in ids] == [("text", text) for text in texts]
    finally:
        led.close()


def test_migration_skips_a_row_rewritten_concurrently_and_leaves_unreadable_rows(tmp_path, monkeypatch, enabled):
    led = make_ledger(tmp_path)
    try:
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
        changed = led.artifact_add(KIND, _text(), project_id=1)
        kept = led.artifact_add(KIND, _text(30), project_id=1)
        led.db.commit()
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
        compress = artifact_content._compress

        def racing(content):
            # Another writer replaces the row between the read and the conditional write.
            led.db.execute("UPDATE artifacts SET content='{\"raced\": true}' WHERE artifact_id=?", (changed,))
            return compress(content)

        monkeypatch.setattr(artifact_content, "_compress", racing)
        stats = artifact_content.migrate_batch(led.db, [KIND])
        assert (stats["conflict"], stats["rewritten"]) == (1, 1)
        assert _rows(led)[changed] == ("text", '{"raced": true}')
        monkeypatch.setattr(artifact_content, "_compress", compress)
        artifact_content.migrate_batch(led.db, [KIND])
        assert _rows(led)[kept][0] == "blob"

        broken = _blob(b"x" * 2000, declared=1999)
        led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (broken, kept))
        led.db.commit()
        stats = artifact_content.migrate_batch(led.db, [KIND], decode_rows=True)
        assert stats["unreadable"] == 1 and _rows(led)[kept] == ("blob", broken)
    finally:
        led.close()


def test_migration_keeps_unreadable_legacy_text_and_continues(enabled):
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, content TEXT)")
        malformed = b"\xff" * 2048
        db.execute("INSERT INTO artifacts VALUES(1,?,CAST(? AS TEXT))", (KIND, malformed))
        db.execute("INSERT INTO artifacts VALUES(2,?,?)", (KIND, _text()))
        db.commit()
        batch = artifact_content.migrate_batch(db, [KIND])
        assert batch["unreadable"] == batch["rewritten"] == 1
        assert batch["done"] and batch["next_after_id"] == 2
        assert db.execute("SELECT typeof(content),CAST(content AS BLOB) FROM artifacts WHERE artifact_id=1").fetchone() == (
            "text", malformed)
        assert artifact_content.decode(db.execute("SELECT content FROM artifacts WHERE artifact_id=2").fetchone()[0]) == _text()
    finally:
        db.close()


@pytest.mark.parametrize("encoding", ["UTF-16le", "UTF-16be"])
def test_migration_uses_the_database_encoding_for_cast_text(enabled, encoding):
    db = sqlite3.connect(":memory:")
    try:
        db.execute(f"PRAGMA encoding='{encoding}'")
        db.execute("CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, content TEXT)")
        db.execute("INSERT INTO artifacts VALUES(1,?,?)", (KIND, _text()))
        db.commit()
        assert artifact_content.migrate_batch(db, [KIND])["rewritten"] == 1
        assert artifact_content.migrate_batch(db, [KIND], decode_rows=True)["rewritten"] == 1
        assert db.execute("SELECT content FROM artifacts").fetchone() == (_text(),)
    finally:
        db.close()


class _CountingDb:
    """The ledger connection, counting the artifact rows a migration batch fetches."""

    def __init__(self, db):
        self.db, self.fetched = db, 0

    def __enter__(self):
        return self.db.__enter__()

    def __exit__(self, *exc):
        return self.db.__exit__(*exc)

    @property
    def in_transaction(self):
        return self.db.in_transaction

    def execute(self, sql, params=()):
        cursor = self.db.execute(sql, params)
        return _CountingCursor(cursor, self) if sql.lstrip().startswith("SELECT") else cursor


class _CountingCursor:
    def __init__(self, cursor, owner):
        self.cursor, self.owner = cursor, owner

    def fetchone(self):
        row = self.cursor.fetchone()
        self.owner.fetched += row is not None
        return row

    def fetchall(self):
        rows = self.cursor.fetchall()
        self.owner.fetched += len(rows)
        return rows

    def __iter__(self):
        for row in self.cursor:
            self.owner.fetched += 1
            yield row

    def close(self):
        self.cursor.close()


def test_migration_batch_reads_no_row_past_its_byte_budget(tmp_path, monkeypatch, enabled):
    led = make_ledger(tmp_path)
    try:
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
        ids = [led.artifact_add(KIND, _text(60 + i), project_id=1) for i in range(6)]
        led.db.commit()
        monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset({KIND}))
        counting = _CountingDb(led.db)
        stats = artifact_content.migrate_batch(counting, [KIND], max_bytes=1)
        # The first row spends the budget: the other five candidates are never fetched.
        assert counting.fetched == 1
        assert stats["rewritten"] == 1 and stats["next_after_id"] == ids[0] and not stats["done"]
        assert [kind for kind, _ in (_rows(led)[i] for i in ids)] == ["blob"] + ["text"] * 5
    finally:
        led.close()


def test_migration_refuses_kinds_this_version_does_not_write_compressed(tmp_path, monkeypatch):
    monkeypatch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
    led = make_ledger(tmp_path)
    try:
        for kinds in ([KIND], [], ["", KIND], [KIND, KIND]):
            with pytest.raises(ValueError):
                artifact_content.migrate_batch(led.db, kinds)
        with pytest.raises(ValueError, match="kind_not_enabled"):
            artifact_content.migration_plan(led.db, [KIND])
        # Decoding back is allowed for any kind, so a rollback never depends on the setting.
        assert artifact_content.migration_plan(led.db, [KIND], decode_rows=True) == {KIND: {"rows": 0, "bytes": 0}}
    finally:
        led.close()


def test_this_version_writes_the_six_semantic_result_kinds_compressed(tmp_path):
    expected = {"semantic_facts", "semantic_extraction_chunk", "semantic_summary",
                "semantic_summary_chunk", "semantic_candidate", "semantic_drain_run"}
    assert artifact_content.ENCODE_KINDS == expected
    led = make_ledger(tmp_path)
    try:
        for kind in sorted(expected) + ["semantic_audit", "semantic_assess", "extract_llm"]:
            led.artifact_add(kind, _text(), project_id=1)
        stored = dict(led.db.execute("SELECT kind,typeof(content) FROM artifacts").fetchall())
        assert stored == {**dict.fromkeys(expected, "blob"),
                          **dict.fromkeys(("semantic_audit", "semantic_assess", "extract_llm"), "text")}
        assert all(artifact_content.text(value) == _text()
                   for (value,) in led.db.execute("SELECT content FROM artifacts"))
    finally:
        led.close()
