"""Synthetic guided first sign-in: dedicated Chrome, the user's own login, one session check."""
import pytest

import browser_setup
import mcs_adapter
import mcs_cli
import mcs_setup
import setup_wizard


class _Adapter:
    def __init__(self, *states):
        self.states = list(states)
        self.calls = []

    def open_browser_session(self, profile_dir, chrome_bin):
        self.calls.append((profile_dir, chrome_bin))
        return self.states.pop(0)


def _run(tmp_path, adapter, answers=(), **kwargs):
    chrome = tmp_path / "chrome"
    chrome.write_text("")
    replies = list(answers)
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return replies.pop(0)

    kwargs.setdefault("platform", "darwin")
    result = browser_setup.run(adapter=adapter, ask=ask, chrome_bin=str(chrome),
                               profile_dir=str(tmp_path / "profile"), **kwargs)
    return result, asked


@pytest.fixture
def legacy_login(tmp_path, monkeypatch):
    _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "synthetic", "notify_target": "off"})


def test_live_session_finishes_without_asking(tmp_path, capsys, legacy_login):
    adapter = _Adapter("ok")
    result, asked = _run(tmp_path, adapter)
    assert result == 0 and asked == []
    assert (tmp_path / "profile").stat().st_mode & 0o777 == 0o700
    out = capsys.readouterr().out
    assert "ログインした状態を確認しました" in out and "mcs doctor" in out


def test_waits_for_the_user_then_confirms(tmp_path, capsys, legacy_login):
    adapter = _Adapter("login_needed", "login_needed", "ok")
    result, asked = _run(tmp_path, adapter, ["", ""])
    assert result == 0 and len(asked) == 2 and len(adapter.calls) == 3
    # a user already signed in must learn that the check itself failed, once per failed check
    assert capsys.readouterr().out.count("ログインを確認できませんでした") == 1


def test_quit_keeps_the_resume_command(tmp_path, capsys, legacy_login):
    result, _ = _run(tmp_path, _Adapter("login_needed"), ["q"])
    assert result == 130
    notice = capsys.readouterr().out
    assert "mcs setup browser" in notice and "確認できるまで収集を止めます" in notice
    assert "既読化" in notice and "自動で始まります" not in notice


@pytest.mark.parametrize("state,expected", [
    ("manual_required:multi_user_host", "管理担当者に相談"),
    ("failed", "Google Chrome"),
    ("unexpected", "Google Chrome"),
])
def test_stops_with_a_reason_and_an_action(tmp_path, capsys, state, expected, legacy_login):
    result, asked = _run(tmp_path, _Adapter(state))
    assert result == 1 and asked == []
    out = capsys.readouterr().out
    assert "停止:" in out and "対処:" in out and expected in out


def test_refuses_outside_macos_and_without_chrome(tmp_path, capsys):
    adapter = _Adapter()
    assert _run(tmp_path, adapter, platform="linux")[0] == 1
    assert browser_setup.run(adapter=adapter, ask=None, platform="darwin",
                             chrome_bin=str(tmp_path / "missing"),
                             profile_dir=str(tmp_path / "profile")) == 1
    assert adapter.calls == [] and not (tmp_path / "profile").exists()
    assert "Google Chromeが見つかりません" in capsys.readouterr().out


def test_public_route_reaches_the_browser_step(monkeypatch):
    monkeypatch.setenv("MCS_LIFECYCLE_PINNED", "1")
    seen = []
    monkeypatch.setattr(browser_setup, "run", lambda **_kwargs: seen.append(1) or 0)
    assert mcs_cli.main(["setup", "browser"]) == 0
    assert seen == [1]


def test_auto_login_shares_the_browser_session_step(monkeypatch):
    adapter = mcs_adapter.MCSAdapter()
    monkeypatch.setattr(mcs_adapter.MCSAdapter, "open_browser_session",
                        lambda self, *a: "manual_required:multi_user_host")
    assert adapter.auto_login("/synthetic/profile", "/synthetic/chrome") == "manual_required:multi_user_host"
    monkeypatch.setattr(mcs_adapter.MCSAdapter, "open_browser_session", lambda self, *a: "ok")
    assert adapter.auto_login("/synthetic/profile", "/synthetic/chrome") == "ok"


