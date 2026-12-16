"""Guided account setup branches for legacy chat and resident staff workspaces."""
from types import SimpleNamespace

import pytest

import account_setup
import homecare_catalog
import homecare_store

HOST = "mac-mini.example-tailnet.ts.net"


def _args(**extra):
    return SimpleNamespace(**({"account_mode": None, "skip_mcs": True, "staff_id": None} | extra))


def _run(args, cfg, home, events, answers=()):
    """Drive the interactive path; an unscripted prompt takes the Enter default."""
    lines, pending = [], list(answers)

    def ask(prompt):
        events.append(("ask", prompt.split("（")[0].split(" [")[0]))
        answer = pending.pop(0) if pending else ""
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return (account_setup.run(args, cfg=cfg, home=home,
                              browser=lambda: events.append("browser") or 0,
                              remote=lambda *, url: events.append("remote-url" if url else "remote") or 0,
                              enroll=lambda **kw: events.append(kw) or 0,
                              owner=lambda _: "owner@example.invalid", ask=ask, out=lines.append), lines)


def _actions(events):
    return [event for event in events if not (isinstance(event, tuple) and event[0] == "ask")]


def _ledger(home):
    path = homecare_store.default_path(home)
    homecare_store.connect(path, homecare_catalog.registry(("pharmacy",)).modules).close()
    return path


def test_branch_defaults_to_mcs_only_for_legacy_chat_and_to_staff_for_tailscale():
    assert account_setup.branch({}) == "mcs-only"
    assert account_setup.branch({"install_args": ["--with-tailscale"]}) == "local-staff"
    assert account_setup.branch({"remote_access": {"tailnet_host": HOST}}) == "local-staff"
    assert account_setup.branch({"install_args": ["--with-tailscale"]}, "mcs-only") == "mcs-only"


def test_personal_setup_guides_only_the_owners_own_devices(tmp_path):
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST, "viewer": "personal"}}
    result, lines = _run(_args(), cfg, tmp_path, events)
    assert result == 0 and _actions(events) == ["remote-url"]
    assert "--me --open" in "".join(lines) and "--me --qr" in "".join(lines)
    assert any("別のMac" in line and line.endswith("remote-enroll --me") for line in lines)
    assert "--staff-id" not in "".join(lines) and "--first-admin" not in "".join(lines)


@pytest.mark.parametrize(("remote", "editable"), [
    ({"https_identity": "f" * 64}, True),
    ({}, False),
])
def test_personal_guidance_names_ledger_editing_only_for_direct_https(tmp_path, remote, editable):
    # Only the direct HTTPS workspace starts writable (resident_argv); Serve's personal workspace stays read-only.
    cfg = {"remote_access": {"tailnet_host": HOST, "viewer": "personal"} | remote}
    _, lines = _run(_args(), cfg, tmp_path, [])
    steps = "".join(account_setup.overview(cfg, "local-staff"))
    for text in ("".join(lines), steps):
        assert ("訪問台帳の編集" in text) is editable and ("閲覧専用" in text or "閲覧画面" in text) is not editable


def test_mcs_only_branch_never_creates_local_staff_accounts(tmp_path):
    events = []
    result, lines = _run(_args(), {}, tmp_path, events)
    assert result == 0 and events == []
    assert "管理者・スタッフアカウントの登録は省略" in "".join(lines)


def test_local_branch_issues_the_first_admin_enrollment_when_the_register_is_empty(tmp_path):
    _ledger(tmp_path)
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(account_mode="local-staff"), cfg, tmp_path, events)
    assert result == 0
    assert _actions(events) == ["remote-url", {"first_admin": True, "staff_id": None}]
    assert "最初の管理者" in "".join(lines)


def test_local_branch_issues_a_staff_link_for_a_registered_staff_id(tmp_path):
    path = _ledger(tmp_path)
    db = homecare_store.connect(path, homecare_catalog.registry(("pharmacy",)).modules)
    db.execute("INSERT INTO staff(name,admin,active,version,created_at,updated_at) VALUES('管理者',1,1,1,0,0)")
    db.close()
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(account_mode="local-staff", staff_id=1), cfg, tmp_path, events)
    assert result == 0
    assert _actions(events) == ["remote-url", {"first_admin": False, "staff_id": 1}]
    assert "30分以内・1回だけ" in "".join(lines)


def test_declining_the_mcs_login_never_opens_the_browser(tmp_path):
    events = []
    result, lines = _run(_args(skip_mcs=False), {}, tmp_path, events, ["n"])
    assert result == 1 and _actions(events) == []
    assert "mcs setup browser" in "".join(lines)


def test_mcs_login_is_judged_on_the_configuration_saved_by_the_browser_step(tmp_path):
    events = []
    reloaded = {"mcs_account_user_id": 7}
    args = _args(skip_mcs=False, reload_config=lambda: reloaded)
    result, lines = _run(args, {}, tmp_path, events)
    assert result == 0 and _actions(events) == ["browser"]
    args = _args(skip_mcs=False, reload_config=lambda: {})
    result, lines = _run(args, {}, tmp_path, [])
    assert result == 1 and "登録されていません" in "".join(lines)


