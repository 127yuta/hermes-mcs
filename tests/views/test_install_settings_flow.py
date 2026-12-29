"""Resident admin settings from an authenticated HTTP request to a durable receipt and reread."""
from contextlib import closing
import json
from pathlib import Path
import uuid

import command_drain
import ledger
import mcs_drug
from local_chat_ops_testkit import env as env
from test_local_chat_install_settings import DICTIONARY, submit, view
from test_mcs_drug_bundled import _bundle
from test_stamp_operator_settings_flow import drain, flow as flow, receipts


def _queue(flow, review, section, changes):
    before = flow.config.read_bytes()
    body = dict(section=section, changes=changes, version=review["version"],
                command_id=str(uuid.uuid4()), reason="合成の設定変更", confirm_human=True)
    status, raw = submit(flow, body)
    assert status == 200, raw
    answer = json.loads(raw)
    assert answer["outcome"] == "queued" and answer["command_id"] == body["command_id"]
    assert answer["command_id"] not in receipts(flow) and flow.config.read_bytes() == before
    assert str(flow.config.parent) not in raw.decode()
    return answer


def _apply(flow, answer, key):
    drain(flow)
    receipt = receipts(flow)[answer["command_id"]]
    assert receipt["cmd"] == "ops.settings_apply" and receipt["outcome"] == "applied"
    assert receipt["actor"] == f"homecare:{flow.staff['staff_id']}"
    assert receipt["payload_hash"] == answer["payload_hash"]
    assert receipt["settings_apply"]["keys"] == [key]
    assert not list(flow.inbox.glob("*.json"))
    return receipt["settings_apply"]["changes"][key]


def _pages(review):
    group = next(section for section in review["sections"] if section["id"] == "collection")
    return next(item["value"] for item in group["fields"] if item["key"] == "trickle_pages")


def _dictionary(flow, review, mode):
    return _queue(flow, review, "dictionary", {
        "mode": mode, "revision": review["dictionary"]["revision"],
        "terms_confirmed": mode != "off", "policy_confirmed": mode != "off",
    })


def test_admin_operating_settings_flow(flow):
    # One approved section at a time. Read the published values through the same
    # endpoint the screen uses and preserve the account, recipients and operators.
    initial = json.loads(flow.config.read_bytes())
    snapshot = view(flow)
    assert "自動で起動し直します" in snapshot["restart_notice"]
    for section, key, value in (
        ("monitoring", "health.tick_interval_s", 45.5),
        ("maintenance", "auto_recovery.max_attempts", 5),
        ("notifications", "notify_max_age_h", 0.25),
        ("notifications", "notify_max_age_h", None),
        ("signals", "signals.digest_interval_h", 2.75),
        ("urgent", "urgency_escalation.room_cooldown_min", 12.5),
        ("urgent", "urgency_escalation.mode", "shadow"),
        ("periodic", "periodic_summary.first_window_h", 2.5),
        ("periodic", "daily_digest.homecare_notices", True),
        ("ocr", "attachment_ocr.timeout_seconds", 130.5),
        ("semantic", "semantic.delayed_notice_seconds", 600),
        ("semantic", "cloud_llm.usd_jpy", 147.5),
    ):
        answer = _queue(flow, snapshot, section, {key: value})
        assert _apply(flow, answer, key) == value
        current = view(flow)
        assert current["version"] != snapshot["version"]
        fields = next(group["fields"] for group in current["sections"] if group["id"] == section)
        field = next(f for f in fields if f["key"] == key)
        assert field["value"] == value and field["specified"] == (value is not None)
        snapshot = current
    saved = json.loads(flow.config.read_bytes())
    assert "notify_max_age_h" not in saved
    assert all(saved[k] == v for k, v in initial.items())
    assert saved["cloud_llm"] == {"usd_jpy": 147.5}


def test_admin_collection_and_dictionary_flow(flow, tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path))
    initial = view(flow)
    assert _pages(initial) != 9
    answer = _queue(flow, initial, "collection", {"trickle_pages": 9})
    assert _apply(flow, answer, "trickle_pages") == 9
    changed = view(flow)
    assert _pages(changed) == 9 and changed["version"] != initial["version"]

    review = view(flow, DICTIONARY)
    assert review["dictionary"]["mode"] == "off" and review["dictionary"]["rows"] == 2
    assert not (tmp_path / "data/drug-map").exists()
    actor = f"homecare:{flow.staff['staff_id']}"
    files = []
    for mode in ("on", "reference", "off"):
        answer = _dictionary(flow, review, mode)
        pin = _apply(flow, answer, "drug_map")
        cfg = json.loads(flow.config.read_bytes())
        assert cfg["trickle_pages"] == 9
        if mode == "off":
            assert pin is None and "drug_map" not in cfg
        else:
            assert pin == cfg["drug_map"]
            path = Path(pin["path"])
            files.append(path)
            source = json.loads(path.read_bytes())["source"]
            assert source["status_policy"]["confirmed_by"] == actor
            assert source.get("approved_by") == (actor if mode == "on" else None)
        current = view(flow, DICTIONARY)
        assert current["version"] != review["version"]
        assert current["dictionary"]["mode"] == mode
        assert current["dictionary"]["revision"] != review["dictionary"]["revision"]
        assert actor not in json.dumps(current) and str(tmp_path) not in json.dumps(current)
        review = current
    assert len(set(files)) == 2 and all(path.is_file() for path in files)
    assert len(receipts(flow)) == 4


def test_admin_dictionary_replaced_before_drain_is_rejected(flow, tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path))
    review = view(flow, DICTIONARY)
    answer = _dictionary(flow, review, "on")
    path, = (tmp_path / "data/drug-map").glob("*.json")
    path.write_bytes(b"substitution")
    with closing(ledger.Ledger(str(flow.live))) as store:
        result = {"errors": []}
        command_drain.drain_commands(store, result, str(flow.inbox))
    assert result["errors"] == ["cmd_invalid: settings_changed"]
    receipt = receipts(flow)[answer["command_id"]]
    assert receipt["outcome"] == "rejected" and receipt["error"] == "settings_changed"
    assert "drug_map" not in json.loads(flow.config.read_bytes())
    assert view(flow, DICTIONARY) == review
