"""登録済みモデルの識別と比較計画（#1323）。完全合成。実サーバー・launchctl・実モデルには触れない。"""
from dataclasses import asdict
import json
import os
import plistlib
import struct
from types import SimpleNamespace

import pytest

import error_codes
import llm_candidates as lc
import llm_switch as sw

GIB = 1024**3


def _mach_o(libraries, search=()):
    def command(kind, text, head):
        body = struct.pack("<I", head) + bytes(head - 12) + text.encode() + b"\0"
        body += bytes(-len(body) % 8)
        return struct.pack("<2I", kind, len(body) + 8) + body
    rows = [command(0xC, text, 24) for text in libraries] + [command(0x8000001C, text, 12) for text in search]
    data = b"".join(rows)
    return b"\xcf\xfa\xed\xfe" + struct.pack("<7I", 0x0100000C, 0, 2, len(rows), len(data), 0, 0) + data


@pytest.fixture
def host(tmp_path, monkeypatch):
    """現行が元の LaunchAgent で動き、SQ-10 と任意の登録を持つ架空の端末。"""
    root, home, models = tmp_path / "switch", tmp_path / "home", tmp_path / "models"
    for folder in (root, home / "Library/LaunchAgents", models):
        folder.mkdir(parents=True)
    state = SimpleNamespace(root=root, models=models, model="Qwen", elapsed="00:00", args=None,
                            free=100 * GIB, calls=[], opened=[], helper=[], profile={}, rows=[])

    def file(name, body=None):
        path = models / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body or f"synthetic {name}")
        return str(path)

    def config(name, *paths, **values):
        return file(name, json.dumps({"runtime": {"files": list(paths)}, **values}))

    engine, llama = file("bin/strata"), file("bin/llama-server")
    for path in (engine, llama):
        with open(path, "wb") as stream:
            stream.write(_mach_o([]))
        os.chmod(path, 0o755)
    state.command = [llama, "-m", file("qwen.gguf"), "--alias", "Qwen", "--host", "127.0.0.1", "--port", "8080"]
    plist = home / "Library/LaunchAgents" / (sw.LABELS[0] + ".plist")

    def launch_agent(command, prefix=("/usr/bin/python3", "-I", "/x/run_log.py", "exec", "--data-dir", "/x", "--")):
        plist.write_bytes(plistlib.dumps({"Label": sw.LABELS[0], "ProgramArguments": [*prefix, *command]}))

    def save():
        (root / "profile.json").write_text(json.dumps(state.profile))
        if state.rows is not None:
            path = root / lc.DEFINITIONS
            path.write_text(json.dumps({"version": 1, "candidates": state.rows}))
            path.chmod(0o600)

    def register(key, weights=None, **values):
        weights = weights or [file(f"{key}.strata")]
        row = {"id": key, "name": f"架空 {key}", "model": f"Imaginary-{key}", "launch": lc.LAUNCH_STRATA,
               "engine_builds": [lc._build([(engine, lc._digest(engine)[-1])])], "config": config(f"{key}.json", weights[0]),
               "weights": weights, "context": 16384, **values}
        state.rows.append(row)
        save()
        return row

    def preset(key, **values):
        weights, draft = file(f"{key}.strata"), file(f"{key}-draft.strata")
        entry = {"model": f"Preset-{key}", "config": config(f"{key}.json", weights, draft),
                 "weights": weights, "draft": draft, **values}
        state.profile.setdefault("profiles", {})[key] = entry
        save()
        return entry

    def run(*args):
        state.calls.append(args)
        if args[0] == "/usr/sbin/lsof":
            def listing(paths):
                rows = [(os.stat(path), path) for path in paths]
                return "".join(f"ftxt\ntREG\nD{hex(info.st_dev)}\ns{info.st_size}\ni{info.st_ino}\nn{path}\n"
                               for info, path in rows)
            return SimpleNamespace(returncode=0, stdout="p42\nfcwd\ntDIR\nD0x1\ni2\nn/\n"
                                   + listing(state.opened) + "p43\n" + listing(state.helper))
        assert args[:3] == ("/usr/bin/env", "LC_ALL=en_US.UTF-8", "/bin/ps"), "停止・起動のコマンドを呼ばない"
        return SimpleNamespace(returncode=0, stdout=f" {state.elapsed} {state.args or ' '.join(state.command)}\n")

    launch_agent(state.command)
    weights, draft = file("sq10.strata"), file("sq10-draft.strata")
    state.profile = {"label": sw.LABELS[0], "qwen": "Qwen", "inkling": "Inkling", "strata": engine,
                     "config": config("sq10.json", weights, draft, family="inkling-2-mini", model="SQ-10"),
                     "weights": weights, "draft": draft}
    save()
    monkeypatch.setattr(sw, "ROOT", root)
    monkeypatch.setattr(lc.Path, "home", lambda: home)
    monkeypatch.setattr(lc, "SQ10_MINIMUM", {"weights": 1, "draft": 1})
    monkeypatch.setattr(sw, "verified_backend", lambda *, require_idle=True: state.model)
    monkeypatch.setattr(sw, "current", lambda: (sw.LABELS[0], plist, 42))
    monkeypatch.setattr(sw, "run", run)
    monkeypatch.setattr(sw, "probe", lambda path: pytest.fail("サーバーへ接続しない"))
    monkeypatch.setattr(lc.shutil, "disk_usage", lambda path: SimpleNamespace(free=state.free))
    for name in ("stop", "start", "switch", "publish", "choose_profile", "preflight"):
        monkeypatch.setattr(sw, name, lambda *a, **k: pytest.fail("切替の操作を呼ばない"))
    state.file, state.config, state.save, state.engine = file, config, save, engine
    state.register, state.preset, state.launch_agent, state.plist = register, preset, launch_agent, plist
    return state


