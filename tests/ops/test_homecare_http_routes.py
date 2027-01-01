"""Freeze the external home-care HTTP contract independently of its module declarations."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

import homecare_catalog
from homecare_http import HttpRoutes
from homecare_modules import Module, Registry
import local_chat_evidence
import local_chat_homecare as hc
import mcs_local_chat as chat
import pharmacy_evidence_resume
import pharmacy_read_session


@pytest.mark.parametrize(("route", "fields"), [
    ("problem", "patient id version plan order kind from to offset history actor"),
    ("problem-sources", "patient id version link kind offset actor source_id row_key"),
    ("outstanding-visits", "through scope actor staff task method offset"),
    ("report-status", "actor scope from to patient_id visit_id"),
    ("reports", "patient_id summary"),
    ("visit-report-materials", "record_id"),
    ("usage-candidates", "q patient_id code_system drug_code rp_index exclude_id master form"),
    ("work-items", "patient id on episode status assignee before offset through scope actor order overdue completed_on unrecorded"),
])
def test_module_read_fields_are_scoped_and_single_valued(route, fields):
    route = "pharmacy/" + route
    values = {field: str(i) for i, field in enumerate(fields.split(), 1)}
    assert hc._read_params(route, urlencode(values)) == values
    with pytest.raises(ValueError):
        hc._read_params(route, "unexpected=1")
    field = fields.split()[0]
    with pytest.raises(ValueError):
        hc._read_params(route, f"{field}=1&{field}=2")


@pytest.mark.parametrize(("route", "preview", "ordinary"), [
    ("reports", "actor patient_id record_id record_version visit_version", "summary"),
    ("visit-report-materials", "actor record_id", None),
])
def test_only_an_explicit_preview_accepts_preview_fields(route, preview, ordinary):
    route = "pharmacy/" + route
    fields = dict.fromkeys(preview.split(), "1")
    assert hc._read_params(route, urlencode({"preview": "1", **fields})) == {"preview": "1", **fields}
    for value in ("", "0", "2", "1&preview=1"):
        with pytest.raises(ValueError):
            hc._read_params(route, "actor=1&preview=" + value)
    if ordinary:
        with pytest.raises(ValueError):
            hc._read_params(route, f"preview=1&{ordinary}=1")


def test_only_room_bearing_reads_refresh_and_record_rooms(monkeypatch):
    calls = []
    rows = {"items": [{"project_id": 11}, {"project_id": 11}, {"project_id": 22}]}
    server = SimpleNamespace(allowed=None, tailnet_host="synthetic")
    handler = SimpleNamespace(server=server, user=None, _json=lambda code, result: calls.append(("result", code)))

    def audit(action, kind, **fields):
        calls.append((action, kind, fields))
        return True

    handler._audit = audit
    monkeypatch.setattr(hc, "refresh_import", lambda s: calls.append(("import", s)))
    monkeypatch.setattr(hc, "answer", lambda *args, **kwargs: rows)
    for route, expected in (("pharmacy/cooperation/events/unlinked", (None, [11, 22])),
                            ("pharmacy/work-items", None)):
        calls.clear()
        hc.handle(handler, "GET", route, "offset=50")
        if expected:
            assert calls == [("import", server), ("view", "homecare.pharmacy.cooperation.events.unlinked",
                                                   {"outcome": "ok", "project_id": None, "shown": 2,
                                                    "channel": "scope=all;next_page"}), ("result", 200)]
        else:
            assert calls == [("result", 200)]
        assert hc.mcs_subject("GET", route, "", None, rows) == expected
        assert hc.mcs_subject("GET", route, "", None, {}) is None


def test_publication_pin_does_not_extend_to_unrelated_writes():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        for route in ("pharmacy/prescription.create", "other/state.confirm", "state.confirm"):
            with hc._team_publication(SimpleNamespace(), db, route) as pin:
                assert pin is None and not db.in_transaction


@pytest.mark.parametrize(("op", "expected"), [
    ("pharmacy/prescription.create", 256 * 1024),
    ("pharmacy/prescription.update", 256 * 1024),
    ("pharmacy/prescription.preview", 256 * 1024),
    ("other/prescription.create", 64 * 1024),
    ("pharmacy/prescription.create/extra", 64 * 1024),
    ("pharmacy/prescription.scan/extra", 64 * 1024),
    ("pharmacy/prescription.scan", 404),
])
def test_raw_and_large_posts_match_the_exact_module_path(op, expected):
    calls = []

    def read(limit):
        calls.append(limit)
        return chat._NO_BODY

    server = SimpleNamespace(tailnet_host=None, homecare=None,
                             homecare_registry=homecare_catalog.registry(["pharmacy"]))
    handler = SimpleNamespace(server=server, _send=calls.append,
                              _route=lambda *, write: ("api/hc/" + op, ""), _read_json=read)
    chat.ChatHandler.do_POST(handler)
    assert calls == [expected]


def test_a_missing_adapter_leaves_its_binary_route_unexecuted(monkeypatch):
    import local_chat_module_http as module_http

    def missing(name):
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(module_http, "import_module", missing)
    registry = homecare_catalog.registry(["pharmacy"])
    assert module_http.raw_post("api/hc/pharmacy/prescription.scan", registry) is None


def test_signed_out_reaches_a_disabled_modules_adapter(monkeypatch):
    import local_chat_module_http as module_http

    imported, dropped = [], []
    def adapter(name):
        imported.append(name)
        return SimpleNamespace(signed_out=dropped.append)

    monkeypatch.setattr(module_http, "import_module", adapter)
    registry = Registry([], bundled=homecare_catalog.AVAILABLE.values())
    module_http.signed_out(registry, 7)
    assert imported == ["local_chat_pharmacy_read"]
    assert dropped == [7]


def test_signed_out_disposes_only_the_authenticated_staffs_pending_reads(monkeypatch):
    dropped, evidence = [], []
    monkeypatch.setattr(pharmacy_read_session, "STORE", SimpleNamespace(discard_staff=dropped.append))
    monkeypatch.setattr(pharmacy_evidence_resume, "STORE", SimpleNamespace(discard_staff=evidence.append))
    monkeypatch.setattr(hc, "handle", lambda *args, **kwargs: None)
    server = SimpleNamespace(tailnet_host="synthetic", homecare_registry=homecare_catalog.registry(["pharmacy"]))
    handler = SimpleNamespace(server=server, user={"staff_id": 7},
                              _route=lambda *, write: ("api/hc/session.signout", ""), _csrf_ok=lambda: True,
                              _cookie_header=lambda: "", _read_json=lambda limit: {})
    chat.ChatHandler.do_POST(handler)
    assert dropped == evidence == [7]


def test_disabled_provider_sources_are_not_registered():
    registry = Registry([], bundled=homecare_catalog.AVAILABLE.values())
    assert registry.evidence_sources == {}
    params = {"patient": "1", "source": "records", "from": "2026-12-01", "to": "2026-12-31"}
    with pytest.raises(ValueError, match="^bad_search_filter$"):
        local_chat_evidence.search(SimpleNamespace(homecare_registry=registry), None, params, actor=None,
                                   scope="all", projects=None, patients=None)


@pytest.mark.parametrize("routes", [
    HttpRoutes(read_fields={"typo": frozenset({"q"})}),
    HttpRoutes(read_fields={"list": frozenset()}),
    HttpRoutes(preview_fields={"list": frozenset({"preview"})}),
    HttpRoutes(record_item_rooms={"typo": ("offset",)}),
    HttpRoutes(refresh_import=frozenset({"typo"})),
    HttpRoutes(pin_publication=frozenset({"typo"})),
    HttpRoutes(large_json=frozenset({"typo"})),
])
def test_invalid_http_declaration_is_rejected_at_module_creation(routes):
    with pytest.raises(ValueError, match="module"):
        Module("nursing", "合成職種", api=SimpleNamespace(READS={"list": {}}, WRITES={"save": {}}), http=routes)
