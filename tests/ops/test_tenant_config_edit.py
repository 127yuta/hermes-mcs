"""Synthetic settings edits keep the enrolled login and execution account on both storage paths."""
import hashlib
import json
import re

import pytest

import cloud_policy
import config_edit
import tenant_enrollment
import mcs_util
import provider_settings


LOGIN, OTHER_LOGIN = "synthetic-login-a", "synthetic-login-b"
USER, OTHER_USER = 410021, 410022
PRIVATE = "synthetic-private-canary"
MARKER = ".machisoi-tenant.json"


def _put(path, value):
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture(params=["legacy", "split"])
def install(tmp_path, request, monkeypatch):
    root = tmp_path / "synthetic-installation"
    root.mkdir(mode=0o700)
    path = root / "config.json"
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(path))
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None: None)

    def create(*, enrolled=True, **binding):
        cfg = {"mcs_login_id": LOGIN, "notify_target": "local", "extension": {"private": PRIVATE},
               "cloud_llm": {"mode": "off", "provider": "openai"}, "semantic": {"mode": "off"}, **binding}
        with config_edit._edit_lock(path):
            if enrolled:
                tenant_enrollment.enroll(root, cfg)
            _put(path, cfg)
            if request.param == "split":
                data = root / "data"
                data.mkdir(mode=0o700, exist_ok=True)
                directory = data / "provider_settings"
                directory.mkdir(mode=0o700)
                hashes = {name: _put(directory / (name + ".json"), {}) for name in provider_settings.PROVIDERS}
                _put(data / ".provider-settings-authority.json", {
                    "version": 2, "state": "committed", "files": hashes,
                    "common_policy_sha256": provider_settings.common_policy_digest(cfg)})
        assert mcs_util._provider_config_active(str(path)) == (request.param == "split")
        assert (root / MARKER).exists() == enrolled
        return root

    return create


def _files(root):
    return {p.relative_to(root): (p.stat().st_ino, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def _reject(root, changes, *, origin="settings"):
    before = _files(root)
    marker = root / MARKER
    record = json.loads(marker.read_bytes()) if marker.exists() else {}
    calls = []
    saved, errors = config_edit.apply(changes, origin=origin,
        admission=lambda *_: calls.append("admitted"), on_saved=lambda *_: calls.append("saved"))
    assert saved is None
    assert isinstance(errors, list) and errors and all(re.search("[ぁ-んァ-ヶ一-龯]", error) for error in errors)
    for value in (LOGIN, OTHER_LOGIN, str(USER), str(OTHER_USER), PRIVATE, str(root),
                  *[record[key] for key in ("tenant_id", "login_sha256") if key in record]):
        assert value not in str(errors)
    assert calls == []
    assert _files(root) == before


def _accept(root, changes, *, origin="settings"):
    path = root / "config.json"
    before = path.read_bytes()
    calls = []
    saved, errors = config_edit.apply(changes, origin=origin,
        admission=lambda *args: calls.append(("admitted", *args)), on_saved=lambda *args: calls.append(("saved", *args)))
    assert errors == [] and saved == config_edit.read_strict()
    assert [(event, name, raw) for event, name, raw, _ in calls] == [
        ("admitted", str(path), before), ("saved", str(path), path.read_bytes())]
    return json.loads(path.read_bytes())


@pytest.mark.parametrize("changes", [
    {"mcs_login_id": OTHER_LOGIN},
    {"mcs_login_id": None},
    {"mcs_account_user_id": OTHER_USER},
    {"mcs_account_user_id": None},
    {"stamps.account_user_id": OTHER_USER},
    {"mcs_account_user_id": None, "stamps.account_user_id": OTHER_USER},
    {"mcs_account_user_id": None, "stamps": {"account_user_id": OTHER_USER}},
])
def test_edit_cannot_replace_or_remove_the_enrolled_identity(install, changes):
    root = install(mcs_account_user_id=USER)
    _reject(root, {"extract.prefilter": False, **changes})


def test_legacy_alias_may_only_migrate_to_the_same_account(install):
    root = install(stamps={"account_user_id": USER})
    marker = (root / MARKER).read_bytes()
    assert json.loads(marker)["account_id"] == USER
    _reject(root, {"stamps.account_user_id": OTHER_USER})
    _reject(root, {"stamps.account_user_id": None})
    _reject(root, {"stamps.account_user_id": None, "mcs_account_user_id": OTHER_USER})
    cfg = _accept(root, {"stamps.account_user_id": None, "mcs_account_user_id": USER})
    assert cfg["mcs_account_user_id"] == USER and "account_user_id" not in cfg.get("stamps", {})
    assert (root / MARKER).read_bytes() == marker


def test_unrelated_setting_keeps_the_existing_account_and_marker(install):
    root = install(mcs_account_user_id=USER)
    marker = (root / MARKER).read_bytes()
    cfg = _accept(root, {"extract.prefilter": False})
    assert cfg["extract"]["prefilter"] is False
    assert cfg["mcs_login_id"] == LOGIN and cfg["mcs_account_user_id"] == USER
    assert (root / MARKER).read_bytes() == marker


def test_existing_settings_are_protected_even_before_enrollment(install):
    root = install(enrolled=False, mcs_account_user_id=USER)
    _reject(root, {"mcs_login_id": OTHER_LOGIN})
    _reject(root, {"mcs_account_user_id": None, "stamps.account_user_id": OTHER_USER})
    cfg = _accept(root, {"extract.prefilter": False})
    assert cfg["mcs_login_id"] == LOGIN and cfg["mcs_account_user_id"] == USER
    assert not (root / MARKER).exists()


def test_conflicting_legacy_alias_can_only_be_removed_in_favour_of_the_canonical_account(install):
    root = install(enrolled=False, mcs_account_user_id=USER, stamps={"account_user_id": OTHER_USER})
    _reject(root, {"mcs_account_user_id": OTHER_USER})
    _reject(root, {"mcs_account_user_id": None, "stamps.account_user_id": None})
    _reject(root, {"stamps.account_user_id": None, "mcs_login_id": OTHER_LOGIN})
    saved = _accept(root, {"stamps.account_user_id": None})
    assert saved["mcs_account_user_id"] == USER and "account_user_id" not in saved.get("stamps", {})
    assert not (root / MARKER).exists()


def test_only_browser_setup_can_confirm_the_account_once(install):
    root = install()
    marker = root / MARKER
    pending = json.loads(marker.read_bytes())
    assert pending["account_id"] is None
    _reject(root, {"mcs_account_user_id": USER})
    _reject(root, {"stamps.account_user_id": USER})
    _reject(root, {"mcs_account_user_id": USER}, origin="unattributed")
    _reject(root, {"mcs_login_id": OTHER_LOGIN, "mcs_account_user_id": USER}, origin="setup_browser")
    cfg = _accept(root, {"mcs_account_user_id": USER}, origin="setup_browser")
    assert cfg["mcs_account_user_id"] == USER
    assert json.loads(marker.read_bytes()) == {**pending, "account_id": USER}
    _reject(root, {"mcs_account_user_id": OTHER_USER}, origin="setup_browser")


def test_refused_browser_admission_does_not_pin_the_account(install):
    root = install()
    before = _files(root)

    def refuse(*_):
        raise config_edit.ConfigConflict("config_changed")

    with pytest.raises(config_edit.ConfigConflict, match="config_changed"):
        config_edit.apply({"mcs_account_user_id": USER}, origin="setup_browser", admission=refuse,
                          on_saved=lambda *_: pytest.fail("a refused edit has no receipt"))
    assert _files(root) == before
