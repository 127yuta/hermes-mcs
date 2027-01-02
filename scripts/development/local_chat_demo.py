#!/usr/bin/env python3
"""Create a completely synthetic snapshot for the local patient chat demonstration."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401
from ledger import Ledger, publish_snapshot
from mcs_contract import Message
from patient_context import extract_context
from inference_version import CURRENT_VERSION, VERSION_KEY
from semantic_projection import PROJECTION_VERSION

# These handwritten projections exercise the same summary renderer as a saved
# post. Leave one reply and both other patients unsummarized to show the fallback.
_SUMMARY = {
    1: {"summary": "朝食は全量摂取。水分摂取の状況を引き続き確認", "vitals": {"bt": 36.5}},
    2: {"summary": "服薬カレンダーを確認。次回の訪問で残薬を確認予定"},
    4: {"summary": "ご家族は金曜日の午後の訪問を希望",
        "requests": [{"action": "訪問日時の調整", "evidence": "金曜日の午後を希望されています。"}]},
    5: {"summary": "金曜日14時で調整中。確定後に共有予定"},
    6: {"summary": "同日の訪問で調整可能"},
    7: {"summary": "食欲に変化なし。室内歩行あり", "vitals": {"bt": 36.6}},
}


def _picture(width, height, colour):
    """A small synthetic PNG: one colour growing lighter from top to bottom."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes(min(255, part + y * 2) for part in colour) * width for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _store_pictures(db, folder):
    """Two stored pictures on post 7, so the page has images to show. ``folder`` must be new."""
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    for attachment_id, name, colour in ((9001, "合成_食事の写真.png", (196, 150, 90)),
                                        (9002, "合成_歩行の様子.png", (90, 150, 170))):
        data, path = _picture(96, 72, colour), folder / str(attachment_id)
        path.write_bytes(data)
        path.chmod(0o600)
        # The ledger tells a post's files apart by file_id.
        db.execute("INSERT INTO attachments(attachment_id,message_id,file_id,name,state,bytes,sha256,local_path) "
                   "VALUES(?,7,?,?,'downloaded',?,?,?)",
                   (attachment_id, f"synthetic-{attachment_id}", name, len(data), hashlib.sha256(data).hexdigest(),
                    str(path)))


def create(output, *, admission_example=False, attachment_dir=None):
    """Build the snapshot under the new directory ``output``. ``attachment_dir`` also stores two synthetic
    pictures there; it must be the attachment folder of the root the page is served from, and must not exist."""
    output = Path(output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    path = output / "synthetic-ledger.db"
    store = Ledger(str(path))
    try:
        with store.db:
            for pid, name in ((101, "デモ 花子"), (102, "サンプル 太郎"), (103, "テスト さくら")):
                store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,is_archived,history_floor) "
                                 "VALUES(?,?,'incomplete',0,NULL)", (pid, name))
        followup = ("テストさくらさんは入院中です。入院日は確認中です。" if admission_example
                    else "テストさくらさんの合成記録です。次週のサービス予定を確認中です。")
        rows = [
            (1, 101, None, "2026-11-16T09:00:00+09:00", "訪問看護 デモ", "看護師", "病名: 合成デモ疾患A\nADL: 歩行は見守り\n生活環境: 長女と同居\nアレルギー: なし\n訪問しました。体温36.5℃。朝食は全量摂取されています。\n水分摂取の状況を引き続き確認します。", 0),
            (2, 101, None, "2026-11-17T10:20:00+09:00", "薬局 サンプル", "薬剤師", "服薬カレンダーを確認しました。飲み忘れの記録はありません。\n次回訪問時に残薬を確認予定です。", 1),
            (3, 101, 2, "2026-11-17T11:05:00+09:00", "訪問看護 デモ", "看護師", "共有ありがとうございます。次回の訪問で服薬状況を確認します。", 0),
            (4, 101, None, "2026-11-18T09:15:00+09:00", "ケア担当 テスト", "介護支援専門員", "ご家族より、今週の訪問予定について相談がありました。\n金曜日の午後を希望されています。", 2),
            (5, 101, 4, "2026-11-18T09:45:00+09:00", "訪問看護 デモ", "看護師", "金曜日14時で調整しています。確定しましたら共有します。", 0),
            (6, 101, 4, "2026-11-18T10:10:00+09:00", "薬局 サンプル", "薬剤師", "同日の訪問で調整可能です。", 0),
            (7, 101, None, "2026-11-18T13:30:00+09:00", "訪問看護 デモ", "看護師", "本日の訪問記録を添付しました。\n体温36.6℃、食欲に変化なし。室内を歩行されています。", 0),
            (8, 102, None, "2026-11-18T10:00:00+09:00", "薬局 サンプル", "薬剤師", "病名: 合成デモ疾患B\nADL: 自立\nサンプル太郎さんの合成記録です。お薬の受け取り予定を確認しました。", 0),
            (9, 103, None, "2026-11-18T11:00:00+09:00", "ケア担当 テスト", "介護支援専門員", followup, 0),
        ]
        messages = [Message(mid, pid, parent, 100 + mid % 3, sender, "staff", profession,
                            "合成デモ事業所", stamp, text.replace("\n", "<br>"), "full", False, replies)
                    for mid, pid, parent, stamp, sender, profession, text, replies in rows]
        store.save_messages(messages)
        with store.db:
            store.db.execute("INSERT INTO attachments(message_id,name,state,bytes,error) "
                             "VALUES(7,'合成_訪問記録.pdf','failed',0,'download_failed')")
            if attachment_dir is not None:
                _store_pictures(store.db, attachment_dir)
            for message in messages:
                store.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=?",
                                 (int(datetime.fromisoformat(message.posted_at).timestamp()), message.message_id))
                row = store.db.execute("SELECT body_text,content_hash FROM messages WHERE message_id=?",
                                       (message.message_id,)).fetchone()
                store.artifact_add_tx("extract_v1", json.dumps(
                    {"patient_context": extract_context(row[0])}, ensure_ascii=False),
                    project_id=message.project_id, message_id=message.message_id,
                    meta={"hash": row[1], VERSION_KEY: CURRENT_VERSION})
                if summary := _SUMMARY.get(message.message_id):
                    store.artifact_add_tx("canonical_projection", json.dumps(summary, ensure_ascii=False),
                                          project_id=message.project_id, message_id=message.message_id,
                                          meta={"hash": row[1], VERSION_KEY: CURRENT_VERSION,
                                                "projection_version": PROJECTION_VERSION})
        return publish_snapshot(str(path), str(output / "snapshots"))
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory; existing paths are refused")
    parser.add_argument("--synthetic-attachments", action="store_true",
                        help="Also store two synthetic pictures in the attachment folder of MCS_ROOT, which must "
                             "not exist yet; use only with a scratch MCS_ROOT")
    args = parser.parse_args()
    if args.synthetic_attachments:
        from mcs_util import ATTACH_DIR
    print(create(args.output, attachment_dir=ATTACH_DIR if args.synthetic_attachments else None))