def item(key, **values):
    return next(row for row in lc.inventory(**{"baseline": False, **values}).candidates if row.key == key)


def pick(*keys):
    found = lc.inventory(baseline=False).candidates
    return [next(row.opaque for row in found if row.key == key) for key in keys]


def outcome(key):
    row = item(key)
    return row.status, *row.reasons


def refused(code, call, *args, **values):
    with pytest.raises(lc.PlanRefused) as error:
        call(*args, **values)
    assert error.value.code == code and code in error_codes.KNOWN_ERROR_CODES
    return error.value


def test_the_running_model_comes_first_and_the_chosen_order_is_kept(host):
    host.register("beta")
    host.register("alpha")
    lc.fingerprint()
    plan = lc.plan(pick("beta", "qwen", "alpha", "beta"), memory={"pressure": 1, "swap": 5})
    assert [row.key for row in plan.order] == ["qwen", "beta", "alpha"] and not plan.excluded
    assert plan.memory == {"pressure": 1, "swap": 5, "ram_fit": "unverified"}
    assert lc.plan(pick("beta", "alpha")).plan_id == plan.plan_id
    assert lc.plan(pick("alpha", "beta")).plan_id != plan.plan_id
    assert lc.confirm(plan.plan_id, pick("beta", "alpha")).plan_id == plan.plan_id


def test_planning_changes_nothing_and_returns_no_paths_or_commands(host):
    host.register("alpha")
    host.preset("old")
    lc.fingerprint()
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in host.root.iterdir()}
    plist = host.plist.read_bytes()
    text = json.dumps([lc.plan(pick("alpha", "old", "inkling")).public(), lc.inventory().public()])
    assert str(host.models) not in text and str(host.root) not in text and "--profile" not in text
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in host.root.iterdir()} == before
    assert host.plist.read_bytes() == plist and {call[0] for call in host.calls} == {"/usr/bin/env", "/usr/sbin/lsof"}


def test_without_fingerprints_a_candidate_waits_and_nothing_is_hashed(host, monkeypatch):
    host.register("alpha")
    monkeypatch.setattr(lc, "_digest", lambda path: pytest.fail("計画の作成では大きなファイルを読まない"))
    assert outcome("alpha") == ("recheck", "fingerprint_needed")
    refused("baseline_recheck", lc.plan, pick("alpha"))


def test_fingerprints_are_reused_and_expire_when_a_file_is_replaced(host):
    row = host.register("alpha")
    assert lc.fingerprint(["alpha"]) == 2 and lc.fingerprint(["alpha"]) == 0
    assert (host.root / lc.DIGESTS).stat().st_mode & 0o077 == 0
    lc.fingerprint()
    chosen, old = pick("alpha"), item("alpha")
    plan = lc.plan(chosen)
    host.file("alpha.strata", "synthetic replaced")
    assert outcome("alpha") == ("recheck", "fingerprint_needed")
    refused("candidate_changed", lc.confirm, plan.plan_id, chosen)
    lc.fingerprint()
    assert item("alpha").identity != old.identity and row["model"] == item("alpha").model
    refused("candidate_changed", lc.plan, chosen)
    assert lc.plan(pick("alpha")).plan_id != plan.plan_id


def test_a_swapped_link_is_a_different_entity(host):
    first, second = host.file("a/one.strata"), host.file("b/one.strata", "other bytes")
    link = host.models / "current.strata"
    link.symlink_to(first)
    host.register("alpha", [str(link)])
    lc.fingerprint()
    old = item("alpha")
    link.unlink()
    link.symlink_to(second)
    lc.fingerprint()
    assert old.status == item("alpha").status == "ready" and old.identity != item("alpha").identity


def test_an_unknown_model_is_added_by_registration_alone(host):
    shards = [host.file(f"big-0000{n}-of-00003.strata") for n in (1, 2, 3)]
    ple = host.file("big.ple")
    host.register("sharded", shards, aux=[{"role": "ple", "path": ple, "required": True}],
                  quantization="SQ-6", structured_output="native", metrics=["server_timings"],
                  config=host.config("sharded-run.json", shards[0], ple))
    host.register("nodraft")
    lc.fingerprint()
    plan = lc.plan(pick("sharded", "nodraft"))
    row = plan.public()["order"][1]
    assert (row["quantization"], row["structured_output"], row["metrics"]) == ("SQ-6", "native", ["server_timings"])
    assert not row["notes"] and plan.public()["order"][2]["structured_output"] is None
    assert [role for role, _path, _sha in plan.order[1].files] == ["engine", "weights", "weights", "weights", "ple"]
    os.unlink(ple)
    assert outcome("sharded") == ("missing", "ple_missing")


def test_the_same_model_name_with_another_quantization_needs_its_own_configuration(host):
    host.register("small", model="Same", quantization="SQ-4")
    host.register("large", model="Same", quantization="SQ-8")
    lc.fingerprint()
    assert [row.key for row in lc.plan(pick("small", "large")).order] == ["qwen", "small", "large"]
    weights = [host.rows[0]["weights"][0], host.rows[1]["weights"][0]]
    shared = host.config("shared.json", weights[0], host.file("vision.strata"))
    host.rows = [dict(host.rows[0], config=shared, aux=[
        {"role": "vision", "path": host.file("vision.strata"), "required": True}])]
    host.rows.append(dict(host.rows[0], id="large", aux=[
        {"role": "other", "path": host.file("vision.strata"), "required": True}]))
    host.save()
    lc.fingerprint()
    assert outcome("small") == ("ready",) and outcome("large") == ("unsupported", "entity_indistinct")


