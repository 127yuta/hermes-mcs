"""cloud_compare_label_queue: read-only disagreement ranking over a synthetic temp ledger."""
from contextlib import closing
import json
import time

import cloud_compare_label_queue as queue_cli
from common_testkit import make_ledger

MARK = "SYNTHETIC-氏名-本文-0000"


def _measured(local, cloud, matched, **extra):
    return {"version": 2, "route": "reextract", "units": 1, "local_facts": local,
            "cloud_facts": cloud, "matched": matched, "validated": cloud, "validated_units": 1,
            "rejected": 0, "held": 0, "repairs": 1, **extra}


def _ledger(tmp_path, metas):
    with closing(make_ledger(tmp_path)) as led:
        ids = [led.artifact_add("cloud_compare_v1", "{}", project_id=pid, meta=meta)
               for pid, meta in metas]
        led.artifact_add("extraction", MARK, project_id=1, meta={"local_facts": 99, "cloud_facts": 0,
                                                                  "matched": 0})
    return tmp_path / "ledger.db", ids


def test_ranks_by_disagreement_and_counts_exclusions(tmp_path):
    path, ids = _ledger(tmp_path, [
        (11, _measured(5, 5, 5)),                                   # mismatch 0
        (12, _measured(4, 1, 1)),                                   # mismatch 3
        (13, _measured(2, 6, 1, route="patient_context")),          # mismatch 6
        (14, _measured(3, 0, 0)),                                   # mismatch 3, later id
        (15, {"version": 2, "route": "reextract", "local_facts": 3, "cloud_facts": None,
              "matched": None, "unit": "ab" * 16, "uncompared": "pending"}),
        (16, _measured(3, None, None)),
        (17, _measured(1, 1, 2)),                                   # matched > min: invalid
    ])
    report = queue_cli.queue(str(path), days=1, limit=3)
    assert [r["project_id"] for r in report["rows"]] == [13, 12, 14]
    top = report["rows"][0]
    assert top == {"artifact_id": ids[2], "project_id": 13, "route": "patient_context",
                   "created_at": top["created_at"], "local_facts": 2, "cloud_facts": 6,
                   "matched": 1, "rejected": 0, "held": 0, "repairs": 1,
                   "local_only": 1, "cloud_only": 5, "mismatch": 6}
    assert report["ranked"] == 4
    assert report["excluded"] == {"pending": 1, "unmeasured": 1, "invalid": 1}
    only = queue_cli.queue(str(path), days=1, route="patient_context")
    assert [r["project_id"] for r in only["rows"]] == [13]


def test_output_has_no_text_names_or_unit_keys(tmp_path, capsys):
    path, _ = _ledger(tmp_path, [(21, _measured(2, 0, 0, route=MARK, unit="cd" * 16,
                                                note=MARK, rejected=MARK))])
    for flag in ([], ["--json"]):
        assert queue_cli.main(["--db", str(path), *flag]) == 0
        out = capsys.readouterr().out
        assert MARK not in out and "cd" * 16 not in out
    row, = queue_cli.queue(str(path))["rows"]
    assert row["route"] == "other" and row["rejected"] is None


def test_window_row_budget_and_deadline_are_not_partial_lists(tmp_path):
    path, _ = _ledger(tmp_path, [(31, _measured(2, 0, 0)), (32, _measured(1, 0, 0))])
    assert queue_cli.queue(str(path), now=time.time() + 10 * 86400, days=1)["ranked"] == 0
    assert queue_cli.queue(str(path), read_rows=1) == {"unknown": "row_budget_exceeded"}
    assert queue_cli.queue(str(path), read_seconds=-1) == {"unknown": "deadline"}
    assert queue_cli.queue(str(tmp_path / "missing.db")) == {"unknown": "ledger_unreadable"}


def test_opens_read_only(tmp_path):
    path, _ = _ledger(tmp_path, [(41, _measured(2, 1, 1))])
    before = path.read_bytes()
    queue_cli.queue(str(path))
    assert path.read_bytes() == before
    assert json.loads(json.dumps(queue_cli.queue(str(path))))["ranked"] == 1