def test_declining_the_remote_check_stops_before_publishing(tmp_path):
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(account_mode="local-staff"), cfg, tmp_path, events, ["n"])
    assert result == 1 and _actions(events) == []
    assert "mcs setup remote" in "".join(lines)


def test_unconfigured_remote_setup_requires_an_explicit_choice(tmp_path):
    events = []
    cfg = {"install_args": ["--with-tailscale"]}
    result, lines = _run(_args(), cfg, tmp_path, events)
    assert result == 1 and _actions(events) == []
    assert "台帳を編集" in "".join(lines)
    assert "公開の証明書台帳" in "".join(lines)
    cfg_after = {"remote_access": {"tailnet_host": HOST, "viewer": "personal", "https_identity": "f" * 64}}
    _ledger(tmp_path)
    result, lines = _run(_args(reload_config=lambda: cfg_after), cfg, tmp_path, events, ["はい", "2", ""])
    assert result == 1 and "登録を確認できません" in "".join(lines)
    assert _actions(events) == ["remote", {"first_admin": True, "staff_id": None, "me": True, "qr": True,
                                            "open_here": False, "administrator": (cfg_after["remote_access"],
                                                                                  "owner@example.invalid")}]


def test_unavailable_fixed_url_does_not_publish_or_enroll(tmp_path):
    _ledger(tmp_path)
    cfg = {"remote_access": {"tailnet_host": HOST}}
    calls = []
    result = account_setup.run(_args(), cfg=cfg, home=tmp_path, browser=None,
                               remote=lambda *, url: calls.append(url) or 3,
                               enroll=lambda **kwargs: calls.append(kwargs) or 0,
                               ask=lambda _: "", out=lambda _: None)
    assert result == 3 and calls == [True]


def test_explicit_staff_never_falls_back_to_first_admin_or_another_user(tmp_path):
    _ledger(tmp_path)
    for viewer in (None, "personal", "staff"):
        events = []
        cfg = {"remote_access": {"tailnet_host": HOST}}
        if viewer:
            cfg["remote_access"]["viewer"] = viewer
        result, lines = _run(_args(staff_id=9), cfg, tmp_path, events)
        assert result == 1 and _actions(events) == ([] if viewer == "personal" else ["remote-url"])
        assert "職員ID" in "".join(lines)


def _one_staff(home):
    path = _ledger(home)
    db = homecare_store.connect(path, homecare_catalog.registry(("pharmacy",)).modules)
    db.execute("INSERT INTO staff(name,admin,active,version,created_at,updated_at) VALUES('管理者',1,1,1,0,0)")
    db.close()


@pytest.mark.parametrize("invalid", ["private-input", "0", "-2", "1.2", str(2**63), "1" * 5000])
def test_mistyped_staff_number_never_issues_a_link_or_echoes_input(tmp_path, invalid):
    _one_staff(tmp_path)
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(), cfg, tmp_path, events, ["", invalid])
    assert result == 1 and _actions(events) == ["remote-url"]
    assert "職員IDの数字" in lines[-1] and invalid not in lines[-1]
    with pytest.raises(ValueError):
        account_setup.staff_number(invalid)


def test_typed_staff_id_issues_that_staff_link(tmp_path):
    _one_staff(tmp_path)
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, _ = _run(_args(account_mode="local-staff"), cfg, tmp_path, events, ["", "1"])
    assert result == 0 and _actions(events) == ["remote-url", {"first_admin": False, "staff_id": 1}]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), EOFError()])
def test_interrupted_staff_id_prompt_issues_nothing(tmp_path, interrupt):
    _one_staff(tmp_path)
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(account_mode="local-staff"), cfg, tmp_path, events, ["", interrupt])
    assert result == 0 and _actions(events) == ["remote-url"]
    guide = "\n".join(lines)
    assert "mcs setup remote-enroll --staff-id STAFF_ID" in guide
    assert "端末・ブラウザごと" in guide and "30分以内に1回" in guide
    assert "<職員ID>" not in guide

def test_incomplete_mcs_confirmation_is_not_hidden_by_a_successful_staff_step(tmp_path):
    _ledger(tmp_path)
    events = []
    cfg = {"remote_access": {"tailnet_host": HOST}}
    result, lines = _run(_args(account_mode="local-staff", skip_mcs=False), cfg, tmp_path, events, ["n"])
    assert result == 1
    assert _actions(events) == ["remote-url", {"first_admin": True, "staff_id": None}]



def test_stamp_actor_guidance_is_explicit_until_both_settings_are_true():
    text = account_setup.stamp_actor_guidance({"metadata_shadow": True})
    assert "metadata_shadow=true" in text and "metadata_actors=true" in text
    assert "無期限保持" in text
    assert account_setup.stamp_actor_guidance(
        {"metadata_shadow": True, "metadata_actors": True}) is None