def test_another_name_for_the_same_entity_is_measured_once(host):
    row = host.register("alpha")
    host.rows.append(dict(row, id="alias"))
    host.save()
    lc.fingerprint()
    plan = lc.plan(pick("alpha", "alias"))
    assert [row.key for row in plan.order] == ["qwen", "alpha"]
    assert [(row["key"], row["reason"]) for row in plan.excluded] == [("alias", "same_entity")]


def test_a_configuration_only_difference_is_told_apart_from_a_duplicate(host):
    row = host.register("alpha")
    host.rows.append(dict(row, id="tuned", config=host.config("tuned.json", row["weights"][0], temperature=0)))
    host.save()
    lc.fingerprint()
    assert item("alpha").weights_identity == item("tuned").weights_identity
    assert [row.key for row in lc.plan(pick("alpha", "tuned")).order] == ["qwen", "alpha", "tuned"]


def test_existing_presets_and_the_default_model_need_no_migration(host):
    host.rows = None
    (host.root / lc.DEFINITIONS).unlink()
    host.preset("old")
    lc.fingerprint()
    before = (host.root / "profile.json").read_bytes()
    assert [row.key for row in lc.plan(pick("inkling", "old")).order] == ["qwen", "inkling", "old"]
    assert (host.root / "profile.json").read_bytes() == before
    host.profile["config"] = host.config("other.json", host.profile["weights"], family="something else")
    host.save()
    assert outcome("inkling") == ("unsupported", "expected_sq10")


def test_a_comparison_can_start_from_a_registered_preset(host):
    entry = host.preset("old")
    lc.fingerprint()
    (host.root / "active").write_text(entry["model"])
    (host.root / "preset").write_text("old")
    host.args = f"{host.engine} serve --profile {entry['config']} --port 8080"
    assert [row.key for row in lc.plan(pick("qwen")).order] == ["old", "qwen"]
    host.args = host.args.replace("old.json", "alpha.json")
    refused("baseline_unverified", lc.plan, pick("qwen"))


@pytest.mark.parametrize("change,code", [
    (lambda h: setattr(h, "args", "/other/llama-server -m x"), "baseline_unverified"),
    (lambda h: (os.utime(h.command[2]), setattr(h, "elapsed", "05:00")), "baseline_changed"),
    (lambda h: h.launch_agent(["/bin/sh", "start.sh"]), "baseline_unsupported"),
    (lambda h: h.file("qwen.gguf", "replaced"), "baseline_recheck")])
def test_an_unproven_running_model_stops_the_plan(host, change, code):
    host.register("alpha")
    lc.fingerprint()
    chosen = pick("alpha")
    change(host)
    if code == "baseline_changed":
        lc.fingerprint()  # 差し替えた後に識別し直しても、動いているのは差し替える前の実体
    refused(code, lc.plan, chosen)


def test_a_backend_that_cannot_be_verified_stops_the_plan(host, monkeypatch):
    host.register("alpha")
    lc.fingerprint()

    def broken(*, require_idle=True):
        raise sw.Refused("/secret/path")
    monkeypatch.setattr(sw, "verified_backend", broken)
    found = lc.inventory()
    assert found.baseline is None and found.baseline_reason == "baseline_unverified"
    refused("baseline_unverified", lc.plan, pick("alpha"))


def _config(**values):
    return lambda h, row: row.update(config=h.config("changed.json", row["weights"][0], **values))


