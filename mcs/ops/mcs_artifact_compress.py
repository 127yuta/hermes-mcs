"""Move stored analysis results to the compressed form, or back, in short locked batches with a private record."""
from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: E402,F401

import artifact_compress_cli  # noqa: E402
import artifact_content  # noqa: E402
from cli_args import operator_hint  # noqa: E402
import locked_command  # noqa: E402
from ledger import LedgerReader  # noqa: E402
from mcs_util import valid_text  # noqa: E402
from safe_io import atomic_write  # noqa: E402

# One lock hold stays short so scheduled writers keep their turn between slices.
SLICE_SECONDS = 2.0
PAUSE_SECONDS = 0.5


def _kinds(value):
    if value is None:
        kinds = tuple(sorted(artifact_content.ENCODE_KINDS))
        if not kinds:
            raise ValueError("artifact_compress_kinds_required")
        return kinds
    kinds = tuple(part.strip() for part in value.split(","))
    if not kinds or any(not part for part in kinds):
        raise ValueError("artifact_compress_kinds_invalid")
    return kinds


def _record_path(command_id):
    folder = locked_command.ledger_path().parent / "artifact_compress"
    os.makedirs(folder, mode=0o700, exist_ok=True)
    return folder / f"{command_id}.json"


def _save(path, record):
    atomic_write(str(path), lambda f: json.dump(record, f, ensure_ascii=False, indent=2, sort_keys=True),
                 mode=0o600)


def _slice(ledger, kinds, decode_rows, after_id, deadline):
    """Run batches on one locked ledger for up to SLICE_SECONDS, never starting one past ``deadline``."""
    totals = dict.fromkeys(("rewritten", "kept", "conflict", "unreadable", "bytes_before", "bytes_after"), 0)
    until = min(time.monotonic() + SLICE_SECONDS, deadline)
    while True:
        if time.monotonic() >= deadline:
            # the lock came after the command's time limit: rewrite nothing more
            return totals, after_id, False
        batch = artifact_content.migrate_batch(ledger.db, kinds, decode_rows=decode_rows, after_id=after_id)
        for key in totals:
            totals[key] += batch[key]
        after_id = batch["next_after_id"]
        if batch["done"] or time.monotonic() >= until:
            return totals, after_id, batch["done"]


def plan(kinds, decode_rows):
    """Count what a migration would visit on a read-only connection; the ledger is not changed."""
    path = locked_command.ledger_path()
    if path.is_symlink() or not path.is_file():
        raise ValueError("ledger_unavailable")
    with closing(LedgerReader(str(path))) as reader:
        return artifact_content.migration_plan(reader.db, kinds, decode_rows=decode_rows)


def apply(kinds, decode_rows, *, reason, after_id, max_seconds):
    """Rewrite rows slice by slice under run.lock, keeping a private record of every slice."""
    if type(after_id) is not int or after_id < 0:
        raise ValueError("artifact_compress_cursor_invalid")
    if not 1 <= max_seconds <= 3600:
        raise ValueError("artifact_compress_time_invalid")
    # Refuse a kind this version does not write compressed before taking any lock.
    kinds = artifact_content.check_kinds(kinds, decode_rows)
    command_id = str(uuid.uuid4())
    path = _record_path(command_id)
    record = {"version": 1, "command_id": command_id, "mode": "decode" if decode_rows else "encode",
              "kinds": list(kinds), "reason": reason, "human_confirmed": True,
              "started_at": time.time(), "finished_at": None, "status": "running",
              "start_after_id": after_id, "next_after_id": after_id,
              "totals": dict.fromkeys(("rewritten", "kept", "conflict", "unreadable",
                                       "bytes_before", "bytes_after"), 0)}
    _save(path, record)
    deadline = time.monotonic() + max_seconds
    status = "time_limit"
    try:
        while time.monotonic() < deadline:
            result = locked_command.run_locked(
                lambda ledger: _slice(ledger, kinds, decode_rows, record["next_after_id"], deadline),
                wait_s=max(0.0, deadline - time.monotonic()))
            if result is None:
                status = "lock_busy"
                break
            totals, record["next_after_id"], done = result
            for key, value in totals.items():
                record["totals"][key] += value
            _save(path, record)
            if done:
                status = "complete"
                break
            time.sleep(PAUSE_SECONDS)
    except BaseException:
        record.update(status="failed", finished_at=time.time())
        _save(path, record)
        raise
    record.update(status=status, finished_at=time.time())
    _save(path, record)
    return {"dry_run": False, "status": status, "record": str(path), **record}


def main(argv: list[str] | None = None) -> int:
    """Print a dry-run count, or rewrite rows after an explicit human confirmation."""
    parser = artifact_compress_cli.build_parser(sorted(artifact_content.ENCODE_KINDS))
    args = parser.parse_args(argv)
    try:
        kinds = _kinds(args.kinds)
        if not args.apply:
            result = {"dry_run": True, "mode": "decode" if args.decode else "encode",
                      "kinds": plan(kinds, args.decode)}
        else:
            if not args.confirm_human or not valid_text(args.reason, 2000):
                raise ValueError("artifact_compress_confirmation_required")
            result = apply(kinds, args.decode, reason=args.reason, after_id=args.after_id,
                           max_seconds=args.max_seconds)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, sqlite3.Error) as error:
        code = error.args[0] if isinstance(error, ValueError) and error.args else None
        # Error text from SQLite or the filesystem can name private paths.
        print(json.dumps({"ok": False, "error": code if isinstance(code, str) and code.isidentifier()
                          else "artifact_compress_refused"}))
        operator_hint(artifact_compress_cli.refusal_hint(code))
        return 1
    operator_hint(artifact_compress_cli.result_hint(result))
    return 0


if __name__ == "__main__":
    sys.modules.setdefault("mcs_artifact_compress", sys.modules[__name__])
    sys.exit(main())
