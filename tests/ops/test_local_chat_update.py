"""/developer shows the offer and queues exactly the approval it showed. Synthetic versions and logins only."""
import json
from pathlib import Path
import shutil
import subprocess
import sqlite3
import time
import uuid

import pytest

import homecare_store
import local_backup
import local_chat_update
import mcs_requests
import mcs_util
import update_journal
import update_offer
import update_reservation as reservation
from ledger import Ledger
from test_local_chat_developer import DEV, _enter
from test_local_chat_developer import board as board

HEAD, NEXT = "a" * 40, "b" * 40
PREVIEW, CONFIRM, CANCEL = (f"api/developer/update/{name}" for name in ("preview", "confirm", "cancel"))


@pytest.fixture
def screen(board, tmp_path):
    """A signed-in developer on a runtime with a ledger, an inbox and v1.6.0 on offer."""
    data = tmp_path / "data"
    inbox = data / "cmd"
    inbox.mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text(HEAD)
    ledger = data / "ledger.db"
    Ledger(str(ledger)).close()
    board.server.live_ledger, board.server.command_inbox = ledger, inbox
    board.server.status_path = data / "status.json"
    board.server.access_log_dir = data
    board.data, board.inbox = data, inbox
    board.cookie = _enter(board)
    session = json.loads(board.request("api/developer/session", cookie=board.cookie)[1])

    def offer(**plan):
        update_offer.write(data, update_offer.build(
            {"tag": "v1.5.2", "sha": HEAD}, target={"tag": "v1.6.0", "sha": NEXT}, versions=[],
            plan={"route": "apply", "blockers": [], "reinstall": [], "restarts": [], "rollback": "program", **plan}))

    def ask(route, body=None, **options):
        status, raw, _ = board.request(route, body, cookie=board.cookie, csrf=session["csrf"], **options)
        return status, json.loads(raw) if raw else None

    def take_in():
        db = Ledger(str(ledger))
        try:
            return [mcs_requests.apply_command(db, json.loads(path.read_text())) for path in sorted(inbox.glob("*.json"))]
        finally:
            db.close()
    offer()
    board.offer, board.ask, board.take_in = offer, ask, take_in
    return board


def _plan(**changes):
    return {"tag": "v1.6.0", "start": "morning", "agreed_with": "合成 薬局長",
            "agreed_on": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600)), **changes}


def _stored(board, receipt):
    with sqlite3.connect(board.server.live_ledger) as db:
        db.execute("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
                   " VALUES(?,?,?,'applied',?)",
                   (receipt["command_id"], "0" * 64, json.dumps({**receipt, "scheduled": True}), time.time()))
    db.close()


def test_the_confirmed_approval_is_the_one_that_was_shown(screen):
    status, page = screen.ask("api/developer/update")
    assert status == 200 and page["blocked"] is None and page["offer"]["tag"] == "v1.6.0"
    assert page["offer"]["impact"]["rollback"] == "program" and page["reservation"] is None
    status, shown = screen.ask(PREVIEW, _plan())
    payload = shown["payload"]
    assert status == 200 and mcs_requests.validate(payload) is None and not list(screen.inbox.iterdir())
    assert (payload["cmd"], payload["actor"], payload["target_sha"], payload["base_sha"]) == (
        reservation.SCHEDULE, f"tailscale:{DEV}", NEXT, HEAD)
    assert payload["reason"].startswith("導入先の了承: 合成 薬局長（")
    assert screen.ask(CONFIRM, shown)[0] == 200 and screen.ask(CONFIRM, shown)[0] == 200      # pressed twice
    [queued, again] = [json.loads(path.read_text()) for path in screen.inbox.glob("*.json")]
    assert queued == again == payload
    kinds = [json.loads(line)["kind"] for path in Path(screen.data).glob("**/access-*.jsonl")
             for line in path.read_text().splitlines()]
    assert kinds.count("update_preview") == 1 and kinds.count(reservation.SCHEDULE) == 2