@pytest.mark.parametrize("change,expected", [
    (_config(api_monitor=True), ("unsupported", "config_unsafe")),
    (_config(server={"open_browser": 1}), ("unsupported", "config_unsafe")),
    (_config(server=[{"lazy_load": "yes"}]), ("unsupported", "config_unsafe")),
    (_config(lazy_load=False, host="127.0.0.1:8080"), ("ready",)),
    (_config(host="0.0.0.0"), ("unsupported", "remote_endpoint")),
    (_config(upstream="https://example.invalid/v1"), ("unsupported", "remote_endpoint")),
    (_config(upstream="http://127.0.0.1.example.invalid/"), ("unsupported", "remote_endpoint")),
    (_config(upstream="http://[bad"), ("unsupported", "remote_endpoint")),
    (_config(upstream="http://127.0.0.1:8080/v1"), ("ready",)),
    (_config(extra="hidden.gguf"), ("unsupported", "config_undeclared_file")),
    (lambda h, row: row.update(config=h.config("c.json", h.file("elsewhere/alpha.strata"))),
     ("unsupported", "config_undeclared_file")),  # 同じ名前の別の場所の重み
    (lambda h, row: row.update(config=h.config("c.json", note="uses alpha.strata by name")),
     ("unsupported", "config_weights_mismatch")),  # 文の中の名前は参照とみなさない
    (lambda h, row: row.update(config=h.config("c.json", note="no file")), ("unsupported", "config_weights_mismatch")),
    (lambda h, row: row.update(config=h.file("c.json", "not json")), ("unsupported", "config_invalid")),
    (lambda h, row: row.update(config=h.file("c.json", '{"a":1,"a":2}')), ("unsupported", "config_invalid")),
    (lambda h, row: row.update(config="relative.json"), ("unsupported", "path_invalid")),
    (lambda h, row: row.update(launch="shell"), ("unsupported", "launch_unsupported")),
    (lambda h, row: row.update(launch=lc.LAUNCH_LLAMA), ("unsupported", "launch_unsupported")),
    (lambda h, row: row.update(command=["/bin/sh"]), ("unsupported", "definition_fields")),
    (lambda h, row: row.update(env={"A": "b"}), ("unsupported", "definition_fields")),
    (lambda h, row: row.pop("context"), ("unsupported", "definition_fields")),
    (lambda h, row: row.update(context=16383), ("unsupported", "context_too_small")),
    (lambda h, row: row.update(context=True), ("unsupported", "definition_invalid")),
    (lambda h, row: row.update(engine_builds=["0" * 64]), ("unsupported", "engine_unverified")),
    (lambda h, row: row.update(metrics=["telepathy"]), ("unsupported", "capability_unknown")),
    (lambda h, row: row.update(structured_output="maybe"), ("unsupported", "capability_unknown")),
    (lambda h, row: row.update(id="qwen"), None),
    (lambda h, row: row.update(id="Bad ID"), None),
    (lambda h, row: row.update(weights=[h.file("x-00001-of-00002.strata")]), ("missing", "shards_incomplete")),
    (lambda h, row: row.update(weights=[str(h.models / "absent.strata")]), ("missing", "weights_missing")),
    (_config(api_monitor={"enabled": True}), ("unsupported", "config_unsafe")),
    (_config(host={"address": "0.0.0.0"}), ("unsupported", "remote_endpoint")),
    (lambda h, row: _config(table=h.file("alpha.ple"))(h, row), ("unsupported", "config_undeclared_file")),
    (lambda h, row: h.file("alpha.strata", " ") and open(h.models / "alpha.strata", "w").close(),
     ("missing", "weights_missing")),
    (lambda h, row: row.update(aux=[{"role": "draft", "path": str(h.models / "no"), "required": True}]),
     ("missing", "draft_missing")),
    (lambda h, row: row.update(aux=[{"role": "draft", "path": str(h.models / "no"), "required": False}]), ("ready",)),
    (lambda h, row: row.update(aux=[{"role": "draft", "path": row["weights"][0], "required": True}]),
     ("unsupported", "file_role_conflict"))])
def test_a_broken_registration_is_explained_and_leaves_the_others_usable(host, change, expected):
    row = host.register("alpha")
    host.register("good")
    change(host, row)
    host.save()
    lc.fingerprint()
    if expected:
        assert outcome("alpha") == expected
    else:
        bad = lc.inventory(baseline=False).candidates[2]
        assert bad.status == "unsupported" and bad.reasons[0] in ("id_conflict", "id_invalid")
    assert outcome("good") == ("ready",) and outcome("inkling") == ("ready",)
    assert [row.key for row in lc.plan(pick("good")).order] == ["qwen", "good"]


def test_an_unused_draft_is_noted_rather_than_required(host):
    row = host.register("alpha", aux=[{"role": "draft", "path": host.file("d.strata"), "required": True}])
    lc.fingerprint()
    assert item("alpha").notes == ("draft_unreferenced",)
    row["aux"][0].update(path=str(host.models / "gone"), required=False)
    host.save()
    assert item("alpha").notes == ("draft_absent",)


def test_the_limit_counts_both_formats_and_keeps_the_existing_ones(host):
    for number in range(10):
        host.preset(f"old{number}")
    for number in range(7):
        host.register(f"new{number}")
    lc.fingerprint()
    rows = {row.key: row for row in lc.inventory(baseline=False).candidates}
    assert all(rows[f"old{n}"].status == "ready" for n in range(10))
    assert [rows[f"new{n}"].status for n in range(7)] == ["ready"] * 6 + ["unsupported"]
    assert rows["new6"].reasons == ("catalog_limit",)


def test_a_new_registration_never_takes_over_an_existing_name(host):
    host.preset("shared")
    host.register("shared", weights=[host.file("other.strata")])
    host.register("twice")
    host.rows.append(dict(host.rows[-1]))
    host.save()
    lc.fingerprint()
    rows = [(row.key, row.status, row.reasons) for row in lc.inventory(baseline=False).candidates]
    assert [row[2] for row in rows if row[0] in ("shared", "twice")][1:] == [("id_conflict",)] * 3


@pytest.mark.parametrize("damage", ["text", "version", "permission", "link"])
def test_an_unreadable_registration_file_keeps_old_candidates_but_not_old_plans(host, damage):
    host.preset("old")
    host.register("alpha")
    lc.fingerprint()
    chosen = pick("old")
    plan, path = lc.plan(chosen), host.root / lc.DEFINITIONS
    if damage == "text":
        path.write_text("{")
    elif damage == "version":
        path.write_text(json.dumps({"version": 2, "candidates": []}))
    elif damage == "permission":
        path.chmod(0o666)
    else:
        path.rename(host.root / "real.json")
        path.symlink_to(host.root / "real.json")
    found = lc.inventory()
    assert found.definitions_broken and "alpha" not in [row.key for row in found.candidates]
    refused("plan_changed", lc.confirm, plan.plan_id, chosen)
    assert [row.key for row in lc.plan(chosen).order] == ["qwen", "old"]


def test_a_broken_existing_catalog_does_not_hide_new_candidates(host):
    host.preset("old", extra="x")
    host.register("alpha")
    lc.fingerprint()
    assert outcome("old") == ("unsupported", "catalog_invalid")
    assert [row.key for row in lc.plan(pick("alpha")).order] == ["qwen", "alpha"]


