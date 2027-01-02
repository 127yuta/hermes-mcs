#!/usr/bin/env python3
"""本番の文面では実行物が起動できないとき、足りない許可の最小の組を実測で特定する。

録音の隔離のコードは変えない。本番の関数が組んだ文面の後ろに、この表の規則を足した文面で
自明な実行物と認識の実行物を起動し、どの組なら通るかと、記録された拒否を出す。GitHub の macOS ランナー用。
最小の組は「起動」（自明な実行物）と「認識」（全部の実行物）で別に出す。
通る組が無くても、表が作れれば終了コードは 0。
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

import check_chibi_engine as engine_check

isolation = engine_check.isolation
RUN_TIMEOUT_SECONDS = 120

# /System/Library/Sandbox/Profiles/dyld-support.sb（Apple 同梱）が挙げる cryptex の接ぎ木の場所。
CRYPTEXES = ("/System/Volumes/Preboot/Cryptexes/App/System", "/System/Volumes/Preboot/Cryptexes/Incoming/OS",
             "/System/Volumes/Preboot/Cryptexes/OS", "/System/Cryptexes/App", "/System/Cryptexes/OS")


def _filters(kind: str, paths) -> str:
    return " ".join(f'({kind} "{path}")' for path in paths)


# 同じファイルの (path-ancestors …) を、版1の文面でも読める literal に書き下したもの（"/" は root で扱う）。
_ANCESTORS = sorted({str(parent) for path in CRYPTEXES for parent in Path(path).parents} - {"/"})

# 候補の表。名前: (本番の文面の後ろに足す規則, 根拠)。候補はここへ足す。
# ネットワーク・書込み・ほかの実行物の起動・利用者のフォルダーの中身を読む規則は入れない。
RULES = {
    "root": ('(allow file-read* (literal "/"))',
             "dyld-support.sb: libignition は / を openat の起点として開く"),
    "cryptex_read": (f'(allow file-read* {_filters("subpath", CRYPTEXES)})', "dyld-support.sb"),
    "cryptex_map": (f'(allow file-map-executable {_filters("subpath", CRYPTEXES)})',
                    "dyld-support.sb、Chromium sandbox/policy/mac/common.sb"),
    "ancestors": (f'(allow file-read* {_filters("literal", _ANCESTORS)})', "dyld-support.sb の path-ancestors"),
    "exists": (f'(allow file-test-existence (literal "/") {_filters("subpath", CRYPTEXES)} '
               f'{_filters("literal", _ANCESTORS)})', "dyld-support.sb の file-test-existence"),
    "system_map": ('(allow file-map-executable (subpath "/System/Library") (subpath "/usr/lib"))',
                   "system.sb の Map system frameworks + dylibs"),
    "dyld_syscalls": ("(allow syscall-unix (syscall-number SYS___mac_syscall) (syscall-number SYS_getfsstat "
                      "SYS_getfsstat64) (syscall-number SYS_map_with_linking_np) (syscall-number SYS_open) "
                      "(syscall-number SYS_openat) (syscall-number SYS_fstatat SYS_fstatat64) "
                      "(syscall-number SYS_dup))", "dyld-support.sb の syscall-unix"),
    "dyld_fcntl": ("(allow system-fcntl (fcntl-command F_ADDFILESIGS_RETURN F_CHECK_LV F_GETPATH))",
                   "dyld-support.sb の system-fcntl"),
    "dyld_mac": ('(with-filter (mac-policy-name "Sandbox") (allow system-mac-syscall (mac-syscall-number 2)))',
                 "dyld-support.sb の system-mac-syscall"),
    "preboot_os": ('(allow file-read* (subpath "/System/Volumes/Preboot/Cryptexes/OS"))', "親の指定（V1）"),
    "preboot_map": ('(allow file-map-executable (subpath "/System/Volumes/Preboot/Cryptexes/OS"))',
                    "cryptex_map を1か所に絞ったもの"),
    "metadata": ("(allow file-read-metadata)", "親の指定（V2）。全ファイルの属性が読めるので広い"),
    "dyld_db": ('(allow file-read* (subpath "/private/var/db/dyld"))', "親の指定（V3）"),
    "apple_dyld": ('(import "dyld-support.sb")',
                   "Apple の定義をそのまま取り込む上限。system.sb が取り込み、版1の bsd.sb は system.sb を取り込む"),
}
NAMED = {"V0": (), "V1": ("preboot_os",), "V2": ("preboot_os", "metadata"), "V3": ("preboot_os", "dyld_db")}
# 下の段ほど広い。通った段から、後ろ（広い規則）を先に外していく。最後の段は表の全部。
_BASE = ("root", "cryptex_read", "cryptex_map", "ancestors")
_MAPS = (*_BASE, "exists", "system_map")
_CALLS = (*_MAPS, "dyld_syscalls", "dyld_fcntl", "dyld_mac")
LADDER = (_BASE, _MAPS, _CALLS, (*_CALLS, "preboot_os", "preboot_map", "dyld_db", "metadata"), tuple(RULES))
# 最小の組が決まったあと、場所の広い規則を1か所だけの規則へ置き換えられるかを試す。
NARROWER = {"cryptex_read": "preboot_os", "cryptex_map": "preboot_map"}
# 許す範囲が広いので、規則の数が少なくても結論には選ばない。単独の結果は別に出す。
BROAD = ("metadata", "apple_dyld")


def find_minimum(ladder, passes) -> tuple[str, ...] | None:
    """最初に通った段から1つずつ外し、どれを外しても通らない組を返す。どの段も通らなければ None。

    同じ大きさの別の組がある可能性は残る。
    """
    for step in ladder:
        if passes(step):
            chosen = tuple(step)
            for name in reversed(step):
                trial = tuple(other for other in chosen if other != name)
                if passes(trial):
                    chosen = trial
            return chosen
    return None


def narrowed(names: tuple[str, ...], passes) -> tuple[str, ...]:
    """場所の広い規則を、通る限り狭い規則へ置き換える。"""
    chosen = names
    for wide, narrow in NARROWER.items():
        if wide in chosen:
            trial = tuple(dict.fromkeys(narrow if name == wide else name for name in chosen))
            if passes(trial):
                chosen = trial
    return chosen


def rules_text(names) -> str:
    return "".join(RULES[name][0] for name in names)


def classify(returncode: int, stderr: str, output_ok: bool) -> str:
    """文面が読めないのか、起動できないのか、実行物が落ちたのかを分ける。"""
    if returncode == 0:
        return "ok" if output_ok else "bad_output"
    if returncode < 0:
        return f"signal_{-returncode}"
    # 65（EX_DATAERR）は文面が読めないときの sandbox-exec の終了コード。実行物は 0・1・2 しか返さない。
    if returncode == 65 or (stderr.startswith("sandbox-exec:") and "execvp" not in stderr):
        return "profile_error"
    return "failed"


class Target:
    """1つの実行物を、構成台帳の形に1回だけ置いて、何度も起動する。"""

    def __init__(self, root: Path, name: str, engine: Path, model: Path, pcm: bytes):
        root.mkdir(mode=0o700)
        engine_check.write_registry(root, engine, model, name)
        self.root, self.name = root, name
        self.candidate = engine_check.registered_candidate(root)
        settings = engine_check.audio_pipeline.stage_settings(engine_check.STAGE, self.candidate)
        total = len(pcm) // isolation.SAMPLE_BYTES
        self.stdin = isolation.encode_stage_header(engine_check.STAGE, total, settings) + pcm

    def run(self, rules: str) -> dict:
        try:
            _, done, pid = engine_check.observe(self.root, self.candidate, self.stdin, rules, RUN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return {"outcome": "timeout", "returncode": None, "pid": None, "stderr": ""}
        stderr = done.stderr[-600:].decode("utf-8", "replace")
        try:
            rows = json.loads(done.stdout)
            output_ok = isinstance(rows, list) and bool(rows)
        except ValueError:
            output_ok = False
        return {"outcome": classify(done.returncode, stderr, output_ok), "returncode": done.returncode,
                "pid": pid, "stderr": stderr}


def denials(since: str) -> dict[int, list[str]]:
    """この実行で起動した実行物の拒否を、PID ごとに重複なしで返す。"""
    time.sleep(10)  # 記録の書き出しを待つ
    shown = subprocess.run(
        ["/usr/bin/log", "show", "--start", since, "--style", "compact", "--predicate",
         'eventMessage CONTAINS "Sandbox: vt_"'],
        capture_output=True, text=True, errors="replace", timeout=600, check=False)
    if shown.returncode != 0:
        print(f"log show failed ({shown.returncode}): {shown.stderr[-500:]}")
    found: dict[int, dict[str, None]] = {}
    for pid, operation in re.findall(r"Sandbox: vt_\w+\((\d+)\) deny\(\d+\) (.+)", shown.stdout):
        found.setdefault(int(pid), {})[operation.strip()] = None
    return {pid: list(operations) for pid, operations in found.items()}


def report(rows: list[dict], minimums: dict[str, tuple[str, ...] | None], binaries: list[str]) -> str:
    """要約の先頭に結論、続けて変種 × 実行物の表を作る。"""
    def outcomes(row: dict) -> str:
        return " / ".join(f"{name} {row['results'][name]['outcome']}" for name in binaries)

    lines = ["#### 隔離の追加許可の実測（本番の文面の後ろに規則を足す）",
             f"- 本番の文面そのまま（V0）: {outcomes(rows[0])}"]
    for label, minimum in minimums.items():
        if minimum is None:
            lines.append(f"- **結論（{label}）: 表のどの組でも通りませんでした**")
        elif not minimum:
            lines.append(f"- **結論（{label}）: 追加の許可なしで通ります**")
        else:
            lines.append(f"- **結論（{label}）: 通った中で最小の組は `{'`, `'.join(minimum)}`**（どれを1つ外しても通らない）")
            lines += ["", "```scheme", *(RULES[name][0] for name in minimum), "```"]
    for name in BROAD:
        alone = next(row for row in rows if row["rules"] == [name])
        lines.append(f"- 広い規則 `{name}` だけを足した場合: {outcomes(alone)}")
    if "vt_chibi" not in binaries:
        lines.append("- 認識の実行物が無いため、認識の組は判定していません")
    lines.append("- 拒否の記録は省かれることがあります。空欄は拒否が無かった証明ではありません")
    lines += ["", "| 変種 | 足した規則 | " + " | ".join(binaries) + " | 記録された拒否 |",
              "|---" * (len(binaries) + 3) + "|"]
    for row in rows:
        cells = [f"{row['results'][name]['outcome']} ({row['results'][name]['returncode']})" for name in binaries]
        denied = dict.fromkeys(operation for name in binaries for operation in row["results"][name]["denials"])
        shown = "<br>".join(f"`{operation.replace('|', '/')}`" for operation in list(denied)[:15])
        if len(denied) > 15:
            shown += f"<br>ほか {len(denied) - 15} 件（JSON を参照）"
        lines.append(f"| {row['variant']} | {', '.join(row['rules']) or 'なし'} | " + " | ".join(cells) +
                     f" | {shown or 'なし'} |")
    return "\n".join(lines) + "\n"


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trivial", required=True, type=Path)
    parser.add_argument("--chibi", type=Path, help="認識の実行物。モデルと音声も揃うときだけ試す")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--wav", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="表と通った組を書くフォルダー")
    options = parser.parse_args(args)

    since = time.strftime("%Y-%m-%d %H:%M:%S")
    with tempfile.TemporaryDirectory() as temporary:
        base = Path(temporary).resolve()
        dummy = base / "dummy.gguf"
        dummy.write_bytes(b"synthetic")
        targets = [Target(base / "trivial", "vt_trivial", options.trivial, dummy,
                          engine_check.tone(isolation.SAMPLE_RATE))]
        optional = (options.chibi, options.model, options.wav)
        if all(path is not None and path.is_file() for path in optional):
            targets.append(Target(base / "chibi", "vt_chibi", options.chibi, options.model,
                                  engine_check.read_wav(options.wav)))

        rows: list[dict] = []
        seen: dict[frozenset, dict] = {}

        def run(names, label: str | None = None) -> dict:
            key = frozenset(names)
            if key not in seen:
                text = rules_text(names)
                seen[key] = {"variant": label or f"T{len(rows)}", "rules": list(names),
                             "results": {target.name: target.run(text) for target in targets}}
                rows.append(seen[key])
                print(seen[key]["variant"], list(names),
                      {name: result["outcome"] for name, result in seen[key]["results"].items()}, flush=True)
            return seen[key]

        for label, names in NAMED.items():
            run(names, label)
        for name in RULES:
            run((name,))
        # 版1の文面で読めない規則があると、それを含む組が全部読めなくなるので外す。
        unreadable = {name for name in RULES
                      if any(result["outcome"] == "profile_error" for result in run((name,))["results"].values())}
        ladder = [tuple(name for name in step if name not in unreadable) for step in LADDER]

        def minimum_for(needed: list[str]) -> tuple[str, ...] | None:
            def passes(names) -> bool:
                results = run(names)["results"]
                return all(results[name]["outcome"] == "ok" for name in needed)

            minimum = find_minimum(ladder, passes)
            if minimum is None:
                return None
            # 段に含まれない、より小さい組が通っていればそちらを結論にする。
            smaller = [tuple(row["rules"]) for row in rows
                       if not set(BROAD) & set(row["rules"]) and passes(row["rules"])]
            return narrowed(min([minimum, *smaller], key=len), passes)

        minimums = {"起動": minimum_for(["vt_trivial"])}
        if len(targets) > 1:
            minimums["認識"] = minimum_for([target.name for target in targets])

    denied = denials(since)
    for row in rows:
        for result in row["results"].values():
            result["denials"] = denied.get(result["pid"], [])

    options.out.mkdir(parents=True, exist_ok=True)
    binaries = [target.name for target in targets]
    # 計測は認識まで通る組の下で動かす。
    chosen = minimums.get("認識", minimums["起動"])
    table = {"binaries": binaries, "rules": {name: {"rule": rule, "source": source}
                                             for name, (rule, source) in RULES.items()},
             "unreadable_rules": sorted(unreadable),
             "minimum": {label: None if names is None else list(names) for label, names in minimums.items()},
             "variants": rows}
    (options.out / "sandbox_variants.json").write_text(json.dumps(table, ensure_ascii=False, indent=2),
                                                       encoding="utf-8")
    summary = report(rows, minimums, binaries)
    (options.out / "sandbox_variants.md").write_text(summary, encoding="utf-8")
    (options.out / "sandbox_rules.json").write_text(
        json.dumps({"names": None if chosen is None else list(chosen),
                    "rules": None if chosen is None else rules_text(chosen)}),
        encoding="utf-8")
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
