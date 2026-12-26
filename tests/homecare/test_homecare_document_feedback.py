"""推論の候補の扱いの記録（documents D01, #1111）。合成の職種の作り手と一時台帳だけを使う。"""
import contextlib
import dataclasses
import json
import sqlite3
import time

import pytest

import homecare_document_checks as checks
import homecare_document_feedback as feedback
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_schema_contract as contract
import homecare_store
import homecare_testkit
from test_homecare_document_pipeline import LETTER, NOTE, REGISTRY, get, new_staff, registry_with, save, world as world

CANDIDATE, HAND_WRITTEN = "SYNTHETICCANDIDATE", "SYNTHETICEDITED"


def suggest(db, actor, document_id, *, value=CANDIDATE, now=None, **steps):
    """候補を1つ返す生成。"""
    return pipeline.generate(db, registry_with(candidates=lambda materials, items: {"assessment": value}, **steps),
                             document_id, actor=actor, now=now, suggest=True)


def confirm(db, actor, document_id):
    draft = get(db, document_id)
    with homecare_store.transaction(db):
        return lifecycle.confirm_tx(db, REGISTRY, document_id, expected_version=draft["version"],
                                    expected_digest=draft["digest"], actor=actor)


def correct(db, actor, document_id, step=lifecycle.start_correction_tx, *args):
    with homecare_store.transaction(db):
        return step(db, REGISTRY, document_id, *args, actor=actor,
                    expected_version=documents.row(db, document_id)["version"])


def rows(db):
    return [tuple(row) for row in db.execute(
        "SELECT confirmed_version,item,outcome,level,actor FROM document_feedback ORDER BY feedback_id")]


def last_session(db):
    return db.execute("SELECT session_id,binding_json FROM document_sessions ORDER BY rowid DESC").fetchone()


# ---- 記録 ----

@pytest.mark.parametrize("saved,outcome", [(CANDIDATE, "accepted"), (HAND_WRITTEN, "edited"), (None, "rejected")])
def test_the_confirmation_records_what_became_of_the_candidate(world, saved, outcome):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    session = last_session(db)["session_id"]
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": saved})
    assert rows(db) == []  # 下書きの間は残さない
    confirm(db, actor, document_id)
    assert rows(db) == [(1, "assessment", outcome, "undetermined", actor)]
    assert db.execute("SELECT session_id FROM document_feedback").fetchone()[0] == session


def test_a_generation_without_candidates_does_not_hide_the_last_suggestion(world):
    """候補を採った後に規則の値だけを作り直しても、比べる相手は候補を返した生成のまま。"""
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    pipeline.generate(db, REGISTRY, document_id, actor=actor)
    confirm(db, actor, document_id)
    assert [row[2] for row in rows(db)] == ["accepted"]


def test_the_last_suggestion_is_the_one_compared(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id, value="合成の古い候補")
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    confirm(db, actor, document_id)
    assert [row[2] for row in rows(db)] == ["accepted"]


def test_a_held_candidate_is_bound_with_its_reason_and_a_dropped_one_is_not(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id, document_checks={"nursing.any": lambda value, texts: checks.Finding("synthetic_drop")})
    assert "candidates" not in json.loads(last_session(db)["binding_json"])
    result = suggest(db, actor, document_id,
                     document_checks={"nursing.any": lambda value, texts: checks.Finding("synthetic_hold", held=True)})
    assert result["held"] and not result["candidates"]
    bound = json.loads(last_session(db)["binding_json"])["candidates"]
    assert set(bound) == {"assessment"} and bound["assessment"]["check"] == "synthetic_hold"
    assert "candidates" not in json.loads(documents.row(db, document_id)["binding_json"])  # 確定版へは写らない
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    confirm(db, actor, document_id)
    assert [row[2] for row in rows(db)] == ["accepted"]


# ---- 記録しない場面 ----

