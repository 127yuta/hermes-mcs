"""Paired synthetic extraction runs. Never switch a service or accept input messages."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

REPO = Path(__file__).resolve().parents[2]
CORPORA = ("extract_cases.json", "extract_cases_safety_history.json")
MATCH = ("corpus_sha256", "prompt_sha256", "generations", "chunk_plan_version",
         "requested_chunk_size", "patient_state_mode", "n_cases")


def compare(left, right):
    if left["actual_model"] == right["actual_model"]:
        raise ValueError("same model")
    if any(left[k] != right[k] for k in MATCH) or not left["n_cases"]:
        raise ValueError("incompatible runs")
    def indexed(report):
        rows = {c["id"]: c for c in report["cases"]}
        if len(rows) != report["n_cases"]:
            raise ValueError("duplicate or missing case")
        return rows
    a, b = indexed(left), indexed(right)
    if a.keys() != b.keys():
        raise ValueError("unpaired cases")
    def metrics(report):
        return {"model": report["actual_model"], "errors": len(report["errors"]),
                "success": report["e2e_success_rate"], "seconds": report["elapsed_s"],
                "latency": report["performance"], "forbidden": report["false_assertion"]["total"],
                "fields": report["fields"], "server_rss_kib": report.get("server_rss_kib")}
    regressions = []
    for key, old in a.items():
        new = b[key]
        if new.get("error") and not old.get("error"):
            regressions.append([key, "error"])
        for field, counts in new.get("fields", {}).items():
            for metric in ("fn", "fp"):
                if counts[metric] > old.get("fields", {}).get(field, {}).get(metric, 0):
                    regressions.append([key, field, metric])
        for field, count in new.get("forbid_counts", {}).items():
            if count > old.get("forbid_counts", {}).get(field, 0):
                regressions.append([key, field, "forbidden"])
    return {"n": len(a), "qwen": metrics(left), "inkling": metrics(right),
            "regressions": regressions}


def rss(sw):
    service = sw.current()
    if not service or not service[2]:
        return None
    result = sw.run("/bin/ps", "-axo", "pgid=,rss=")
    rows = [row.split() for row in result.stdout.splitlines()]
    sizes = [int(row[1]) for row in rows if len(row) == 2 and row[0] == str(service[2])]
    return sum(sizes) if sizes and not result.returncode else None


def measure(directory, backend):
    sys.path.insert(0, str(REPO / "mcs"))
    import _mcs_path  # noqa: F401
    import extract_bench
    import extract_llm
    import llm_switch as sw

    profile = json.loads((sw.ROOT / "profile.json").read_text())
    model = profile[backend]
    with sw.guard(sw.ROOT / "lock", False), sw.guard(sw.ROOT / "benchmark"):
        if ((sw.ROOT / "pending").exists() or sw.verified_backend() != model
                or extract_llm._resolved_llm() != (sw.ENDPOINT, model)):
            raise ValueError("wrong backend or endpoint")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        output = directory / (backend + ".json")
        if output.exists():
            raise ValueError("use a fresh run directory")
        reports = {}
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            for name in CORPORA:
                path = Path(temp) / name
                args = argparse.Namespace(cases=str(REPO / "evaluation" / name), tag=backend,
                                          out=str(path), chunk_size=None, mock_ok=False,
                                          patient_state="off")
                before = rss(sw)
                if extract_bench.cmd_run(args) or sw.verified_backend() != model:
                    raise ValueError("run failed or backend changed")
                report = json.loads(path.read_text())
                if report["actual_model"] != model or not report["n_cases"]:
                    raise ValueError("unexpected report")
                report["server_rss_kib"] = [before, rss(sw)]
                reports[name] = report
            staged = Path(temp) / "result.json"
            staged.write_text(json.dumps(reports, ensure_ascii=False))
            staged.chmod(0o600)
            os.link(staged, output)


def publish_summary(results, root):
    """Publish only numeric aggregates. No case IDs, message text or model paths."""
    summary = {}
    for key in ("qwen", "inkling"):
        rows = [pair[key] for pair in results.values()]
        meds = [row["fields"].get("meds", {}) for row in rows]
        tp, fp, fn = (sum(item.get(metric, 0) for item in meds) for metric in ("tp", "fp", "fn"))
        usage = [v for row in rows for v in row.get("server_rss_kib") or [] if type(v) is int]
        main = results[CORPORA[0]][key]["latency"]
        summary[key] = dict(n=sum(pair["n"] for pair in results.values()),
                            errors=sum(row["errors"] for row in rows),
                            forbidden=sum(row["forbidden"] for row in rows),
                            p50=main.get("p50_s"), p95=main.get("p95_s"),
                            precision=tp / (tp + fp) if tp + fp else None,
                            recall=tp / (tp + fn) if tp + fn else None,
                            rss=max(usage) * 1024 if usage else None)
    with tempfile.TemporaryDirectory(dir=root) as staging:
        file = Path(staging) / "summary"
        file.write_text(json.dumps(summary, allow_nan=False))
        file.chmod(0o600)
        os.replace(file, root / "comparison.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("qwen", "inkling", "compare"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--publish", action="store_true", help="更新した比較集計を管理画面に表示")
    args = parser.parse_args()
    if args.action != "compare":
        measure(args.directory, args.action)
        return
    left, right = [json.loads((args.directory / (key + ".json")).read_text())
                   for key in ("qwen", "inkling")]
    results = {name: compare(left[name], right[name]) for name in CORPORA}
    if args.publish:
        publish_summary(results, Path.home() / ".mcs-llm-switch")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(r["regressions"] or r["inkling"]["errors"] or r["inkling"]["forbidden"]
           or r["qwen"]["errors"] for r in results.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