def test_offer_after_init_without_terminal_prints_the_command(monkeypatch, capsys):
    monkeypatch.setattr(mcs_setup.sys.stdin, "isatty", lambda: False)
    mcs_setup._offer_browser_sign_in()
    assert "mcs setup browser" in capsys.readouterr().out


def test_recommended_course_keeps_the_installed_runtime(monkeypatch, capsys):
    asked = []

    def ask(key, kind, default, desc, cur, present=False, *, allow_back=False):
        asked.append(key)
        return "recommended" if key == "setup_detail" else (cur if cur is not None else default)

    monkeypatch.setattr(setup_wizard, "ask", ask)
    cfg = {"runtime_mode": "standalone", "mcs_login_id": "synthetic", "notify_target": "local"}
    setup_wizard.wizard(cfg)
    assert "runtime_mode" not in asked and cfg["runtime_mode"] == "standalone"
    assert "導入時に選択済み" in capsys.readouterr().out
    asked.clear()
    setup_wizard.wizard({"mcs_login_id": "synthetic", "notify_target": "local"})
    assert "runtime_mode" in asked


class _ProfileAdapter(_Adapter):
    def __init__(self, *states, profile=None):
        super().__init__(*states)
        self._profile = profile or {}

    def self_profile(self):
        if isinstance(self._profile, Exception):
            raise self._profile
        return self._profile


def _write_config(tmp_path, cfg):
    import json
    path = tmp_path / "home" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg))
    return path


def _patch_config(tmp_path, monkeypatch, cfg):
    import mcs_util
    path = _write_config(tmp_path, cfg)
    monkeypatch.setattr(mcs_util, "HOME", str(path.parent))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(path))
    monkeypatch.setattr("config_edit.mcs_util.CONF_PATH", str(path))
    return path


def test_public_browser_command_without_config_stops_before_adapter_creation(tmp_path, monkeypatch, capsys):
    from functools import partial
    path = _patch_config(tmp_path, monkeypatch, {})
    path.unlink()
    chrome = tmp_path / "chrome"
    chrome.touch()
    monkeypatch.setenv("MCS_LIFECYCLE_PINNED", "1")
    monkeypatch.setattr(browser_setup, "run", partial(
        browser_setup.run, platform="darwin", chrome_bin=str(chrome), profile_dir=str(tmp_path / "profile")))
    monkeypatch.setattr(mcs_adapter, "MCSAdapter", lambda **kw: pytest.fail("constructed adapter"))
    monkeypatch.setattr(browser_setup, "trigger_initial_check", lambda *args: pytest.fail("collection started"))
    assert mcs_cli.main(["setup", "browser"]) == 1
    assert not path.exists() and not (tmp_path / "profile").exists()
    notice = capsys.readouterr().out
    assert "~/.local/bin/mcs setup" in notice and "mcs setup browser" not in notice
    assert "共有MCSアカウント" in notice and "ログインID" in notice and "職員ID" in notice


@pytest.mark.parametrize("cfg", [
    {},
    {"runtime_mode": "standalone", "install_args": ["--with-tailscale"]},
    {"mcs_login_id": None},
    {"mcs_login_id": "  ", "mcs_account_user_id": True},
    {"mcs_login_id": 42, "stamps": {"account_user_id": -1}},
    {"mcs_login_id": "synthetic-private", "mcs_account_user_id": 42, "stamps": {"account_user_id": 7}},
    None,
])
def test_unusable_login_never_opens_chrome_or_starts_collection(tmp_path, monkeypatch, capsys, cfg):
    path = _patch_config(tmp_path, monkeypatch, cfg)
    if cfg is None:
        path.write_text('{"mcs_login_id":"synthetic-private"')
    before = path.read_bytes()
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42})
    result, asked = _run(tmp_path, adapter, start_initial_check=lambda home: pytest.fail("collection started"))
    assert result == 1 and not asked and not adapter.calls and not (tmp_path / "profile").exists()
    assert path.read_bytes() == before
    message = capsys.readouterr().out
    assert "~/.local/bin/mcs setup" in message and "synthetic-private" not in message


