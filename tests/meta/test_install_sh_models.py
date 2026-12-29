"""Synthetic install sh models contracts; shared helpers preserve isolated runtime state."""
import hashlib
import json
import os
import pty
import re
import select
import subprocess
import time
import pytest
from install_sh_testkit import INSTALL as INSTALL, _bootstraps as _bootstraps, _calls as _calls, _installed_world_snapshot as _installed_world_snapshot, _run as _run, _world as _world, installed_world as installed_world


def test_llama_stage_when_models_endpoint_unanswered(installed_world):
    """The whole llama branch is exercised: model 'download' via stub
    curl, plist render, bootstrap — then rerun skips cleanly."""
    home, hermes_home, stub_root, env = installed_world
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    assert model.read_text() == "stub-model-bytes\n"
    # second run: model exists + launchd label loaded -> quiet
    r2 = _run(env, hermes_home)
    assert r2.returncode == 0, r2.stderr
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 1


def test_llama_start_requires_a_nonempty_model_list_and_rerun_rechecks_it(tmp_path):
    """Empty /v1/models is not a successful start, and the loaded rerun checks again."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_LLM_NO_AUTO_SERVE": "1", "STUB_LLM_SERVING": "1",
           "STUB_MODEL_RESPONSE": '{"data":[]}', "MCS_INSTALL_LLM_WAIT_SECONDS": "1"}
    r = _run(env, hermes_home)
    assert r.returncode == 1
    assert "モデル一覧を確認できません" in r.stderr
    assert "AI サーバーの常駐サービスを起動しました" not in r.stderr
    env["STUB_MODEL_RESPONSE"] = '{"data":[{"id":"Qwen3.5-9B"}]}'
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "AI サーバーは起動済みで、起動設定にも変更はありません" in r.stdout
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 1


def test_bootstrap_dies_when_the_answering_model_is_not_the_installed_one(tmp_path):
    """A server that answers on port 8080 without being the installer's model
    (a foreign or stale server winning the port) must never be recorded as the
    installed model: the install fails before any config sync."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_LLM_SERVE_RESPONSE": '{"data":[{"id":"foreign-stale-model"}]}'}
    r = _run(env, hermes_home)
    assert r.returncode == 1
    assert "foreign-stale-model" in r.stderr
    assert "一致しません" in r.stderr
    assert "AI サーバーの常駐サービスを起動しました" not in r.stderr
    # the model-name sync of stage 5 is never reached
    assert "【5/6】" not in r.stdout


def test_rerun_with_a_mismatched_live_model_keeps_the_saved_name_and_warns(tmp_path):
    """A loaded agent whose plist is unchanged but whose answering model is not
    the plist's alias is abnormal: warn and leave local_llm.model untouched
    rather than binding the semantic fingerprint to a model that is not live."""
    home, hermes_home, env, config = _configured_world(tmp_path, {"model": "synthetic-drifting-name"})
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert json.loads(config.read_text())["local_llm"] == {"model": "Qwen3.5-9B"}
    config.write_text(json.dumps({**json.loads(config.read_text()),
                                  "local_llm": {"model": "synthetic-drifting-name"}}))
    config.chmod(0o600)
    r = _run({**env, "STUB_LLM_SERVE_RESPONSE": '{"data":[{"id":"foreign-stale-model"}]}'},
             hermes_home)
    assert r.returncode == 0, r.stderr
    assert "foreign-stale-model" in r.stderr
    assert "一致しません" in r.stderr
    assert "変えずに残します" in r.stderr
    assert "AI サーバーは起動済みで、起動設定にも変更はありません" not in r.stdout
    assert json.loads(config.read_text())["local_llm"] == {"model": "synthetic-drifting-name"}


def test_restart_dies_when_the_reloaded_model_does_not_match(installed_world):
    home, hermes_home, stub_root, env = installed_world
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    plist.write_text(plist.read_text().replace("49152", "4096"))
    (stub_root / "state" / "llm-serving").unlink()
    r = _run({**env, "STUB_LLM_SERVE_RESPONSE": '{"data":[{"id":"foreign-stale-model"}]}'},
             hermes_home)
    assert r.returncode == 1
    assert "再起動しましたが、応答したモデル" in r.stderr
    assert "foreign-stale-model" in r.stderr
    assert "設定変更に合わせて AI サーバーを再起動しました" not in r.stderr
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 2


def test_expected_model_among_multiple_listed_models_is_accepted(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_LLM_SERVE_RESPONSE":
           '{"data":[{"id":"other-model"},{"id":"Qwen3.5-9B"}]}'}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen3.5-9B"


