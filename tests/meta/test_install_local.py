"""Desktop bootstrap places a permanent checkout over fictional git repos only."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("install_local", ROOT / "scripts/install_local.py")
install_local = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install_local)

LOCAL = {"platform": "darwin", "home": "", "home_writable": True,
         "gui_session": True, "git": True, "sandbox_hints": []}
FAKE_INSTALL = """#!/bin/sh
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
printf '%s\\n' "$here" "$PWD" "$*" > "$HOME/install-ran"
"""


def _git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _repo(path, marker="mcs"):
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "fictional@example.invalid")
    _git(path, "config", "user.name", "Fictional")
    (path / "install.sh").write_text(FAKE_INSTALL)
    (path / "README").write_text(marker)
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", f"fictional {marker}")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home with 'quote' $(x)"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(install_local, "environment", lambda: dict(LOCAL, home=str(home)))
    return home


@pytest.fixture
def source(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    repo = _repo(tmp_path / "desktop workspace" / "hermes-mcs")
    _git(repo, "remote", "add", "origin", str(bare))
    return repo


def _ran(home):
    return (home / "install-ran").read_text().splitlines()


def test_default_clones_to_runtime_root_and_runs_its_installer(home, source):
    assert install_local.main(["--mode", "hermes"], source=str(source)) == 0
    dest = home / ".mcs"
    assert _git(dest, "rev-parse", "HEAD") == _git(source, "rev-parse", "HEAD")
    assert _git(dest, "symbolic-ref", "--short", "HEAD") == "main"
    assert _git(dest, "remote", "get-url", "origin") == _git(source, "remote", "get-url", "origin")
    here, cwd, args = _ran(home)
    assert Path(here) == Path(cwd) == dest.resolve() and args == "--mode hermes"
    assert not list(home.glob(".mcs-clone-*"))


def test_uncommitted_source_changes_are_reported_and_not_copied(home, source, capsys):
    (source / "local-edit").write_text("fictional")
    assert install_local.main([], source=str(source)) == 0
    assert "コミットされていない変更" in capsys.readouterr().out
    assert not (home / ".mcs" / "local-edit").exists()


def test_existing_same_project_checkout_is_reused_untouched(home, source):
    dest = home / ".mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    (dest / "data").mkdir()
    (dest / "data" / "ledger.db").write_bytes(b"fictional")
    before = _git(dest, "rev-parse", "HEAD")
    assert install_local.main([], source=str(source)) == 0
    assert _git(dest, "rev-parse", "HEAD") == before
    assert (dest / "data" / "ledger.db").read_bytes() == b"fictional"
    assert Path(_ran(home)[0]) == dest.resolve()


@pytest.mark.parametrize("shallow_source", [True, False])
def test_same_head_shallow_and_full_checkouts_are_reused(home, source, tmp_path, shallow_source):
    (source / "README").write_text("fictional second revision")
    _git(source, "commit", "-am", "second fictional commit")
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", source.as_uri(), str(shallow)],
                   check=True, capture_output=True)
    assert _git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    assert _git(shallow, "rev-parse", "HEAD") == _git(source, "rev-parse", "HEAD")
    origin, dest = (shallow, source) if shallow_source else (source, shallow)
    before = _git(dest, "rev-parse", "HEAD")
    assert install_local.main(["--dest", str(dest)], source=str(origin)) == 0
    assert _git(dest, "rev-parse", "HEAD") == before
    assert Path(_ran(home)[0]) == dest.resolve()


def test_installed_checkout_at_another_version_is_never_installed_over(home, source, capsys):
    dest = home / ".mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    before = _git(dest, "rev-parse", "HEAD")
    (source / "README").write_text("fictional newer revision")
    _git(source, "commit", "-qam", "newer fictional commit")
    assert install_local.main([], source=str(source)) == 2
    assert "UPGRADE_AGENT.md" in capsys.readouterr().err
    assert _git(dest, "rev-parse", "HEAD") == before
    assert not (home / "install-ran").exists()


@pytest.mark.parametrize("settings_saved", [False, True])
def test_another_version_names_the_way_out_of_an_unfinished_first_install(home, source, capsys, settings_saved):
    """A first install that stopped before saving settings has nothing the updater
    can work on: only the destination's own installer finishes it, so the refusal
    prints that exact command. A finished one still goes to the update guide."""
    dest = home / ".mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    if settings_saved:
        (dest / "config.json").write_text("{}")
    (source / "README").write_text("fictional newer revision")
    _git(source, "commit", "-qam", "newer fictional commit")
    assert install_local.main(["--mode", "standalone"], source=str(source)) == 2
    err = capsys.readouterr().err
    commands = [row for row in err.splitlines() if row.startswith("  ") and "install.sh" in row]
    assert not (home / "install-ran").exists()
    if settings_saved:
        assert "導入済み" in err and not commands
    else:
        assert "初回導入の途中" in err
        command, = commands
        subprocess.run(["sh", "-c", command], cwd=source, check=True)
        here, cwd, args = _ran(home)
        assert Path(here) == Path(cwd) == dest.resolve() and args == "--mode standalone"


@pytest.mark.parametrize("change, stopped", [
    ({}, True), ({"invocation": "update"}, False), ({"status": "complete", "stage": "done"}, False), ({"version": 2}, False),
    (None, False),
])
def test_an_install_that_stopped_after_saving_settings_is_not_called_installed(home, source, capsys, change, stopped):
    """Settings exist from stage 2 on: only the installer's own record tells a stopped install from a finished one."""
    dest = home / ".mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    (dest / "config.json").write_text("{}")
    (dest / "data").mkdir()
    record = {"version": 1, "status": "running", "stage": "llm", "invocation": "install",
              "run_id": "synthetic", "updated_at": 0}
    (dest / "data/install_progress.json").write_text("[" * 4000 if change is None else json.dumps({**record, **change}))
    (source / "README").write_text("fictional newer revision")
    _git(source, "commit", "-qam", "newer fictional commit")
    assert install_local.main(["--mode", "standalone"], source=str(source)) == 2
    err = capsys.readouterr().err
    assert ("続きを行うコマンド:" in err) == stopped and ("導入済み" in err) != stopped
    assert not (home / "install-ran").exists()


