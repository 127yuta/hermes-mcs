"""Send a few invented posts through the ordinary extraction, to see what a comparison does to waiting work.

``local_backend_requests.py FOLDER`` makes FOLDER with a ledger of its own at the first call. Each call is one
ordinary pass over it, with the local model only, and prints counts. Run it during a comparison and again after
the original model is back: the first pass must hold every post back, and the later ones must finish each once.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

import extract_llm  # noqa: E402
from ledger import Ledger  # noqa: E402
from mcs_contract import Message  # noqa: E402

POSTS = tuple(f"合成の依頼{number}番 カロナール服用" for number in (1, 2, 3))
FILE = "synthetic-requests.db"


def _seed(ledger):
    """Put only the acceptance posts in a new ledger."""
    ledger.ensure_patient(1)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ledger.save_messages([
        Message(message_id=number, project_id=1, parent_id=None, sender_id=1, sender_name="合成", sender_type="user",
                profession="", organization="", posted_at=now, body_html=body, body_state="full", is_unread=False,
                reply_count=0) for number, body in enumerate(POSTS, 1)])


def _identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise FileExistsError
    return f"{info.st_dev}:{info.st_ino}"


def once(folder):
    """One ordinary pass: how many posts it finished, held back or failed, and the results kept so far."""
    path, marker = folder / FILE, folder / ".synthetic-requests"
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        # Opening a Ledger can change permissions and migrate it. Check ownership before that happens.
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or not marker.is_file() or marker.is_symlink() or marker.read_text() != _identity(path)):
            raise
        new = False
    else:
        new = True
    ledger = Ledger(str(path))
    try:
        if new:
            _seed(ledger)
            with marker.open("x") as stream:
                stream.write(_identity(path))
        rows = ledger.db.execute("SELECT message_id,project_id,body_text FROM messages ORDER BY message_id LIMIT ?",
                                 (len(POSTS) + 1,))
        if [tuple(row) for row in rows] != [(i, 1, body) for i, body in enumerate(POSTS, 1)]:
            raise ValueError("unexpected messages")
        report = extract_llm.run_pending(ledger, limit=len(POSTS), budget_s=900, allow_cloud=False)
        return {"requests": len(POSTS), **{name: report[name] for name in ("done", "deferred", "failed")},
                "saved": len(ledger.artifacts(extract_llm.KIND))}
    finally:
        ledger.close()


def main():
    parser = argparse.ArgumentParser(description="合成の依頼を通常の情報抽出に1回通し、件数を表示する")
    parser.add_argument("folder", type=Path, help="この確認だけに使うフォルダー。初回は、まだない場所を指定する")
    try:
        print(json.dumps(once(parser.parse_args().folder)))
    except Exception as error:                  # its text could quote a path
        sys.exit(type(error).__name__)


if __name__ == "__main__":
    main()
