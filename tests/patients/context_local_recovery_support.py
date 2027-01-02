"""Fresh interpreter per resident visit, sharing only a temporary synthetic installation."""
from datetime import datetime, timedelta, timezone
from contextlib import closing
import hashlib
import importlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback

JST = timezone(timedelta(hours=9))
BASE = datetime(2026, 10, 17, 8, tzinfo=JST).timestamp()
MODEL = "synthetic"
_CHILD = False


def stop_child():
    """Stop only this test's disposable interpreter, without closing or committing SQLite."""
    if not _CHILD:
        raise RuntimeError("not the recovery worker")
    _event("stop", True)
    os.kill(os.getpid(), signal.SIGKILL)


def _event(key, value):
    print(json.dumps([key, value]), file=_PIPE, flush=True)


def _forbidden(*args, **kwargs):
    # Assertions in a model or transport can be swallowed by normal retry handling.
    _event("error", [(Path(f.filename).name, f.lineno) for f in traceback.extract_stack()[-10:]])
    os._exit(86)


def _external_rows(root):
    db = root / "ledger.db"
    if not db.exists():
        return 0
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM artifacts WHERE kind GLOB 'cloud_*' OR kind='semantic_shadow_v2' "
            "OR (kind='semantic_usage' AND COALESCE(model,'') NOT LIKE 'local-jev/%')"
        ).fetchone()[0]


def run_step(root, t, *, posts=(), pids=(1,), crash=None, hook=None, semantic="assist",
             admission=False, passes=8, fault=None, outside_scope=False):
    """Run one startup. posts: (patient, post, body[, state]); crash: (HTTP stage, ordinal).

    An optional module.function(ledger, cfg) runs after ingest and before extraction.
    Only completed calls to run_due have outcomes. A killed writer has no reader snapshot.
    """
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    env = {"HOME": str(root), "MCS_ROOT": str(root), "TMPDIR": str(root), "TZ": "Asia/Tokyo",
           "MCS_TEST_SANDBOX": "1", "MCS_LLM_ADMISSION": str(root / "admission.db") if admission else "0"}
    options = dict(t=t, posts=posts, pids=pids, crash=crash, hook=hook, semantic=semantic,
                   admission=admission, passes=passes, fault=fault, outside_scope=outside_scope)
    before = _external_rows(root)
    worker = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve())],
                            cwd=root, env=env, input=json.dumps(options), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    assert _external_rows(root) == before, "unexpected external accounting"
    result = dict(calls=[], scans=[], outcomes=[], patients={}, done=None, stopped=False)
    for line in worker.stdout.splitlines():
        key, value = json.loads(line)
        if key in ("calls", "outcomes", "scans"):
            result[key].append(value)
        else:
            result[key] = value
    if worker.returncode != (-signal.SIGKILL if result.pop("stop", False) else 0):
        raise AssertionError((worker.returncode, result.get("error"), result["calls"]))
    result["stopped"] = worker.returncode != 0
    if fault and result.get("fault") != fault[1]:
        raise AssertionError(("missed fault", fault, result["calls"]))
    if crash and not result["stopped"]:
        raise AssertionError(("missed interruption", crash, result["calls"], result["outcomes"]))
    return result


def _response(body):
    import scan_wire_testkit as wire
    prompt = body["messages"][-1]["content"]
    if prompt == 'Reply with {"ok": true}':
        return "probe", {"probe": "schema"} if body["response_format"]["type"] == "json_schema" else {"ok": True}
    if "Answer every question independently" in prompt:
        questions = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
        answers = {}
        for key, question in questions.items():
            if question["type"] == "choice":
                choices = list(question["criteria"])
                chosen = next((v for v in ("complete", "supports") if v in choices), choices[0])
                answers[key] = {"type": "choice", "choice": chosen, "confidence": 1,
                                "probabilities": {v: int(v == chosen) for v in choices}}
            else:
                answers[key] = {"type": "noul", "noul": 0.95}
        return "QA", {"answers": answers}
    if "<<<" in prompt and not prompt.startswith("{"):
        answer = {"summary": "合成の生活記録", "urgency": "routine", "symptoms": []}
        # Long inputs need two grounded facts to avoid an unrelated sparse-extraction retry.
        quotes = re.findall(r"合成の生活記録[0-9]{3}。", prompt)
        if quotes:
            answer["patient_context"] = [{"category": "living", "text": q, "evidence": q,
                                           "subject": "patient"} for q in quotes[-2:]]
        return "extract", answer
    payload = json.loads(prompt)
    if wire.is_scan(payload):
        return "B", wire.whole_chunk_answer({"units": payload["units"][:1]})
    return "A", {"fact_ids": [r["id"] for r in payload["reports"][:12]]}