@pytest.mark.parametrize("flag", ["--dry-run", "--preflight", "--check-only", None])
def test_resume_command_keeps_read_only_mode_and_relative_hermes_location(home, source, monkeypatch, capsys, flag):
    # The only installer these commands can reach is this fixture's argument recorder.
    (source / "install.sh").write_text('printf "%s\\n" "$PWD" "$MCS_ROOT" "$@" > "$HOME/install-ran"\n')
    _git(source, "commit", "-qam", "record the synthetic command")
    dest = home / "permanent source"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    (source / "README").write_text("synthetic newer checkout")
    _git(source, "commit", "-qam", "a newer version")
    monkeypatch.chdir(home)
    monkeypatch.setenv("MCS_ROOT", ".mcs")
    location = "relative 'work' folder (合成) $HOME" + "\\\\end\\"
    args = (["--dry-run"] if flag == "--dry-run" else []) + ["--mode", "hermes", location]
    if flag and flag != "--dry-run":
        args.append(flag)
    assert install_local.main(["--dest", str(dest), *args], source=str(source)) == 2
    assert not (home / "install-ran").exists()
    err = capsys.readouterr().err
    assert ("確認だけ" in err) == bool(flag)
    command, = [row for row in err.splitlines() if row.startswith("  ") and "install.sh" in row]
    # The user's outer shell need only run a command, not parse a POSIX subshell.
    shell, option, script, name, checkout, *forwarded = shlex.split(command)
    assert (shell, option, name) == ("sh", "-c", "sh")
    assert checkout == str(dest.resolve()) and forwarded == args
    assert checkout not in script and location not in script
    assert shlex.quote(location) not in command  # a trailing backslash must not escape the closing quote in fish
    subprocess.run(["sh", "-c", command], cwd=home, check=True)
    cwd, data_root, *received = _ran(home)
    assert Path(cwd).resolve() == dest.resolve()
    assert Path(data_root) == home / ".mcs"
    assert received == args


