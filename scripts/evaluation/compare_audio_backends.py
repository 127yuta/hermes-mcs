"""訪問録音の段階別分離・全工程ベンチマークを別プロセスで起動する比較専用入口。

``mcs/ops/local_chat/local_chat_audio_runs.py`` や運用 CLI から ``subprocess`` で
起動されることを前提とし、本体ランタイム側の ``no_eval_import`` を維持する。
固定合成台本のみを使用し、任意音声ファイルパス引数は一切受け付けない。
標準出力・標準エラーには会話本文や絶対パスを含めず、固定コードと数値集計のみを返す。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

REPO = Path(__file__).resolve().parents[2]

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_FOUND = 2
EXIT_CANCELLED = 20
EXIT_REFUSED = 22

_REFUSED_CODES = frozenset({
    "run_busy",
    "bad_plan",
    "stale_plan",
    "bad_phase",
    "bad_arguments",
    "invalid_fields",
    "symlink_rejected",
    "permissions",
    "too_large",
    "disk_full",
    "settings_changed",
    "audio_deferred_busy",
    "audio_deferred_llm_busy",
    "audio_deferred_memory",
    "audio_deferred_ocr",
    "audio_deferred_recovery",
    "audio_deferred_swap",
    "audio_deferred_unverifiable",
    "audio_deferred_update",
    "audio_release_pending",
})


def _load_bench_modules():
    mcs_dir = str(REPO / "mcs")
    if mcs_dir not in sys.path:
        sys.path.insert(0, mcs_dir)
    import _mcs_path  # noqa: F401
    import error_codes
    import homecare_audio_series_bench as series_bench
    from mcs_util import strict_json
    import safe_io
    return error_codes, series_bench, strict_json, safe_io


def _safe_code(error_codes_mod, exc: BaseException, default: str = "audio_stage_failed") -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code in error_codes_mod.KNOWN_ERROR_CODES:
        return code
    if isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
        raw = exc.args[0]
        if raw in error_codes_mod.KNOWN_ERROR_CODES:
            return raw
    return default


def _emit_json(payload: dict[str, Any], *, stream=None) -> None:
    target = sys.stdout if stream is None else stream
    target.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    target.flush()


def _read_plan_file(plan_path: Path, *, series_bench, strict_json, safe_io) -> dict[str, Any]:
    if plan_path.is_symlink() or plan_path.parent.is_symlink():
        raise ValueError("symlink_rejected")
    try:
        raw, st = safe_io.read_regular_nofollow(
            plan_path,
            series_bench.MAX_PLAN_BYTES,
            lambda: ValueError("bad_plan"),
            with_stat=True,
        )
    except FileNotFoundError as exc:
        raise ValueError("not_found") from exc
    except OSError as exc:
        raise ValueError("bad_plan") from exc
    if len(raw) > series_bench.MAX_PLAN_BYTES:
        raise ValueError("too_large")
    if st.st_uid != os.getuid() or (stat.S_IMODE(st.st_mode) & 0o022):
        raise ValueError("permissions")
    try:
        parsed = strict_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("bad_plan") from exc
    return series_bench.normalize_plan(parsed)


class _SilentArgumentParser(argparse.ArgumentParser):
    """引数エラー時にファイルパスや入力値を標準エラーへ漏らさないパーサ。"""

    def error(self, message: str) -> None:  # noqa: ARG002
        raise ValueError("bad_arguments")


def _build_parser() -> argparse.ArgumentParser:
    parser = _SilentArgumentParser(
        prog="compare_audio_backends.py",
        description="固定合成台本による訪問録音の段階別・全工程逐次ベンチマーク専用 CLI",
        add_help=True,
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_SilentArgumentParser)

    p_series = sub.add_parser("series", help="指定 run_id の段階別・全工程ベンチマークを逐次実行する")
    p_series.add_argument("run_id", help="実行 ID（英数字と . _ - のみ）")
    p_series.add_argument("--root", required=True, help="MCS_ROOT ディレクトリ")
    p_series.add_argument("--plan", dest="plan_path", default=None, help="計画 JSON ファイル（任意音声パス不可）")
    p_series.add_argument(
        "--allow-system-say",
        action="store_true",
        default=False,
        help="実機手動測定時のみ /usr/bin/say による固定台本合成を許可する",
    )

    p_status = sub.add_parser("status", help="指定 run_id の耐久状態を取得し、必要なら孤立作業物を復元する")
    p_status.add_argument("run_id", help="実行 ID")
    p_status.add_argument("--root", required=True, help="MCS_ROOT ディレクトリ")

    p_cancel = sub.add_parser("cancel", help="指定 run_id へ停止要求マーカーを記録する")
    p_cancel.add_argument("run_id", help="実行 ID")
    p_cancel.add_argument("--root", required=True, help="MCS_ROOT ディレクトリ")

    return parser


def _cmd_series(
    args: argparse.Namespace,
    *,
    series_bench,
    strict_json,
    safe_io,
    runner_overrides: dict[str, Any] | None = None,
) -> int:
    run_id = series_bench.validate_run_id(args.run_id)
    root = Path(args.root)
    plan_doc = None
    if args.plan_path is not None:
        plan_doc = _read_plan_file(
            Path(args.plan_path),
            series_bench=series_bench,
            strict_json=strict_json,
            safe_io=safe_io,
        )

    kwargs: dict[str, Any] = {"allow_system_say": bool(args.allow_system_say)}
    if runner_overrides:
        kwargs.update(runner_overrides)

    result = series_bench.run_series(root, run_id, plan_doc, **kwargs)
    state = result["state"]
    pub = series_bench.public_status_view(state)
    pub["ok"] = bool(state.get("succeeded", False))
    _emit_json(pub)

    outcome = state.get("outcome")
    if state.get("succeeded") is True:
        return EXIT_OK
    if outcome == "cancelled":
        return EXIT_CANCELLED
    if outcome in ("deferred", "aborted") or state.get("error_code") in _REFUSED_CODES:
        return EXIT_REFUSED
    return EXIT_ERROR


def _cmd_status(args: argparse.Namespace, *, series_bench) -> int:
    run_id = series_bench.validate_run_id(args.run_id)
    root = Path(args.root)
    state = series_bench.get_run_status(root, run_id, reconcile=True)
    pub = series_bench.public_status_view(state)
    pub["ok"] = True
    _emit_json(pub)
    return EXIT_OK


def _cmd_cancel(args: argparse.Namespace, *, series_bench) -> int:
    run_id = series_bench.validate_run_id(args.run_id)
    root = Path(args.root)
    res = series_bench.request_cancel(root, run_id)
    _emit_json(res)
    return EXIT_OK


def main(argv: list[str] | None = None, *, runner_overrides: dict[str, Any] | None = None) -> int:
    error_codes_mod, series_bench, strict_json, safe_io = _load_bench_modules()
    parser = _build_parser()
    safe_run_id: str | None = None
    try:
        args = parser.parse_args(argv)
        if getattr(args, "run_id", None) is not None:
            safe_run_id = series_bench.validate_run_id(args.run_id)
        if args.command == "series":
            return _cmd_series(
                args,
                series_bench=series_bench,
                strict_json=strict_json,
                safe_io=safe_io,
                runner_overrides=runner_overrides,
            )
        if args.command == "status":
            return _cmd_status(args, series_bench=series_bench)
        if args.command == "cancel":
            return _cmd_cancel(args, series_bench=series_bench)
        raise ValueError("bad_arguments")
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 -- パス・本文・トレースバックを一切出さない
        code = _safe_code(error_codes_mod, exc)
        _emit_json(
            {
                "ok": False,
                "run_id": safe_run_id,
                "error_code": code,
                "diagnostic_only": series_bench.DIAGNOSTIC_ONLY,
                "approval_eligible": series_bench.APPROVAL_ELIGIBLE,
            },
            stream=sys.stderr,
        )
        if code == "not_found":
            return EXIT_NOT_FOUND
        if code == "audio_cancelled":
            return EXIT_CANCELLED
        if code in _REFUSED_CODES:
            return EXIT_REFUSED
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
