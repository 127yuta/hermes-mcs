"""台帳のファイルの OCR 入口（#708）— 完全合成、スタブの実行環境だけ。"""
import pytest

import homecare_ocr as ocr


def _file(db, kind="document", sha="sha-1"):
    db.execute("INSERT OR IGNORE INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    db.execute("INSERT OR IGNORE INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO patient_files(patient_id, kind, title, format, size, sha256, added_by, added_at)"
               " VALUES(1, ?, '書類', 'jpeg', 100, ?, 1, 0)", (kind, sha))
    db.commit()
    return db.execute("SELECT * FROM patient_files ORDER BY file_id DESC").fetchone()


def test_failed_page_only_retried_and_done_not_reprocessed(db):
    f = _file(db)
    calls = []

    def runner(page):
        calls.append(page)
        if page == "p2-bad":
            raise RuntimeError("ocr failed")
        return {"text": f"text-of-{page}"}

    found = ocr.process_file(db, f, ["p1", "p2-bad"], "rt-v1", runner)
    assert found["processed"] == 1 and found["failed"] == 1
    # 再試行: 読めたページは再処理しない、失敗分だけ
    calls.clear()

    def runner2(page):
        calls.append(page)
        return {"text": "fixed"}

    found2 = ocr.process_file(db, f, ["p1", "p2-bad"], "rt-v1", runner2)
    assert found2["reused"] == 1 and calls == ["p2-bad"]  # 失敗分だけ再試行、既に読めたページの再処理0


def test_no_cross_patient_reuse(db):
    f1 = _file(db)
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(2, '別患者', '000', 0, 0)")
    db.execute("INSERT INTO patient_files(patient_id, kind, title, format, size, sha256, added_by, added_at)"
               " VALUES(2, 'document', '同じ画像', 'jpeg', 100, 'sha-1', 1, 0)")
    db.commit()
    f2 = db.execute("SELECT * FROM patient_files WHERE patient_id=2").fetchone()
    ocr.process_file(db, f1, ["p1"], "rt-v1", lambda p: {"text": "same-image-text"})
    # 同じ画像（同じsha）でも別患者のファイルは未読——画像の一致だけで文字を流用しない
    found = ocr.read_text(db, f2["file_id"], "rt-v1", "sha-1", "sha-1")
    assert found["usable"] is False and "未取得です" in found["note"]


def test_file_hash_change_marks_stale(db):
    f = _file(db)
    ocr.process_file(db, f, ["p1"], "rt-v1", lambda p: {"text": "x"})
    found = ocr.read_text(db, f["file_id"], "rt-v1", "sha-2-changed", "sha-1")
    assert found["usable"] is False and "変わっています" in found["note"]


def test_withdrawal_deletes_texts_and_photos_not_read(db):
    f = _file(db)
    ocr.process_file(db, f, ["p1"], "rt-v1", lambda p: {"text": "x"})
    ocr.withdraw(db, f["file_id"])
    assert db.execute("SELECT count(*) FROM file_texts WHERE file_id=?", (f["file_id"],)).fetchone()[0] == 0
    photo = _file(db, kind="other", sha="sha-p")
    found = ocr.process_file(db, photo, ["p1"], "rt-v1", lambda p: {"text": "x"})
    assert found["state"] == "out_of_scope"


def test_states_disabled_memory_and_unread_not_empty(db):
    f = _file(db)
    assert ocr.process_file(db, f, ["p1"], "rt-v1", lambda p: {"text": "x"}, enabled=False)["state"] == "disabled"
    assert "手入力がそのまま使えます" in ocr.process_file(db, f, ["p1"], "rt-v1", lambda p: {"text": "x"}, enabled=False)["note"]
    assert ocr.process_file(db, f, ["p1"], "rt-v1", lambda p: {"text": "x"}, memory_ok=False)["state"] == "memory_deferred"
    # 2ページ中1ページ失敗: 失敗ページは unread、空文書ではない
    def runner(page):
        if page == "bad":
            raise RuntimeError()
        return {"text": "ok"}
    ocr.process_file(db, f, ["good", "bad"], "rt-v1", runner)
    found = ocr.read_text(db, f["file_id"], "rt-v1", "sha-1", "sha-1")
    assert found["pages"][1]["status"] == "unread" and found["pages"][1]["text"] is None


def test_no_mcs_artifacts_writes():
    """このモジュールは原本DBへの参照を持たない（構造で固定）。"""
    import inspect
    src = inspect.getsource(ocr)
    assert "artifacts" not in src and "mcs_db" not in src