def test_only_unchanged_release_text_is_skipped_when_reading_update_status(screen, monkeypatch):
    def set_notes(text, tag="v1.6.0"):
        update_offer.write(screen.data, update_offer.build(
            {"tag": "v1.5.2", "sha": HEAD}, target={"tag": tag, "sha": NEXT},
            versions=[{"version": tag[1:], "summary": "合成のお知らせ", "before": "", "features": "",
                       "fixes": "", "notes": text, "cut": []}],
            plan={"route": "apply", "blockers": [], "reinstall": [], "restarts": [], "rollback": "program"}))

    path = "api/developer/update"
    set_notes("合成の注意")
    status, first = screen.ask(path)
    revision = first["offer"]["notes_revision"]
    assert status == 200 and first["offer"]["versions"][0]["notes"] == "合成の注意"
    headers = [("X-MCS-Release-Notes", revision)]
    assert screen.request(path, headers=headers)[0] == 403
    monkeypatch.setattr(local_chat_update, "_storage", lambda *_: {"free_bytes": 2, "need_bytes": 5})
    query = f"{path}?command_id={uuid.uuid4()}&payload_hash={'0' * 64}"
    status, again = screen.ask(query, headers=headers)
    assert status == 200 and again["offer"]["notes_unchanged"] is True
    assert again["offer"]["notes_revision"] == revision and "versions" not in again["offer"]
    assert again["receipt"]["outcome"] == "not_processed" and again["csrf"]
    assert again["blocked"] == "insufficient_disk" and again["storage"]["free_bytes"] == 2
    for invalid in ([], headers * 2, [("X-MCS-Release-Notes", "old")]):
        assert screen.ask(path, headers=invalid)[1]["offer"]["versions"] == first["offer"]["versions"]
    set_notes("新しい注意")
    changed = screen.ask(path, headers=headers)[1]["offer"]
    assert changed["notes_revision"] != revision and changed["versions"][0]["notes"] == "新しい注意"
    set_notes("合成の注意", "v1.6.1")
    new = screen.ask(path, headers=headers)[1]["offer"]
    assert new["notes_revision"] != revision and new["versions"][0]["version"] == "1.6.1"


def test_a_version_left_since_the_last_check_is_offered_with_its_warning(screen):
    assert screen.ask("api/developer/update")[1]["offer"]["rolled_back"] is False
    update_journal.save_state(str(screen.data / "update_state.json"), {
        **update_journal.default_state(), "attempts": {"v1.6.0": {"result": "rolled_back", "at": 200.0}}})
    assert screen.ask("api/developer/update")[1]["offer"]["rolled_back"] is True


def test_a_changed_or_stale_confirmation_is_refused(screen):
    shown = screen.ask(PREVIEW, _plan(start="now"))[1]
    changed = {**shown, "payload": {**shown["payload"], "target_sha": "c" * 40}}
    assert screen.ask(CONFIRM, changed) == (400, {"error": "payload_hash_mismatch"})
    update_offer.write(screen.data, update_offer.build(
        {"tag": "v1.5.2", "sha": HEAD}, target={"tag": "v1.6.1", "sha": "c" * 40}, versions=[],
        plan={"route": "apply", "blockers": [], "reinstall": [], "restarts": [], "rollback": "program"}))
    assert screen.ask(CONFIRM, shown) == (409, {"error": "offer_changed"})
    assert screen.ask(PREVIEW, _plan()) == (409, {"error": "offer_changed"})
    (screen.data.parent / ".git/HEAD").write_text("d" * 40)
    assert screen.ask(CONFIRM, shown) == (409, {"error": "offer_moved"})
    assert not list(screen.inbox.iterdir())


@pytest.mark.parametrize("reason", ["急ぎ", "導入先の了承:  （2026-12-22）", "導入先の了承: 合成 薬局長（2999-01-01）"])
def test_a_confirmation_that_skipped_the_sites_agreement_is_refused(screen, reason):
    payload = {**screen.ask(PREVIEW, _plan())[1]["payload"], "reason": reason}
    body = {"payload": payload, "payload_hash": mcs_util.payload_hash(payload)}
    assert screen.ask(CONFIRM, body) == (400, {"error": "agreed_with_required"}) and not list(screen.inbox.iterdir())


