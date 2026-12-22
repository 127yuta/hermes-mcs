"""Send a few invented posts through the ordinary extraction, to see what a comparison does to waiting work.

``local_backend_requests.py FOLDER`` makes FOLDER with a ledger of its own at the first call. Each call is one
ordinary pass over it, with the local model only, and prints counts. Run it during a comparison and again after
the original model is back: the first pass must hold every post back, and the later ones must finish each once.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

import extract_llm  # noqa: E402
from ledger import Ledger  # noqa: E402
from mcs_contract import Message  # noqa: E402

POSTS = tuple(f"合成の依頼{number}番 カロナール服用" for number in (1, 2, 3))
FILE = "synthetic-requests.db"


def _create(folder):
    """A new ledger with the posts. An existing folder is refused, so no other ledger is ever opened."""
    folder.mkdir(mode=0o700)
    ledger = Ledger(str(folder / FILE))
    ledger.ensure_patient(1)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ledger.save_messages([
        Message(message_id=number, project_id=1, parent_id=None, sender_id=1, sender_name="合成", sender_type="user",
                profession="", organization="", posted_at=now, body_html=body, body_state="full", is_unread=False,
                reply_count=0) for number, body in enumerate(POSTS, 1)])
    return ledger


def once(folder):
    """One ordinary pass: how many posts it finished, held back or failed, and the results kept so far."""
    ledger = Ledger(str(folder / FILE)) if (folder / FILE).is_file() else _create(folder)
    try:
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