@pytest.mark.parametrize("prepare", ["rules_only", "another_staff", "expired"])
def test_without_a_usable_suggestion_the_confirmation_passes_and_records_nothing(world, prepare):
    db, actor, _visit, document_id = world
    confirmer = actor
    if prepare == "rules_only":
        pipeline.generate(db, REGISTRY, document_id, actor=actor)
    elif prepare == "expired":
        suggest(db, actor, document_id, now=time.time() - pipeline.SESSION_RETENTION - 60)
    else:
        suggest(db, actor, document_id)
    if prepare == "another_staff":
        confirmer = new_staff(db, actor)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    assert confirm(db, confirmer, document_id)["status"] == "confirmed"
    assert rows(db) == []


@pytest.mark.parametrize("candidates", [
    [1], {"assessment": {}}, {"assessment": {"digest": 1}},
    *({name: {"digest": "0" * 64}} for name in ("", "a" * 64, "\0", "\ud800")),
], ids=["list", "no_digest", "digest_type", "empty_name", "long_name", "nul_name", "surrogate_name"])
def test_a_broken_binding_never_blocks_the_confirmation(world, candidates):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    binding = json.loads(last_session(db)["binding_json"]) | {"candidates": candidates}
    db.execute("UPDATE document_sessions SET binding_json=?", (json.dumps(binding),))
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    assert confirm(db, actor, document_id)["status"] == "confirmed"
    assert rows(db) == []


@pytest.mark.parametrize("binding", ["[]", '["candidates"]', '"x"', "null", "1"])
def test_a_binding_that_is_not_an_object_is_not_skipped_for_an_older_suggestion(world, binding):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    suggest(db, actor, document_id, value="合成の新しい候補")
    db.execute("UPDATE document_sessions SET binding_json=? WHERE session_id=?", (binding, last_session(db)["session_id"]))
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    assert confirm(db, actor, document_id)["status"] == "confirmed"
    assert rows(db) == []


