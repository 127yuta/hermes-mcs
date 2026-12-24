"""固定した合成台本だけを読み上げ、実機測定中だけ音声と時刻表を保持する。"""

import argparse
import hashlib
import itertools
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401

from homecare_inference_contract import VISIT_SCRIPT

_SCRIPT = Path(__file__).resolve().parents[3] / "evaluation/homecare_visit_conversation_cases.json"
_SAY = "/usr/bin/say"
_RATE = 16000
_SPEED = 180
_PAUSE = _RATE // 2
_LIMIT = 500 * 1024**2
_CLIP_LIMIT = 1024**2


def _cases():
    raw = _SCRIPT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != VISIT_SCRIPT:
        raise ValueError("invalid_fields")
    return json.loads(raw)["cases"]


def _voices(names):
    listing = subprocess.check_output([_SAY, "-v", "?"], text=True, timeout=15)
    installed = set(re.findall(r"^(.+?)\s+ja_JP\s", listing, re.M))
    if len(set(names)) != 2 or not set(names) <= installed:
        raise ValueError("invalid_fields")
    return dict(zip(("薬剤師", "本人", "家族"), (*names, names[1])))


def _clip(path, voice, text):
    import resource

    def limit_size():
        resource.setrlimit(resource.RLIMIT_FSIZE, (_CLIP_LIMIT, _CLIP_LIMIT))

    try:
        subprocess.run([_SAY, "-v", voice, "-r", str(_SPEED), "-o", str(path),
                        "--file-format=WAVE", "--data-format=LEI16@16000", "--channels=1", text],
                       check=True, timeout=30, preexec_fn=limit_size)
        with wave.open(str(path)) as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, _RATE):
                raise ValueError("invalid_fields")
            frames = stream.readframes(stream.getnframes())
            if not frames or len(frames) != stream.getnframes() * 2:
                raise ValueError("invalid_fields")
            return frames
    finally:
        path.unlink(missing_ok=True)


def _turns(case, voices, render):
    for speaker, text in case["material"]["script"]:
        pcm = render(voices[speaker], text) if text else b""
        yield pcm, _PAUSE if text else 5 * _RATE


def visits(names):
    """承認用は台本を一巡し、訪問ごとの音声と各発言の実際の開始位置を渡す。"""
    voices = _voices(names)
    with tempfile.TemporaryDirectory(prefix="visit-bench-", dir="/private/tmp") as folder:
        def render(voice, text):
            return _clip(Path(folder) / "turn.wav", voice, text)

        for case in _cases():
            pcm, starts = bytearray(), []
            for clip, gap in _turns(case, voices, render):
                starts.append(len(pcm) // 2)
                pcm.extend(clip)
                pcm.extend(bytes(gap * 2))
            yield case["id"], bytes(pcm), starts


def _assemble(out, cases, voices, render):
    timeline = []
    for visit, case in enumerate(itertools.cycle(cases)):
        for index, (pcm, gap) in enumerate(_turns(case, voices, render)):
            start = out.tell()
            end = start + len(pcm) // 2 + gap
            # 留めておく余白は WAV ヘッダーと作成途中の1区間の分。
            if end * 2 + 44 + _CLIP_LIMIT > _LIMIT:
                raise ValueError("invalid_fields")
            out.writeframesraw(pcm)
            out.writeframesraw(bytes(gap * 2))
            timeline.append({"visit": visit, "case": case["id"], "turn": index,
                             "start": start, "speech_end": end - gap, "end": end})
        if out.tell() >= 1800 * _RATE:
            break
    return timeline


def _build(folder, voices):
    cases = _cases()
    audio = folder / "visits.wav"
    with wave.open(str(audio), "wb") as out:
        out.setparams((1, 2, _RATE, 0, "NONE", ""))
        timeline = _assemble(out, cases, voices,
                             lambda voice, text: _clip(folder / "turn.wav", voice, text))
    with audio.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {"script_sha256": VISIT_SCRIPT, "wav_sha256": digest, "os": platform.mac_ver()[0],
              "engine_sha256": hashlib.sha256(Path(_SAY).read_bytes()).hexdigest(),
              "voices": voices, "speed": _SPEED, "rate": _RATE, "pause_frames": _PAUSE,
              "silence_frames": 5 * _RATE, "timeline": timeline}
    encoded = json.dumps(report, ensure_ascii=False).encode()
    if audio.stat().st_size + len(encoded) > _LIMIT:
        raise ValueError("invalid_fields")
    (folder / "manifest.json").write_bytes(encoded)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voices", nargs=2, required=True, metavar=("STAFF", "PATIENT"))
    args = parser.parse_args()
    voices = _voices(args.voices)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="visit-bench-", dir="/private/tmp") as folder:
        _build(Path(folder), voices)
        print(folder)
        input("測定を終えて集計を控えたら、Enter で音声と時刻表を削除します。")


if __name__ == "__main__":
    main()