def test_history_less_clones_of_one_project_are_not_called_another_project(home, source, tmp_path, capsys):
    """Two --depth 1 clones end at different boundary commits and share no root;
    the remote both were fetched from still proves the same project."""
    def shallow(name):
        (source / "README").write_text(f"fictional revision for {name}")
        _git(source, "commit", "-qam", f"fictional commit for {name}")
        path = tmp_path / name
        subprocess.run(["git", "clone", "-q", "--depth", "1", source.as_uri(), str(path)],
                       check=True, capture_output=True)
        assert _git(path, "rev-parse", "--is-shallow-repository") == "true"
        return path

    dest, newer = shallow("first"), shallow("second")
    assert install_local.main(["--dest", str(dest)], source=str(newer)) == 2
    err = capsys.readouterr().err
    assert "別のプロジェクト" not in err and "初回導入の途中" in err
    # Clones made before and after the GitHub account and repository were renamed;
    # a local path that merely contains such an address is still its own project.
    https, scp, ssh = "https://github.com/", "git@github.com:", "ssh://git@github.com/"
    for old, new in ((https, https), (scp, scp), (ssh, ssh), (https, scp), (ssh, https),
                     ("https://GitHub.com:443/", "ssh://git@github.com:22/")):
        _git(dest, "remote", "set-url", "origin", old + "yusuketakuma/hermes-mcs.git")
        _git(newer, "remote", "set-url", "origin", new + "127yuta/machisoi")
        assert install_local.main(["--dest", str(dest)], source=str(newer)) == 2
        assert "初回導入の途中" in capsys.readouterr().err
        _git(dest, "remote", "set-url", "origin", old + "127yuta/hermes-mcs.git")
        assert install_local._same_project(str(dest), str(newer))
        assert _git(dest, "config", "remote.origin.url") == old + "127yuta/hermes-mcs.git"
    for other in ("/build/https://github.com/127yuta/hermes-mcs", "https://github.com/127yuta/another",
                  "https://github.com:444/127yuta/machisoi", "https://github.com/yusuketakuma/machisoi",
                  "https://github.com/127yuta/hermes-mcs-other", "git@github.com:another/machisoi.git",
                  "https://github.com/another/hermes-mcs", "https://example.invalid/127yuta/hermes-mcs"):
        _git(newer, "remote", "set-url", "origin", other)
        assert install_local.main(["--dest", str(dest)], source=str(newer)) == 2
        assert "別のプロジェクト" in capsys.readouterr().err
    _git(dest, "remote", "set-url", "origin", "/build/https://github.com/yusuketakuma/hermes-mcs.git")
    _git(newer, "remote", "set-url", "origin", "/build/https://github.com/127yuta/hermes-mcs")
    assert install_local.main(["--dest", str(dest)], source=str(newer)) == 2
    assert "別のプロジェクト" in capsys.readouterr().err
    _git(newer, "remote", "set-url", "origin", (tmp_path / "unrelated.git").as_uri())
    assert install_local.main(["--dest", str(dest)], source=str(newer)) == 2
    assert "別のプロジェクト" in capsys.readouterr().err
    assert not (home / "install-ran").exists()


def test_interrupt_waits_for_the_installer_to_report_and_exit(home, source, monkeypatch):
    """Ctrl-C reaches install.sh through the terminal as well; killing it here would
    drop its own report of how to resume."""
    dest = home / ".mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True)
    waits = []

    class Installer:
        def wait(self):
            waits.append(len(waits))
            if len(waits) == 1:
                raise KeyboardInterrupt
            return 130

        def kill(self):
            pytest.fail("the installer was killed before it could report")

    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        return Installer() if argv[0] == "sh" else real(argv, *args, **kwargs)

    monkeypatch.setattr(install_local.subprocess, "Popen", popen)
    assert install_local.main([], source=str(source)) == 130
    assert waits == [0, 1]


def test_recorded_install_location_wins_without_dest(home, source, tmp_path):
    previous = tmp_path / "elsewhere" / "mcs"
    subprocess.run(["git", "clone", "-q", str(source), str(previous)], check=True)
    (home / ".mcs-recovery").mkdir()
    (home / ".mcs-recovery" / "repo_path").write_text(f"{previous}\n")
    assert install_local.main([], source=str(source)) == 0
    assert Path(_ran(home)[0]) == previous.resolve()
    assert not (home / ".mcs").exists()


