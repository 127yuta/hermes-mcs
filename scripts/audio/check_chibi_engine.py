#!/usr/bin/env python3
"""認識の実行物を、録音の隔離の文面（stage_command）と実行経路（run_stage）のまま動かして確かめる。

GitHub の macOS ランナー用。合成の音声と公開されたモデルだけを使う。隔離の文面は変えない。
失敗したときだけ、原因を分けるために同じ入力で再実行し、stderr と終了コードを出す。
"""
import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401
import homecare_audio_isolation as isolation  # noqa: E402

STAGE = "asr"
# 本番のヘッダーが渡す言語と計算装置。実行物の任意の指定（thresholds）は付けず、上流の既定で動かす。
SETTINGS = {"language": isolation.LANGUAGE, "device_policy": "cpu"}
TIMEOUT_SECONDS = 600


def normalize_text(text: str) -> str:
    """句読点・空白・全角半角の違いを除き、文字と数字だけを残す。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c)[0] in "LMN")


def match_ratio(expected: str, actual: str) -> float:
    """期待する文に対する文字単位の一致率。1 から編集距離の割合を引き、0 を下限にする。"""
    wanted, got = normalize_text(expected), normalize_text(actual)
    if not wanted:
        raise ValueError("expected text has no letters")
    previous = list(range(len(got) + 1))
    for i, a in enumerate(wanted, 1):
        current = [i]
        for j, b in enumerate(got, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = current
    return max(0.0, 1.0 - previous[-1] / len(wanted))


def place_artifacts(root: Path, engine: Path, model: Path) -> dict[str, str]:
    """隔離が照合する場所・権限で実行物とモデルを置き、SHA-256 の manifest を返す。"""
    folder = root / "data/homecare_transcription"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    manifest = {}
    for role, source, mode in (("engine", engine, 0o500), ("model", model, 0o400)):
        target = folder / f"{STAGE}_{role}"
        shutil.copyfile(source, target)
        target.chmod(mode)
        with target.open("rb") as stream:
            manifest[role] = hashlib.file_digest(stream, "sha256").hexdigest()
    return manifest


def tone(samples: int) -> bytes:
    """無音でない合成の矩形波（200 Hz）。"""
    period = (3000).to_bytes(2, "little", signed=True) * 40 + (-3000).to_bytes(2, "little", signed=True) * 40
    return (period * (samples // 80 + 1))[:samples * isolation.SAMPLE_BYTES]


def read_wav(path: Path) -> bytes:
    """16 kHz・モノラル・16 ビットの WAV から生の音声を読む。"""
    with wave.open(str(path), "rb") as stream:
        form = (stream.getframerate(), stream.getnchannels(), stream.getsampwidth())
        if form != (isolation.SAMPLE_RATE, 1, isolation.SAMPLE_BYTES):
            raise ValueError(f"unexpected WAV format (rate, channels, width): {form}")
        pcm = stream.readframes(stream.getnframes())
    if len(pcm) < isolation.SAMPLE_RATE // 2 * isolation.SAMPLE_BYTES or not any(pcm):
        raise ValueError("the WAV is shorter than 0.5 s or silent")
    return pcm


def _note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def diagnose(argv: list[str], stdin: bytes) -> None:
    """失敗の原因を分ける。run_stage は stderr を捨てるので、同じ入力で起動し直して表示する。"""
    # argv は [sandbox-exec, -p, 文面, 実行物, モデル, 引数...]。4番目からは隔離なしの直接実行になる。
    for label, command in (("同じ隔離で再実行", argv), ("隔離なしの対照実行（合否に使わない）", argv[3:])):
        _note(f"--- {label}")
        try:
            done = subprocess.run(command, input=stdin, capture_output=True, cwd="/", env={},
                                  timeout=TIMEOUT_SECONDS, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            _note(f"起動できません: {exc!r}")
            continue
        _note(f"returncode={done.returncode}（負の値は信号）")
        _note("stderr:\n" + done.stderr[-4000:].decode("utf-8", "replace"))
        _note("stdout（先頭）:\n" + done.stdout[:2000].decode("utf-8", "replace"))
    _note("--- otool -L")
    linked = subprocess.run(["/usr/bin/otool", "-L", argv[3]], capture_output=True, text=True, check=False)
    _note(linked.stdout + linked.stderr)


def run(engine: Path, model: Path, pcm: bytes) -> tuple[list[dict] | None, dict]:
    """一時フォルダーに置いた実行物を1回動かす。失敗したら診断を出して行を None にする。"""
    total = len(pcm) // isolation.SAMPLE_BYTES
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        argv = isolation.stage_command(root, STAGE, place_artifacts(root, engine, model))
        _note("sandbox profile: " + argv[2])
        started = time.monotonic()
        try:
            # 0件も同じ検査を通してから、呼び出し元で扱いを決める。
            rows, _ = isolation.run_stage(
                STAGE, pcm, total, argv, deadline=started + TIMEOUT_SECONDS, current=lambda: True,
                launch_guard=nullcontext, settings=SETTINGS, allow_empty=True,
            )
        except (isolation.AudioIsolationError, isolation.AudioStageTimeout, ValueError) as exc:
            _note(f"run_stage failed: {type(exc).__name__}: {exc}")
            diagnose(argv, isolation.encode_stage_header(STAGE, total, SETTINGS) + pcm)
            rows = None
        elapsed = time.monotonic() - started
    seconds = total / isolation.SAMPLE_RATE
    return rows, {
        "audio_seconds": round(seconds, 3),
        "elapsed_seconds": round(elapsed, 3),
        "realtime_factor": round(elapsed / seconds, 4),
        "peak_child_rss_bytes": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
    }


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stage", required=True, choices=("trivial", "chibi"))
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--model", type=Path, help="chibi のときの GGUF")
    parser.add_argument("--wav", type=Path, help="chibi のときの 16 kHz モノラルの合成音声")
    parser.add_argument("--expect-text")
    parser.add_argument("--min-match", type=float, default=0.7)
    parser.add_argument("--allow-empty", action="store_true", help="認識結果が0件でも失敗にしない")
    options = parser.parse_args(args)

    if options.stage == "trivial":
        pcm = tone(isolation.SAMPLE_RATE)
        with tempfile.NamedTemporaryFile() as dummy:
            dummy.write(b"synthetic")
            dummy.flush()
            rows, report = run(options.engine, Path(dummy.name), pcm)
        expected = [{"n": 0, "start_sample": 0, "end_sample": isolation.SAMPLE_RATE, "text": "合成"}]
        problem = None if rows == expected else "段1の出力が期待と違います"
    else:
        if options.model is None or options.wav is None:
            parser.error("--stage chibi needs --model and --wav")
        rows, report = run(options.engine, options.model, read_wav(options.wav))
        problem = None
        if not rows and not options.allow_empty:
            problem = "認識結果が空です"
        if options.expect_text and rows is not None:
            ratio = match_ratio(options.expect_text, "".join(row["text"] for row in rows))
            report["match_ratio"] = round(ratio, 4)
            report["min_match"] = options.min_match
            if ratio < options.min_match:
                problem = "認識した文字の一致率がしきい値未満です"
    if rows is None:
        problem = "実行に失敗しました"
    print(json.dumps({"stage": options.stage, "ok": problem is None, "problem": problem, **report, "rows": rows},
                     ensure_ascii=False, indent=2))
    return 0 if problem is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