class _Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/slots":
            _forbidden()
        _event("calls", "slots")
        self._reply([{"id": i, "is_processing": False} for i in range(3)])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] != MODEL or self.path != "/v1/chat/completions":
            _forbidden()
        stage, answer = _response(body)
        self.server.calls.append(stage)
        _event("calls", stage)
        if stage == "B":
            import scan_wire_testkit as wire
            chunk = wire.scan_text(json.loads(body["messages"][-1]["content"]))
            _event("scans", hashlib.sha256(chunk.encode()).hexdigest())
        if self.server.crash == [stage, self.server.calls.count(stage)]:
            stop_child()
        reply = {"choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}]}
        if self.server.fault and self.server.fault[0] == stage:
            _, error = self.server.fault
            self.server.fault = None
            _event("fault", error)
            if error in (503, 500):
                return self._reply({}, status=error)
            if error == "json":
                reply["choices"][0]["message"]["content"] = "{"
            elif error == "protocol":
                reply = {"choices": []}
            else:
                _forbidden()
        self._reply(reply)

    def _reply(self, reply, status=200):
        raw = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _inject_fault(server):
    """Inject one failure at the physical turn or transport boundary, never into the probe."""
    from contextlib import nullcontext
    from unittest.mock import patch
    import bounded_http
    import local_llm
    errors = {"refused": ConnectionRefusedError, "unsent": bounded_http.NotSentTimeout,
              "transport": ConnectionResetError, "timeout": TimeoutError}
    target, error = server.fault
    if error not in errors and error != "busy":
        return
    chat = local_llm.chat

    def send(prompt, **kwargs):
        if server.fault and prompt.startswith("{") and _response({"messages": [{"content": prompt}]})[0] == target:
            server.fault = None
            _event("fault", error)
            if error == "busy":
                with patch.object(local_llm, "_request_turn", return_value=nullcontext(None)):
                    return chat(prompt, **kwargs)
            with patch.object(bounded_http, "bounded_http_request", side_effect=errors[error]):
                return chat(prompt, **kwargs)
        return chat(prompt, **kwargs)

    local_llm.chat = send


def _isolate(endpoint):
    import bounded_http
    import cloud_client
    import cloud_inference
    import patient_context_refresh_unit as unit
    import patient_context_refresh_state as state
    import semantic_jev

    request = bounded_http.bounded_http_request

    def loopback(url, method, body, timeout, *, api_key=None, **kwargs):
        if api_key is not None or (method, url) not in (
                ("POST", endpoint), ("GET", endpoint.split("/v1/")[0] + "/slots")):
            _forbidden()
        return request(url, method, body, timeout, api_key=None, **kwargs)

    def audit(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "os.system"):
            _forbidden()
        if event == "subprocess.Popen" and args[1] != [
                sys.executable, os.path.abspath(bounded_http.__file__), bounded_http._HTTP_WORKER_ARG]:
            _forbidden()

    sys.addaudithook(audit)
    bounded_http.bounded_http_request = loopback
    cloud_client.CloudClient.complete = _forbidden
    cloud_inference.CloudInferenceUnit.__init__ = _forbidden
    unit._Unit.cloud_for = _forbidden
    unit._Unit.cloud_route = _forbidden
    record = state._record_backend

    def local_only(meta, provenance, **kwargs):
        if provenance["backend"] != "local" or kwargs.get("route_provider") is not None:
            _forbidden()
        record(meta, provenance, **kwargs)

    state._record_backend = local_only
    semantic_jev.JevClient.evaluate = _forbidden


def _ingest(ledger, posts):
    from mcs_contract import Message
    for pid, mid, body, *state in posts:
        ledger.ensure_patient(pid)
        ledger.save_messages([Message(message_id=mid, project_id=pid, body_html=body,
            body_state=state[0] if state else "full", parent_id=None, sender_id=1, sender_name="synthetic",
            sender_type="user", profession="", organization="", is_unread=False, reply_count=0,
            posted_at=datetime.fromtimestamp(time.time(), JST).isoformat())])
        with ledger.db:
            ledger.db.execute("UPDATE patients SET fetch_state='complete',fetch_reason=NULL,history_floor=-1 "
                              "WHERE project_id=?", (pid,))


def _visit(ledger, cfg, options):
    import extract_llm
    import extract_llm_call_context
    import extract_llm_resident as resident
    import local_llm
    import patient_context_refresh as refresh
    import patient_context_refresh_readiness as readiness
    import writer_lock
    import patient_context_view

    resident.disk_free_mb = lambda db: 100000
    resident._context_memory_available = lambda: True
    extract_llm_call_context._SLOT_OVERRIDE = local_llm.LANES[3]
    run_due = refresh.run_due

    def observe(*args, **kwargs):
        if kwargs.get("role", "any") != ("local" if options["outside_scope"] else "any"):
            _forbidden()
        outcome = run_due(*args, **kwargs)
        _event("outcomes", outcome)
        return outcome

    refresh.run_due = observe
    assert local_llm.admission_enabled() == options["admission"]
    if options["admission"]:
        # Each process has just started its own model, with no earlier work on it.
        import llm_admission
        llm_admission._proc_started = lambda pid: f"proc:{pid}"
        directory = local_llm.admission_state_dir()
        marker = Path(directory) / llm_admission.DIRECT_SEND_MARKER
        if not marker.exists():
            now = time.time()
            time.time = lambda: now - 1
            llm_admission.claim_store(directory, os.environ["MCS_LLM_ADMISSION"])
            os.utime(marker, (now - 1, now - 1))
            time.time = lambda: now
        assert local_llm._broker().open_epoch(lambda: True)
    _ingest(ledger, options["posts"])
    if options["hook"]:
        module, name = options["hook"].rsplit(".", 1)
        getattr(importlib.import_module(module), name)(ledger, cfg)
    result = extract_llm.run_pending(ledger, allow_cloud=False)
    _event("done", result["done"])
    initial = writer_lock.updater_state()
    for _ in range(options["passes"]):
        result = resident._background_context_refresh(ledger, initial)
        if result["status"] == "error":
            raise RuntimeError(result["error"])
        if result["status"] != "progressed":
            break
    patients = {}
    for pid in options["pids"]:
        _, progress, pending = readiness._pending(ledger.db, pid, cfg, now=time.time())
        coverage = readiness.inference_coverage(ledger.db, pid, cfg)
        view, shown = readiness.context_view_read(ledger.db, pid, cfg=cfg)
        assert coverage == shown
        evidence = patient_context_view.evidence(ledger.db, pid, cfg=cfg)
        assert evidence["summary"] == ((view or {}).get("summary") or [])
        assert evidence["coverage"]["inference"] == coverage
        patients[str(pid)] = dict(pending=pending, coverage=coverage, view=view, progress=progress)
    _event("patients", patients)


def _main(options):
    root = Path.cwd()
    if os.environ.get("MCS_TEST_SANDBOX") != "1" or os.environ.get("MCS_ROOT") != str(root):
        raise RuntimeError("synthetic worker only")
    (root / "data").mkdir(exist_ok=True)
    time.time = lambda: BASE + options["t"]
    sys.path[:0] = [str(Path(__file__).resolve().parents[2] / "mcs"), str(Path(__file__).resolve().parent)]
    import _mcs_path  # noqa: F401
    with HTTPServer(("127.0.0.1", 0), _Model) as server:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        _isolate(endpoint)
        assert options["semantic"] in ("assist", "off")
        cfg = {"cloud_llm": {"mode": "off"}, "local_llm": {"model": MODEL, "url": endpoint},
               "extract": {"patient_context": {"enabled": True, "publication": True}},
               "semantic": {"judge": "local", "mode": options["semantic"], "project_ids": None, "fact_source": "legacy"}}
        if options["outside_scope"]:
            # Only the absent, synthetic patient 2 is in scope. All cloud calls remain forbidden.
            cfg["cloud_llm"] = {"mode": "on", "project_ids": [2]}
        (root / "config.json").write_text(json.dumps(cfg))
        from ledger import Ledger
        server.calls, server.crash, server.fault = [], options["crash"], options["fault"]
        if server.fault:
            _inject_fault(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        ledger = Ledger(str(root / "ledger.db"))
        try:
            _visit(ledger, cfg, options)
        finally:
            ledger.close()
            server.shutdown()


if __name__ == "__main__":
    _CHILD = True
    sys.modules["context_local_recovery_support"] = sys.modules[__name__]
    _PIPE, sys.stdout = sys.stdout, sys.stderr
    try:
        _main(json.load(sys.stdin))
    except Exception as exc:
        _event("error", [type(exc).__name__, [(Path(f.filename).name, f.lineno)
                                              for f in traceback.extract_tb(exc.__traceback__)]])
        sys.exit(1)