def test_nothing_to_compare_is_refused_with_the_reasons(host):
    host.register("alpha", context=1)
    lc.fingerprint()
    error = refused("no_comparison", lc.plan, pick("alpha", "qwen"))
    assert [(row["key"], row["reason"]) for row in error.excluded] == [("alpha", "context_too_small")]
    refused("no_comparison", lc.plan, [])
    refused("candidate_changed", lc.plan, ["c-unknown"])
    refused("selection_invalid", lc.plan, "alpha")


@pytest.mark.parametrize("free,ready", [(sw.RESERVE, True), (sw.RESERVE - 1, False)])
def test_the_free_space_boundary(host, free, ready):
    host.register("alpha")
    lc.fingerprint()
    chosen = pick("alpha")
    host.free = free
    assert (item("alpha").status == "ready") is ready
    if ready:
        volumes = lc.plan(chosen).public()["volumes"]
        assert sum(row["existing"] for row in volumes) == sum(
            row.size for row in lc.inventory().candidates if row.key in ("qwen", "alpha"))
        assert all(row["required_free"] == sw.RESERVE and row["free"] == free for row in volumes)


def test_an_unplugged_disk_is_missing_and_comes_back_without_hashing_again(host):
    host.register("alpha", [host.file("usb/alpha.strata")])
    lc.fingerprint()
    old = item("alpha")
    (host.models / "usb").rename(host.models / "away")
    assert outcome("alpha") == ("missing", "weights_missing") and lc.fingerprint() == 0
    (host.models / "away").rename(host.models / "usb")
    assert item("alpha").identity == old.identity


def test_a_file_that_changes_while_it_is_read_gets_no_fingerprint(host, monkeypatch):
    path, real = host.file("moving.strata"), os.stat
    monkeypatch.setattr(lc.os, "stat", lambda *a, **k: SimpleNamespace(
        st_ino=1, st_size=2, st_mtime_ns=3, st_ctime_ns=4) if a[0] == path else real(*a, **k))
    with pytest.raises(lc._Unfit):
        lc._digest(path)


def test_a_link_moved_after_the_start_is_not_taken_for_the_running_model(host, monkeypatch):
    first, second, link = host.file("a.gguf"), host.file("b.gguf"), host.models / "cur.gguf"
    link.symlink_to(first)
    host.command[2] = str(link)
    host.launch_agent(host.command)
    lc.fingerprint()
    assert lc.inventory().baseline.key == "qwen"
    link.unlink()
    link.symlink_to(second)
    lc.fingerprint()
    real = os.lstat  # 差し替えた先のファイルは起動より古く、新しいのはリンクだけ
    monkeypatch.setattr(lc.os, "lstat", lambda path, **k: SimpleNamespace(
        st_mode=real(path).st_mode, st_ctime=real(path).st_ctime + 60) if str(path) == str(link) else real(path, **k))
    assert lc.inventory().baseline_reason == "baseline_changed"


def test_the_files_the_server_holds_open_decide_which_model_is_running(host):
    folder = host.models / "a"
    host.command[2] = host.file("a/model.gguf", "running")
    host.launch_agent(host.command)
    host.file("b/model.gguf", "other")
    lc.fingerprint()
    host.opened = [host.command[2]]
    assert lc.inventory().baseline.notes == ()
    folder.rename(host.models / "old")
    (host.models / "b").rename(folder)
    lc.fingerprint()
    host.opened = [str(host.models / "old/model.gguf")]
    assert item("qwen").status == "ready" and lc.inventory().baseline_reason == "baseline_changed"
    host.opened = []
    assert lc.inventory().baseline.notes == ("running_files_unobserved",)


def test_an_updated_library_makes_a_different_engine(host):
    library, deeper = host.file("lib/libmodel.dylib"), host.file("lib/libmath.dylib")
    with open(library, "wb") as stream:
        stream.write(_mach_o(["@loader_path/libmath.dylib", "/usr/lib/libSystem.B.dylib"]))
    with open(deeper, "wb") as stream:
        stream.write(_mach_o([]))
    with open(host.command[0], "wb") as stream:
        stream.write(_mach_o(["@rpath/libmodel.dylib", "/usr/lib/libc++.1.dylib"], ["@executable_path/../lib"]))
    lc.fingerprint()
    old = item("qwen")
    assert [os.path.basename(path) for role, path, _sha in old.files if role == "engine"] == [
        "llama-server", "libmodel.dylib", "libmath.dylib"] and old.notes == ()
    with open(deeper, "w") as stream:
        stream.write("updated")
    assert outcome("qwen") == ("recheck", "fingerprint_needed")
    lc.fingerprint()
    assert item("qwen").engine_build != old.engine_build and item("qwen").identity != old.identity
    os.unlink(deeper)
    assert "engine_library_unresolved" in item("qwen").notes


def test_split_weights_are_recognised_by_their_link_names(host):
    names = [f"z-0000{n}-of-00003.gguf" for n in (1, 2, 3)]
    for name in names:
        (host.models / name).symlink_to(host.file(f"blobs/{name[:7]}"))
    host.command[2] = str(host.models / names[0])
    host.launch_agent(host.command)
    lc.fingerprint()
    old = item("qwen")
    assert old.status == "ready" and [row[0] for row in old.files].count("weights") == 3
    host.file("blobs/z-00002", "replaced")
    lc.fingerprint()
    assert item("qwen").identity != old.identity
    host.register("alpha", [host.command[2]])
    assert outcome("alpha") == ("missing", "shards_incomplete")
    os.unlink(host.models / names[2])
    assert outcome("qwen") == ("missing", "weights_missing")


