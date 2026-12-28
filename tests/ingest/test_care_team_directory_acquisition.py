"""Synthetic scheduled directory reads on an isolated ledger and a stub transport."""
import base64
from contextlib import contextmanager, closing
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ledger import Ledger, LedgerReader, publish_snapshot
from mcs_adapter import MCSAdapter
import project_metadata as metadata
from project_metadata_contract import ARTIFACT_KIND, CARE_TEAM_DIRECTORY_KIND


@contextmanager
def _world(tmp_path, count=1):
    state = SimpleNamespace(now=1790000000.0, elapsed=0, pages=1, calls=[], current=True,
                            status=200, hook=None, empty=False)

    def wire(request, *, timeout, deadline):
        url = urlsplit(request["url"])
        query = parse_qs(url.query)
        state.calls.append(url.path)
        assert request["operation"] == "api" and request["method"] == "GET" and request["data"] is None
        assert query["no_extend_session"] == ["1"] and 0 < timeout <= deadline <= 25
        if url.path.endswith("/members"):
            assert query["user_type"] == ["any"] and query["per_page"] == ["50"]
            page = int(query["page"][0])
            assert not store.db.in_transaction
            if state.hook:
                state.hook()
            if state.status != 200:
                return {"status": state.status, "headers": {}, "body": ""}
            if page > 1:
                assert query["timestamp"] == ["91"]
            member = {"id": page, "type": "staff", "first_name": "OMIT_NAME",
                      "last_name": "OMIT_NAME", "photo": "OMIT_PHOTO", "contact": "OMIT_CONTACT",
                      "phone": "OMIT_PHONE", "tel": "OMIT_TEL",
                      "station": {"name": "Synthetic"}, "specialist_categories": [{"name": "A"}, {"name": "B"}]}
            body = {"users": [] if state.empty else [member],
                    "paginate": {"timestamp": 91, "current_page": page, "has_next": page < state.pages}}
        elif url.path.endswith("/medication_periods"):
            body = {"medication_periods": []}
        else:
            assert url.path.endswith("/observation_items")
            body = {"observation_items": [], "paginate": {"has_next": False}}
        return {"status": 200, "headers": {}, "body": base64.b64encode(json.dumps(body).encode()).decode()}

    with closing(Ledger(str(tmp_path / "rooms.db"))) as store:
        for pid in range(1, count + 1):
            store.ensure_patient(pid)
        with store.db:
            store.db.execute("UPDATE patients SET project_type='medical',karte_id=project_id+100,is_archived=0")
        client = MCSAdapter(worker=wire, token_cache=str(tmp_path / "synthetic-cache.json"))
        client._write_cache("synthetic-session")
        assert client.load_cached_session()
        checked = client._token

        def run(*, members=True, clinical=False, deadline=300, session=checked):
            return metadata.sync_scheduled_metadata(
                store, client, clinical=clinical, members=members, deadline=deadline,
                checked_session=session, current=lambda: state.current)

        clock = SimpleNamespace(time=lambda: state.now, monotonic=lambda: state.elapsed)
        with patch.object(metadata, "time", clock), patch("mcs_adapter.time", clock):
            yield store, client, state, run


def _attempts(store, pid=1):
    return [json.loads(row["content"]) for row in store.iter_artifacts(CARE_TEAM_DIRECTORY_KIND, project_id=pid, descending=True)]


def test_scheduled_default_uses_only_the_proven_session_and_respects_opt_out(tmp_path, monkeypatch):
    import run_check

    monkeypatch.setattr(run_check, "HOME", str(tmp_path))
    for name in ("_drain_tick_commands", "_run_stage", "_drain_after_jobs"):
        monkeypatch.setattr(run_check, name, lambda *args, **kwargs: None)
    with _world(tmp_path) as (store, client, state, run):
        monkeypatch.setattr(client, "self_profile", lambda: {"sender_id": 50})

        def tick(cfg):
            result = {"errors": []}
            members = run_check._directory_enabled(store.db, cfg, result)
            session = run_check._collect_or_drain(
                client, store, SimpleNamespace(jobs_only=True), cfg, result, 300, 1, False, None)
            assert client._token not in json.dumps(result)
            return run(members=members, session=session)

        assert tick({"mcs_login_id": "synthetic-login"})["care_team_metadata"]["held"] == "account_unverified"
        assert tick({"mcs_account_user_id": 50, "care_team_metadata": False}) == {}
        assert not state.calls and not _attempts(store)
        assert tick({"mcs_account_user_id": 50})["care_team_metadata"]["complete"] == 1
        assert len(state.calls) == 1 and state.calls[0].endswith("/1/members")
        assert "OMIT_" not in json.dumps(_attempts(store))