@pytest.mark.parametrize("state", ["login_needed", "ok"])
def test_removed_config_blocks_browser_retry_and_initial_check(tmp_path, monkeypatch, state):
    path = _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "synthetic"})

    class RemovedDuringSignIn(_Adapter):
        def open_browser_session(self, *args):
            path.unlink()
            return super().open_browser_session(*args)

        def self_profile(self):
            pytest.fail("read profile")

    adapter = RemovedDuringSignIn(state)
    result, _ = _run(tmp_path, adapter, [""], start_initial_check=lambda home: pytest.fail("collection started"))
    assert result == 1 and len(adapter.calls) == 1 and not path.exists()


@pytest.mark.parametrize("cfg", [{"mcs_account_user_id": 42}, {"stamps": {"account_user_id": 42}}])
def test_bound_matching_account_finishes(tmp_path, monkeypatch, cfg):
    _patch_config(tmp_path, monkeypatch, cfg)
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42, "name": "shared", "organizations": []})
    result, _ = _run(tmp_path, adapter)
    assert result == 0


def test_interrupted_account_save_points_to_setup_without_exposing_the_confirmed_id(tmp_path, monkeypatch, capsys):
    import mcs_tenant
    import tenant_enrollment

    base = {"mcs_login_id": "synthetic-pharmacy"}
    path = _patch_config(tmp_path, monkeypatch, base)
    tenant_enrollment.enroll(path.parent, base)
    mcs_tenant.confirm_account(path.parent, {**base, "mcs_account_user_id": 986731})
    before = path.read_bytes()
    adapter = _ProfileAdapter("ok", profile={"sender_id": 986731})
    result, asked = _run(tmp_path, adapter)
    assert not adapter.calls and not (tmp_path / "profile").exists()
    assert result == 1 and not asked and path.read_bytes() == before
    message = capsys.readouterr().out
    assert "~/.local/bin/mcs setup" in message
    assert "986731" not in message and "synthetic-pharmacy" not in message


def test_bound_mismatched_account_stops_without_saving(tmp_path, monkeypatch, capsys):
    path = _patch_config(tmp_path, monkeypatch, {"mcs_account_user_id": 42})
    adapter = _ProfileAdapter("ok", profile={"sender_id": 7, "name": "personal", "organizations": []})
    result, _ = _run(tmp_path, adapter)
    assert result == 1
    assert "一致しません" in capsys.readouterr().out
    import json
    assert json.loads(path.read_text()) == {"mcs_account_user_id": 42}


def test_unbound_saves_only_when_confirmed_shared(tmp_path, monkeypatch):
    path = _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "x", "notify_target": "y"})
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42, "name": "shared", "organizations": ["s"]})
    result, _ = _run(tmp_path, adapter, ["y"])
    assert result == 0
    import json
    assert json.loads(path.read_text())["mcs_account_user_id"] == 42


def test_unbound_without_confirmation_saves_nothing(tmp_path, monkeypatch):
    path = _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "x", "notify_target": "y"})
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42, "name": "personal", "organizations": []})
    result, _ = _run(tmp_path, adapter, [""])
    assert result == 0
    import json
    assert "mcs_account_user_id" not in json.loads(path.read_text())


def test_profile_unreadable_still_finishes_unbound(tmp_path, monkeypatch):
    _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "x", "notify_target": "y"})
    adapter = _ProfileAdapter("ok", profile=RuntimeError("synthetic"))
    result, _ = _run(tmp_path, adapter)
    assert result == 0


