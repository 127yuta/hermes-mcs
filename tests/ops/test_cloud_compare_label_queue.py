"""cloud_compare_label_queue: read-only disagreement ranking over a synthetic temp ledger."""
from contextlib import closing
import json
import time

import pytest

import cloud_compare_label_queue as queue_cli
from common_testkit import make_ledger

MARK = "SYNTHETIC-氏名-本文-0000"


def _measured(local, cloud, matched, **extra):
    """A version-2 one-unit row shaped like extract_llm_provider._cloud_compare_tx writes."""
    return {"version": 2, "route": "reextract", "units": 1, "local_facts": local,
            "cloud_facts": cloud, "matched": matched, "validated": cloud,
            "validated_units": int(cloud is not None), "rejected": 0, "rejected_units": 0,
            "rejection_observations": 1, "held": 0, "held_observations": 1,
            "repairs": 1, "repaired_units": 1, "repair_observations": 1, **extra}


def _ledger(tmp_path, metas):
    with closing(make_ledger(tmp_path, data_dir=True)) as led:
        ids = [led.artifact_add("cloud_compare_v1", "{}", project_id=pid, meta=meta)
               for pid, meta in metas]
        led.artifact_add("extraction", MARK, project_id=1, meta={"local_facts": 99, "cloud_facts": 0,
                                                                  "matched": 0})
    return tmp_path / "data" / "ledger.db", ids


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
        (18, {"route": "reextract", "local_facts": 9, "cloud_facts": 0, "matched": 0}),  # legacy
        (19, _measured(9, 0, 0, units=2)),                          # not one unit: invalid
    ])
    report = queue_cli.queue(str(tmp_path), days=1, limit=3)
    assert [r["project_id"] for r in report["rows"]] == [13, 12, 14]
    top = report["rows"][0]
    assert top == {"artifact_id": ids[2], "project_id": 13, "route": "patient_context",
                   "created_at": top["created_at"], "local_facts": 2, "cloud_facts": 6,
                   "matched": 1, "rejected": 0, "held": 0, "repairs": 1,
                   "local_only": 1, "cloud_only": 5, "mismatch": 6}
    assert report["ranked"] == 4
    assert report["excluded"] == {"pending": 1, "legacy": 1, "unmeasured": 1, "invalid": 2}
    only = queue_cli.queue(str(tmp_path), days=1, route="patient_context")
    assert [r["project_id"] for r in only["rows"]] == [13]
    assert only["ranked"] == 1
    assert only["excluded"] == {"pending": 0, "legacy": 0, "unmeasured": 0, "invalid": 0}


def test_reads_rows_written_by_the_comparison_writer(tmp_path):
    import extract_llm
    with closing(make_ledger(tmp_path, data_dir=True)) as led:
        extract_llm._cloud_compare(led, route="reextract", project_id=51,
                                   local_facts={"a", "b", "c"}, cloud_facts={"c", "d"},
                                   rejected=1, held=0, repairs=0)
        extract_llm._cloud_compare(led, route="reextract", project_id=52, local_facts={"a"},
                                   unit="ef" * 16, pending=True)
    report = queue_cli.queue(str(tmp_path))
    row, = report["rows"]
    assert (row["project_id"], row["local_only"], row["cloud_only"], row["mismatch"]) == (51, 2, 1, 3)
    assert row["rejected"] == 1 and report["excluded"]["pending"] == 1


def test_output_has_no_text_names_or_unit_keys(tmp_path, capsys):
    path, _ = _ledger(tmp_path, [(21, _measured(2, 0, 0, route=MARK, unit="cd" * 16,
                                                note=MARK, rejected=MARK))])
    for flag in ([], ["--json"]):
        assert queue_cli.main(["--root", str(tmp_path), *flag]) == 0
        out = capsys.readouterr().out
        assert MARK not in out and "cd" * 16 not in out
    row, = queue_cli.queue(str(tmp_path))["rows"]
    assert row["route"] == "other" and row["rejected"] is None


def test_window_row_budget_and_deadline_are_not_partial_lists(tmp_path):
    path, _ = _ledger(tmp_path, [(31, _measured(2, 0, 0)), (32, _measured(1, 0, 0))])
    root = str(tmp_path)
    assert queue_cli.queue(root, now=time.time() + 10 * 86400, days=1)["ranked"] == 0
    assert queue_cli.queue(root, read_rows=1) == {"unknown": "row_budget_exceeded"}
    assert queue_cli.queue(root, read_seconds=-1) == {"unknown": "deadline"}
    assert queue_cli.queue(str(tmp_path / "missing")) == {"unknown": "ledger_unreadable"}
    linked = tmp_path / "linked" / "data"
    linked.mkdir(parents=True)
    (linked / "ledger.db").symlink_to(path)
    assert queue_cli.queue(str(tmp_path / "linked")) == {"unknown": "ledger_unreadable"}


def test_opens_read_only(tmp_path):
    path, _ = _ledger(tmp_path, [(41, _measured(2, 1, 1))])
    before = path.read_bytes()
    queue_cli.queue(str(tmp_path))
    assert path.read_bytes() == before
    assert json.loads(json.dumps(queue_cli.queue(str(tmp_path))))["ranked"] == 1


def test_help_and_table_warn_that_output_is_private(tmp_path, capsys):
    _ledger(tmp_path, [(61, _measured(2, 1, 1))])
    assert queue_cli.main(["--root", str(tmp_path)]) == 0
    assert "private" in capsys.readouterr().out
    try:
        queue_cli.main(["--help"])
    except SystemExit:
        pass
    assert "never paste it into public issues" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("days", ["inf", "nan", "0", "-1"])
def test_a_non_finite_or_empty_window_is_an_argument_error(tmp_path, days):
    with pytest.raises(SystemExit) as stop:
        queue_cli.main(["--root", str(tmp_path), "--days", days, "--json"])
    assert stop.value.code == 2