def test_a_damaged_launch_agent_only_disables_its_own_candidate(host):
    host.register("alpha")
    lc.fingerprint()
    host.plist.write_text("<?xml version='1.0'?><plist><dict>")
    found = lc.inventory()
    assert found.baseline_reason == "baseline_unsupported"
    assert outcome("qwen") == ("unsupported", "launch_agent_unsupported") and outcome("alpha") == ("ready",)


@pytest.mark.parametrize("joined", [True, False])
def test_other_files_named_in_the_arguments_are_part_of_the_entity(host, joined):
    lora = host.file("style.lora")
    host.command += [f"--lora={lora}"] if joined else ["--lora", lora]
    host.command += ["--log-file", host.file("server.log")]
    host.launch_agent(host.command)
    lc.fingerprint()
    old = item("qwen")
    host.file("server.log", "grown")
    assert item("qwen").identity == old.identity
    host.file("style.lora", "replaced")
    lc.fingerprint()
    assert item("qwen").identity != old.identity


def test_a_copy_in_another_folder_is_measured_once(host):
    host.register("alpha", [host.file("one/m.strata", "same bytes")])
    host.register("copy", [host.file("two/m.strata", "same bytes")])
    lc.fingerprint()
    plan = lc.plan(pick("alpha", "copy"))
    assert [row["reason"] for row in plan.excluded] == ["same_entity"]


def test_existing_presets_may_name_a_folder_or_split_weights(host):
    shard = host.file("set/m-00001-of-00002.strata")
    host.file("set/m-00002-of-00002.strata")
    draft = host.file("set/d.strata")
    host.preset("old", weights=shard, draft=draft, config=host.config(
        "cfg/run.json", os.path.basename(shard), os.path.basename(draft), model_dir=str(host.models / "set")))
    host.profile["config"] = host.config("keys.json", host.profile["weights"], **{"Inkling": {"SQ-10": 1}})
    host.save()
    lc.fingerprint()
    assert outcome("old") == ("ready",) and outcome("inkling") == ("ready",)
    assert item("old").notes == ("config_folder_reference",)


def test_an_existing_entry_with_a_bad_name_stays_visible(host):
    host.preset("old")
    host.profile["profiles"]["Bad ID"] = {}
    host.save()
    assert [row.reasons for row in lc.inventory(baseline=False).candidates[2:]] == [("catalog_invalid",), ("id_invalid",)]
    host.profile["profiles"] = []
    host.save()
    assert lc.inventory(baseline=False).candidates[2].reasons == ("catalog_invalid",)


def test_an_existing_preset_may_use_files_it_has_no_field_for(host):
    entry = host.preset("old")
    template, log = host.file("t.jinja"), host.file("run.log")
    entry["config"] = host.config("more.json", entry["weights"], entry["draft"], template, log)
    host.save()
    lc.fingerprint()
    old = item("old")
    host.file("run.log", "grown")
    assert old.status == "ready" and item("old").identity == old.identity
    host.file("t.jinja", "replaced")
    assert outcome("old") == ("recheck", "fingerprint_needed")
    lc.fingerprint()
    assert item("old").identity != old.identity


@pytest.mark.parametrize("option,form", [("--lora", "{0},{1}"), ("--lora-scaled", "{0}:0.5,{1}:1"),
                                         ("--control-vector", "{0}")])
def test_adapter_lists_are_identified_or_refused(host, option, form):
    first, second = host.file("a.adapter"), host.file("b.adapter")
    host.command += [option, form.format(first, second)]
    host.launch_agent(host.command)
    lc.fingerprint()
    old = item("qwen")
    host.file("a.adapter", "replaced")
    lc.fingerprint()
    assert old.status == "ready" and item("qwen").identity != old.identity
    os.unlink(first)
    assert outcome("qwen") == ("unsupported", "launch_agent_unsupported")


def test_a_link_inside_the_configuration_is_checked_against_the_start(host, monkeypatch):
    entry, link = host.preset("old"), host.models / "cur.strata"
    link.symlink_to(entry["weights"])
    entry["config"] = host.config("linked.json", str(link), entry["draft"])
    host.save()
    lc.fingerprint()
    (host.root / "active").write_text(entry["model"])
    (host.root / "preset").write_text("old")
    host.args = f"{host.engine} serve --profile {entry['config']} --port 8080"
    assert lc.inventory().baseline.key == "old"
    real = os.lstat
    monkeypatch.setattr(lc.os, "lstat", lambda path, **k: SimpleNamespace(
        st_mode=real(path).st_mode, st_ctime=real(path).st_ctime + 60) if str(path) == str(link) else real(path, **k))
    assert lc.inventory().baseline_reason == "baseline_changed"


def test_the_engine_build_is_available_before_any_candidate_is_usable(host):
    os.unlink(host.profile["draft"])
    assert outcome("inkling") == ("missing", "draft_missing") and lc.engine_build() is None
    lc.fingerprint([])
    build = lc.engine_build()
    host.register("alpha", engine_builds=[build])
    lc.fingerprint()
    assert outcome("alpha") == ("ready",)


@pytest.mark.parametrize("shown,known", [("/bin/bash {engine} {rest}", True), ("/x/libexec/strata {rest}", True),
                                         ("/x/libexec/strata serve --profile /other.json --port 8080", False)])
def test_a_script_that_starts_the_engine_is_noted_and_still_matched(host, shown, known):
    host.file("bin/strata", "#!/bin/bash\nexec real \"$@\"")
    entry = host.preset("old")
    lc.fingerprint()
    (host.root / "active").write_text(entry["model"])
    (host.root / "preset").write_text("old")
    host.args = shown.format(engine=host.engine, rest=f"serve --profile {entry['config']} --port 8080")
    found = lc.inventory()
    assert "engine_library_unresolved" in item("old").notes and (found.baseline is not None) is known


