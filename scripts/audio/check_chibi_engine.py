#!/usr/bin/env python3
"""認識の実行物を、録音の隔離の下で本番と同じ経路を通して確かめる。

合否は本番の経路（構成台帳 → run_candidate_stage）で決める。より厳しい旧来の文面（stage_command）の
結果は参考として別に出す。GitHub の macOS ランナー用で、合成の音声と公開されたモデルだけを使う。
段1・段3の隔離の文面は変えない。失敗したときは、原因を分けるための再実行で stderr と終了コードを出す。
計測だけは、sandbox_variants.py が見つけた追加の規則を本番の文面の後ろに足して動かせる。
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
import homecare_audio_pipeline as audio_pipeline  # noqa: E402
import homecare_audio_probe as audio_probe  # noqa: E402
import homecare_audio_registry as audio_registry  # noqa: E402

STAGE = "asr"
TIMEOUT_SECONDS = 600
GENERATION = "engine-check"
# 構成台帳に chibi の認識方式はまだ無い。専用の分割経路を持たない方式名を代わりに書く。
# 任意の指定（thresholds）は付けず、上流の既定で動かす。
REGISTRY_ASR = {"method": "whisper_cpp", "runtime_version": "speech-cpp-0.21.0", "quantization": "f16"}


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


def _install(source: Path, target: Path, mode: int) -> tuple[int, str]:
    """実行物かモデルを所有者だけの権限で置き、大きさと SHA-256 を返す。"""
    shutil.copyfile(source, target)
    target.chmod(mode)
    with target.open("rb") as stream:
        return target.stat().st_size, hashlib.file_digest(stream, "sha256").hexdigest()


def place_artifacts(root: Path, engine: Path, model: Path) -> dict[str, str]:
    """stage_command が照合する場所・権限で実行物とモデルを置き、SHA-256 の manifest を返す。"""
    folder = root / "data/homecare_transcription"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    return {role: _install(source, folder / f"{STAGE}_{role}", mode)[1]
            for role, source, mode in (("engine", engine, 0o500), ("model", model, 0o400))}


def write_registry(root: Path, engine: Path, model: Path, engine_name: str = "asr_engine") -> None:
    """本番の経路が読む構成台帳と世代フォルダーを、合成の 1 件だけで作る。"""
    folder = root / audio_registry.V2_GENERATIONS_REL / GENERATION
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    artifacts = []
    for role, name, source, mode in (("asr_engine", engine_name, engine, 0o500),
                                     ("asr_weights", "model.gguf", model, 0o400)):
        size, digest = _install(source, folder / name, mode)
        artifacts.append({"role": role, "relpath": name, "size": size, "sha256": digest,
                          "executable": role == "asr_engine"})
    entry = {
        "entry_id": GENERATION, "display_name": "synthetic engine check", "generation_id": GENERATION,
        "asr": REGISTRY_ASR, "merge_rule": {"rule": "asr_only", "version": "1.0"}, "device_policy": "cpu",
        "artifacts": artifacts,
    }
    registry = root / audio_registry.V2_REGISTRY_REL
    registry.write_text(json.dumps({"version": audio_registry.REGISTRY_VERSION, "candidates": [entry]}),
                        encoding="utf-8")
    registry.chmod(0o600)


def registered_candidate(root: Path, **platform: str) -> audio_registry.AudioCandidate:
    """合成の台帳を本番の検査で読み、使える 1 件を返す。"""
    inspection = audio_registry.inspect(root, **platform)
    if not inspection.candidates:
        raise ValueError(f"synthetic registry has no candidate: {inspection.reason}")
    candidate = inspection.candidates[0]
    if candidate.status != audio_registry.STATUS_AVAILABLE:
        raise ValueError(f"synthetic candidate is unavailable: {candidate.reasons}")
    return candidate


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


def observe(root: Path, candidate: audio_registry.AudioCandidate, stdin: bytes, rules: str | None = "",
            timeout: float = TIMEOUT_SECONDS) -> tuple[list[str], subprocess.CompletedProcess, int]:
    """本番と同じ文面・環境・作業領域で直接起動し、作業領域に残ったもの・終了の様子・PID を返す。

    run_stage は子の stderr を捨て、作業領域を終了時に消すので、確認にはこの起動を使う。
    rules は本番の文面の後ろに足す規則で、None なら隔離なしで起動する。
    """
    workdir = Path(tempfile.mkdtemp(prefix="observe_", dir=root))
    argv = audio_pipeline._generation_stage_command(root, STAGE, candidate)(workdir)
    # argv は [sandbox-exec, -p, 文面, 実行物, モデル, 引数...]。
    argv = argv[3:] if rules is None else [*argv[:2], argv[2] + rules, *argv[3:]]
    # sandbox-exec は実行物に入れ替わるので、この PID が拒否の記録に出る PID になる。
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd="/", env=audio_probe.sandbox_env(workdir)) as process:
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
    leftovers = sorted(str(path.relative_to(workdir)) for path in workdir.rglob("*"))
    return leftovers, subprocess.CompletedProcess(argv, process.returncode, stdout, stderr), process.pid


def _show(label: str, done: subprocess.CompletedProcess) -> None:
    _note(f"--- {label}: returncode={done.returncode}（負の値は信号）")
    _note("stderr:\n" + done.stderr[-4000:].decode("utf-8", "replace"))
    _note("stdout（先頭）:\n" + done.stdout[:2000].decode("utf-8", "replace"))


def diagnose(argv: list[str], stdin: bytes, done: subprocess.CompletedProcess | None = None) -> None:
    """失敗の原因を分ける。同じ文面で起動し直した結果と、隔離なしの対照を表示する。"""
    # argv は [sandbox-exec, -p, 文面, 実行物, モデル, 引数...]。4番目からは隔離なしの直接実行になる。
    runs = [("隔離なしの対照実行（合否に使わない）", argv[3:])]
    if done is None:
        runs.insert(0, ("同じ隔離で再実行", argv))
    else:
        _show("同じ隔離で再実行", done)
    for label, command in runs:
        try:
            _show(label, subprocess.run(command, input=stdin, capture_output=True, cwd="/", env={},
                                        timeout=TIMEOUT_SECONDS, check=False))
        except (OSError, subprocess.SubprocessError) as exc:
            _note(f"--- {label}: 起動できません: {exc!r}")
    linked = subprocess.run(["/usr/bin/otool", "-L", argv[3]], capture_output=True, text=True, check=False)
    _note("--- otool -L\n" + linked.stdout + linked.stderr)


def attempt(label: str, run, seconds: float) -> tuple[list[dict] | None, dict]:
    """1 回の実行を測る。失敗は理由を表示して行を None にする。"""
    started = time.monotonic()
    try:
        rows, error = run(), None
    except Exception as exc:  # 失敗の種類を問わず、次の実行と要約まで進める
        rows, error = None, f"{type(exc).__name__}: {exc}"
        _note(f"{label} failed: {error}")
    elapsed = time.monotonic() - started
    return rows, {"elapsed_seconds": round(elapsed, 3), "realtime_factor": round(elapsed / seconds, 4),
                  "error": error}


def judge(rows: list[dict] | None, options: argparse.Namespace) -> dict:
    """行が期待どおりかを判定し、合否と理由を返す。"""
    result: dict = {"problem": None}
    if rows is None:
        result["problem"] = "実行に失敗しました"
    elif options.stage == "trivial":
        if rows != [{"n": 0, "start_sample": 0, "end_sample": isolation.SAMPLE_RATE, "text": "合成"}]:
            result["problem"] = "段1の出力が期待と違います"
    else:
        if not rows and not options.allow_empty:
            result["problem"] = "認識結果が空です"
        if options.expect_text:
            ratio = match_ratio(options.expect_text, "".join(row["text"] for row in rows))
            result.update(match_ratio=round(ratio, 4), min_match=options.min_match)
            if ratio < options.min_match:
                result["problem"] = "認識した文字の一致率がしきい値未満です"
    return {"ok": result["problem"] is None, **result, "rows": rows}


def check(engine: Path, model: Path, pcm: bytes, options: argparse.Namespace) -> dict:
    """本番の経路と厳しい文面の両方で 1 回ずつ動かす。合否は本番の経路で決める。"""
    total = len(pcm) // isolation.SAMPLE_BYTES
    seconds = total / isolation.SAMPLE_RATE
    with tempfile.TemporaryDirectory() as temporary:
        base = Path(temporary).resolve()
        production_root, strict_root = base / "production", base / "strict"
        production_root.mkdir(mode=0o700)
        strict_root.mkdir(mode=0o700)

        write_registry(production_root, engine, model)
        candidate = registered_candidate(production_root)
        settings = audio_pipeline.stage_settings(STAGE, candidate)
        stdin = isolation.encode_stage_header(STAGE, total, settings) + pcm

        def run_production() -> list[dict]:
            # 切替前の検査と同じく 0 件も受け取り、空の扱いは judge で決める。
            return audio_pipeline.run_candidate_stage(
                production_root, STAGE, candidate, total_samples=total,
                budget=isolation.StageBudget.start(timeout_s=TIMEOUT_SECONDS), temp_root=production_root / "work",
                pcm_source=pcm, synthetic_probe=True,
            ).rows

        rows, measured = attempt("本番の経路", run_production, seconds)
        production = {**judge(rows, options), **measured}
        try:
            production["workdir_leftovers"], done, _ = observe(production_root, candidate, stdin)
            production["observe_returncode"] = done.returncode
            if rows is None:
                diagnose(done.args, stdin, done)
        except (OSError, ValueError, subprocess.SubprocessError, isolation.AudioIsolationError) as exc:
            _note(f"作業領域の確認に失敗: {exc!r}")
            production["workdir_leftovers"] = None

        strict_argv: list[str] = []

        def run_strict() -> list[dict]:
            strict_argv.extend(isolation.stage_command(strict_root, STAGE,
                                                       place_artifacts(strict_root, engine, model)))
            output, _ = isolation.run_stage(
                STAGE, pcm, total, strict_argv, deadline=time.monotonic() + TIMEOUT_SECONDS,
                current=lambda: True, launch_guard=nullcontext, settings=settings, allow_empty=True,
            )
            return output

        rows, measured = attempt("厳しい文面", run_strict, seconds)
        strict = {**judge(rows, options), **measured}
        if rows is None and strict_argv:
            diagnose(strict_argv, stdin)
    return {
        "stage": options.stage, "ok": production["ok"], "audio_seconds": round(seconds, 3),
        "peak_child_rss_bytes": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        "production": production, "strict": strict,
    }


def sandbox_condition(found: Path | None) -> tuple[str | None, dict]:
    """計測を動かす隔離を決める。found は sandbox_variants.py が書いた、通った組。

    指定が無ければ本番の文面。通った組が無いか読めなければ隔離なしにする。
    """
    if found is None:
        return "", {"condition": "production", "added": []}
    try:
        chosen = json.loads(found.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chosen = {"names": None}
    if chosen["names"] is None:
        return None, {"condition": "none", "added": []}
    return chosen["rules"], {"condition": "production+added" if chosen["names"] else "production",
                             "added": chosen["names"]}


def measure_stream(probe: Path, model: Path, pcm: bytes, found: Path | None) -> dict:
    """計測用の実行物を本番の経路と同じ起動で動かし、出力をそのまま返す。合否には使わない。"""
    total = len(pcm) // isolation.SAMPLE_BYTES
    rules, condition = sandbox_condition(found)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        write_registry(root, probe, model)
        candidate = registered_candidate(root)
        stdin = isolation.encode_stage_header(STAGE, total, audio_pipeline.stage_settings(STAGE, candidate)) + pcm

        def run(extra: str | None) -> tuple[list[str], dict | None]:
            leftovers, done, _ = observe(root, candidate, stdin, extra)
            try:
                measured = json.loads(done.stdout) if done.returncode == 0 else None
            except ValueError:
                measured = None
            if measured is None:
                _show("計測", done)
            elif done.stderr:
                _note("stderr:\n" + done.stderr[-4000:].decode("utf-8", "replace"))
            return leftovers, measured

        leftovers, measured = run(rules)
        if measured is None and rules is not None:
            # 通った組は段の実行物で確かめたもの。計測用だけが落ちるなら、隔離なしで数値を取る。
            condition = {"condition": "none", "added": [], "failed_under": condition["added"]}
            leftovers, measured = run(None)
    ok = measured is not None and not any("error" in config for config in measured["configs"])
    return {"stage": "stream", "ok": ok, "sandbox": condition, "workdir_leftovers": leftovers, "probe": measured}


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stage", required=True, choices=("trivial", "chibi", "stream"))
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--model", type=Path, help="chibi・stream のときの GGUF")
    parser.add_argument("--wav", type=Path, help="chibi・stream のときの 16 kHz モノラルの合成音声")
    parser.add_argument("--expect-text")
    parser.add_argument("--min-match", type=float, default=0.7)
    parser.add_argument("--allow-empty", action="store_true", help="認識結果が0件でも失敗にしない")
    parser.add_argument("--sandbox-rules", type=Path, help="stream のとき、sandbox_variants.py が書いた通った組")
    options = parser.parse_args(args)

    if options.stage == "trivial":
        with tempfile.NamedTemporaryFile() as dummy:
            dummy.write(b"synthetic")
            dummy.flush()
            report = check(options.engine, Path(dummy.name), tone(isolation.SAMPLE_RATE), options)
    elif options.model is None or options.wav is None:
        parser.error(f"--stage {options.stage} needs --model and --wav")
    elif options.stage == "chibi":
        report = check(options.engine, options.model, read_wav(options.wav), options)
    else:
        report = measure_stream(options.engine, options.model, read_wav(options.wav), options.sandbox_rules)
    # 計測の推移は点が多いので、詰めて書く。
    print(json.dumps(report, ensure_ascii=False, indent=None if options.stage == "stream" else 2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