def test_empty_explicit_dest_with_spaces_is_cloned(home, source, tmp_path):
    dest = tmp_path / "my apps" / "M C S"
    dest.mkdir(parents=True)
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 0
    assert (dest / "README").read_text() == "mcs"
    assert Path(_ran(home)[0]) == dest.resolve()


# Synthetic files carrying only the headers Finder metadata starts with.
FINDER_METADATA = {".DS_Store": b"\0\0\0\1Bud1" + bytes(24), ".localized": b"",
                   "._README": b"\0\x05\x16\x07" + bytes(28)}


def test_dest_with_only_finder_metadata_is_cloned(home, source, tmp_path):
    dest = tmp_path / "Finder folder"
    dest.mkdir()
    for name, raw in FINDER_METADATA.items():
        (dest / name).write_bytes(raw)
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 0
    assert (dest / "README").read_text() == "mcs"
    assert not any((dest / name).exists() for name in FINDER_METADATA)
    previous = dest / ".git" / "mcs-previous-directory"
    assert {p.name: p.read_bytes() for p in previous.iterdir()} == FINDER_METADATA


def test_clone_restores_files_changed_after_planning(home, source, tmp_path, monkeypatch):
    dest = tmp_path / "Finder folder"
    dest.mkdir()
    (dest / ".DS_Store").write_bytes(FINDER_METADATA[".DS_Store"])
    rename = install_local.os.rename

    def change_during_placement(old, new):
        if Path(old) == dest:
            (dest / ".DS_Store").write_bytes(b"synthetic user content")
        return rename(old, new)

    monkeypatch.setattr(install_local.os, "rename", change_during_placement)
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 4
    assert (dest / ".DS_Store").read_bytes() == b"synthetic user content"
    assert not (dest / ".git").exists()


@pytest.mark.parametrize("other", ["notes.txt", ".DS_Store/", "._notes", ".DS_Store", ".localized"])
def test_finder_metadata_does_not_hide_other_content(home, source, tmp_path, other, capsys):
    """Names alone never make a file disposable: a user's own ._notes or a
    .DS_Store/.localized without Finder's format is content and is kept."""
    dest = tmp_path / "dest"
    dest.mkdir()
    if other.endswith("/"):
        (dest / other).mkdir()
    else:
        for name, raw in FINDER_METADATA.items():
            if name != other:
                (dest / name).write_bytes(raw)
        (dest / other).write_text("fictional")
    before = sorted(p.name for p in dest.iterdir())
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 2
    assert sorted(p.name for p in dest.iterdir()) == before
    assert other.endswith("/") or (dest / other).read_text() == "fictional"
    assert repr(other.rstrip("/")) in capsys.readouterr().err


@pytest.mark.parametrize("root_value", ["empty", "different"])
def test_unsupported_data_root_is_refused_before_clone(home, source, tmp_path, monkeypatch, capsys, root_value):
    dest = tmp_path / "permanent-source"
    other = tmp_path / "other-root"
    monkeypatch.setenv("MCS_ROOT", "" if root_value == "empty" else str(other))
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 2
    assert "MCS_ROOT" in capsys.readouterr().err
    assert not dest.exists() and not other.exists()
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("root_value", ["unset", "default", "normalized", "physical", "tilde"])
def test_default_data_root_spellings_keep_custom_source_dest(home, source, tmp_path, monkeypatch, root_value):
    monkeypatch.delenv("MCS_ROOT", raising=False)
    if root_value == "default":
        monkeypatch.setenv("MCS_ROOT", str(home / ".mcs"))
    elif root_value == "normalized":
        monkeypatch.setenv("MCS_ROOT", str(home) + "/./.mcs/")
    elif root_value == "physical":
        alias = tmp_path / "home-alias"
        alias.symlink_to(home, target_is_directory=True)
        monkeypatch.setenv("MCS_ROOT", str(alias / ".mcs"))
    elif root_value == "tilde":
        monkeypatch.setenv("MCS_ROOT", "~/.mcs")
    dest = tmp_path / "permanent-source"
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 0
    assert Path(_ran(home)[0]) == dest.resolve()