def test_a_part_loaded_while_running_is_noted(host):
    lc.fingerprint()
    host.opened, host.helper = [host.command[2]], [host.file("python/_json.so")]
    assert lc.inventory().baseline.notes == ()  # 同じ組にいる記録用のプロセスの部品
    host.opened.append(host.file("libexec/backend.so"))
    assert lc.inventory().baseline.notes == ("engine_library_unresolved",)


def test_the_default_model_must_not_read_other_weights(host):
    host.profile["config"] = host.config("sq.json", host.file("other.strata"), title="Inkling SQ-10")
    host.save()
    assert outcome("inkling") == ("unsupported", "config_weights_mismatch")
    host.profile["config"] = host.config("sq.json", title="Inkling SQ-10")
    host.save()
    lc.fingerprint()
    assert outcome("inkling") == ("ready",) and item("inkling").notes == ("config_binding_unverified",)


def test_a_changed_adapter_scale_is_a_different_entity(host):
    adapter, seen = host.file("a.adapter"), set()
    base = list(host.command)
    for scale in ("0.5", "1"):
        host.launch_agent([*base, "--lora-scaled", f"{adapter}:{scale}"])
        lc.fingerprint()
        assert item("qwen").status == "ready"
        seen.add(item("qwen").identity)
    assert len(seen) == 2


def test_the_order_of_registered_parts_does_not_make_another_entity(host):
    shards = [host.file(f"m-0000{n}-of-00003.strata") for n in (1, 2, 3)]
    aux = [{"role": role, "path": host.file(f"m.{role}"), "required": True} for role in ("ple", "vision")]
    config = host.config("m-run.json", shards[0], *(part["path"] for part in aux))
    host.register("first", shards, aux=aux, config=config)
    host.register("second", [shards[0], shards[2], shards[1]], aux=aux[::-1], config=config)
    lc.fingerprint()
    plan = lc.plan(pick("first", "second"))
    assert [row.key for row in plan.order] == ["qwen", "first"]
    assert [row["reason"] for row in plan.excluded] == ["same_entity"]


def test_swapping_the_contents_of_scaled_adapters_is_a_different_entity(host):
    first, second = host.file("a.adapter"), host.file("b.adapter")
    host.launch_agent([*host.command, "--lora-scaled", f"{first}:0.5,{second}:1"])
    lc.fingerprint()
    before = item("qwen")
    swap = first + ".swap"
    for source, target in ((first, swap), (second, first), (swap, second)):
        os.rename(source, target)
    lc.fingerprint()
    assert (before.status, item("qwen").status) == ("ready", "ready")
    assert item("qwen").identity != before.identity


def _saved(row):
    """復旧の記録のように、JSON に書いて別のプロセスで読み戻した1件。"""
    return lc.Candidate(**json.loads(json.dumps(asdict(row))))


def _break_everything_else(host):
    (host.root / "profile.json").write_text("{")
    (host.root / lc.DEFINITIONS).write_text("{")


def test_the_launch_is_kept_as_it_was_checked_and_without_the_logging_wrapper(host):
    link = host.models / "cur.json"
    row = host.register("alpha")
    link.symlink_to(row["config"])
    row["config"] = str(link)
    host.save()
    old, qwen = item("alpha"), item("qwen")  # ハッシュを計算する前でも、2者比較の起動方法は分かる
    _break_everything_else(host)
    host.plist.write_text("damaged")
    assert old.status == "recheck" and lc.launch_spec(_saved(old)) == {
        "argv": [host.engine, "serve", "--profile", str(link), "--port", "8080"], "cwd": str(host.models)}
    assert lc.launch_spec(qwen) == {"argv": host.command, "cwd": "/"}


@pytest.mark.parametrize("change", [{"launch": "future-v9"}, {"argv": ()}, {"stamps": ()}, {"config_sha256": ""},
                                    {"status": "unsupported"}, {"status": "missing"}])
def test_an_entity_this_version_cannot_start_is_never_launched_or_confirmed(host, change):
    host.register("alpha")
    lc.fingerprint()
    row = lc.replace(item("alpha"), **change)
    refused("llm_entity_unverified", lc.launch_spec, row)
    assert lc.verify(row, rehash=True) == "llm_entity_unverified"
    assert lc.running_matches(row, 42) == ("llm_entity_unverified", ()) and not host.calls


def test_one_entity_is_checked_even_when_every_other_registration_is_broken(host, monkeypatch):
    host.register("alpha")
    lc.fingerprint()
    rows = [_saved(item(key)) for key in ("alpha", "qwen", "inkling")]
    _break_everything_else(host)
    monkeypatch.setattr(lc, "_digest", lambda path: pytest.fail("状態が同じファイルは計算し直さない"))
    assert [lc.verify(row, rehash=rehash) for row in rows for rehash in (False, True)] == [None] * 6


def _rewrite(host, name, body):
    os.unlink(host.models / name)
    host.file(name, body)
    os.utime(host.models / name, (1, 1))


def test_a_file_put_back_is_accepted_only_after_its_content_is_read_again(host):
    host.register("alpha")
    unhashed = item("alpha")
    lc.fingerprint()
    old, digests = item("alpha"), (host.root / lc.DIGESTS).read_bytes()
    _rewrite(host, "alpha.strata", "synthetic alpha.strata")
    assert item("alpha").status == "recheck"
    assert lc.verify(_saved(old)) == "llm_entity_changed" and lc.verify(_saved(old), rehash=True) is None
    assert lc.verify(unhashed, rehash=True) == "llm_entity_unverified"
    _rewrite(host, "alpha.strata", "synthetic ALPHA.strata")
    assert lc.verify(old, rehash=True) == "llm_entity_changed"
    assert (host.root / lc.DIGESTS).read_bytes() == digests
    os.unlink(host.models / "alpha.strata")
    assert lc.verify(old, rehash=True) == "llm_entity_unverified"


