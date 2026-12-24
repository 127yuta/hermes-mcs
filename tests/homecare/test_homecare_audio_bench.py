"""読み上げや実機を使わずに、音声の作成条件と破棄を検査する。"""

import sys
from pathlib import Path

import pytest

import homecare_audio_bench as bench


def test_fixed_script(monkeypatch, tmp_path):
    assert len(bench._cases()) >= 60
    changed = tmp_path / "changed"
    changed.write_bytes(b"{}")
    monkeypatch.setattr(bench, "_SCRIPT", changed)
    with pytest.raises(ValueError):
        bench._cases()


def test_voice_selection(monkeypatch):
    monkeypatch.setattr(bench.subprocess, "check_output", lambda *a, **kw: "V1  ja_JP #\nV2  ja_JP #\n")
    assert bench._voices(["V1", "V2"]) == {"薬剤師": "V1", "本人": "V2", "家族": "V2"}
    for names in (["V1", "V1"], ["V1", "V3"]):
        with pytest.raises(ValueError):
            bench._voices(names)


class FrameCounter:
    frames = 0

    def tell(self):
        return self.frames

    def writeframesraw(self, data):
        self.frames += len(data) // 2


def test_complete_visits_and_limit(monkeypatch):
    voices = {"本人": "V2"}
    cases = [{"id": "stub", "material": {"script": [["本人", "合成"], ["無音", ""]]}}]
    monkeypatch.setattr(bench, "_RATE", 2)
    monkeypatch.setattr(bench, "_PAUSE", 1)
    out = FrameCounter()
    timeline = bench._assemble(out, cases, voices, lambda *_: bytes(4))
    assert 3600 <= out.frames < 3613
    assert timeline[0] == dict(visit=0, case="stub", turn=0, start=0, speech_end=2, end=3)
    assert timeline[1] == dict(visit=0, case="stub", turn=1, start=3, speech_end=3, end=13)
    assert timeline[-1]["turn"] == 1
    monkeypatch.setattr(bench, "_LIMIT", bench._CLIP_LIMIT + 44)
    with pytest.raises(ValueError):
        bench._assemble(FrameCounter(), cases, voices, lambda *_: bytes(4))


@pytest.mark.parametrize("failure", [False, True])
def test_private_cleanup(monkeypatch, tmp_path, failure):
    folders = []

    def build(folder, voices):
        folders.append(folder)
        assert folder.stat().st_mode & 0o777 == 0o700
        (folder / "manifest.json").touch()
        if failure:
            raise OSError

    create = bench.tempfile.TemporaryDirectory
    monkeypatch.setattr(bench.tempfile, "TemporaryDirectory", lambda **kw: create(dir=tmp_path))
    monkeypatch.setattr(bench, "_build", build)
    monkeypatch.setattr(bench, "_voices", lambda names: {})
    monkeypatch.setattr(bench.os, "umask", lambda mask: None)
    monkeypatch.setattr(sys, "argv", ["bench", "--voices", "V1", "V2"])
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    if failure:
        with pytest.raises(OSError):
            bench.main()
    else:
        bench.main()
    assert len(folders) == 1 and not Path(folders[0]).exists()


def test_approval_audio_uses_actual_turn_lengths_and_silence(tmp_path, monkeypatch):
    create = bench.tempfile.TemporaryDirectory
    monkeypatch.setattr(bench.tempfile, "TemporaryDirectory", lambda **kw: create(dir=tmp_path))
    monkeypatch.setattr(bench, "_cases", lambda: [
        {"id": "stub", "material": {"script": [["本人", "合成"], ["無音", ""], ["薬剤師", "回答"]]}}])
    monkeypatch.setattr(bench, "_voices", lambda names: {"本人": "V1", "薬剤師": "V2"})
    monkeypatch.setattr(bench, "_RATE", 2)
    monkeypatch.setattr(bench, "_PAUSE", 1)
    monkeypatch.setattr(bench, "_clip", lambda path, voice, text: bytes(4 if voice == "V1" else 6))
    assert list(bench.visits(["V1", "V2"])) == [("stub", bytes(34), [0, 3, 13])]
    assert not list(tmp_path.iterdir())