@pytest.mark.parametrize(("mem_gib", "chip", "filename", "model_name"), [
    # 16/24 GiB take the same 0|* fallback as 31; 96 GiB Ultra takes the same
    # 64|* row as 64 GiB Max. Chip-specific 128/512 rows have their own tests.
    (31, "Apple M4", "Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.5-9B"),
    (32, "Apple M4", "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf", "Qwen4-35B-A3B-UD-IQ4_XS"),
    (36, "Apple M4 Max", "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", "Qwen4-35B-A3B-UD-Q4_K_XL"),
    (48, "Apple M4 Pro", "Qwen4-35B-A3B-UD-Q6_K-00001-of-00002.gguf", "Qwen4-35B-A3B-UD-Q6_K"),
    (64, "Apple M4 Max", "Qwen4-35B-A3B-UD-Q8_K_XL-00001-of-00002.gguf", "Qwen4-35B-A3B-UD-Q8_K_XL"),
])
def test_mac_memory_and_chip_select_qwen_model(tmp_path, mem_gib, chip, filename, model_name):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(mem_gib * 1024**3), "STUB_CPU_BRAND": chip}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert (hermes_home / "models" / filename).read_text() == "stub-model-bytes\n"
    if "00001-of-00002" in filename:
        assert (hermes_home / "models" / filename.replace("00001-of-00002", "00002-of-00002")).read_text() == "stub-model-bytes\n"
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert filename in plist.read_text()
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == model_name