@pytest.mark.parametrize("dry_run", [False, True])
def test_relative_data_root_stays_default_when_installer_changes_directory(home, source, tmp_path, monkeypatch, dry_run):
    with (source / "install.sh").open("a") as stream:
        stream.write('printf \'%s\\n\' "$MCS_ROOT" > "$HOME/installer-root"\n')
    _git(source, "commit", "-am", "record synthetic installer root")
    dest = tmp_path / "permanent-source"
    if dry_run:
        subprocess.run(["git", "clone", "-q", str(source), str(dest)],
                       check=True, capture_output=True)
    monkeypatch.chdir(home)
    monkeypatch.setenv("MCS_ROOT", ".mcs")
    args = ["--dest", str(dest), *(["--dry-run"] if dry_run else [])]
    assert install_local.main(args, source=str(source)) == 0
    assert (home / "installer-root").read_text().strip() == str(home / ".mcs")
    assert os.environ["MCS_ROOT"] == ".mcs"
    assert Path(_ran(home)[0]) == dest.resolve()


@pytest.mark.parametrize("kind", ["other_project", "runtime_data", "nonempty", "file"])
def test_unsafe_destinations_are_refused_without_changes(home, source, tmp_path, kind, capsys):
    dest = tmp_path / "dest"
    if kind == "other_project":
        _repo(dest, marker="other")
    elif kind == "file":
        dest.write_text("fictional")
    else:
        dest.mkdir()
        (dest / ("config.json" if kind == "runtime_data" else "notes.txt")).write_text("{}")
    before = sorted(p.name for p in dest.iterdir()) if dest.is_dir() else dest.read_text()
    assert install_local.main(["--dest", str(dest)], source=str(source)) == 2
    after = sorted(p.name for p in dest.iterdir()) if dest.is_dir() else dest.read_text()
    assert after == before and not (home / "install-ran").exists()
    if kind == "runtime_data":
        assert "データは移動しません" in capsys.readouterr().err


def test_source_that_is_not_a_checkout_is_refused(home, tmp_path):
    plain = tmp_path / "zip-download"
    plain.mkdir()
    assert install_local.main([], source=str(plain)) == 2


def test_unpacked_source_inside_another_repository_is_refused(home, tmp_path):
    outer = _repo(tmp_path / "unrelated-project", marker="other")
    unpacked = outer / "downloads" / "hermes-mcs"
    unpacked.mkdir(parents=True)
    (unpacked / "install.sh").write_text(FAKE_INSTALL)
    assert install_local.main([], source=str(unpacked)) == 2
    assert not (home / ".mcs").exists() and not (home / "install-ran").exists()


def test_home_repository_does_not_turn_data_only_runtime_root_into_a_checkout(home, source, capsys):
    _git(home, "init", "-q", "-b", "main")
    runtime = home / ".mcs"
    (runtime / "data").mkdir(parents=True)
    (runtime / "config.json").write_text("{}")
    assert install_local.main([], source=str(source)) == 0
    dest = home / ".local" / "share" / "hermes-mcs"
    assert (dest / "README").read_text() == "mcs" and Path(_ran(home)[0]) == dest.resolve()
    assert sorted(p.name for p in runtime.iterdir()) == ["config.json", "data"]
    assert "設定・データだけ" in capsys.readouterr().out


@pytest.mark.parametrize("problem", [
    {"gui_session": False}, {"platform": "linux"}, {"home_writable": False}, {"git": False}])
def test_non_local_session_is_not_reported_as_installed(home, source, monkeypatch, problem, capsys):
    monkeypatch.setattr(install_local, "environment", lambda: dict(LOCAL, home=str(home), **problem))
    assert install_local.main([], source=str(source)) == 3
    err = capsys.readouterr().err
    assert "導入しません" in err and "python3" in err
    assert not (home / ".mcs").exists() and not (home / "install-ran").exists()


@pytest.mark.parametrize(("flags", "status"), [
    (["--dry-run"], 0), (["--preflight"], 2), (["--check-only"], 2),
    (["--dry-run", "--preflight"], 2), (["--dry-run", "--check-only"], 2)])
