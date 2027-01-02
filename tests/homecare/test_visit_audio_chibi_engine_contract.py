"""実行物の検査スクリプトのうち、実行物を使わない部分を確かめる。"""
import importlib.util
from pathlib import Path

import homecare_audio_isolation as isolation
import homecare_audio_registry as audio_registry
import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/audio"


def _script(name="check_chibi_engine"):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_match_ratio_counts_characters_and_ignores_punctuation_and_width():
    check = _script()
    assert check.match_ratio("血圧の薬を１錠。", "血圧の 薬を1錠") == 1.0
    assert check.match_ratio("あいうえお", "あいうえか") == pytest.approx(0.8)
    assert check.match_ratio("あいうえお", "") == 0.0
    assert check.match_ratio("あい", "かきくけこ") == 0.0
    with pytest.raises(ValueError):
        check.match_ratio("。、 ", "あ")


def test_placed_artifacts_pass_the_isolation_verification(tmp_path):
    check = _script()
    root = tmp_path.resolve()
    engine = root / "built-engine"
    model = root / "built-model"
    engine.write_bytes(b"synthetic engine")
    model.write_bytes(b"synthetic model")

    manifest = check.place_artifacts(root, engine, model)
    placed_engine, placed_model = isolation.verify_stage_artifact(
        root / "data/homecare_transcription", "asr", manifest)

    assert placed_engine.read_bytes() == b"synthetic engine"
    assert placed_model.read_bytes() == b"synthetic model"
    assert placed_engine.stat().st_mode & 0o100


def test_synthetic_registry_is_an_available_candidate_for_the_production_path(tmp_path):
    check = _script()
    root = tmp_path.resolve()
    engine = root / "built-engine"
    model = root / "built-model"
    engine.write_bytes(b"synthetic engine")
    model.write_bytes(b"synthetic model")

    check.write_registry(root, engine, model)
    candidate = check.registered_candidate(root, macos_version="15.0", arch="arm64")

    assert audio_registry.stage_engine(candidate.artifacts, "asr").relpath == "asr_engine"
    assert [a.role for a in candidate.artifacts if not a.executable] == ["asr_weights"]


def test_sandbox_variants_keep_only_the_rules_that_are_needed(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    variants = _script("sandbox_variants")

    def passes(names):
        return {"b", "d"} <= set(names)

    assert variants.find_minimum([("a",), ("a", "b", "c", "d")], passes) == ("b", "d")
    assert variants.find_minimum([("a", "b")], passes) is None
    assert variants.narrowed(("root", "cryptex_read"), lambda names: "preboot_os" in names) == ("root", "preboot_os")
    assert variants.narrowed(("cryptex_map",), lambda names: False) == ("cryptex_map",)
    assert variants.classify(-6, "", False) == "signal_6"
    assert variants.classify(65, "sandbox-exec: unbound variable", False) == "profile_error"
    assert variants.classify(71, "sandbox-exec: execvp() of 'x' failed: Operation not permitted", False) == "failed"