def test_directory_daily_attempts_paging_failure_and_empty(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        state.pages = 2
        assert run()["care_team_metadata"]["complete"] == 1
        team, marker = _attempts(store)
        assert not marker["complete"] and marker["attempted_at"] == team["attempted_at"] == state.now
        assert team["complete"] and team["scheduled"] and not team["names_retained"]
        assert team["project_type"] == "medical" and team["karte_id"] == 101
        assert len(team["rows"]) == 2 and team["rows"][0]["professions"] == ["A", "B"]
        assert "OMIT_" not in json.dumps(team) and not store.artifacts(ARTIFACT_KIND)
        snapshot = publish_snapshot(str(tmp_path / "rooms.db"), str(tmp_path / "published"))
        with closing(LedgerReader(snapshot)) as reader:
            assert _attempts(reader) == [team, marker] and not reader.artifacts(ARTIFACT_KIND)
        state.now += 86399
        assert run()["care_team_metadata"]["requests"] == 0
        state.now += 1
        state.status = 403
        assert run()["care_team_metadata"]["held"] == "session_expired"
        assert len(state.calls) == 3
        latest = _attempts(store)[0]
        assert not latest["complete"] and latest["rows"] == []
        state.now -= 1
        assert run()["care_team_metadata"]["requests"] == 0
        state.now += 86401
        state.status, state.pages, state.empty = 200, 1, True
        assert run()["care_team_metadata"]["complete"] == 1
        assert _attempts(store)[0]["rows"] == []


def test_directory_requires_unchanged_proven_session_and_time(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        assert run(members=False) == {}
        assert run(session=None)["care_team_metadata"]["held"] == "account_unverified"
        assert run(deadline=60)["care_team_metadata"]["held"] == "deadline"
        state.current = False
        assert run()["care_team_metadata"]["held"] == "code_changed"
        state.current = True
        client._write_cache("different-session")
        assert run()["care_team_metadata"]["held"] == "session_changed"
        with patch.object(client, "_read_cache", return_value=None):
            assert run()["care_team_metadata"]["held"] == "cached_session_required"
        assert not state.calls and not _attempts(store)


def test_clinical_only_preserves_the_verified_session(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        client._write_cache("different-session")
        result = run(members=False, clinical=True)
        assert result["clinical_metadata"]["held"] == "session_changed"
        assert not state.calls and not store.artifacts(ARTIFACT_KIND)


def test_directory_checks_room_every_page_and_before_publication(tmp_path):
    with _world(tmp_path, 7) as (store, client, state, run):
        with store.db:
            store.db.execute("UPDATE patients SET project_type='group' WHERE project_id=1")
            store.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=2")
            store.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=3")
            store.db.execute("UPDATE patients SET karte_id=NULL WHERE project_id=4")
            store.db.execute("UPDATE patients SET karte_id=105 WHERE project_id=6")
            store.db.execute("UPDATE patients SET project_type='patient' WHERE project_id=7")

        def remap():
            with store.db:
                store.db.execute("UPDATE patients SET karte_id=karte_id+1 WHERE project_id=7")

        state.hook = remap
        for state.pages in (2, 1):
            assert run()["care_team_metadata"]["held"] == "scope_changed"
            assert not _attempts(store, 7)[0]["complete"]
            state.now += 86400
        assert len(state.calls) == 2 and all(path.endswith("/7/members") for path in state.calls)


def test_directory_interruption_and_partial_results_do_not_retry_early(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        def crash():
            assert _attempts(store)[0]["complete"] is False
            raise InterruptedError

        state.hook = crash
        try:
            run()
        except InterruptedError:
            pass
        else:
            raise AssertionError("expected simulated interruption")
        state.hook = None
        assert run()["care_team_metadata"]["requests"] == 0
        state.pages = 6
        state.now += 86400
        assert run()["care_team_metadata"]["requests"] == 5
        latest = _attempts(store)[0]
        assert latest["reason"] == "page_limit" and not latest["rows"]
        assert run()["care_team_metadata"]["requests"] == 0


def test_directory_and_clinical_share_actual_requests_and_rotate(tmp_path):
    with _world(tmp_path, 18) as (store, client, state, run):
        state.pages = 5
        result = run(clinical=True)
        assert result["care_team_metadata"]["requests"] == 5
        assert result["clinical_metadata"]["requests"] == 7 and len(state.calls) == 12
        assert all(path.endswith("/1/members") for path in state.calls[:5])
        state.pages = 1
        for pid in (2, 10, 18):
            before = len(state.calls)
            result = run()["care_team_metadata"]
            assert result["requests"] == len(state.calls) - before <= 12
            assert state.calls[before].endswith(f"/{pid}/members")
        assert run()["care_team_metadata"]["requests"] == 0


def test_combined_run_stops_on_a_directory_session_or_rate_failure(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        for status, reason in ((401, "session_expired"), (403, "session_expired"), (429, "rate_limited")):
            state.status = status
            state.now += 86400
            result = run(clinical=True)
            assert result["care_team_metadata"]["requests"] == 1
            assert result["care_team_metadata"]["held"] == result["clinical_metadata"]["held"] == reason
            assert result["clinical_metadata"]["requests"] == 0
        client._write_cache("other-session")
        result = run(clinical=True)
        assert result["clinical_metadata"]["held"] == "session_changed"
        assert not store.artifacts(ARTIFACT_KIND) and len(state.calls) == 3


def test_combined_run_rechecks_cache_on_clinical_handoff(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        # The last directory check still sees the verified cache. Only the
        # clinical copy would acquire a different session.
        read = client._read_cache
        after_get = []

        def refreshed():
            if state.calls:
                after_get.append(True)
                if len(after_get) > 1:
                    return "different-session"
            return read()

        with patch.object(client, "_read_cache", refreshed):
            result = run(clinical=True)
        assert result["care_team_metadata"]["complete"] == 1
        assert result["clinical_metadata"]["held"] == "session_changed"
        assert result["clinical_metadata"]["requests"] == 0 and len(state.calls) == 1
        assert not store.artifacts(ARTIFACT_KIND)


def test_only_combined_clinical_reads_stop_before_a_probe_or_retry(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        assert run()["care_team_metadata"]["complete"] == 1
        for status, reason in ((403, "session_expired"), (429, "rate_limited")):
            with patch.object(client, "_worker", return_value={"status": status, "headers": {}, "body": ""}) as send:
                result = run(clinical=True)
            assert send.call_count == 1 and result["clinical_metadata"]["held"] == reason
        assert not store.artifacts(ARTIFACT_KIND)
        assert run(members=False, clinical=True)["clinical_metadata"]["requests"] == 2


def test_directory_transport_stop_outlives_a_late_or_changed_room(tmp_path):
    with _world(tmp_path) as (store, client, state, run):
        for status, reason in ((401, "session_expired"), (403, "session_expired"), (429, "rate_limited")):
            for late in (True, False):
                state.status = status
                state.elapsed = 0
                state.now += 86400
                client._rate_limited = 0

                def change():
                    if late:
                        state.elapsed = 12.6
                    else:
                        with store.db:
                            store.db.execute("UPDATE patients SET karte_id=karte_id+1")

                state.hook = change
                result = run(clinical=True)
                member = result["care_team_metadata"]
                assert member["requests"] == member["failed"] == 1 and member["held"] == reason
                assert result["clinical_metadata"]["held"] == reason
                assert result["clinical_metadata"]["requests"] == 0
                assert not _attempts(store)[0]["complete"]
                assert not store.db.in_transaction and client._rate_limited == int(status == 429)
                state.elapsed = 0
                state.now += 86399
                assert run()["care_team_metadata"]["requests"] == 0
        assert len(state.calls) == 6 and not store.artifacts(ARTIFACT_KIND)
