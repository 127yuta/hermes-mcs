"""患者単位の抽出と利用停止・削除（#1195）。

開示の請求には読取り専用の抽出で応え、利用停止・削除の請求にはプレビュー→人の承認→一括実行→
実行の記録（receipt）で応える。原本となる監査・閲覧の記録と、追記専用に設計された表は消さず、
理由をレシートに示す。判断は人が行う。実データへの操作は施設の責任で行う。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _mcs_path  # noqa: E402, F401
from cli_args import JapaneseArgumentParser  # noqa: E402

# Append-only by design (triggers reject UPDATE/DELETE). They are the tamper-evident record itself;
# erasing them would destroy the proof of what happened, so the procedure keeps them and says why.
PROTECTED_TABLES = {"patient_external_ids", "referral_stages", "import_batches", "import_records",
                    "audit_log", "access_log", "output_events"}
PROTECTED_REASON = "追記専用の記録で、改ざん防止の構造上そのままでは消せません。法令上の保存と照合のため残します"


def _connect(path, write=False):
    """Read paths open the ledger read-only; only the approved erasure writes."""
    if write:
        db = sqlite3.connect(path)
    else:
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def patient_tables(db):
    """Ledger tables carrying a patient_id column, discovered from the schema itself."""
    found = {}
    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        name = row[0]
        columns = [col[1] for col in db.execute(f"PRAGMA table_info({name})")]
        if "patient_id" in columns:
            found[name] = [col[1] for col in db.execute(f"PRAGMA table_info({name})")]
    return found


def inventory(db, patient_id):
    """Per table the rows naming this patient, including kept-back rows with their reason."""
    tables, total = {}, 0
    for name in sorted(patient_tables(db)):
        rows = [dict(row) for row in db.execute(f"SELECT * FROM {name} WHERE patient_id=?", (patient_id,))]
        if rows:
            tables[name] = rows
            total += len(rows)
    return {"patient_id": patient_id, "tables": tables, "total_rows": total}


def extract(db_path, patient_id, out_dir):
    """Write every ledger row naming the patient to one JSON file per table, in a private directory.

    Read-only: nothing in the ledger changes. The output holds patient data and must stay in the
    facility's private storage; the command refuses a world-readable target."""
    db = _connect(db_path)
    try:
        found = inventory(db, patient_id)
    finally:
        db.close()
    out = Path(out_dir)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    written = []
    for name, rows in sorted(found["tables"].items()):
        target = out / f"{name}.json"
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(target, 0o600)
        written.append({"table": name, "rows": len(rows)})
    manifest = {"patient_id": patient_id, "extracted_at": time.time(), "tables": written,
                "total_rows": found["total_rows"],
                "note": "患者データを含みます。施設の非公開の場所に保管し、使用後は回収・廃棄してください。"}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def erase_preview(db, patient_id):
    """What an erasure would remove and what it would keep, per table. Changes nothing."""
    erasable, kept = {}, {}
    for name in sorted(patient_tables(db)):
        count = db.execute(f"SELECT count(*) FROM {name} WHERE patient_id=?", (patient_id,)).fetchone()[0]
        if not count:
            continue
        if name in PROTECTED_TABLES:
            kept[name] = {"rows": count, "reason": PROTECTED_REASON}
        else:
            erasable[name] = count
    return {"patient_id": patient_id, "erase": erasable, "keep": kept,
            "erase_total": sum(erasable.values()), "keep_total": sum(item["rows"] for item in kept.values())}


def erase(db_path, patient_id, *, confirm_human, reason, receipt_dir):
    """Erase the patient's rows from every erasable table in one transaction, or nothing.

    Without --confirm-human and a reason nothing is deleted. The receipt names both the removed and
    the kept rows; a failure anywhere rolls the whole erasure back. Backups keep their copies until
    their generation expires — the procedure document says so."""
    if not confirm_human or not reason or not str(reason).strip():
        raise ValueError("human_confirmation_required")
    db = _connect(db_path, write=True)
    try:
        preview = erase_preview(db, patient_id)
        removed = {}
        try:
            db.execute("BEGIN")
            for name in sorted(preview["erase"]):
                before = db.execute(f"SELECT count(*) FROM {name} WHERE patient_id=?", (patient_id,)).fetchone()[0]
                db.execute(f"DELETE FROM {name} WHERE patient_id=?", (patient_id,))
                removed[name] = before
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    receipt = {"patient_id": patient_id, "erased_at": time.time(), "reason": reason,
               "removed": removed, "removed_total": sum(removed.values()), "kept": preview["keep"],
               "backups": "バックアップに残る分は世代の保存期間まで残り、次の世代から消えます（COMPLIANCE.md）。"}
    out = Path(receipt_dir)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = out / f"erase-receipt-{patient_id}-{int(receipt['erased_at'])}.json"
    target.write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(target, 0o600)
    return receipt


def main(argv=None) -> int:
    parser = JapaneseArgumentParser(prog="patient_disclosure", description="患者単位の抽出と利用停止・削除（#1195）")
    parser.add_argument("--db", required=True, help="在宅台帳DBのパス")
    parser.add_argument("--patient", required=True, type=int, help="対象の患者ID")
    parser.add_argument("--out", help="抽出の出力先（非公開の場所）")
    parser.add_argument("--erase", action="store_true", help="削除を実行する（既定はプレビュー）")
    parser.add_argument("--confirm-human", action="store_true", help="内容を確認した本人が実行するときに指定（必須）")
    parser.add_argument("--reason", default="", help="請求の経緯・根拠（必須）")
    parser.add_argument("--receipt-dir", default="", help="実行の記録の置き場所")
    args = parser.parse_args(argv)
    if args.out:
        print(json.dumps(extract(args.db, args.patient, args.out), ensure_ascii=False, sort_keys=True))
        return 0
    db = _connect(args.db)
    try:
        preview = erase_preview(db, args.patient)
    finally:
        db.close()
    if not args.erase:
        print(json.dumps({"preview": preview, "note": "実行には --erase --confirm-human --reason が必要です"},
                         ensure_ascii=False, sort_keys=True))
        return 0
    receipt = erase(args.db, args.patient, confirm_human=args.confirm_human, reason=args.reason,
                    receipt_dir=args.receipt_dir or os.path.dirname(os.path.abspath(args.db)))
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
