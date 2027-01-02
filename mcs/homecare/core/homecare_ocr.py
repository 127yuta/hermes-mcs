"""台帳のファイルを OCR にかける入口（#708）。文字は台帳の側だけに置く。

- 原本DB へは1行も書かない（このモジュールは原本DBへの参照を持たない）
- 既定で読むのは書類だけ（所有者の決定: 処方箋・指示書等。写真は読まない）
- 読んだ文字は元のファイルと同じ期間持ち、ファイルを消したら一緒に消す
- 原本の版・ページ・読取条件（実行環境の版）が一致する既存の結果を再利用し、読めたページを再処理しない
- 2ページ中1ページの失敗は失敗分だけ再試行する。別の患者への結果の流用はしない（再利用は file_id の中だけ）
- ファイルのハッシュや実行環境の版が変わった文字は「今のものではない」
- 未読のページは未取得で、空の文書と誤認しない
- 同じ画像でも MCS の添付と台帳の資料で利用範囲が違うとき、画像の一致だけで文字や許可を流用しない"""
from __future__ import annotations

READABLE_KINDS = ("directions", "document")  # 所有者の決定: 書類だけ。写真（other）は読まない
FAILURE_CODES = ("memory_deferred", "runtime_error", "invalid_output", "disabled")

STATES = ("disabled", "queued", "memory_deferred", "failed", "done", "out_of_scope")


def readable(file_row):
    return file_row["kind"] in READABLE_KINDS and not file_row["withdrawn_at"]


def process_file(db, file_row, pages, runtime_version, runner, now=0, memory_ok=True, enabled=True):
    """pages: 画像のページの一覧（何でもよい不透過な参照）。runner(page) -> {"text":..., "tables_unrecovered":...}。
    runner は例外を投げてよい（失敗のページだけ残る）。返り値はページごとの結果と再利用の数。
    enabled=False なら状態 disabled、memory_ok=False なら memory_deferred で処理しない。"""
    file_id = file_row["file_id"]
    if not readable(file_row):
        return {"state": "out_of_scope", "processed": 0, "reused": 0,
                "note": "読み取る種類ではないか、取り下げ済みです"}
    if not enabled:
        return {"state": "disabled", "processed": 0, "reused": 0,
                "note": "OCR は無効です。画像を見ながらの手入力がそのまま使えます"}
    if not memory_ok:
        return {"state": "memory_deferred", "processed": 0, "reused": 0,
                "note": "メモリー不足で見送りました。次の回に回します"}
    processed = reused = failed = 0
    for page_no, page in enumerate(pages, start=1):
        existing = db.execute(
            "SELECT status, runtime_version FROM file_texts WHERE file_id=? AND page=? AND runtime_version=?",
            (file_id, page_no, runtime_version)).fetchone()
        if existing and existing["status"] == "done":
            reused += 1  # 読めたページは再処理しない
            continue
        try:
            result = runner(page)
            text = result["text"]
            db.execute(
                "INSERT INTO file_texts(file_id, page, text, text_hash, tables_unrecovered, runtime_version, status, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(file_id, page, runtime_version) DO UPDATE SET text=excluded.text, text_hash=excluded.text_hash,"
                " tables_unrecovered=excluded.tables_unrecovered, status='done', failure_code=NULL, updated_at=excluded.updated_at",
                (file_id, page_no, text, _hash(text), int(result.get("tables_unrecovered") or 0), runtime_version, "done", now, now))
            processed += 1
        except Exception:
            db.execute(
                "INSERT INTO file_texts(file_id, page, runtime_version, status, failure_code, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(file_id, page, runtime_version) DO UPDATE SET status='failed', failure_code='runtime_error', updated_at=excluded.updated_at",
                (file_id, page_no, runtime_version, "failed", "runtime_error", now, now))
            failed += 1
    db.commit()
    state = "failed" if failed and not processed and not reused else ("done" if not failed else "failed")
    return {"state": state, "processed": processed, "reused": reused, "failed": failed,
            "note": "失敗したページだけを次の回で再試行します"}


def read_text(db, file_id, runtime_version, current_sha, file_sha):
    """今使える文字だけを返す。ファイルのハッシュが変わっていれば「今のものではない」。
    未読のページは unread で、空の文書と誤認しない。"""
    if current_sha != file_sha:
        return {"usable": False, "pages": [], "note": "ファイルが変わっています。読み直しの対象です"}
    rows = db.execute(
        "SELECT page, text, status FROM file_texts WHERE file_id=? AND runtime_version=? ORDER BY page",
        (file_id, runtime_version)).fetchall()
    if not rows:
        return {"usable": False, "pages": [], "note": "未取得です。空の文書ではありません"}
    pages = [{"page": r["page"], "text": r["text"] if r["status"] == "done" else None,
              "status": r["status"] if r["status"] == "done" else "unread"} for r in rows]
    return {"usable": any(p["text"] for p in pages), "pages": pages,
            "note": "未読のページは未取得です。空の文書と誤認しないでください"}


def withdraw(db, file_id):
    """ファイルの取り下げ・削除で文字も消す（元のファイルと同じ期間だけ持つ）。"""
    db.execute("DELETE FROM file_texts WHERE file_id=?", (file_id,))
    db.commit()


def _hash(text):
    import hashlib
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]