def test_read_only_writes_nothing(home, source, flags, status, capsys):
    assert install_local.main(flags, source=str(source)) == status
    assert not (home / ".mcs").exists() and not (home / "install-ran").exists()
    if status:
        assert "導入前の確認は未実施" in capsys.readouterr().err


def test_interrupted_clone_leaves_no_partial_checkout_and_rerun_converges(home, source, monkeypatch):
    real = install_local._git

    def broken(path, *args, **kwargs):
        if args[:1] == ("checkout",):
            raise install_local.Refused("synthetic interruption")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(install_local, "_git", broken)
    assert install_local.main([], source=str(source)) == 4
    assert not (home / ".mcs").exists() and not list(home.glob(".mcs-clone-*"))
    monkeypatch.setattr(install_local, "_git", real)
    assert install_local.main([], source=str(source)) == 0
    assert (home / ".mcs" / "README").exists()


def test_environment_reports_where_it_runs():
    env = install_local.environment()
    assert set(env) == set(LOCAL)
    json.dumps(env)   # plain data only, printed to the operator
    assert os.path.isabs(env["home"])


def test_data_only_runtime_root_falls_back_to_a_permanent_source_dir(home, source, capsys):
    runtime = home / ".mcs"
    (runtime / "data").mkdir(parents=True)
    (runtime / "config.json").write_text("{}")
    assert install_local.main([], source=str(source)) == 0
    dest = home / ".local" / "share" / "hermes-mcs"
    assert (dest / "README").read_text() == "mcs" and Path(_ran(home)[0]) == dest.resolve()
    assert sorted(p.name for p in runtime.iterdir()) == ["config.json", "data"]
    assert "設定・データだけ" in capsys.readouterr().out


def test_sandbox_variables_alone_do_not_block_a_reachable_session(home, source, monkeypatch, capsys):
    monkeypatch.setattr(install_local, "environment", lambda: dict(
        LOCAL, home=str(home), sandbox_hints=["CODEX_SANDBOX_NETWORK_DISABLED"]))
    assert install_local.main([], source=str(source)) == 0
    assert "参考: サンドボックス" in capsys.readouterr().out


def test_suggested_command_is_safely_quoted(home, tmp_path, monkeypatch, capsys):
    import shlex
    odd = _repo(tmp_path / "it's $(touch x) `y` dir")
    monkeypatch.setattr(install_local, "environment", lambda: dict(LOCAL, home=str(home), gui_session=False))
    assert install_local.main(["--mode", "standalone"], source=str(odd)) == 3
    line = [row for row in capsys.readouterr().err.splitlines() if "install_local.py" in row][0]
    assert shlex.split(line) == ["python3", str(odd / "scripts" / "install_local.py"),
                                 "--mode", "standalone"]


def test_missing_git_binary_is_a_controlled_refusal(home, source, monkeypatch, capsys):
    real = subprocess.run

    def no_git(argv, *args, **kwargs):
        if argv[0] == "git":
            raise FileNotFoundError("synthetic: git missing")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(install_local.subprocess, "run", no_git)
    assert install_local.main([], source=str(source)) == 2
    assert "git を実行できません" in capsys.readouterr().err
    assert not (home / ".mcs").exists()


def test_launchctl_timeout_means_no_gui_session(monkeypatch):
    monkeypatch.setattr(install_local.shutil, "which", lambda name: "/bin/" + name)

    def hang(argv, *args, **kwargs):
        raise subprocess.TimeoutExpired(argv, 10)

    monkeypatch.setattr(install_local.subprocess, "run", hang)
    env = install_local.environment()
    assert env["gui_session"] is False
    assert any("launchd" in problem for problem in install_local.local_problems(env))


def test_japanese_help_and_invalid_arguments(capsys):
    with pytest.raises(SystemExit) as help_exit:
        install_local.main(["--help"])
    assert help_exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "使い方:" in help_text and "オプション" in help_text
    assert "この Mac の恒久的な保存先" in help_text
    with pytest.raises(SystemExit) as invalid_exit:
        install_local.main(["--dest"])
    assert invalid_exit.value.code == 2
    assert "--help で指定方法を確認" in capsys.readouterr().err