@pytest.mark.parametrize("changes, error", [
    ({"agreed_with": " "}, "agreed_with_required"), ({"agreed_with": "合成\n改行"}, "agreed_with_required"),
    ({"agreed_on": "2999-01-01"}, "agreed_on_required"), ({"agreed_on": "きのう"}, "agreed_on_required"),
    ({"start": "tonight"}, "bad_request"), ({"command_id": str(uuid.uuid4())}, "bad_request")])
def test_the_sites_agreement_and_the_time_are_required(screen, changes, error):
    assert screen.ask(PREVIEW, _plan(**changes)) == (400, {"error": error})


@pytest.mark.parametrize("why", ["reinstall", "blockers", "in_progress", "state_unreadable", "update_off",
                                 "insufficient_disk", "commands_unavailable"])
def test_a_version_that_cannot_be_applied_here_has_no_way_in(screen, monkeypatch, why):
    if why == "reinstall":
        screen.offer(route="reinstall", reinstall=["install_sh_changed"])
    elif why == "blockers":
        screen.offer(route="blocked", blockers=["tree_dirty"])
    elif why == "in_progress":
        update_journal.save_state(str(screen.data / "update_state.json"), {
            **update_journal.default_state(), "applying": {"tag": "v1.5.2", "command_id": None}})
    elif why == "state_unreadable":
        (screen.data / "update_state.json").write_text("not json")
    elif why == "update_off":
        screen.cfg["update"]["mode"] = "off"
    elif why == "insufficient_disk":
        monkeypatch.setattr(local_chat_update.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(1, 1, 0))
    else:
        screen.server.command_inbox = None
    assert screen.ask("api/developer/update")[1]["blocked"] == why
    assert screen.ask(PREVIEW, _plan()) == (409, {"error": why})


@pytest.mark.parametrize("floor", [0, 512, 20480])
def test_the_space_asked_for_is_what_the_updater_will_ask_for(screen, monkeypatch, floor):
    mib = 1024 * 1024
    monkeypatch.setattr(local_backup, "disk_floor_mb", lambda: float(floor))
    copies = screen.server.live_ledger.stat().st_size * 2 + Path(screen.server.homecare).stat().st_size
    need = copies + max(floor, 64) * mib
    for free, blocked in ((need - 1, "insufficient_disk"), (need, None)):
        monkeypatch.setattr(local_chat_update.shutil, "disk_usage",
                            lambda _path, free=free: shutil._ntuple_diskusage(need, 0, free))
        page = screen.ask("api/developer/update")[1]
        assert (page["storage"], page["blocked"]) == ({"free_bytes": free, "need_bytes": need}, blocked)


def test_a_waiting_approval_is_shown_and_can_be_withdrawn(screen):
    shown = screen.ask(PREVIEW, _plan())[1]
    held = {key: value for key, value in shown["payload"].items() if key not in ("version", "human_confirmed")}
    _stored(screen, held)
    page = screen.ask("api/developer/update")[1]
    assert page["blocked"] == "reserved" and page["reservation"]["status"] == "waiting"
    assert screen.ask(PREVIEW, _plan()) == (409, {"error": "reserved"})
    assert screen.ask(CONFIRM, shown)[0] == 200 and not list(screen.inbox.iterdir())           # already taken in
    assert screen.ask(CANCEL, {"reservation_id": str(uuid.uuid4())}) == (409, {"error": "reservation_not_found"})
    assert screen.ask(CANCEL, {"reservation_id": held["command_id"]})[0] == 200
    assert screen.ask(CANCEL, {"reservation_id": held["command_id"]})[0] == 200
    first, second = [json.loads(path.read_text()) for path in screen.inbox.glob("*.json")]
    assert first == second and first["cmd"] == reservation.CANCEL
    update_journal.save_state(str(screen.data / "update_state.json"), {
        **update_journal.default_state(), "applying": {"tag": "v1.6.0", "command_id": held["command_id"]}})
    assert screen.ask(CANCEL, {"reservation_id": held["command_id"]}) == (409, {"error": "update_already_started"})


