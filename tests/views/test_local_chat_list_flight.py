"""Synthetic patient-list reads: identical concurrent reads share one read, and a read past its deadline
answers nothing instead of running on behind a closed browser."""
import threading
import time

import pytest

import local_chat_view
import mcs_local_chat as chat
from test_local_chat import handler
from test_local_chat import snapshot as snapshot  # noqa: F401 - shared synthetic snapshot fixture


@pytest.fixture(autouse=True)
def _fresh_generation_cache():
    local_chat_view._CACHE.clear()
    yield
    local_chat_view._CACHE.clear()


class _Waits(threading.Event):
    """A flight's completion event that says when a later identical read started waiting on it."""

    waiting = None

    def wait(self, timeout=None):
        type(self).waiting.set()
        return super().wait(timeout)


@pytest.fixture
def observed_flights(monkeypatch):
    _Waits.waiting = threading.Event()

    class Flight(chat._Flight):
        def __init__(self):
            super().__init__()
            self.done = _Waits()

    monkeypatch.setattr(chat, "_Flight", Flight)
    return _Waits.waiting


def _until(condition):
    stop = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < stop
        time.sleep(0.01)


def test_identical_list_reads_share_one_read_while_it_runs(snapshot, monkeypatch, observed_flights):
    real = local_chat_view.patients
    release, calls = threading.Event(), []

    def slow(view, allowed, **kwargs):
        calls.append(allowed)
        assert release.wait(10)
        return real(view, allowed, **kwargs)

    monkeypatch.setattr(local_chat_view, "patients", slow)
    results = {}

    def read(name, allowed, query=""):
        results[name] = chat.response(snapshot, allowed, "patients", query)

    first = threading.Thread(target=read, args=("first", {1}))
    first.start()
    _until(lambda: len(calls) == 1)
    second = threading.Thread(target=read, args=("second", {1}))
    second.start()
    assert observed_flights.wait(10)                   # the reload waits on the running read
    # Another scope or other arguments are another read, never the first one's answer.
    other = threading.Thread(target=read, args=("other", {2}))
    sorted_ = threading.Thread(target=read, args=("sorted", {1}, "sort=name"))
    other.start()
    sorted_.start()
    _until(lambda: len(calls) == 3)
    release.set()
    for thread in (first, second, other, sorted_):
        thread.join(10)
    assert results["second"] is results["first"]
    assert sorted(sorted(scope) for scope in calls) == [[1], [1], [2]]
    assert [item["project_id"] for item in results["other"]["items"]] == [2]
    # A finished read is not kept: the next identical read reads again.
    chat.response(snapshot, {1}, "patients", "")
    assert len(calls) == 4 and not chat._FLIGHTS


def test_a_failed_read_reaches_its_waiters_and_is_not_kept(observed_flights):
    release, runs, outcomes = threading.Event(), [], []

    def failing():
        runs.append(1)
        assert release.wait(10)
        raise ValueError("bad_arguments")

    def read():
        try:
            chat.single_flight(("synthetic",), failing, time.monotonic() + 10)
        except ValueError as error:
            outcomes.append(str(error))

    leader = threading.Thread(target=read)
    leader.start()
    _until(lambda: runs == [1])
    waiter = threading.Thread(target=read)
    waiter.start()
    assert observed_flights.wait(10)
    release.set()
    leader.join(10)
    waiter.join(10)
    assert outcomes == ["bad_arguments", "bad_arguments"] and runs == [1] and not chat._FLIGHTS
    assert chat.single_flight(("synthetic",), lambda: "again", time.monotonic() + 10) == "again"


def test_a_waiter_stops_at_its_own_deadline(observed_flights):
    release = threading.Event()
    leader = threading.Thread(target=lambda: chat.single_flight(("slow",), lambda: release.wait(10),
                                                                time.monotonic() + 10))
    leader.start()
    _until(lambda: ("slow",) in chat._FLIGHTS)
    with pytest.raises(local_chat_view.ReadDeadline):
        chat.single_flight(("slow",), lambda: pytest.fail("a waiter never reads"), time.monotonic() + 0.05)
    release.set()
    leader.join(10)


def test_a_list_read_past_its_deadline_answers_nothing_and_keeps_nothing(snapshot, monkeypatch):
    monkeypatch.setattr(chat, "LIST_DEADLINE_S", 0)
    with pytest.raises(local_chat_view.ReadDeadline):
        chat.response(snapshot, {1}, "patients", "")
    assert not chat._FLIGHTS
    # Nothing a stopped read saw was kept for the generation: the next read answers in full.
    monkeypatch.setattr(chat, "LIST_DEADLINE_S", 30)
    items = chat.response(snapshot, {1}, "patients", "")["items"]
    assert [item["project_id"] for item in items] == [1]
    assert all(item["replies"]["state"] != "failed" for item in items)


def test_a_statement_running_past_the_deadline_is_interrupted(snapshot, monkeypatch):
    import mcs_view
    view = mcs_view.View(snapshot)
    try:
        view.db.create_function("synthetic_sleep", 0, lambda: time.sleep(0.001) or 0)
        real = local_chat_view._patients

        def long_statement(view, allowed, **kwargs):
            # About 20 s of work if nothing stops it.
            view.db.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1+synthetic_sleep() FROM n "
                            "LIMIT 20000) SELECT count(*) FROM n").fetchone()
            return real(view, allowed, **kwargs)

        monkeypatch.setattr(local_chat_view, "_patients", long_statement)
        started = time.monotonic()
        with pytest.raises(local_chat_view.ReadDeadline):
            local_chat_view.patients(view, {1}, deadline=started + 0.2)
        assert time.monotonic() - started < 5
        # The deadline is released with the read: the same connection reads on afterwards.
        assert view.db.execute("SELECT 1").fetchone()[0] == 1
    finally:
        view.close()


def test_http_answers_a_stopped_read_with_a_fixed_code(monkeypatch):
    obj, result = handler("/synthetic-capability/api/patients")
    monkeypatch.setattr(chat, "response", lambda *args, **kwargs: (_ for _ in ()).throw(
        local_chat_view.ReadDeadline()))
    obj.do_GET()
    assert result == [(503, b'{"error": "read_timeout"}', "application/json")]
