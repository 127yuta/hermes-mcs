"""Synthetic ledger, settings and record helpers shared by the periodic-summary tests."""
from __future__ import annotations

import json

import notify_periodic_summary as summary
from notify_testkit import _at, _llm_extract, _msg, led

__all__ = ["led"]

DAY = "2026-10-01"          # a Thursday
ON = {"notify_target": "discord:1", "periodic_summary": {"enabled": True, "target": "discord:2"},
      "signals": {"self_organizations": ["みどり薬局"]}}
T = _at(DAY, 12, 3)


def _post(led, mid, at, *, pid=1, body="本文", org="", facts=None):
    _msg(led, mid, pid=pid, body=body, org=org, ts=int(at))
    led.db.execute("UPDATE messages SET first_seen=? WHERE message_id=?", (at, mid))
    led.db.commit()
    if facts is not None:
        _llm_extract(led, mid, facts, pid=pid)


def _events(led):
    return led.db.execute("SELECT * FROM notify_outbox WHERE kind='periodic_summary' "
                          "ORDER BY event_id").fetchall()


def _records(led):
    return [json.loads(r["content"]) for r in led.db.execute(
        "SELECT content FROM artifacts WHERE kind='periodic_summary' ORDER BY artifact_id")]


def _text(led, at=-1):
    return json.loads(_events(led)[at]["payload"])["text"]


def _settings(**block):
    return summary.settings({"periodic_summary": {"enabled": True, **block}})