def test_a_later_suggestion_of_another_staff_member_is_not_attributed_to_the_confirmer(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    suggest(db, new_staff(db, actor), document_id, value="合成の別の候補")
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    confirm(db, actor, document_id)
    assert rows(db) == []


def test_a_generation_whose_binding_cannot_be_written_still_returns_its_candidates(world):
    db, actor, _visit, document_id = world
    db.execute("CREATE TRIGGER reject_binding BEFORE UPDATE ON document_sessions "
               "WHEN json_type(NEW.binding_json,'$.candidates') IS NOT NULL "
               "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    result = suggest(db, actor, document_id)
    assert result["candidates"] == {"assessment": CANDIDATE} and result["document"]["generated"]
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    confirm(db, actor, document_id)
    assert rows(db) == []


# ---- 再送と訂正 ----

def test_a_resent_confirmation_adds_no_row(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    draft = get(db, document_id)
    for _attempt in range(2):
        with homecare_store.transaction(db):
            lifecycle.confirm_tx(db, REGISTRY, document_id, expected_version=draft["version"],
                                 expected_digest=draft["digest"], actor=actor)
    assert len(rows(db)) == 1


def test_a_correction_counts_only_the_candidates_made_during_it(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": CANDIDATE})
    confirm(db, actor, document_id)
    # 前の版の候補も、やめた訂正の中の候補も、次の版では数えない。
    correct(db, actor, document_id, lifecycle.start_correction_tx, "合成の理由")
    suggest(db, actor, document_id, value="合成のやめた候補")
    correct(db, actor, document_id, lifecycle.cancel_correction_tx)
    correct(db, actor, document_id, lifecycle.start_correction_tx, "合成の理由")
    confirm(db, actor, document_id)
    assert [row[:3] for row in rows(db)] == [(1, "assessment", "accepted")]
    correct(db, actor, document_id, lifecycle.start_correction_tx, "合成の理由")
    suggest(db, actor, document_id, value="合成の新しい候補")
    confirm(db, actor, document_id)
    assert [row[:3] for row in rows(db)] == [(1, "assessment", "accepted"), (3, "assessment", "edited")]


# ---- 台帳 ----

def test_a_record_that_cannot_be_written_undoes_the_confirmation(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見"})
    db.execute("CREATE TRIGGER reject_feedback BEFORE INSERT ON document_feedback "
               "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    before = get(db, document_id)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic"):
        confirm(db, actor, document_id)
    assert get(db, document_id) == before and before["status"] == "draft"
    assert db.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 0


def test_no_text_of_the_candidate_or_the_value_is_kept_or_logged(world, caplog, capfd):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    assert CANDIDATE not in "\n".join(db.iterdump())
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": HAND_WRITTEN})
    confirm(db, actor, document_id)
    assert [row[2] for row in rows(db)] == ["edited"]
    assert CANDIDATE not in "\n".join(db.iterdump())
    # 人が書いた値は確定版だけが持つ。
    kept = [str(tuple(row)) for table in ("document_feedback", "document_sessions", "audit_events")
            for row in db.execute(f"SELECT * FROM {table}")]
    assert not any(HAND_WRITTEN in row for row in kept)
    printed = capfd.readouterr()
    assert not any(text in caplog.text + printed.out + printed.err for text in (CANDIDATE, HAND_WRITTEN))


def test_a_record_is_append_only_and_one_per_item_of_a_version(world):
    db, actor, _visit, document_id = world
    suggest(db, actor, document_id)
    save(db, actor, document_id, {"memo": "合成の所見"})
    confirm(db, actor, document_id)
    for statement in ("UPDATE document_feedback SET level='x'", "DELETE FROM document_feedback"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(statement)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.execute("INSERT INTO document_feedback(document_id,confirmed_version,item,session_id,outcome,actor,created_at) "
                   "SELECT document_id,confirmed_version,item,session_id,outcome,actor,created_at FROM document_feedback")
    # 生成の束縛が保持期間を過ぎて消えても、記録は残る。
    db.execute("DELETE FROM document_sessions")
    assert len(rows(db)) == 1


def test_values_that_are_not_text_are_compared_too(world):
    db, actor, _visit, document_id = world
    fields = tuple(dataclasses.replace(f, type="integer") if f.item == "assessment" else f for f in NOTE.fields)
    registry = registry_with(documents=(dataclasses.replace(NOTE, fields=fields), LETTER),
                             candidates=lambda materials, items: {"assessment": 0})
    pipeline.generate(db, registry, document_id, actor=actor, suggest=True)
    digest = json.loads(last_session(db)["binding_json"])["candidates"]["assessment"]["digest"]
    assert digest == feedback._digest(0) != feedback._digest(False)


def test_the_ledger_before_this_table_upgrades_or_stays_as_it_was(tmp_path):
    core, pharmacy = REGISTRY.modules[0], homecare_testkit.pharmacy_before_core_coverages(tmp_path)
    entries = homecare_store._compiled_migrations(core.migrations)
    (number,) = [entry[0] for entry in entries if entry[1].endswith("_document_feedback.sql")]
    folder = tmp_path / "before"
    folder.mkdir()
    for _number, name, sql, _digest in entries[:number - 1]:
        (folder / name).write_text(sql, encoding="utf-8")
    older = [dataclasses.replace(core, migrations=folder), pharmacy]
    path = tmp_path / "homecare.db"
    with contextlib.closing(homecare_store.connect(path, older)) as db:
        before = contract.schema_dump(db)
    # 表を作った後で止まれば、表も残らない。
    broken = folder / entries[number - 1][1]
    broken.write_text(entries[number - 1][2] + "\nINSERT INTO missing_table VALUES(1);\n", encoding="utf-8")
    with pytest.raises(sqlite3.OperationalError):
        homecare_store.connect(path, older)
    broken.unlink()
    with contextlib.closing(homecare_store.connect(path, older, migrate=False)) as db:
        assert contract.schema_dump(db) == before
    broken.write_text(entries[number - 1][2], encoding="utf-8")
    with contextlib.closing(homecare_store.connect(path, older)) as db:
        assert rows(db) == []