def test_explicit_model_choice_overrides_hardware_detection(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(16 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
           "MCS_LOCAL_MODEL": "QWEN3.6-35B-A3B"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert (hermes_home / "models" / "Qwen3.6-35B-A3B-UD-Q4_K_M.gguf").read_text() == "stub-model-bytes\n"
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen3.6-35B-A3B"


def test_24gb_mac_can_still_choose_qwen4_iq3xxs_explicitly(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(24 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
           "MCS_LOCAL_MODEL": "qwen4-35b-a3b-iq3xxs"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    for part in ("00001", "00002"):
        name = f"Qwen4-35B-A3B-UD-IQ3_XXS-{part}-of-00002.gguf"
        assert (hermes_home / "models" / name).read_text() == "stub-model-bytes\n"
    assert not (hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf").exists()
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen4-35B-A3B-UD-IQ3_XXS"


def test_qwen4_plist_uses_engram_mtp_and_nonthinking_settings(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(32 * 1024**3), "STUB_CPU_BRAND": "Apple M4"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text()
    for fragment in (
        "<string>--load-mode</string><string>mmap</string>",
        "<string>--lazy-mode</string><string>on</string>",
        "<string>-ot</string><string>per_layer_token_embd=CPU</string>",
        "<string>--spec-type</string><string>draft-mtp</string>",
        "<string>--spec-draft-n-max</string><string>2</string>",
        "<string>--reasoning</string><string>off</string>",
        "<string>--top-p</string><string>0.8</string>",
        "<string>--presence-penalty</string><string>1.5</string>",
    ):
        assert fragment in plist
    assert "ngram-simple" not in plist
    assert "__MODEL_EXTRA_ARGS__" not in plist
    assert "__SPEC_TYPE_ARGS__" not in plist


def test_qwen4_requires_llama_cpp_1_1_1_before_model_download(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(32 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
           "STUB_LLAMA_VERSION": "1.1.0"}
    r = _run(env, hermes_home)
    assert r.returncode == 1
    assert "Qwen4 には llama.cpp 1.1.1 以降が必要です" in r.stderr
    assert not (hermes_home / "models" / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf.part").exists()


def test_qwen3_plist_keeps_ngram_simple_without_qwen4_arguments(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(16 * 1024**3), "STUB_CPU_BRAND": "Apple M4"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text()
    assert "<string>--spec-type</string><string>ngram-simple</string>" in plist
    assert "draft-mtp" not in plist
    assert "per_layer_token_embd" not in plist
    assert "__MODEL_EXTRA_ARGS__" not in plist
    assert "__SPEC_TYPE_ARGS__" not in plist
    # An existing non-Qwen4 plist must render byte-identically, so ngram-simple
    # stays right after -np: a moved line would mark every serving install as
    # changed and leave a reload pending on each update.
    lines = plist.splitlines()
    assert lines[lines.index("    <string>-np</string><string>3</string>") + 1] \
        == "    <string>--spec-type</string><string>ngram-simple</string>"
    assert plist.count("--spec-type") == 1


def test_llama_log_verbosity_added_only_when_help_confirms_warn_and_info_levels(tmp_path):
    home, hermes_home, _stub_root, env = _world(tmp_path)
    supported_help = "  -lv, --log-verbosity N   1: error, 2: warning, 3: info (default: 3)"
    r = _run({**env, "STUB_MEMSIZE": str(16 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
              "STUB_LLAMA_HELP": supported_help}, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text()
    assert plist.count("<string>-lv</string><string>2</string>") == 1
    assert "__LOG_VERBOSITY_ARGS__" not in plist
    lines = plist.splitlines()
    assert lines[lines.index("    <string>-np</string><string>3</string>") + 1] \
        == "    <string>--spec-type</string><string>ngram-simple</string>"

    # Re-running install.sh with the same binary keeps the plist unchanged.
    r2 = _run({**env, "STUB_MEMSIZE": str(16 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
               "STUB_LLAMA_HELP": supported_help}, hermes_home)
    assert r2.returncode == 0, r2.stderr
    assert (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text() == plist

    # Older --help or failing --help omits -lv and leaves no placeholder behind.
    for extra in ({"STUB_LLAMA_HELP": "  -lv N  0: default, 1: debug"}, {"STUB_LLAMA_HELP_FAIL": "1"}):
        home_old, hermes_old, _, env_old = _world(tmp_path / ("old-" + next(iter(extra))))
        r_old = _run({**env_old, "STUB_MEMSIZE": str(16 * 1024**3), "STUB_CPU_BRAND": "Apple M4",
                      **extra}, hermes_old)
        assert r_old.returncode == 0, r_old.stderr
        old_plist = (home_old / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text()
        assert "<string>-lv</string>" not in old_plist
        assert "__LOG_VERBOSITY_ARGS__" not in old_plist


def test_explicit_qwen4_quant_choice_is_accepted(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "MCS_LOCAL_MODEL": "qwen4-35b-a3b-q6k"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert (hermes_home / "models" / "Qwen4-35B-A3B-UD-Q6_K-00001-of-00002.gguf").read_text() == "stub-model-bytes\n"
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen4-35B-A3B-UD-Q6_K"
    plist = (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").read_text()
    assert "<string>--alias</string><string>Qwen4-35B-A3B-UD-Q6_K</string>" in plist


def test_invalid_explicit_model_choice_is_rejected_before_changes(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    r = _run({**env, "MCS_LOCAL_MODEL": "unsupported"}, hermes_home)
    assert r.returncode == 1
    assert "MCS_LOCAL_MODEL の指定が不正です" in r.stderr
    assert not (hermes_home / "models").exists()


def test_max_chip_with_128gb_selects_split_122b_model(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(128 * 1024**3), "STUB_CPU_BRAND": "Apple M4 Max"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    models = hermes_home / "models"
    for number in range(1, 4):
        assert (models / f"Qwen3.5-122B-A10B-Q4_K_M-0000{number}-of-00003.gguf").read_text() == "stub-model-bytes\n"
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.5-122B-A10B-Q4_K_M-00001-of-00003.gguf" in plist.read_text()
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen3.5-122B-A10B"


def test_ultra_chip_with_512gb_selects_split_397b_model(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    env = {**env, "STUB_MEMSIZE": str(512 * 1024**3), "STUB_CPU_BRAND": "Apple M3 Ultra"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    models = hermes_home / "models"
    for number in range(1, 7):
        assert (models / f"Qwen3.5-397B-A17B-Q4_K_M-0000{number}-of-00006.gguf").read_text() == "stub-model-bytes\n"
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.5-397B-A17B-Q4_K_M-00001-of-00006.gguf" in plist.read_text()
    cfg = json.loads((home / ".mcs" / "config.json").read_text())
    assert cfg["local_llm"]["model"] == "Qwen3.5-397B-A17B"


def test_existing_qwen_model_is_kept_on_high_memory_mac(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"stub-model-bytes\n")
    env = {**env, "STUB_MEMSIZE": str(128 * 1024**3), "STUB_CPU_BRAND": "Apple M4 Max"}
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert model.read_bytes() == b"stub-model-bytes\n"
    assert not (hermes_home / "models" / "Qwen3.5-122B-A10B-Q4_K_M-00001-of-00003.gguf").exists()
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.5-9B-Q4_K_M.gguf" in plist.read_text()


def test_active_plist_model_wins_over_larger_cached_model(installed_world):
    """A rerun must keep the model the launch agent actually loads: a larger
    GGUF that merely sits in the models directory is not a switch."""
    home, hermes_home, stub_root, env = installed_world
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.5-9B-Q4_K_M.gguf" in plist.read_text()
    bigger = hermes_home / "models" / "Qwen3.8-27B-UD-Q4_K_M.gguf"
    bigger.write_bytes(b"stub-model-bytes\n")
    env = {**env, "STUB_MEMSIZE": str(128 * 1024**3), "STUB_CPU_BRAND": "Apple M4 Max"}
    r2 = _run(env, hermes_home)
    assert r2.returncode == 0, r2.stderr
    text = plist.read_text()
    assert "Qwen3.5-9B-Q4_K_M.gguf" in text
    assert "Qwen3.8-27B-UD-Q4_K_M.gguf" not in text


def test_larger_cached_model_is_used_without_an_active_agent(tmp_path):
    """Without a launch agent the largest complete cached set is still kept,
    so a manually prepared model is not downloaded again."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    models = hermes_home / "models"
    models.mkdir(parents=True)
    for name in ("Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.8-27B-UD-Q4_K_M.gguf"):
        (models / name).write_bytes(b"stub-model-bytes\n")
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.8-27B-UD-Q4_K_M.gguf" in plist.read_text()


def _configured_world(tmp_path, local_llm):
    home, hermes_home, stub_root, env = _world(tmp_path, configured=True)
    config = home / ".mcs" / "config.json"
    cfg = {"runtime_mode": "hermes", "mcs_login_id": "synthetic-login",
           "notify_target": "synthetic-target"}
    if local_llm is not None:
        cfg["local_llm"] = local_llm
    config.write_text(json.dumps(cfg))
    config.chmod(0o600)
    return home, hermes_home, env, config


def test_saved_model_name_follows_the_model_the_server_runs(tmp_path):
    """A switched model is saved once the server runs it, not while a reload waits."""
    home, hermes_home, env, config = _configured_world(tmp_path, {"model": "Qwen3.5-9B"})
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    switched = {**env, "MCS_LOCAL_MODEL": "qwen3.8-27b"}
    r = _run({**switched, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "Qwen3.8-27B-UD-Q4_K_M.gguf" in plist.read_text()
    assert json.loads(config.read_text())["local_llm"] == {"model": "Qwen3.5-9B"}
    # A bootstrapped fixture keeps answering /v1/models; stop it so the deferred
    # reload runs, as the serving request would have finished by now.
    (tmp_path / "stub" / "state" / "llm-serving").unlink()
    r = _run(switched, hermes_home)
    assert r.returncode == 0, r.stderr
    saved = json.loads(config.read_text())
    assert saved["local_llm"] == {"model": "Qwen3.8-27B"}
    assert saved["mcs_login_id"] == "synthetic-login"


@pytest.mark.parametrize("local_llm", [None, {"url": "http://127.0.0.1:8090/v1/chat/completions",
                                              "model": "synthetic-own-model"}],
                         ids=["unset", "own_server"])
def test_unset_or_own_server_model_name_is_kept(tmp_path, local_llm):
    home, hermes_home, env, config = _configured_world(tmp_path, local_llm)
    r = _run({**env, "MCS_LOCAL_MODEL": "qwen3.8-27b"}, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.8-27B-UD-Q4_K_M.gguf" in plist.read_text()
    assert json.loads(config.read_text()).get("local_llm") == local_llm


@pytest.mark.parametrize("semantic", [{"fact_source": "shadow"},
                                      {"fact_source": "legacy", "fact_source_gate": "synthetic-gate"}],
                         ids=["shadow", "gate_kept"])
def test_model_name_bound_to_semantic_evaluation_is_kept(tmp_path, semantic):
    """The name feeds the semantic candidate fingerprint, so a switch never drops an approval."""
    home, hermes_home, env, config = _configured_world(tmp_path, {"model": "Qwen3.5-9B"})
    config.write_text(json.dumps({**json.loads(config.read_text()), "semantic": semantic}))
    r = _run({**env, "MCS_LOCAL_MODEL": "qwen3.8-27b"}, hermes_home)
    assert r.returncode == 0, r.stderr
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    assert "Qwen3.8-27B-UD-Q4_K_M.gguf" in plist.read_text()
    saved = json.loads(config.read_text())
    assert saved["local_llm"] == {"model": "Qwen3.5-9B"}
    assert saved["semantic"] == semantic
    assert "評価をやり直して承認を受けてください" in r.stderr


def test_llama_plist_change_reloads_only_when_not_serving(installed_world):
    """F9/F13: a changed plist is applied when the agent is loaded but
    not serving; a serving one is kept with an exact reload hint."""
    home, hermes_home, stub_root, env = installed_world
    plist = home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist"
    plist.write_text(plist.read_text().replace("49152", "4096"))
    # A successful first bootstrap leaves the fixture serving; clear only that
    # endpoint state so this case exercises a loaded but non-serving agent.
    (stub_root / "state" / "llm-serving").unlink()
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 2
    assert "49152" in plist.read_text()
    plist.write_text(plist.read_text().replace("49152", "4096"))
    r = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "起動設定を更新しました" in r.stderr and "launchctl bootout" in r.stderr
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 2
    # The deferred reload is not forgotten once the plist on disk is current.
    r = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "まだ反映されていません" in r.stderr and "起動設定にも変更はありません" not in r.stdout
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 2
    # The deferred reload case ends with the fixture serving again; make the
    # endpoint stop answering before expecting the bootout/bootstrap path.
    (stub_root / "state" / "llm-serving").unlink()
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 3
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "起動設定にも変更はありません" in r.stdout
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 3


def test_model_download_resumes_from_part(tmp_path):
    """F15: a dropped download keeps .part; the re-run resumes it."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    r1 = _run({**env, "STUB_FAIL_MODEL_ONCE": "1"}, hermes_home)
    assert r1.returncode == 1 and "再開します" in r1.stderr
    part = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf.part"
    assert part.read_text() == "stub-model-"
    r2 = _run(env, hermes_home)
    assert r2.returncode == 0, r2.stderr
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    assert model.read_text() == "stub-model-bytes\n"
    dl = [c for c in _calls(stub_root) if c.startswith("curl") and ".part" in c]
    assert dl and all("-C -" in c and "--retry" in c and "--speed-time" in c for c in dl)
    heads = [c for c in _calls(stub_root) if c.startswith("curl -fsIL")]
    assert heads and all(" -m " in c for c in heads)


@pytest.mark.parametrize("case", ["complete", "mixed", "corrupt", "oversize", "low_space", "symlink", "hardlink"])
def test_fixed_model_resume_checks_each_part_without_head(tmp_path, case):
    """Use two tiny pinned shards with the same real checksum and no override."""
    _, hermes_home, stub, env = _world(tmp_path)
    del env["MCS_MODEL_SHA256"]
    model = "Qwen3.5-9B-Q4_K_M.gguf"
    content = b"stub-model-bytes\n"
    pin = hashlib.sha256(content).hexdigest()
    script = tmp_path / "install.sh"
    for directory in ("mcs", "deployment"):
        (tmp_path / directory).symlink_to(INSTALL.parent / directory, target_is_directory=True)
    text, count = re.subn(
        rf"MODEL_SPECS='({re.escape(model)})\|([^|]+)\|[a-f0-9]{{64}}\|[0-9]+'",
        lambda m: "MODEL_SPECS='" + "\n".join(
            f"{name}|{m[2]}|{pin}|{len(content)}" for name in (model, "second.gguf")) + "'",
        INSTALL.read_text())
    assert count == 1
    script.write_text(text)
    models = hermes_home / "models"
    models.mkdir(parents=True)
    first = models / (model + ".part")
    first.write_bytes(content)
    second = models / "second.gguf.part"
    if case in ("symlink", "hardlink"):
        target = tmp_path / "protected"
        target.write_bytes(b"stub-model-")
        if case == "symlink":
            second.symlink_to(target)
        else:
            os.link(target, second)
    elif case in ("mixed", "low_space"):
        second.write_bytes(b"stub-model-")
    else:
        second.write_bytes({"corrupt": content[::-1], "oversize": content + b"+"}.get(case, content))
    if case in ("complete", "corrupt"):
        env["STUB_CURL_FAIL"] = "huggingface.co"
    if case in ("complete", "low_space"):
        env["STUB_DF_KB"] = str(6 * 1024 * 1024)
    result = _run(env, hermes_home, "--no-plugin", "--no-services", "--no-recovery", script=script)
    calls = [c for c in _calls(stub) if c.startswith("curl") and "huggingface.co" in c]
    assert not any("-fsIL" in c for c in calls)
    if case in ("complete", "corrupt"):
        assert not calls
    downloads = [c for c in calls if "-C -" in c]
    if case == "mixed":
        assert len(downloads) == 1 and "second.gguf.part" in downloads[0]
    else:
        assert not downloads
    if case in ("complete", "mixed"):
        assert result.returncode == 0, result.stdout + result.stderr
        assert (models / model).read_bytes() == (models / "second.gguf").read_bytes() == content
        assert not first.exists() and not second.exists()
    else:
        assert result.returncode == 1, result.stdout + result.stderr
        assert not (models / "second.gguf").exists()
        assert not _bootstraps(stub, "ai.mcs.llamaserver")
        if case == "corrupt":
            assert "モデルの整合性が確認できません" in result.stderr and not second.exists()
        elif case == "oversize":
            assert "固定版の容量を超えています" in result.stderr and second.read_bytes() == content + b"+"
        elif case == "low_space":
            assert "必要容量" in result.stdout and first.exists() and second.read_bytes() == b"stub-model-"
        else:
            assert "リンクや保存先を確認" in result.stderr and target.read_bytes() == b"stub-model-"


def test_model_download_stops_before_filling_the_volume(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    r = _run({**env, "STUB_DF_KB": "1000"}, hermes_home)
    assert r.returncode == 1
    # install-time preflight stops even earlier than the model stage
    assert "必要容量" in r.stdout
    # only read-only HEAD probes (-o /dev/null) ran; no download started
    assert not [c for c in _calls(stub_root)
                if c.startswith("curl") and " -o " in c and "-o /dev/null" not in c]
    assert not (hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf.part").exists()


def test_complete_part_is_not_requested_again(tmp_path):
    """A .part that already holds every byte (cut between transfer and
    rename) is renamed, not re-requested — a range past the end answers
    416 and would fail every re-run."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    models = hermes_home / "models"
    models.mkdir(parents=True)
    part = models / "Qwen3.5-9B-Q4_K_M.gguf.part"
    part.write_text("complete-model")
    r = _run({**env, "STUB_MODEL_SIZE": str(part.stat().st_size),
              "MCS_MODEL_SHA256": hashlib.sha256(b"complete-model").hexdigest()},
             hermes_home)
    assert r.returncode == 0, r.stderr
    assert (models / "Qwen3.5-9B-Q4_K_M.gguf").read_text() == "complete-model"
    assert not [c for c in _calls(stub_root)
                if c.startswith("curl") and "-C -" in c]


def test_dry_run_plans_no_second_llm_when_hermes_manages_it(tmp_path):
    """The plan mirrors stage 4: with a hermes-managed agent present it
    must not announce a model download or a new ai.mcs.llamaserver."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "ai.hermes.llamacpp.plist").write_text("<plist/>")
    r = _run(env, hermes_home, "--dry-run")
    plan = r.stdout[r.stdout.index("=== 導入予定"):]
    assert "Hermes 管理の" in plan and "を保持" in plan
    assert "ai.mcs.llamaserver" not in plan


def test_model_checksum_mismatch_is_fatal(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    r = _run({**env, "MCS_MODEL_SHA256": "0" * 64}, hermes_home)
    assert r.returncode == 1 and "モデルの整合性が確認できません" in r.stderr
    assert not (hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf").exists()


@pytest.mark.parametrize("model_bytes", [b"", b"corrupt-existing-model"])
def test_existing_invalid_model_is_preserved_and_stops_before_llm_publication(tmp_path, model_bytes):
    home, hermes_home, stub_root, env = _world(tmp_path, configured=True)
    models = hermes_home / "models"
    models.mkdir(parents=True)
    model = models / "Qwen3.5-9B-Q4_K_M.gguf"
    model.write_bytes(model_bytes)
    part = model.with_suffix(".gguf.part")
    part.write_bytes(b"prior-part-must-remain")
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / "ai.mcs.llamaserver.plist"
    plist.write_bytes(b"prior-plist-must-remain")
    r = _run(env, hermes_home)
    assert r.returncode == 1 and "既存モデルの整合性が確認できません" in r.stderr
    assert "ファイルは保持しました" in r.stderr
    assert model.read_bytes() == model_bytes
    assert part.read_bytes() == b"prior-part-must-remain"
    assert plist.read_bytes() == b"prior-plist-must-remain"
    assert not plist.with_suffix(".plist.tmp").exists()
    assert not _bootstraps(stub_root, "ai.mcs.llamaserver")
    assert not (home / ".mcs-recovery").exists()
    calls = _calls(stub_root)
    assert not any(c.startswith("curl") and ("huggingface.co" in c or ".part" in c) for c in calls)
    assert not any("mcs_setup.py services" in c for c in calls)


def test_existing_valid_model_is_verified_without_retrieval(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"stub-model-bytes\n")
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "AI モデルは取得済みで、整合性を確認しました" in r.stdout
    assert model.read_bytes() == b"stub-model-bytes\n"
    assert len(_bootstraps(stub_root, "ai.mcs.llamaserver")) == 1
    assert not any(c.startswith("curl") and "huggingface.co" in c for c in _calls(stub_root))


def test_existing_model_hash_override_still_requires_explicit_opt_in(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"stub-model-bytes\n")
    del env["MCS_ALLOW_MODEL_SHA_OVERRIDE"]
    r = _run(env, hermes_home)
    assert r.returncode == 1 and "既存モデルの整合性が確認できません" in r.stderr
    assert "MCS_ALLOW_MODEL_SHA_OVERRIDE=1 がないため無視" in r.stderr
    assert model.read_bytes() == b"stub-model-bytes\n"
    assert not _bootstraps(stub_root, "ai.mcs.llamaserver")


@pytest.mark.parametrize("owner", ["opt-out", "hermes", "external"])
def test_non_mcs_model_ownership_does_not_inspect_or_replace_existing_model(tmp_path, owner):
    home, hermes_home, stub_root, env = _world(tmp_path)
    model = hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"unmanaged-model")
    flags = ()
    if owner == "opt-out":
        flags = ("--no-llm",)
    elif owner == "hermes":
        agents = home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "ai.hermes.llamacpp.plist").write_text("<plist/>")
    else:
        env["STUB_LLM_SERVING"] = "1"
    r = _run(env, hermes_home, *flags)
    assert r.returncode == 0, r.stderr
    assert model.read_bytes() == b"unmanaged-model"
    assert not _bootstraps(stub_root, "ai.mcs.llamaserver")
    assert not (home / "Library" / "LaunchAgents" / "ai.mcs.llamaserver.plist").exists()
    assert not any(c.startswith("curl") and "huggingface.co" in c for c in _calls(stub_root))


@pytest.mark.parametrize("owner", ["hermes", "external"])
def test_reused_ai_does_not_require_bundled_model_space_or_distribution_access(tmp_path, owner):
    """A server stage 4 will reuse is not blocked by requirements for a model it never fetches."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    del env["MCS_MODEL_SHA256"]
    env["STUB_DF_KB"] = str(7 * 1024 * 1024)  # enough for the install, not the bundled GGUF
    env["STUB_CURL_FAIL"] = "huggingface.co"
    if owner == "hermes":
        agents = home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "ai.hermes.llamacpp.plist").write_text("<plist/>")
    else:
        env["STUB_LLM_SERVING"] = "1"
    r = _run(env, hermes_home)
    assert r.returncode == 0, r.stderr
    assert "huggingface.co に接続できません" not in r.stderr
    assert "空きは 7 GB" not in r.stderr


def _run_interactive(env, hermes_home):
    """Run the installer on a pseudo-terminal and stop at its confirmation prompt."""
    master, slave = pty.openpty()
    proc = subprocess.Popen(["sh", str(INSTALL), str(hermes_home)], stdin=slave, stdout=slave, stderr=slave,
                            env=env, close_fds=True)
    os.close(slave)
    out, deadline = b"", time.time() + 20
    try:
        os.write(master, b"2\n")
        while time.time() < deadline:
            ready, _w, _x = select.select([master], [], [], 0.1)
            if ready:
                try:
                    part = os.read(master, 4096)
                except OSError:
                    break
                if not part:
                    break
                out += part
            if proc.poll() is not None and not ready:
                break
        if proc.poll() is None:
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise AssertionError("interactive install did not reach its confirmation prompt:\n" + out.decode(errors="replace"))
        return proc.returncode, out.decode(errors="replace")
    finally:
        os.close(master)


@pytest.mark.parametrize(("serving", "expected"), [(True, False), (False, True)])
def test_confirmation_download_notice_follows_the_same_reuse_decision(tmp_path, serving, expected):
    """The interactive confirmation announces a download only when stage 4 will perform one."""
    _home, hermes_home, _stub_root, env = _world(tmp_path)
    del env["MCS_MODEL_SHA256"]
    if serving:
        env["STUB_LLM_SERVING"] = "1"
    returncode, out = _run_interactive(env, hermes_home)
    assert "選択 [1・推奨 / 2 / 0・中止]:" in out
    assert returncode == 130
    assert ("AI の取得は" in out) is expected


def test_fresh_install_disk_check_creates_model_dir_in_production_mode(tmp_path):
    """Production mode (no hash override) must pass the whole-model disk check
    on a clean machine where the models directory does not exist yet; the run
    then fails at hash verification of the synthetic bytes, not before."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    del env["MCS_MODEL_SHA256"]
    assert not (hermes_home / "models").exists()
    r = _run(env, hermes_home)
    assert r.returncode == 1
    assert "空き容量を確認できません" not in r.stderr
    assert "空き容量が不足" not in r.stderr
    assert "モデルの整合性が確認できません" in r.stderr


def test_model_download_is_pinned_and_verified_by_default(tmp_path):
    """The GGUF comes from a fixed revision and is checked against its
    published sha256 even when MCS_MODEL_SHA256 is not set."""
    text = INSTALL.read_text()
    pinned = re.findall(
        r"(?:^|\n|')([^\s'\n]+\.gguf)\|(https://huggingface\.co/[^|\n]+/resolve/[0-9a-f]{40}/[^|\n]+\.gguf)\|([0-9a-f]{64})\|([0-9]+)",
        text)
    assert len(pinned) == 22
    assert all(len(entry[2]) == 64 and int(entry[3]) > 0 for entry in pinned)
    home, hermes_home, stub_root, env = _world(tmp_path)
    del env["MCS_MODEL_SHA256"]
    r = _run(env, hermes_home)
    assert r.returncode == 1 and "モデルの整合性が確認できません" in r.stderr
    assert not (hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf").exists()


def test_model_checksum_env_needs_the_explicit_override_flag(tmp_path):
    """MCS_MODEL_SHA256 alone must not replace the pin: without
    MCS_ALLOW_MODEL_SHA_OVERRIDE=1 the stub bytes fail the pinned check."""
    home, hermes_home, stub_root, env = _world(tmp_path)
    del env["MCS_ALLOW_MODEL_SHA_OVERRIDE"]
    r = _run(env, hermes_home)
    assert r.returncode == 1 and "モデルの整合性が確認できません" in r.stderr
    assert "MCS_ALLOW_MODEL_SHA_OVERRIDE=1 がないため無視" in r.stderr
    assert not (hermes_home / "models" / "Qwen3.5-9B-Q4_K_M.gguf").exists()


def test_reload_pending_never_truncates_existing_or_linked_files(installed_world, tmp_path):
    import os

    home, hermes_home, _stub_root, env = installed_world
    plist = home / "Library/LaunchAgents/ai.mcs.llamaserver.plist"
    pending = home / ".mcs/data/.llama-reload-pending"

    # An existing owned single-link marker is preserved without truncating its bytes.
    pending.write_bytes(b"keep-existing-sentinel")
    pending.chmod(0o600)
    r = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r.returncode == 0, r.stderr
    assert pending.read_bytes() == b"keep-existing-sentinel"
    assert "まだ反映されていません" in r.stderr
    assert "毎日の定期再起動が、処理の無いときに" in r.stderr

    # A symlink or multi-link file is never truncated or overwritten; warning is emitted.
    pending.unlink()
    outside = tmp_path / "outside-target"
    outside.write_bytes(b"outside-sentinel")
    outside.chmod(0o600)
    pending.symlink_to(outside)
    plist.write_text(plist.read_text().replace("49152", "4096"))
    r_sym = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r_sym.returncode == 0, r_sym.stderr
    assert outside.read_bytes() == b"outside-sentinel"
    assert pending.is_symlink()
    assert "再起動待ちの記録を保存できません" in r_sym.stderr
    # without a trusted marker the daily restart keeps the old definition
    assert "毎日の定期再起動が" not in r_sym.stderr

    pending.unlink()
    hard_src = tmp_path / "hard-target"
    hard_src.write_bytes(b"hardlink-sentinel")
    hard_src.chmod(0o600)
    os.link(hard_src, pending)
    plist.write_text(plist.read_text().replace("49152", "4096"))
    r_hard = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r_hard.returncode == 0, r_hard.stderr
    assert hard_src.read_bytes() == b"hardlink-sentinel"
    assert "再起動待ちの記録を保存できません" in r_hard.stderr


def test_deferred_model_change_is_left_to_the_installer(installed_world):
    """The daily idle restart never loads a plist that serves another model, so
    the deferral does not promise it and asks for an installer rerun instead."""
    home, hermes_home, _stub_root, env = installed_world
    plist = home / "Library/LaunchAgents/ai.mcs.llamaserver.plist"
    plist.write_text(plist.read_text().replace("49152", "4096"))
    r = _run({**env, "STUB_LLM_SERVING": "1",
              "STUB_LLM_SERVE_RESPONSE": '{"data":[{"id":"synthetic-previous-model"}]}'},
             hermes_home)
    assert r.returncode == 0, r.stderr
    assert "起動設定を更新しましたが、稼働中の処理は保持しました" in r.stderr
    assert "AI モデルが変わるため、毎日の定期再起動では反映しません" in r.stderr
    assert "毎日の定期再起動が、処理の無いときに" not in r.stderr
    assert (home / ".mcs/data/.llama-reload-pending").exists()


def test_deferred_reload_command_waits_for_the_unload_before_bootstrap(installed_world, tmp_path):
    """The printed manual reload must not bootstrap while launchd is still
    unloading the old job: that bootstrap is rejected (5: Input/output error)
    and leaves the AI server unloaded until the next daily restart."""
    home, hermes_home, _stub_root, env = installed_world
    plist = home / "Library/LaunchAgents/ai.mcs.llamaserver.plist"
    pending = home / ".mcs/data/.llama-reload-pending"
    plist.write_text(plist.read_text().replace("49152", "4096"))
    r = _run({**env, "STUB_LLM_SERVING": "1"}, hermes_home)
    assert r.returncode == 0, r.stderr
    assert pending.exists()
    commands = [line.split("注意:", 1)[1].strip() for line in r.stderr.splitlines()
                if "launchctl bootout gui/" in line]
    assert len(commands) == 1, r.stderr

    # launchd keeps the job listed for a few polls after bootout returns.
    stub_bin = tmp_path / "manual-bin"
    stub_bin.mkdir()
    state = tmp_path / "manual-state"
    state.mkdir()
    log = tmp_path / "manual.log"
    (stub_bin / "launchctl").write_text(f"""#!/bin/sh
echo "launchctl $1" >> '{log}'
case "$1" in
  bootout) echo 2 > '{state}/unloading'; exit 0 ;;
  print)
    left="$(cat '{state}/unloading' 2>/dev/null || echo 0)"
    [ "$left" -gt 0 ] || exit 113
    echo $((left - 1)) > '{state}/unloading'; exit 0 ;;
  bootstrap)
    left="$(cat '{state}/unloading' 2>/dev/null || echo 0)"
    if [ "$left" -gt 0 ]; then echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; fi
    exit 0 ;;
esac
exit 0
""")
    (stub_bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for name in ("launchctl", "sleep"):
        (stub_bin / name).chmod(0o755)
    manual = subprocess.run(["/bin/sh", "-c", commands[0]], capture_output=True, text=True,
                            env={"PATH": f"{stub_bin}:/usr/bin:/bin", "HOME": str(home)},
                            timeout=30)
    assert manual.returncode == 0, manual.stderr
    calls = log.read_text().split()[1::2]
    assert calls[0] == "bootout" and calls[-1] == "bootstrap"
    assert calls.count("print") == 3
    assert not pending.exists()


def test_model_resume_uses_only_final_http_content_length_and_never_overestimates_space(tmp_path):
    home, hermes_home, stub_root, env = _world(tmp_path)
    models = hermes_home / "models"
    models.mkdir(parents=True)
    part = models / "Qwen3.5-9B-Q4_K_M.gguf.part"
    part.write_bytes(b"p" * 2048)

    # Redirect has Content-Length: 120, final 200 has none -> falls back to 6 GiB + 1 GiB.
    # 6800000 KiB passes the preflight baseline but not the runtime budget, so the
    # runtime must stop before starting curl -o.
    redirect_missing_final = (
        "HTTP/1.1 302 Found\\r\\nContent-Length: 120\\r\\n\\r\\n"
        "HTTP/2 200\\r\\nServer: synthetic\\r\\n\\r\\n"
    )
    r_missing = _run({**env, "STUB_DF_KB": "6800000",
                      "STUB_MODEL_HEAD_RAW": redirect_missing_final},
                     hermes_home, "--no-brew", "--no-plugin", "--no-services", "--no-recovery")
    assert r_missing.returncode == 1
    assert "空き容量が不足" in r_missing.stderr
    assert part.read_bytes() == b"p" * 2048

    # Final 200 Content-Length smaller than .part (512 < 2048) -> must not go negative.
    smaller_final = "HTTP/2 200\\r\\nContent-Length: 512\\r\\n\\r\\n"
    r_smaller = _run({**env, "STUB_DF_KB": "6800000",
                      "STUB_MODEL_HEAD_RAW": smaller_final},
                     hermes_home, "--no-brew", "--no-plugin", "--no-services", "--no-recovery")
    assert r_smaller.returncode == 1
    assert "空き容量が不足" in r_smaller.stderr
    assert part.read_bytes() == b"p" * 2048

    # Redirect (Content-Length: 120) followed by final 200 with exact complete length -> adopts final.
    exact_final = (
        "HTTP/1.1 302 Found\\r\\nContent-Length: 120\\r\\n\\r\\n"
        f"HTTP/2 200\\r\\nContent-Length: {part.stat().st_size}\\r\\n\\r\\n"
    )
    r_ok = _run({**env, "STUB_DF_KB": "6800000",
                 "STUB_MODEL_HEAD_RAW": exact_final,
                 "MCS_MODEL_SHA256": hashlib.sha256(b"p" * 2048).hexdigest()},
                hermes_home, "--no-brew", "--no-plugin", "--no-services", "--no-recovery")
    assert r_ok.returncode == 0, r_ok.stderr
    assert (models / "Qwen3.5-9B-Q4_K_M.gguf").read_bytes() == b"p" * 2048