def test_config_changed_during_the_shared_account_question_is_not_overwritten(tmp_path, monkeypatch, capsys):
    import json
    path = _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "x", "notify_target": "y"})
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42, "name": "shared", "organizations": []})
    chrome = tmp_path / "chrome"
    chrome.write_text("")

    def ask(prompt):
        path.write_text(json.dumps({"mcs_login_id": "x", "notify_target": "changed"}))
        return "y"

    result = browser_setup.run(adapter=adapter, ask=ask, platform="darwin", chrome_bin=str(chrome),
                               profile_dir=str(tmp_path / "profile"))
    assert result == 1 and "他の処理で更新" in capsys.readouterr().out
    assert json.loads(path.read_text()) == {"mcs_login_id": "x", "notify_target": "changed"}


@pytest.mark.parametrize("failure", [ValueError("provider_settings_unverified"), OSError("synthetic")])
def test_binding_save_failure_stops_with_a_message(tmp_path, monkeypatch, capsys, failure):
    import config_edit
    _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "x", "notify_target": "y"})

    def apply(*args, **kwargs):
        raise failure

    monkeypatch.setattr(config_edit, "apply", apply)
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42, "name": "shared", "organizations": []})
    result, _ = _run(tmp_path, adapter, ["y"])
    assert result == 1 and "保存できませんでした" in capsys.readouterr().out


def test_bound_account_with_an_unreadable_user_id_says_it_was_not_checked(tmp_path, monkeypatch, capsys):
    _patch_config(tmp_path, monkeypatch, {"mcs_account_user_id": 42})
    adapter = _ProfileAdapter("ok", profile={"sender_id": None, "name": "shared", "organizations": []})
    result, _ = _run(tmp_path, adapter)
    assert result == 0 and "照合できませんでした" in capsys.readouterr().out


@pytest.mark.parametrize("bound, observed, answer, allowed", [
    (None, 42, "はい", True),
    (None, 42, "", False),
    (None, None, None, False),
    (42, 42, None, True),
    (42, 7, None, False),
    (42, None, None, False),
    (42, RuntimeError("synthetic"), None, False),
])
def test_fixed_pharmacy_starts_only_after_identity_is_proven(
        tmp_path, monkeypatch, bound, observed, answer, allowed):
    import config_edit
    import mcs_tenant
    cfg = {"mcs_login_id": "synthetic", "notify_target": "off"}
    if bound:
        cfg["mcs_account_user_id"] = bound
    path = _patch_config(tmp_path, monkeypatch, cfg)
    monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: root == str(path.parent))
    monkeypatch.setattr(mcs_tenant, "validate_config", lambda root, config: None)
    calls = []

    def save(changes, *, expected, origin):
        assert expected == cfg and origin == "setup_browser"
        assert changes == {"mcs_account_user_id": 42}
        calls.append("save")
        return {**cfg, **changes}, []

    monkeypatch.setattr(config_edit, "apply", save)
    profile = observed if isinstance(observed, Exception) else {"sender_id": observed}
    result, prompts = _run(tmp_path, _ProfileAdapter("ok", profile=profile),
                           [] if answer is None else [answer],
                           start_initial_check=lambda home: calls.append("start"))
    assert result == (0 if allowed else 1)
    assert len(prompts) == int(answer is not None)
    assert calls == ([] if not allowed else ["start"] if bound else ["save", "start"])


def test_invalid_fixed_binding_never_reprompts_or_rebinds(tmp_path, monkeypatch):
    import mcs_tenant
    _patch_config(tmp_path, monkeypatch, {"mcs_login_id": "synthetic", "notify_target": "off"})
    monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: True)

    def invalid(root, cfg):
        raise ValueError("synthetic")

    monkeypatch.setattr(mcs_tenant, "validate_config", invalid)
    adapter = _ProfileAdapter("ok", profile={"sender_id": 42})
    result, prompts = _run(tmp_path, adapter,
                           start_initial_check=lambda home: pytest.fail("collection started"))
    assert result == 1 and not prompts and not adapter.calls
    assert not (tmp_path / "profile").exists()
