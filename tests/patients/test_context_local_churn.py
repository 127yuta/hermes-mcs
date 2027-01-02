"""Repeated corrections through the persistent local worker and its real selection clock."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import context_local_recovery_support as support

MIDNIGHT = support.BASE - 8 * 3600
START = 32700
DAY = 86400
INTERVAL = 10800
INITIAL = ["本人は合成の住宅に住んでいます。", "合成の居室は二階です。", "合成の通所施設を利用しています。"]
PEERS = [(2, 21, "合成の居室は平屋です。"), (3, 31, "合成の食堂は一階です。")]


def edit(n, mid=1):
    return (1, mid, f"合成の居室を第{n}棟に変更しました。")


def turn(t, posts=(), steps=1, *, race=False, observe=True):
    return dict(t=t, posts=posts, steps=steps, race=race, observe=observe)


def _observe(db, cfg, pid):
    import patient_context_refresh_readiness as readiness
    import patient_context_view
    import patient_context_quota as quota

    view, coverage = readiness.context_view_read(db, pid, cfg=cfg)
    evidence = patient_context_view.evidence(db, pid, cfg=cfg)
    assert coverage == evidence["coverage"]["inference"]
    assert evidence["summary"] == (view or {}).get("summary", [])
    _, _, pending = readiness._pending(db, pid, cfg, now=time.time())
    posts = {row[0]: row[1:] for row in db.execute(
        "SELECT message_id,body_text,content_hash FROM messages WHERE project_id=?", (pid,))}
    if view is not None:
        facts = {fact["id"]: fact for fact in view["facts"]}
        cited = set()
        for sentence in view["summary"]:
            key, = sentence["fact_ids"]
            fact = facts[key]
            assert fact["project_id"] == pid
            mid = fact["message_id"]
            assert posts[mid] == (fact["quote"], fact["content_hash"])
            assert fact["quote"] == sentence["text"]
            cited.add(mid)
        assert len(cited) == len(facts) == len(view["summary"])
    revision = None
    if pid == 1:
        seq = db.execute("SELECT COALESCE(MAX(seq),1) FROM message_revisions WHERE message_id=1").fetchone()[0]
        revision = seq - 1
        assert posts[1][0] == (edit(revision)[2] if revision else INITIAL[0])
    slots = [json.loads(row[0]) for row in db.execute(
        "SELECT content FROM artifacts WHERE kind=? AND project_id=? ORDER BY artifact_id", (quota.KIND, pid))]
    schedule = quota.next_generation(db, pid, now=time.time())
    return dict(revision=revision, status=coverage["status"], complete=coverage["complete"], pending=pending,
                audited=coverage["sources"]["audited"], eligible=coverage["sources"]["eligible"],
                published=coverage["summary"]["published"], total=len(posts),
                reflected=len(cited) if view else None,
                remaining=view["coverage"]["unreflected"] if view else None,
                slots=[s["reserved_at"] - MIDNIGHT for s in slots],
                states=[s["state"] for s in slots], resumes=[s["resumes"] for s in slots],
                next_state=schedule["state"], next_at=schedule["at"] - MIDNIGHT if schedule["at"] else None)


def run_turns(ledger, cfg):
    """Child hook. Keep one ledger and one resident across turns, including idle passes."""
    import extract_llm
    import extract_llm_resident as resident
    from ledger import Ledger
    import patient_context_refresh as refresh
    import writer_lock

    plan = json.loads(Path("turns.json").read_text())
    trace = []
    initial = writer_lock.updater_state()
    remember = refresh._remember_patient
    reply = support._response
    selected = []
    clock = time.monotonic()
    now = plan[0]["t"]
    armed = False

    def observe(owner, pid, result):
        selected.append({1: "target", 2: "peer", 3: "other"}.get(pid))
        return remember(owner, pid, result)

    def answer(request):
        nonlocal armed
        stage, body = reply(request)
        if armed and stage == "A":
            armed = False
            with closing(Ledger(str(Path.cwd() / "ledger.db"))) as writer:
                support._ingest(writer, [edit(10)])
        return stage, body

    with (patch.object(refresh, "_remember_patient", observe), patch.object(support, "_response", answer),
          patch.object(time, "time", lambda: MIDNIGHT + now),
          patch.object(time, "monotonic", lambda: clock + now)):
        for action in plan:
            now = action["t"]
            armed = action["race"]
            if action["posts"]:
                support._ingest(ledger, action["posts"])
            done = extract_llm.run_pending(ledger, allow_cloud=False)["done"]
            results = []
            for offset in range(action["steps"]):
                now = action["t"] + offset
                selected.clear()
                result = resident._background_context_refresh(ledger, initial)
                assert result["status"] != "error"
                results.append(dict(t=now, who=selected[-1] if selected else None, lane=result.get("lane"),
                                    status=result["status"], reason=result.get("generation_reason"),
                                    scanned=bool(selected)))
            patients = [_observe(ledger.db, cfg, pid) for (pid,) in ledger.db.execute(
                "SELECT project_id FROM patients ORDER BY project_id")] if action["observe"] else []
            trace.append(dict(done=done, results=results, patients=patients, armed=armed))
    support._event("trace", trace)


def replay(root, actions):
    root.mkdir(exist_ok=True)
    (root / "turns.json").write_text(json.dumps(actions))
    last = actions[-1]
    result = support.run_step(root, last["t"] + last["steps"] - 1 - 8 * 3600, hook="test_context_local_churn.run_turns",
                              passes=0, pids=())
    assert result["done"] == 0 and "QA" not in result["calls"]
    assert result["calls"].count("extract") == sum(step["done"] for step in result["trace"])
    assert len(result["outcomes"]) == sum(r["scanned"] for row in result["trace"] for r in row["results"])
    return result["trace"]


def history(first=0):
    return [turn(t, [(1, i, body)], 3) for i, (t, body) in enumerate(
        zip([first, 10900, 21800], INITIAL, strict=True), 1)]


def burst(start=START, interval=1, peers=1):
    actions = []
    for i in range(10):
        # The first scan starts before the peers arrive. At longer intervals allow
        # A to be selected between edits, including the first legal retry at +60.
        at = start + i * interval
        posts = [edit(i + 1), *(PEERS[:peers] if i == 1 else [])]
        actions.append(turn(at, posts, min(interval, 6), observe=False))
        if interval == 120 and i == 0:
            actions.append(turn(at + 60))
    return actions


def _lanes(trace, name):
    return [(r["t"], r["lane"]) for row in trace for r in row["results"] if r["who"] == name and r["lane"]]


class LocalChurn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Seed once through ingestion, extraction, scan, audit and publication.
        cls.folder = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.seed = cls.folder / "seed"
        initial = replay(cls.seed, history())
        for i, step in enumerate(initial, 1):
            assert step["done"] == 1 and step["patients"][0]["complete"]
            assert [r["lane"] for r in step["results"]] == ["B", "C", "A"]
            assert step["patients"][0]["slots"] == [2, 10902, 21802][:i]

    def fresh(self, *, seeded=True):
        root = Path(self.enterContext(TemporaryDirectory(dir=self.folder)))
        if seeded:
            with (closing(sqlite3.connect(self.seed / "ledger.db")) as src,
                  closing(sqlite3.connect(root / "ledger.db")) as dst):
                src.backup(dst)
        return root

    def published(self, row, slots, *, revision=10, total=3):
        self.assertEqual(row["revision"], revision)
        self.assertEqual(row["status"], "complete")
        self.assertTrue(row["complete"] and row["published"])
        self.assertEqual(row["pending"], dict.fromkeys("ABC", False))
        self.assertEqual(row["remaining"], 0)
        for key in ("total", "eligible", "reflected", "audited"):
            self.assertEqual(row[key], total)
        self.assertEqual(row["slots"], slots)
        self.assertTrue(all(b - a >= INTERVAL for a, b in zip(slots, slots[1:])))
        self.assertTrue(all(sum(t // DAY == day for t in slots) <= 4 for day in (-1, 0, 1)))
        self.assertEqual(row["resumes"], [0] * len(slots))

    def peers(self, trace, count, *, exact=False):
        self.assertEqual(len(trace[-1]["patients"]), 1 + count)
        for name, row in zip(("peer", "other")[:count], trace[-1]["patients"][1:], strict=True):
            lanes = _lanes(trace, name)
            self.assertEqual([lane for _, lane in lanes], ["B", "C", "A"])
            if exact:
                self.assertEqual([t for t, _ in lanes], [START + 8, START + 9, START + 10])
            self.assertLess(lanes[-1][0], DAY)
            self.published(row, [lanes[-1][0]], revision=None, total=1)

    def test_ten_extracted_edits_share_the_last_slot(self):
        for interval, restart, peers in [(1, False, 1), (4, False, 1), (60, False, 1),
                                         (1, True, 1), (1, False, 2)]:
            with self.subTest(interval=interval, restart=restart, peers=peers):
                root = self.fresh()
                edits = burst(interval=interval, peers=peers)
                due = START + 9 * interval + 60
                # At the exact boundary the next revision has already been ingested.
                rest = [turn(START + 9 * interval + min(interval, 6), steps=9),
                        turn(due - 1), turn(due, steps=9), turn(DAY, steps=4)]
                trace = (replay(root, edits[:6]) + replay(root, edits[6:] + rest)
                         if restart else replay(root, edits + rest))
                self.assertEqual([step["done"] for step in trace[:10]], [1, 1 + peers] + [1] * 8)
                self.peers(trace, peers, exact=interval == 1 and not restart and peers == 1)
                early = trace[-3]["patients"][0]
                self.assertEqual(early["slots"], [2, 10902, 21802])
                self.assertFalse(early["published"])
                self.assertEqual([t for t, lane in _lanes(trace, "target") if lane == "A"], [due])
                for step in trace[-2:]:
                    self.published(step["patients"][0], [2, 10902, 21802, due])

    def test_peer_wakes_edit_wait_without_idle_rescan(self):
        trace = replay(self.fresh(), [turn(START, [edit(1)], 3), turn(START + 3),
                                      turn(START + 9, PEERS[:1], 3), turn(START + 60)])
        self.assertEqual(trace[0]["results"][-1]["status"], "deferred")
        self.assertFalse(trace[1]["results"][0]["scanned"])
        self.assertEqual(trace[2]["done"], 1)
        self.assertEqual(_lanes(trace, "peer"), [(START + 9, "B"), (START + 10, "C"), (START + 11, "A")])
        self.peers(trace, 1)
        self.published(trace[-1]["patients"][0], [2, 10902, 21802, START + 60], revision=1)

    def test_single_and_simultaneous_edits_with_or_without_a_new_post(self):
        for name, extra, count in [("single", [], 3), ("multi", [edit(2, 2)], 3), ("plus", [edit(2, 4)], 4)]:
            with self.subTest(case=name):
                trace = replay(self.fresh(), [turn(START, [edit(1), *extra], 2 * len(extra) + 3),
                                              turn(START + 59), turn(START + 60)])
                self.assertEqual(trace[0]["done"], 1 + len(extra))
                self.assertEqual(trace[1]["patients"][0]["slots"], [2, 10902, 21802])
                self.published(trace[-1]["patients"][0], [2, 10902, 21802, START + 60],
                               revision=1, total=count)

    def test_inflight_and_already_published_last_slot_cannot_be_refunded(self):
        for inflight in (True, False):
            with self.subTest(inflight=inflight):
                if inflight:
                    # Deliver the tenth correction from a second SQLite connection
                    # inside the HTTP handler, after the A request and before its reply.
                    due = START + 8 + 60
                    actions = burst(peers=0)[:9] + [turn(START + 9), turn(due, race=True),
                                                    turn(due + 1, PEERS[:1], 7)]
                else:
                    due = START + 60
                    actions = burst(interval=120) + [turn(START + 9 * 120 + 61, steps=5)]
                trace = replay(self.fresh(), actions + [turn(DAY), turn(DAY + 1)])
                self.peers(trace, 1)
                if inflight:
                    raced = trace[-4]
                    self.assertFalse(raced["armed"])
                    self.assertEqual(raced["results"][0]["status"], "source_changed")
                    self.assertFalse(raced["patients"][0]["published"])
                    self.assertEqual(trace[-3]["done"], 2)
                else:
                    self.published(trace[1]["patients"][0], [2, 10902, 21802, due], revision=1)
                wait = trace[-3]["patients"][0]
                self.assertEqual(wait["next_at"], DAY)
                self.assertEqual(wait["audited"], 3)
                self.assertFalse(wait["published"])
                self.assertEqual(wait["slots"], [2, 10902, 21802, due])
                self.assertEqual(wait["states"][-1], "unknown" if inflight else "complete")
                for step in trace[-2:]:
                    self.published(step["patients"][0], [2, 10902, 21802, due, DAY])

    def test_no_extra_slot_after_late_burst_or_previous_day_seed(self):
        for late in (False, True):
            with self.subTest(late=late):
                root = self.fresh(seeded=late)
                start = DAY - 90 if late else START
                first = 2 if late else -INTERVAL + 2
                if not late:
                    replay(root, history(first=-INTERVAL))
                trace = replay(root, burst(start, peers=0) + [
                    turn(start + 10, steps=2), turn(DAY), turn(DAY + INTERVAL - 79)])
                for step in trace[-3:]:
                    self.published(step["patients"][0], [first, 10902, 21802, start + 11])

    def test_interval_remains_after_the_corrections_settle(self):
        root = self.fresh()
        due = 21802 + INTERVAL
        trace = replay(root, burst(due - 200) + [turn(due - 190, steps=7), turn(due - 1)])
        self.peers(trace, 1)
        waiting = trace[-1]["patients"][0]
        self.assertEqual((waiting["next_state"], waiting["next_at"]), ("interval", due))
        self.assertEqual(waiting["slots"], [2, 10902, 21802])
        self.assertFalse(waiting["published"])
        resumed, = replay(root, [turn(due)])
        self.published(resumed["patients"][0], [2, 10902, 21802, due])

    def test_spent_day_and_interval_both_protect_new_edits(self):
        for fourth in (START, 82500):
            with self.subTest(fourth=fourth):
                root = self.fresh()
                due = max(DAY, fourth + 2 + INTERVAL)
                trace = replay(root, [turn(fourth, [(1, 4, "合成の訪問は週末です。")], 3)] + burst(fourth + 10)
                               + [turn(fourth + 20, steps=7), turn(due - 1)])
                self.peers(trace, 1)
                for step in trace[-2:]:
                    wait = step["patients"][0]
                    self.assertEqual(wait["next_at"], due)
                    self.assertEqual(wait["slots"], [2, 10902, 21802, fourth + 2])
                    self.assertFalse(wait["published"])
                resumed, = replay(root, [turn(due)])
                self.published(resumed["patients"][0], [2, 10902, 21802, fourth + 2, due], total=4)


if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    unittest.main()
