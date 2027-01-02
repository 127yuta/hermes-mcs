# index.html が読み込むスクリプトは、サーバーが配る workspace.js の束にすべて含まれていること。
# コアの一覧と職種モジュールの宣言を合わせた解決済みの配置で確かめる。片方だけに足すと
# 画面が利用者に届かない。
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mcs/ops/local_chat"))
sys.path.insert(0, str(ROOT / "mcs/homecare/core"))


def test_index_html_scripts_in_resolved_bundle():
    html = (ROOT / "mcs/views/local_chat/index.html").read_text()
    tags = re.findall(r'<script src="([a-z0-9_]+\.js)" defer>', html)
    assert tags, "no script tags found in index.html"
    import local_chat_assets
    layout = local_chat_assets.asset_layout(tuple(local_chat_assets.MODULE_ASSETS))
    served = set(layout.scripts)
    missing = [name for name in tags if name not in served]
    assert not missing, f"scripts in index.html missing from workspace.js bundle: {missing}"
