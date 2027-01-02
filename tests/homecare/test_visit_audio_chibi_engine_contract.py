"""実行物の検査スクリプトのうち、実行物を使わない部分を確かめる。"""
import contextlib
import importlib.util
from pathlib import Path

import homecare_audio_isolation as isolation
import homecare_audio_registry as audio_registry
import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/audio"


@pytest.fixture(autouse=True)
def _script_imports(monkeypatch):
    # スクリプトは同じフォルダーの部品を読み込む。
    monkeypatch.syspath_prepend(str(SCRIPTS))


def _script(name="check_chibi_engine"):
    spec = importlib.util.spec_from_file_location(
        name, SCRIPTS / f"{name}.py")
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


@pytest.mark.parametrize(("inside", "passes"), [
    ([0, 1, 0], True),   # 許したものは読め、拒否すべきものは EPERM
    ([0, 0, 0], False),  # 外のファイルが読めた
    ([0, 2, 0], False),  # 拒否ではなく、対象が無いだけの失敗
    ([1, 1, 0], False),  # 許したはずの "/" が読めない
])
def test_boundary_counts_only_a_refusal_as_denied(tmp_path, monkeypatch, inside, passes):
    boundary = _script("sandbox_boundary")
    targets = [("list", "/", "root", True), ("read", "/etc/passwd", "passwd", False),
               ("list", "/", "again", True)]

    @contextlib.contextmanager
    def fixed(base, workdir, readonly):
        yield targets

    answers = iter(([0, 0, 0], inside))
    monkeypatch.setattr(boundary, "_targets", fixed)
    monkeypatch.setattr(boundary, "_attempt", lambda argv, targets, env: next(answers))

    assert boundary.check(["sandbox-exec", "-p", "profile", "engine"], {}, tmp_path)["ok"] is passes