def test_a_file_that_moves_during_the_check_is_unverified_not_an_exception(host, monkeypatch):
    host.register("alpha")
    lc.fingerprint()
    old = item("alpha")
    _rewrite(host, "alpha.strata", "synthetic alpha.strata")

    def moving(path):
        raise lc._Unfit(lc.RECHECK, "file_changed")
    monkeypatch.setattr(lc, "_digest", moving)
    assert lc.verify(old, rehash=True) == "llm_entity_unverified"


def test_an_edited_configuration_is_another_entity_although_no_model_file_changed(host):
    row = host.register("alpha")
    lc.fingerprint()
    alpha, qwen = item("alpha"), item("qwen")
    host.config("alpha.json", row["weights"][0], temperature=0)
    host.launch_agent([*host.command, "--threads", "2"])
    assert item("alpha").files == alpha.files and item("alpha").identity != alpha.identity
    assert [lc.verify(old, rehash=True) for old in (alpha, qwen)] == ["llm_entity_changed"] * 2


def test_a_link_that_now_names_other_weights_is_another_entity(host):
    first, second, link = host.file("a.strata"), host.file("b.strata"), host.models / "cur.strata"
    link.symlink_to(first)
    host.register("alpha", [str(link)])
    lc.fingerprint()
    old = item("alpha")
    assert lc.verify(old) is None
    link.unlink()
    link.symlink_to(second)
    assert lc.verify(old, rehash=True) == "llm_entity_changed"


def test_links_that_exchanged_their_adapters_are_another_entity(host):
    """No file and no written argument changed, but each adapter now gets the other one's scale."""
    links = [host.models / "one.adapter", host.models / "two.adapter"]
    files = [host.file("a.adapter"), host.file("b.adapter")]
    for link, file in zip(links, files, strict=True):
        link.symlink_to(file)
    host.launch_agent([*host.command, "--lora-scaled", f"{links[0]}:0.5,{links[1]}:1"])
    lc.fingerprint()
    old = _saved(item("qwen"))
    assert old.status == "ready" and lc.verify(old, rehash=True) is None
    for link, file in zip(links, reversed(files), strict=True):
        link.unlink()
        link.symlink_to(file)
    assert item("qwen").identity != old.identity
    assert [lc.verify(old), lc.verify(old, rehash=True)] == ["llm_entity_changed"] * 2


def test_a_running_process_is_matched_without_the_saved_selection(host):
    row = host.register("alpha")
    lc.fingerprint()
    alpha, qwen = _saved(item("alpha")), item("qwen")
    _break_everything_else(host)
    host.args = " ".join(lc.launch_spec(alpha)["argv"])
    host.opened = row["weights"]
    assert not (host.root / "active").exists() and lc.running_matches(alpha, 42) == (None, ())
    assert lc.running_matches(qwen, 42) == ("llm_entity_unverified", ())
    host.opened = []  # 食い違いは無いが、重みを開いているところは見えていない
    assert lc.running_matches(alpha, 42) == (None, ("running_files_unobserved",))
    host.opened = [*row["weights"], host.file("hidden.gguf")]
    assert lc.running_matches(alpha, 42) == ("llm_entity_changed", ())


def test_a_large_undeclared_file_is_found_by_its_size(host, monkeypatch):
    lc.fingerprint()
    host.opened = [host.command[2], host.file("blob")]
    assert lc.running_matches(item("qwen"), 42) == (None, ())
    monkeypatch.setattr(lc, "_LARGE", 1)
    assert lc.running_matches(item("qwen"), 42) == ("llm_entity_changed", ())


def test_a_process_that_cannot_be_read_is_unverified_not_an_exception(host, monkeypatch):
    lc.fingerprint()
    row = item("qwen")

    def slow(*args):
        raise lc.subprocess.TimeoutExpired(args, 20)
    monkeypatch.setattr(sw, "run", slow)
    assert lc.running_matches(row, 42) == ("llm_entity_unverified", ())
    monkeypatch.setattr(sw, "run", lambda *args: SimpleNamespace(returncode=1, stdout=""))
    assert lc.running_matches(row, 42) == ("llm_entity_unverified", ())


def test_the_remaining_reasons_a_plan_stops_are_registered_codes(host, monkeypatch):
    host.register("alpha")
    lc.fingerprint()
    chosen = pick("alpha")
    monkeypatch.setattr(lc.shutil, "disk_usage",
                        lambda path: SimpleNamespace(free=0 if path == host.root else 100 * GIB))
    refused("volume_space", lc.plan, chosen)
    os.unlink(host.command[2])
    refused("baseline_missing", lc.plan, chosen)
    (host.root / "profile.json").write_text("{")
    refused("profile_unreadable", lc.plan, chosen)


def test_strip_llama_log_verbosity_preserves_candidate_identity():
    base = ["-m", "/tmp/model.gguf", "--port", "8080", "--cache-ram", "0"]
    assert lc._strip_llama_log_verbosity([*base, "-lv", "2"]) == base
    assert lc._strip_llama_log_verbosity([*base, "--log-verbosity", "2"]) == base
    assert lc._strip_llama_log_verbosity([*base, "-lv=2"]) == base
    assert lc._strip_llama_log_verbosity([*base, "--log-verbosity=2"]) == base
