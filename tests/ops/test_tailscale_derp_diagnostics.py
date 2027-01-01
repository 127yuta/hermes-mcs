"""Synthetic DERP-map classification and single-read probe contracts."""
import json
from types import SimpleNamespace

import pytest

import remote_access_setup
import tailnet_client
import tailscale_derp_diagnostics as derp


def _region(region_id, code, nodes):
    if isinstance(nodes, list):
        nodes = [{"Name": f"synthetic-{region_id}-{i}", "RegionID": region_id,
                  "HostName": "synthetic.invalid", **node} if isinstance(node, dict) else node
                 for i, node in enumerate(nodes)]
    return {"RegionID": region_id, "RegionCode": code, "Nodes": nodes}


def _map(*regions):
    return {"Regions": {str(region["RegionID"]): region for region in regions}}


def _without(region, key):
    return {name: value for name, value in region.items() if name != key}


def test_tokyo_only_when_every_relay_capable_region_is_tokyo():
    result = derp.relay_scope(_map(
        _region(7, "tok", [{"STUNOnly": False}]),
        _region(901, "aaa", [{"STUNOnly": True}]),
    ))
    assert result == derp.TOKYO_ONLY


def test_stun_only_nodes_do_not_make_another_region_relay_capable():
    result = derp.relay_scope(_map(
        _region(7, "tok", [{"STUNOnly": False}, {"STUNOnly": True}]),
        _region(902, "bbb", [{"STUNOnly": True}, {"STUNOnly": True}]),
    ))
    assert result == derp.TOKYO_ONLY


def test_another_relay_capable_region_is_reported():
    result = derp.relay_scope(_map(
        _region(7, "tok", [{"STUNOnly": False}]),
        _region(901, "aaa", [{"STUNOnly": False}]),
    ))
    assert result == derp.INCLUDES_OTHER_REGIONS


def test_regions_without_relay_capable_nodes_are_not_relay_regions():
    result = derp.relay_scope(_map(
        _region(7, "tok", [{"STUNOnly": False}]),
        _region(901, "aaa", []),
        _region(902, "bbb", None),
        _region(903, "ccc", [{"STUNOnly": True}]),
    ))
    assert result == derp.TOKYO_ONLY


def test_omitted_stun_only_is_the_schema_default_false():
    result = derp.relay_scope(_map(
        _region(7, "tok", [{"STUNOnly": False}]),
        _region(901, "aaa", [{"Name": "synthetic-node"}]),
    ))
    assert result == derp.INCLUDES_OTHER_REGIONS


@pytest.mark.parametrize("value", [
    None,
    [],
    {},
    {"Regions": {}},
    {"Regions": []},
    _map({**_region(7, "tok", [{"STUNOnly": False}]), "RegionID": 0}),
    {"Regions": {"9007199254740992": _region(9007199254740992, "tok", [{"STUNOnly": False}])}},
    {"Regions": {"8": _region(7, "tok", [{"STUNOnly": False}])}},
    {"Regions": {"7": {**_region(7, "tok", [{"STUNOnly": False}]), "RegionID": True}}},
    {"Regions": {"7": _without(_region(7, "tok", [{"STUNOnly": False}]), "RegionID")}},
    {"Regions": {"7": _without(_region(7, "tok", [{"STUNOnly": False}]), "RegionCode")}},
    {"Regions": {"7": _without(_region(7, "tok", [{"STUNOnly": False}]), "Nodes")}},
    _map(_region(7, "tok", [{"STUNOnly": True}])),
    _map(_region(7, "tok", {})),
    _map(_region(7, "tok", [None])),
    _map(_region(7, "tok", [{"STUNOnly": "false"}])),
    _map(_region(7, "", [{"STUNOnly": False}])),
    _map(_region(901, "tok", [{"STUNOnly": False}])),
    _map(_region(7, "other", [{"STUNOnly": False}])),
    _map(_region(7, "tok", [{"RegionID": 8}])),
    _map(_region(7, "tok", [{"HostName": " "}])),
    _map(_region(7, "tok", [{"Name": None}])),
    _map({"RegionID": 7, "RegionCode": "tok", "Nodes": [{}]}),
])
def test_malformed_missing_zero_or_indeterminate_maps_are_unknown(value):
    assert derp.relay_scope(value) == derp.UNKNOWN


def test_probe_uses_the_shared_cli_once_and_does_not_echo_the_map(monkeypatch):
    payload = _map(_region(7, "tok", [
        {"STUNOnly": False, "Name": "synthetic-node", "HostName": "synthetic.example"}
    ]))
    calls = []
    monkeypatch.setattr(remote_access_setup, "tailscale_cli", lambda: "/synthetic/tailscale")

    def run(*argv, timeout):
        calls.append((argv, timeout))
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(tailnet_client, "run", run)
    result = derp.probe_relay_regions()
    assert result == {"relay_scope": derp.TOKYO_ONLY, "reason": "classified"}
    assert calls == [(("/synthetic/tailscale", "debug", "derp-map"), 5)]
    encoded = json.dumps(result)
    for leaked in ("synthetic-node", "synthetic.example", "RegionID", "RegionCode", "Nodes"):
        assert leaked not in encoded


def test_probe_reports_command_absent_without_calling_it(monkeypatch):
    monkeypatch.setattr(remote_access_setup, "tailscale_cli", lambda: None)
    monkeypatch.setattr(tailnet_client, "run", lambda *a, **k: pytest.fail("unexpected tailscale invocation"))
    assert derp.probe_relay_regions() == {"relay_scope": derp.UNKNOWN, "reason": "command_unavailable"}


@pytest.mark.parametrize("done", [
    None,
    SimpleNamespace(returncode=1, stdout=json.dumps(_map(_region(7, "tok", [{"STUNOnly": False}]))), stderr=""),
    SimpleNamespace(returncode=0, stdout="not-json", stderr=""),
    SimpleNamespace(returncode=0, stdout=json.dumps({"Regions": {}}), stderr=""),
])
def test_probe_failures_and_indeterminate_output_are_unknown(monkeypatch, done):
    monkeypatch.setattr(remote_access_setup, "tailscale_cli", lambda: "/synthetic/tailscale")
    monkeypatch.setattr(tailnet_client, "run", lambda *a, **k: done)
    result = derp.probe_relay_regions()
    assert result["relay_scope"] == derp.UNKNOWN
    assert result["reason"] in ("no_valid_response", "indeterminate")
