"""System status uses the same home-care module resolution as startup."""
from types import SimpleNamespace

import homecare_catalog
import homecare_modules
import local_chat_system
import mcs_util


def _summary(tmp_path, monkeypatch, cfg):
    path = tmp_path / "config.json"
    path.write_text("{}")
    monkeypatch.setattr(mcs_util, "config_read_state", lambda *args, **kwargs: (cfg, "read"))
    handler = SimpleNamespace(server=SimpleNamespace(homecare_registry=None, config_path=path, access_log_dir=None))
    return local_chat_system._config_summary(handler)


def test_config_summary_never_replaces_an_unknown_module_with_pharmacy(tmp_path, monkeypatch):
    assert _summary(tmp_path, monkeypatch, {"homecare": {"modules": ["pharmacy"]}})["homecare_modules"] == [
        "core", "pharmacy"]
    assert _summary(tmp_path, monkeypatch, {"homecare": {"modules": ["unknown"]}})["homecare_modules"] == []


def test_config_summary_accepts_the_same_injected_configuration(tmp_path, monkeypatch):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "caremanager",
                        homecare_modules.Module("caremanager", "合成ケアマネ"))
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"caremanager"}))
    assert _summary(tmp_path, monkeypatch, {"homecare": {"modules": ["caremanager"]}})["homecare_modules"] == [
        "core", "caremanager"]