def _held(screen):
    held = {key: value for key, value in screen.ask(PREVIEW, _plan())[1]["payload"].items()
            if key not in ("version", "human_confirmed")}
    _stored(screen, held)
    return {"reservation_id": held["command_id"]}


def _withdraw(screen, held):
    status, answer = screen.ask(CANCEL, held)
    assert status == 200
    return answer["receipt"]["command_id"]


def test_a_refused_withdrawal_can_be_pressed_again(screen):
    held, sent = _held(screen), []
    for refusals in range(3):
        sent.append(_withdraw(screen, held))
        assert _withdraw(screen, held) == sent[-1]          # still waiting: two presses are one command
        assert {row["outcome"] for row in screen.take_in()} == {"rejected"}
        assert len(set(sent)) == refusals + 1
    with sqlite3.connect(screen.server.live_ledger) as db:
        kept = {row[0] for row in db.execute("SELECT command_id FROM command_receipts WHERE outcome='rejected'")}
    db.close()
    assert kept == set(sent)


def test_a_withdrawal_that_was_taken_in_keeps_its_id(screen):
    held = _held(screen)
    first = _withdraw(screen, held)
    with sqlite3.connect(screen.server.live_ledger) as db:      # a bare row: the approval itself still reads as waiting
        db.execute("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
                   " VALUES(?,?,'{}','applied',?)", (first, "0" * 64, time.time()))
    db.close()
    assert _withdraw(screen, held) == first


def test_a_withdrawal_is_not_queued_while_the_receipts_cannot_be_read(screen, monkeypatch):
    held = _held(screen)

    def unreadable(_handler):
        raise sqlite3.OperationalError("synthetic")
    monkeypatch.setattr(local_chat_update, "_receipts", unreadable)
    assert screen.ask(CANCEL, held) == (503, {"error": "status_unavailable"})
    assert not list(screen.inbox.iterdir())


def test_the_page_learns_why_the_intake_refused(screen):
    shown = screen.ask(PREVIEW, _plan())[1]
    assert screen.ask(CONFIRM, shown)[0] == 200
    query = f"api/developer/update?command_id={shown['payload']['command_id']}&payload_hash={shown['payload_hash']}"
    assert screen.ask(query)[1]["receipt"]["outcome"] == "not_processed"
    [receipt] = screen.take_in()
    answer = screen.ask(query)[1]["receipt"]
    assert answer == {"outcome": receipt["outcome"], "error": receipt["error"]} and answer["outcome"] == "rejected"


def test_an_unrecorded_operation_is_not_queued_and_every_write_needs_the_session(screen, monkeypatch):
    shown = screen.ask(PREVIEW, _plan())[1]
    for route, body in ((PREVIEW, _plan()), (CONFIRM, shown), (CANCEL, {"reservation_id": str(uuid.uuid4())})):
        assert screen.request(route, body, cookie=screen.cookie)[0] == 403
        assert screen.request(route, body)[0] == 403
    assert screen.request("api/developer/update")[0] == 403
    monkeypatch.setattr("mcs_local_chat.ChatHandler._audit", lambda *_a, **_k: False)
    assert screen.ask(CONFIRM, shown) == (503, {"error": "access_log_unavailable"})
    assert not list(screen.inbox.iterdir())


UNDO = "api/developer/update/undo"


@pytest.fixture
def updated(screen, monkeypatch):
    """v1.5.2 was applied over v1.5.1 and nothing newer is on offer."""
    update_offer.write(screen.data, update_offer.build({"tag": "v1.5.2", "sha": HEAD}))

    def undo(reach="program", **journal):
        update_journal.save_state(str(screen.data / "update_state.json"), {
            **update_journal.default_state(),
            "applied": [{"tag": "v1.5.2", "sha": HEAD, "prev_sha": NEXT, "at": 100.0}], **journal})
        update_offer.write_undo(screen.data, {"v": 1, "tag": "v1.5.2", "from": HEAD, "to": NEXT, "to_name": "v1.5.1",
                                              "gate": False, "reason": None, "reach": reach,
                                              "homecare_copy": str(screen.data / "copy.db") if reach == "homecare" else None})
    monkeypatch.setattr(homecare_store, "default_path", lambda _root: screen.path)
    undo()
    screen.undo = undo
    return screen


