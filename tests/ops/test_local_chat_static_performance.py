"""手動起動の静的配信と常駐版の再検証を合成リクエストで確認する。"""
from email.message import Message
import gzip
from types import SimpleNamespace

import mcs_local_chat as chat


def _get(path):
    handler = chat.ChatHandler.__new__(chat.ChatHandler)
    handler.server = SimpleNamespace(server_port=8765, token="synthetic", tailnet_host=None, homecare=None,
                                     mark_activity=lambda: None)
    handler.path = path
    handler.headers = Message()
    handler.headers["Host"] = "127.0.0.1:8765"
    handler.headers["Accept-Encoding"] = "gzip"
    replies = []
    handler._send = lambda *args: replies.append(args)
    handler.do_GET()
    return replies[0]


def test_manual_static_bundles_keep_capability_and_no_store():
    for route in ("", "workspace.js", "workspace.css"):
        assert _get("/wrong/" + route)[0] == 404
        status, body, mime, headers = _get("/synthetic/" + route)
        plain, kind, _ = chat.local_chat_assets.content(route, True, [])
        assert status == 200 and mime == kind and gzip.decompress(body) == plain
        # _send defaults to no-store unless a route explicitly overrides it.
        # The page itself also lets the care board ask for the microphone (visit recording, #1421).
        page = {"Permissions-Policy": "microphone=(self)"} if not route else {}
        assert dict(headers) == {"Vary": "Accept-Encoding", "Content-Encoding": "gzip", **page}
    for route in ("app.js", "style.css"):
        status, body, _, headers = _get("/synthetic/" + route)
        assert status == 200 and body == (chat.ASSETS / route).read_bytes() and headers == ()


def test_manual_static_assets_follow_the_module_configuration():
    def get(path, modules):
        handler = chat.ChatHandler.__new__(chat.ChatHandler)
        handler.server = SimpleNamespace(server_port=8765, token="synthetic", tailnet_host=None, homecare=None,
                                         mark_activity=lambda: None, local_chat_asset_modules=modules)
        handler.path = path
        handler.headers = Message()
        handler.headers["Host"] = "127.0.0.1:8765"
        replies = []
        handler._send = lambda *args: replies.append(args)
        handler.do_GET()
        return replies[0]

    assert get("/synthetic/pharmacy_parts.js", [])[0] == 404
    assert get("/synthetic/pharmacy_state.css", [])[0] == 404
    assert get("/synthetic/app.js", [])[0] == 200
    assert get("/synthetic/pharmacy_parts.js", ["pharmacy"])[0] == 200
    assets = chat.local_chat_assets
    declaration = assets.ModuleAssets(scripts=(assets.AssetGroup(("pharmacy_parts.js",), "search_all.js"),))
    import homecare_modules
    nursing = homecare_modules.Module("nursing", "合成職種", local_chat_assets=declaration)
    assert get("/synthetic/pharmacy_parts.js", [nursing])[0] == 200


def test_resident_tags_are_built_with_static_bytes(monkeypatch):
    assets = chat.local_chat_assets
    assets.resident_page()
    monkeypatch.setattr(assets, "_etag", lambda data: None)
    for route in assets.BUNDLES:
        for encodings in ([], ["gzip"]):
            assert dict(assets.content(route, True, encodings)[2])["ETag"]
