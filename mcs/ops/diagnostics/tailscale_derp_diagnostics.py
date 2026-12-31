"""DERPマップから中継可能な地域だけを読み取り、東京限定かを分類する。"""
from __future__ import annotations

import tailnet_client

# 公式マップの番号とコードを対で確認する。独自中継の同名コードだけでは判定しない。
TOKYO_REGION_ID = 7
TOKYO_REGION_CODE = "tok"
MAX_REGION_ID = 2**53 - 1
TOKYO_ONLY = "tokyo_only"
INCLUDES_OTHER_REGIONS = "includes_other_regions"
UNKNOWN = "unknown"


def _relay_region_codes(derp_map) -> list[str] | None:
    """Relay-capable region codes in a complete DERP map, or None when it cannot be trusted."""
    regions = derp_map.get("Regions") if isinstance(derp_map, dict) else None
    if not isinstance(regions, dict) or not regions:
        return None
    codes = []
    for key, region in regions.items():
        if not isinstance(key, str) or not isinstance(region, dict):
            return None
        region_id = region.get("RegionID")
        code = region.get("RegionCode")
        if (type(region_id) is not int or not 0 < region_id <= MAX_REGION_ID or str(region_id) != key
                or not isinstance(code, str) or not code.strip() or "Nodes" not in region):
            return None
        if (region_id == TOKYO_REGION_ID) != (code == TOKYO_REGION_CODE):
            return None
        nodes = [] if region["Nodes"] is None else region["Nodes"]
        if not isinstance(nodes, list):
            return None
        relay_capable = False
        for node in nodes:
            if (not isinstance(node, dict) or type(node.get("RegionID")) is not int or node["RegionID"] != region_id
                    or not isinstance(node.get("Name"), str) or not node["Name"].strip()
                    or not isinstance(node.get("HostName"), str) or not node["HostName"].strip()):
                return None
            stun_only = node.get("STUNOnly", False)
            if type(stun_only) is not bool:
                return None
            relay_capable = relay_capable or not stun_only
        if relay_capable:
            codes.append(code)
    return codes or None


def relay_scope(derp_map) -> str:
    """Classify relay-capable regions; omitted STUNOnly is false, and unusable maps are unknown."""
    codes = _relay_region_codes(derp_map)
    if codes is None:
        return UNKNOWN
    return TOKYO_ONLY if all(code == TOKYO_REGION_CODE for code in codes) else INCLUDES_OTHER_REGIONS


def probe_relay_regions() -> dict:
    """Read the local DERP map once through the shared CLI path, with no retry or privilege change."""
    import remote_access_setup

    cli = remote_access_setup.tailscale_cli()
    if cli is None:
        return {"relay_scope": UNKNOWN, "reason": "command_unavailable"}
    done = tailnet_client.run(cli, "debug", "derp-map", timeout=5)
    derp_map = tailnet_client.response(done)
    if derp_map is None:
        return {"relay_scope": UNKNOWN, "reason": "no_valid_response"}
    scope = relay_scope(derp_map)
    return {"relay_scope": scope, "reason": "classified" if scope != UNKNOWN else "indeterminate"}