def _why(**changes):
    return {"tag": "v1.5.2", "reason": "合成の理由", "understood": True, "loss_understood": False, **changes}


def test_the_last_update_can_be_undone_from_the_page(updated):
    page = updated.ask("api/developer/update")[1]
    assert page["blocked"] == "offer_current" and page["undo"] == {
        "tag": "v1.5.2", "to_name": "v1.5.1", "reach": "program", "reason": None, "gate": False, "lost": None}
    status, shown = updated.ask(UNDO, _why())
    assert status == 200 and not list(updated.inbox.iterdir())
    assert (shown["payload"]["cmd"], shown["payload"]["base_sha"], shown["payload"]["target_sha"]) == (
        reservation.UNDO, HEAD, NEXT)
    assert updated.ask(CONFIRM, shown)[0] == 200
    [queued] = [json.loads(path.read_text()) for path in updated.inbox.glob("*.json")]
    assert queued == shown["payload"] and mcs_requests.validate(queued) is None
    updated.undo(attempts={"v1.5.2": {"result": "rolled_back", "at": 200.0}})
    assert updated.ask(CONFIRM, shown) == (409, {"error": "undo_not_available"})


@pytest.mark.parametrize("changes, error", [
    ({"reason": " "}, "undo_reason_required"), ({"reason": "合成\n改行"}, "undo_reason_required"),
    ({"understood": False}, "undo_not_understood"), ({"tag": 1}, "undo_not_available"), ({"extra": 1}, "bad_request")])
def test_an_undo_needs_its_reason_and_the_acknowledgement(updated, changes, error):
    assert updated.ask(UNDO, _why(**changes))[1] == {"error": error}


@pytest.mark.parametrize("why", ["none", "uncounted", "moved", "other_ledger", "update_off"])
def test_an_undo_the_page_cannot_do_is_refused(updated, monkeypatch, why):
    if why in ("none", "uncounted"):            # uncounted: the copy to compare with is gone
        updated.undo("none" if why == "none" else "homecare")
    elif why == "moved":
        (updated.data.parent / ".git/HEAD").write_text("d" * 40)
    elif why == "update_off":
        updated.cfg["update"]["mode"] = "off"
    else:
        monkeypatch.setattr(homecare_store, "default_path", lambda _root: updated.data / "elsewhere.db")
    expected = {"moved": "undo_not_available", "update_off": "update_off"}.get(why, "undo_needs_terminal")
    assert updated.ask(UNDO, _why()) == (409, {"error": expected})


def test_undo_rechecks_later_audio_before_accepting_the_confirmation(updated):
    status, shown = updated.ask(UNDO, _why())
    assert status == 200
    directory = updated.data / "homecare_audio"
    directory.mkdir()
    segment = directory / ("a" * 32)
    segment.write_bytes(b"synthetic")
    undo = updated.ask("api/developer/update")[1]["undo"]
    assert (undo["reach"], undo["reason"]) == ("none", "rollback_audio_retained")
    assert updated.ask(CONFIRM, shown) == (409, {"error": "undo_needs_terminal"})
    assert not list(updated.inbox.iterdir()) and segment.read_bytes() == b"synthetic"
    segment.unlink()
    (directory / ".ledger-mark").write_text("restored")
    assert updated.ask(UNDO, _why())[0] == 200


