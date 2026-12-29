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


def _plan(db, chosen):
    """確認と登録で同じ選択を同じ条件で調べる。撮影後の変更は一括で照合し、上書きしない。"""
    choices = {}
    for text, code, version in chosen:
        if not valid_source(text):
            raise InvalidFields(["usage_text"])
        if version is not None and type(version) is not int:
            raise InvalidFields(["expected_version"])
        if not isinstance(code, str) or code == master.DUMMY_CODE:
            raise InvalidFields(["usage_code"])
        if choices.setdefault(text, (code, version)) != (code, version):
            choices[text] = None
    rows = {row["source_text"]: row for row in _rows(db, choices)}
    entries = {}
    for text, choice in choices.items():
        if choice is None:
            continue
        code, version = choice
        if code not in entries:
            entries[code] = master.get(code)
        entry = entries[code]
        if entry is None:
            raise InvalidFields(["usage_code"])
        before = rows.get(text)
        yield text, entry, before, _outcome(before, code, version)


def upcoming(db, chosen) -> list:
    """登録すると新しく覚える対応（確認の画面に出す）。``chosen`` は（文字, コード, 撮った時の行の版）の並び。"""
    return [{"read": text, "usage": entry["name"]} for text, entry, _, outcome in _plan(db, chosen)
            if outcome == "added"]


def remember_many_tx(db, chosen, *, actor):
    """人が選んだ用法を登録と同じ取引で保存する。1処方の対応と版をまとめて読み、対象だけ監査する。"""
    if not db.in_transaction:
        raise RuntimeError("remember_tx runs inside the registration transaction")
    require_master_editor(db, actor)
    outcomes = []
    now = time.time()
    for text, entry, before, outcome in _plan(db, chosen):
        if outcome != "added":
            outcomes.append((outcome, before["mapping_id"] if before else None))
            continue
        if before is None:
            after = db.execute(
                "INSERT INTO pharmacy_read_usage_mappings(source_text,usage_code,usage_name,edition,chosen_at,chosen_by,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?) RETURNING *",
                (text, entry["code"], entry["name"], master.EDITION, now, actor, now, now)).fetchone()
        else:
            after = db.execute(
                "UPDATE pharmacy_read_usage_mappings SET usage_code=?,usage_name=?,edition=?,chosen_at=?,chosen_by=?,"
                "removed_at=NULL,removed_by=NULL,version=version+1,updated_at=? WHERE mapping_id=? RETURNING *",
                (entry["code"], entry["name"], master.EDITION, now, actor, now, before["mapping_id"])).fetchone()
        audit(db, actor, KIND_SAVE, after["mapping_id"], _audited(before) if before else None, _audited(after))
        outcomes.append((outcome, after["mapping_id"]))
    return outcomes


def remember_tx(db, text, code, *, actor, expected_version):
    """1件の対応を登録する。撮影時の版が違う時や有効な対応は上書きしない。"""
    return remember_many_tx(db, [(text, code, expected_version)], actor=actor)[0]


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
