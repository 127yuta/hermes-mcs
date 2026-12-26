"""読み取った用法の文字から正式な用法への、事業所の対応（#1429）。人が選んだものだけを覚え、推定では作らない。

鍵はコードに入っていた用法の文字そのもので、患者の前回の値ではない。手入力の候補（用法の定型）とは別に持ち、
そちらには混ぜない。用法マスタの版が変わった対応は、人が選び直すまで当てない。外しても行は消さず、選び直すと
戻る。読み取りからの登録で選んだ用法は自動で覚える。すでに有効な対応や、撮った後にほかの人が変えた対応は
そのまま残し（変えるときは一覧で外してから選び直す）、登録は止めない。監査には番号・正式なコード・版だけを残し、
読んだ文字は載せない。
"""
from __future__ import annotations

import time
import unicodedata

from homecare_records import InvalidFields
from homecare_store import Conflict, audit, transaction
from mcs_util import positive
from pharmacy_staff import require_master_editor
import pharmacy_usage_master as master

KIND_SAVE = "pharmacy.read-mapping.save"
KIND_REMOVE = "pharmacy.read-mapping.remove"
# 表 3-23 の用法名称は 100 バイトまで。文字数で同じ上限にする。
MAX_TEXT = 100


def valid_source(text):
    """表 3-23 の用法名称として来うる文字だけ。区切り・改行・制御文字・前後の空白は無い。"""
    return (isinstance(text, str) and 0 < len(text) <= MAX_TEXT and text == text.strip(" \u3000")
            and not any(c == "," or unicodedata.category(c).startswith("C") for c in text))


def get(db, mapping_id):
    row = db.execute("SELECT * FROM pharmacy_read_usage_mappings WHERE mapping_id=?", (mapping_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _audited(row):
    return {key: row[key] for key in ("mapping_id", "usage_code", "edition", "removed_at", "version")}


def _current(row):
    """今の用法マスタで、同じ正式名のまま選べるか。"""
    entry = master.get(row["usage_code"])
    return row["edition"] == master.EDITION and entry is not None and entry["name"] == row["usage_name"]


def _rows(db, texts):
    wanted = sorted({text for text in texts if isinstance(text, str) and text})
    if not wanted:
        return []
    marks = ",".join("?" * len(wanted))
    return [dict(row) for row in db.execute(
        f"SELECT * FROM pharmacy_read_usage_mappings WHERE source_text IN ({marks})", wanted)]


def _applicable(rows):
    return {row["source_text"]: {"mapping_id": row["mapping_id"], "code": row["usage_code"], "name": row["usage_name"],
                                 "version": row["version"]}
            for row in rows if row["removed_at"] is None and _current(row)}


def _versions(rows):
    return {row["source_text"]: row["version"] for row in rows}


def for_scan(db, texts) -> tuple[dict, dict]:
    """撮影後の同じ行から、初期値に使える対応と、登録時に照合する全行の版を取り出す。"""
    rows = _rows(db, texts)
    return _applicable(rows), _versions(rows)


def applicable(db, texts) -> dict:
    """読んだ用法の文字ごとに、当ててよい対応（外していない・今の版）。無ければ含めない。"""
    return _applicable(_rows(db, texts))


def versions(db, texts) -> dict:
    """文字ごとの行の版。外した行・古い版の行も含める（覚える時に、撮った後の変更を見つけるため）。"""
    return _versions(_rows(db, texts))


def listing(db) -> dict:
    """外したものも含めた全部。``current`` が偽の対応は版の違いなどで当たらない。"""
    rows = [dict(row) for row in db.execute(
        "SELECT m.*, s.name AS chosen_by_name FROM pharmacy_read_usage_mappings m "
        "LEFT JOIN staff s ON s.staff_id=m.chosen_by")]
    for row in rows:
        row["current"] = _current(row)
    rows.sort(key=lambda row: (row["removed_at"] is not None, row["source_text"], row["mapping_id"]))
    return {"items": rows, "edition": master.EDITION}


def _outcome(row, code, expected_version):
    """覚えるとこの行がどうなるか。すでに有効な対応や、撮った後に変わった対応はそのまま残す（``kept``）。"""
    if (None if row is None else row["version"]) != expected_version:
        return "kept"
    if row is None or row["removed_at"] is not None or not _current(row):
        return "added"
    return "unchanged" if row["usage_code"] == code else "kept"


def upcoming(db, chosen) -> list:
    """登録すると新しく覚える対応（確認の画面に出す）。``chosen`` は（文字, コード, 撮った時の行の版）の並び。"""
    rows = {row["source_text"]: row for row in _rows(db, [text for text, _, _ in chosen])}
    return [{"read": text, "usage": master.get(code)["name"]} for text, code, version in chosen
            if _outcome(rows.get(text), code, version) == "added"]


def remember_tx(db, text, code, *, actor, expected_version):
    """登録の取引の中で、人が選んだ正式な用法を覚える。原文指定（ダミーのコード）は覚えない。

    ``expected_version`` は撮った時の行の版（行が無かったなら None）。戻り値は（``added``・``unchanged``・
    ``kept``, 対応の番号）。すでに有効な対応があるときは自動で上書きせず ``kept`` にする。"""
    if not db.in_transaction:
        raise RuntimeError("remember_tx runs inside the registration transaction")
    require_master_editor(db, actor)
    entry = master.get(code) if code != master.DUMMY_CODE else None
    if not valid_source(text):
        raise InvalidFields(["usage_text"])
    if entry is None:
        raise InvalidFields(["usage_code"])
    if expected_version is not None and type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    now = time.time()
    before = next(iter(_rows(db, [text])), None)
    outcome = _outcome(before, code, expected_version)
    if outcome in ("kept", "unchanged"):
        return outcome, before["mapping_id"] if before else None
    if before is None:
        mapping_id = db.execute(
            "INSERT INTO pharmacy_read_usage_mappings(source_text,usage_code,usage_name,edition,chosen_at,chosen_by,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (text, code, entry["name"], master.EDITION, now, actor, now, now)).lastrowid
        audit(db, actor, KIND_SAVE, mapping_id, None, _audited(get(db, mapping_id)))
        return outcome, mapping_id
    db.execute("UPDATE pharmacy_read_usage_mappings SET usage_code=?,usage_name=?,edition=?,chosen_at=?,chosen_by=?,"
               "removed_at=NULL,removed_by=NULL,version=version+1,updated_at=? WHERE mapping_id=?",
               (code, entry["name"], master.EDITION, now, actor, now, before["mapping_id"]))
    audit(db, actor, KIND_SAVE, before["mapping_id"], _audited(before), _audited(get(db, before["mapping_id"])))
    return outcome, before["mapping_id"]


def remove(db, mapping_id, *, expected_version, actor):
    """次の読み取りから当てない。行は誰がいつ外したかと一緒に残る。"""
    with transaction(db):
        require_master_editor(db, actor)
        if not positive(mapping_id) or type(expected_version) is not int:
            raise InvalidFields(["expected_version" if positive(mapping_id) else "id"])
        before = get(db, mapping_id)
        if before["version"] != expected_version or before["removed_at"] is not None:
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("UPDATE pharmacy_read_usage_mappings SET removed_at=?,removed_by=?,version=version+1,updated_at=? "
                   "WHERE mapping_id=? AND version=?", (now, actor, now, mapping_id, expected_version))
        after = get(db, mapping_id)
        audit(db, actor, KIND_REMOVE, mapping_id, _audited(before), _audited(after))
        return after