def test_an_undo_that_gives_up_records_shows_how_many_and_needs_its_own_acknowledgement(updated):
    with sqlite3.connect(updated.path) as db, sqlite3.connect(updated.data / "copy.db") as copy:
        db.backup(copy)
        db.executemany("INSERT INTO audit_events(at,kind,entity_id) VALUES(?,'synthetic.note',1)", [(5e9,), (6e9,)])
    db.close()
    copy.close()
    updated.undo("homecare")
    lost = updated.ask("api/developer/update")[1]["undo"]["lost"]
    assert lost["events"] >= 2 and lost["until"] == 6e9 and set(lost) == {"events", "since", "until"}
    assert updated.ask(UNDO, _why()) == (400, {"error": "undo_loss_not_understood"})
    status, shown = updated.ask(UNDO, _why(loss_understood=True))
    assert status == 200 and shown["payload"]["homecare_loss"] is True
    assert shown.pop("lost") == lost            # the number on the page that asks for the last word
    updated.undo("program")                     # what was agreed to is no longer what would happen
    assert updated.ask(CONFIRM, shown) == (409, {"error": "undo_not_available"})
    updated.undo("homecare")
    assert updated.ask(CONFIRM, shown)[0] == 200
    [queued] = [json.loads(path.read_text()) for path in updated.inbox.glob("*.json")]
    assert mcs_requests.validate(queued) is None


def test_a_reinstalled_recovery_tool_opens_the_undo_without_a_new_check(updated, monkeypatch, tmp_path):
    with sqlite3.connect(updated.path) as db, sqlite3.connect(updated.data / "copy.db") as copy:
        db.backup(copy)
    db.close()
    copy.close()
    shipped, folder = updated.data.parent / "deployment/recovery", tmp_path / "installed"
    shipped.mkdir(parents=True)
    folder.mkdir()
    (shipped / "mcs_recover.py").write_text("new")
    (folder / "mcs_recover.py").write_text("old")
    monkeypatch.setattr(update_offer, "RECOVERY_DIR", str(folder))
    updated.undo("homecare")
    undo = updated.ask("api/developer/update")[1]["undo"]
    assert (undo["reach"], undo["reason"]) == ("none", "recovery_tool_outdated")
    assert updated.ask(UNDO, _why(loss_understood=True)) == (409, {"error": "undo_needs_terminal"})
    (folder / "mcs_recover.py").write_text("new")
    undo = updated.ask("api/developer/update")[1]["undo"]
    assert (undo["reach"], undo["reason"]) == ("homecare", None)
    assert updated.ask(UNDO, _why(loss_understood=True))[0] == 200


_REFUSED_PAGE = """
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const nodes = {}, reads = [];
const node = () => ({children: [], listeners: {}, elements: {start: {value: "now"}}, focus() {}, append() {},
  addEventListener(name, run) { this.listeners[name] = run; }, replaceChildren(...items) { this.children = items; }});
const $ = id => nodes[id] ||= node();
const el = (tag, text) => Object.assign(node(), {tag, text});
const page = {csrf: "c", blocked: null, reservation: null, undo: null, storage: {free_bytes: 1, need_bytes: 1},
  offer: {state: "available", tag: "v1.6.0", versions: [], impact: {rollback: "program"}}};
const reply = (status, data) => ({ok: status === 200, status, text: async () => JSON.stringify(data)});
const fetch = async path => {
  if (path === "api/developer/session") return reply(200, {signed_in: true, csrf: "c", login: "synthetic"});
  if (path === "api/developer/update/preview") {
    Object.assign(page, {blocked: "reserved", reservation: {command_id: "r", status: "waiting", tag: "v1.6.0", not_before: 1}});
    return reply(409, {error: "reserved"});
  }
  reads.push(path);
  return reply(200, page);
};
const settle = () => new Promise(done => setTimeout(done, 20));
const context = {$, el, fetch, AbortSignal, fmt: String, location: {hash: ""}, setTimeout: () => 0, clearTimeout() {}};
vm.runInNewContext(fs.readFileSync("mcs/views/local_chat/system_news.js", "utf8"), context);
vm.runInContext(fs.readFileSync("mcs/views/local_chat/developer.js", "utf8"), context);
(async () => {
  await settle();
  assert.equal($("plan").hidden, false);
  $("plan").listeners.submit({preventDefault() {}});
  await settle();
  assert.equal(reads.length, 2);
  assert.equal($("plan").hidden, true);
  assert.match($("problem").textContent, /受け付けられています/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_a_page_that_missed_another_approval_says_so_and_catches_up():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is optional; the page check requires it")
    run = subprocess.run([node, "-e", _REFUSED_PAGE], cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr[-4000:]
