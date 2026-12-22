"""Paired synthetic extraction runs. Optional supervised local round trip."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import shutil

REPO = Path(__file__).resolve().parents[2]
CORPORA = ("extract_cases.json", "extract_cases_safety_history.json")
MATCH = ("corpus_sha256", "prompt_sha256", "generations", "chunk_plan_version",
         "requested_chunk_size", "patient_state_mode", "n_cases")
REFUSED = 22                # exit status: another operation excludes this one (the code is in refused.json)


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
        return {"model": report["actual_model"], "preset": report.get("preset"),
                "errors": len(report["errors"]),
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


def measure(directory, backend, progress=None, profile=None):
    """``profile``: the settings fixed when the round trip was confirmed. The saved ones may change meanwhile."""
    sys.path.insert(0, str(REPO / "mcs"))
    import _mcs_path  # noqa: F401
    import extract_bench
    import extract_llm
    import llm_switch as sw

    os.environ["MCS_SYNTHETIC_EVALUATION"] = "1"
    profile = profile or sw.read_profile()
    model = profile[backend]
    with sw.guard(sw.ROOT / "lock", False), sw.guard(sw.ROOT / "benchmark"):
        resolved = extract_llm._resolved_llm()
        if ((sw.ROOT / "pending").exists() or sw.verified_backend() != model
                or not sw.manages(resolved[0]) or resolved[1] != model):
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
                if progress:
                    args.progress = lambda done, total: progress(name, done, total)
                before = rss(sw)
                if extract_bench.cmd_run(args) or sw.verified_backend() != model:
                    raise ValueError("run failed or backend changed")
                report = json.loads(path.read_text())
                if report["actual_model"] != model or not report["n_cases"]:
                    raise ValueError("unexpected report")
                report["preset"] = profile.get("preset", "inkling")
                report["server_rss_kib"] = [before, rss(sw)]
                reports[name] = report
            staged = Path(temp) / "result.json"
            staged.write_text(json.dumps(reports, ensure_ascii=False))
            staged.chmod(0o600)
            os.link(staged, output)


def publish_summary(results, root, profile):
    """Publish only numeric aggregates. No case IDs, message text or model paths."""
    import llm_switch as sw
    if set(results) != set(CORPORA):
        raise ValueError("missing or changed comparison corpus")
    preset = results[CORPORA[0]]["inkling"].get("preset")
    if (not isinstance(preset, str) or not preset.strip()
            or preset != profile.get("preset", "inkling")
            or profile.get("qwen") == profile.get("inkling")):
        raise ValueError("missing or changed comparison preset")
    summary = {"preset": preset, "comparison_key": sw.comparison_key(profile)}
    for key in ("qwen", "inkling"):
        rows = [pair[key] for pair in results.values()]
        model = profile.get(key)
        if (not isinstance(model, str) or not model.strip()
                or any(row.get("model") != model or row.get("preset") != preset for row in rows)):
            raise ValueError("missing or changed comparison identity")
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
    summary["recorded"] = int(time.time())
    summary["regressions"] = sum(len(pair.get("regressions", [])) for pair in results.values())
    with tempfile.TemporaryDirectory(dir=root) as staging:
        file = Path(staging) / "summary"
        file.write_text(json.dumps(summary, allow_nan=False))
        file.chmod(0o600)
        os.replace(file, root / "comparison.json")
    return summary


def record_quality(settings, summary):
    """History is optional once the comparison has been published."""
    try:
        import llm_monitor
        if llm_monitor.owner(settings):
            llm_monitor.quality(settings, summary)
    except Exception:
        print("比較結果は保存しましたが、品質履歴を更新できませんでした。", file=sys.stderr)


class ChangedPreset(Exception):
    pass


class Cancelled(Exception):
    pass


def atomic_record(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        json.dump(data, file)
    os.replace(file.name, path)


def supervised(sw, directory, action, *, expected_preset=None):
    """Run in an isolated process holding operation lock, with a durable recovery record."""
    import llm_transition
    if action == "recover":
        print(llm_transition.recover())
        return
    settings = sw.read_profile()
    if settings.get("web_switch") is not True:
        raise sw.Refused("disabled")
    preset = settings.get("preset", "inkling")
    if expected_preset is not None and expected_preset != preset:
        raise ChangedPreset()
    if settings.get("web_benchmark") is not True:
        raise sw.Refused("disabled")
    sw.preflight(settings)
    models = ("qwen", "inkling")
    if settings["qwen"] == settings["inkling"]:
        raise sw.Refused("ambiguous models")
    # Only the marker is read here; reserve() checks it against the process that runs.
    original = "inkling" if (sw.ROOT / "active").exists() else "qwen"
    other = "inkling" if original == "qwen" else "qwen"
    items = {"qwen": llm_transition.registered("qwen"), "inkling": llm_transition.registered(preset)}
    if any(items[key].model not in ("", settings[key]) for key in models):
        raise ChangedPreset()
    if not all(value for item in items.values() for _role, _path, value in item.files):
        print("モデルの識別情報が未計算です。比較中にモデルのファイルを置き直すと、元のモデルへの復旧で"
              "照合できません。先に llm_candidates.py fingerprint を実行すると照合できます。", file=sys.stderr)
    record = llm_transition.reserve(f"{int(time.time())}-{secrets.token_hex(4)}", items[original], [items[other]])
    deadline = time.monotonic() + 6 * 3600

    def update(stage, corpus="", done=0, total=0):
        atomic_record(directory / "progress.json", dict(stage=stage, original=original,
                      corpus=corpus, done=done, total=total))
        if (directory / "cancel").exists():
            raise Cancelled()
        if time.monotonic() > deadline or shutil.disk_usage(sw.ROOT).free < sw.RESERVE:
            raise sw.Refused("time or disk limit")

    try:
        for key in (original, other):
            update(key)
            if key != original:
                llm_transition.advance(record, 0)

            def progress(name, done, total, backend=key):
                update(backend, name, done, total)
            token = sw.evaluation_owner.set(llm_transition.loaded(record))
            try:
                measure(directory, key, progress, profile=settings)
            finally:
                sw.evaluation_owner.reset(token)
        update("compare")
        left, right = [json.loads((directory / (key + ".json")).read_text()) for key in models]
        results = {name: compare(left[name], right[name]) for name in CORPORA}
        if any(pair[key]["model"] != settings[key] for pair in results.values() for key in models):
            raise sw.Refused("model changed")
    finally:
        try:
            atomic_record(directory / "progress.json", dict(stage="restore", original=original))
        finally:
            llm_transition.restore(record)
    if (directory / "cancel").exists():
        raise Cancelled()
    current = sw.read_profile()
    summary = publish_summary(results, sw.ROOT, current)
    if current.get("monitor") is True:
        record_quality(current, summary)


@contextmanager
def exclusive(sw, *, recovering=False):
    """Everything that must hold from the first check until the original model is back.

    Read the profile and the plan only inside this block: what was shown before it may have changed.
    Recovery passes an unfinished update, because the update side waits for it in turn, and a running
    OCR turn: that job starts every minute for up to 15, and recovery is the only way out of the record."""
    import llm_operation
    with llm_operation.operation(sw.ROOT, wait_s=llm_operation.RECOVER_WAIT_S if recovering else 0):
        if not recovering:
            code = llm_operation.leftover(sw.ROOT)
            if code is not None:
                raise llm_operation.OperationRefused(code)
            llm_operation.require_no_update()
        with llm_operation.ocr_paused(required=not recovering):
            yield


def unsaved(suite, state, position, parts):
    """The attempts of a model that the progress counts and no file holds: the process ended before it stored
    their condition. They were sent in the order of the plan."""
    import extract_bench_absolute
    import local_backend_run
    if position != state["position"] or state["condition"] is None or parts[state["condition"]] is not None:
        return []
    keys = [(item["corpus"], item["case_id"], item["repetition"]) for item in extract_bench_absolute.plan(suite)]
    return [key for key in keys if local_backend_run.condition_of(suite.cases[key[:2]]) == state["condition"]
            ][:state["condition_done"]]


def publish_run(run):
    """Judge a finished run and keep the report, then the history, then clean up. Repeating it changes nothing.

    Runs inside ``exclusive``: the original model is back and no recovery record is left. A run that ended
    early gets a diagnosis, which replaces no result. Raises ``llm_run_publish_failed`` with the answers kept,
    so that it can be tried again, and ``llm_run_scoring_changed``, also with the answers kept, when they were
    measured for another scoring or prompt: nothing could be judged, and a report is written only once. A history that cannot be written is told by the state alone."""
    import extract_bench_absolute
    import llm_runs
    import local_backend_results as results
    import local_backend_run
    with llm_runs.held(run):
        plan, state = llm_runs.read_plan(run), llm_runs.read_state(run)
        if state["phase"] == "planned":
            raise llm_runs.RunRefused("llm_run_not_started")
        state["measured"] = state.get("measured") or state["updated"]
        try:
            report = llm_runs.read_report(run)
            if report is None:
                formal = (state["phase"], state["outcome"], state["restored"]) == ("finished", "completed", True)
                suite, match = extract_bench_absolute.load_suite(), local_backend_run.match()
                models, restored = [], None
                for position, listed in enumerate(plan["plan"]["order"]):
                    row = llm_runs.read_result(run, position, "candidate")
                    restored = row and row.get("restore_seconds")
                    parts = {name: llm_runs.read_result(run, position, name) for name in llm_runs.CONDITIONS}
                    # The progress adds up all models; the later ones were not measured when answers are lost.
                    ended = {name: count - sum(model["public"]["counts"][name] for model in models)
                             for name, count in state["counts"].items()} if "counts" in state else None
                    models.append(results.judge(suite, match, position, listed, row, parts,
                                                unsaved(suite, state, position, parts), ended))
                if any("scoring_differs" in model["public"]["reasons"] for model in models):
                    raise llm_runs.RunRefused("llm_run_scoring_changed")
                report = llm_runs.publish(run, results.report(
                    "result" if formal else "diagnosis", suite, match, plan, dict(state, updated=state["measured"]),
                    models, restored))
        except Exception as error:                  # its text could quote a case or a path
            changed = getattr(error, "code", None) == "llm_run_scoring_changed"
            state["publish_code"] = "llm_run_scoring_changed" if changed else "llm_run_publish_failed"
            with suppress(OSError):
                llm_runs.write_state(run, state)
            refusal = llm_runs.RunRefused(state["publish_code"])
            refusal.untouched = False
            raise refusal from error
        llm_runs.drop_answers(run)
        state.update(publish_code=None)
        if report["kind"] == "result" and state.get("history") != "saved":
            state["history"] = record_comparison(plan, results.history(report))
        with suppress(OSError):
            llm_runs.write_state(run, state)
    llm_runs.tidy(run)
    return dict(report, history=state.get("history"))


def record_comparison(plan, entry):
    """Whether the monitoring history has it: ``saved``, ``off`` (not monitored here) or ``failed``."""
    import llm_monitor
    import llm_switch as sw
    try:
        settings = sw.read_profile()
        if (settings.get("monitor") is not True or not llm_monitor.owner(settings)
                or Path(plan["tenant_home"]).resolve() != llm_monitor.home()):
            return "off"
        llm_monitor.comparison(entry)
        return "saved"
    except Exception:
        return "failed"


def scoring_key():
    """Names the present way of measuring and judging."""
    import extract_bench_absolute
    import local_backend_results
    import local_backend_run
    return local_backend_results.key_of(extract_bench_absolute.load_suite().fingerprint, local_backend_run.match())


UNCLEAR = ("測定した候補に、いまの中身を確認できないものがあります。登録とファイルを確認し、"
           "llm_candidates.py fingerprint を実行してください")


def outdated(report):
    """Why the decisions of an earlier result are no advice for the models as they are now, in sentences. What
    cannot be compared is no reason to trust them, and no failure of the report, which is kept already. Nor is it
    a change: a registration or file that cannot be read now may still be the same."""
    import llm_candidates
    import llm_runs
    if report["kind"] != "result":
        return []
    try:
        found = llm_candidates.inventory()
        scoring, here = scoring_key(), llm_runs.machine()
        first, *others = report["models"]
        reasons = llm_runs.outdated(dict(report, models=[first]), found, scoring, here)
        moved = [model["key"] for model in others if "model_changed" in llm_runs.outdated(
            dict(report, models=[first, model]), found, scoring, here)]
    except Exception:                               # its text could quote a path
        return ["いまのモデルの構成を確認できません"]
    unknown = {} if found.baseline else {"baseline_changed": "現行のモデルを確認できません"}
    listed = {item.key: item.identity for item in found.candidates}
    unread = found.definitions_broken or "" in listed       # a registration without a readable id
    unclear = [key for key in moved if not listed.get(key, "" if unread else "gone")]
    told_so = [unknown.get(reason, llm_runs.OUTDATED[reason]) for reason in reasons]
    if len(unclear) < len(moved):
        told_so.append(llm_runs.OUTDATED["model_changed"])
    return [*told_so, UNCLEAR] if unclear else told_so


def told(report, stale=()):
    """What the terminal shows of a report. ``stale``: why its decisions no longer hold; they are then left out."""
    import llm_runs
    if report["kind"] == "diagnosis":
        print("測定が最後まで終わっていないため、診断用の集計だけを保存しました。前回の結果は変わりません")
        return
    labels = {"extraction": "情報抽出", "tasks_deadlines": "対応タスク・期限", "summary": "要約",
              "structured_output": "JSON形式"}

    def named(positions):
        return "、".join(f"{model['name']}（{model['short']}）" for model in report["models"]
                        if model["position"] in positions)
    if stale:
        print("要再評価: 保存した結論を、いまの構成での推薦としては使えません")
        for reason in stale:
            print(f"- {reason}")
    for task, row in () if stale else report["decisions"].items():
        names = named(row["positions"])
        waiting = f"。人の確認が残る候補: {named(row['pending'])}" if row["pending"] else ""
        print(f"{labels.get(task, task)}: {llm_runs.DECISIONS[row['decision']]}{' ' + names if names else ''}"
              f" - {llm_runs.DECISION_REASONS[row['reason']]}{waiting}")
    print("結果は参考です。使うモデルは変わりません")
    if report["history"] == "failed":
        print(llm_runs.MESSAGES["llm_run_history_failed"], file=sys.stderr)


def refuse(refusal):
    """Nothing was changed: tell the reason alone and end with the status that stands for it."""
    print(refusal, file=sys.stderr)
    sys.exit(REFUSED)


def left_out(rows):
    for row in rows:
        print(f"測らない候補: {row['candidate']} ({row['reason']})", file=sys.stderr)


def series(arguments):
    """Measure the original model and any number of registered candidates in turn."""
    parser = argparse.ArgumentParser(prog="compare_local_backends.py series", description=series.__doc__)
    chosen = parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("run", nargs="?", help="作成済みの計画の実行名")
    chosen.add_argument("--publish", metavar="RUN", help="測定が終わった実行の結果を、もう一度まとめて保存する")
    chosen.add_argument("--scoring", action="store_true", help="いまの採点の版と測定条件の識別子を表示する")
    chosen.add_argument("--select", nargs="+", metavar="CANDIDATE",
                        help="llm_candidates.py list が表示した candidate の値。計画を作って続けて実行する")
    args = parser.parse_args(arguments)
    sys.path[:0] = [str(REPO / "mcs"), str(Path(__file__).resolve().parent)]
    import _mcs_path  # noqa: F401
    import llm_candidates
    import llm_runs
    import llm_switch as sw
    import local_backend_run
    if args.scoring:
        print(scoring_key())
        return
    run = args.run
    try:
        with exclusive(sw):
            if args.publish is not None:
                report = publish_run(args.publish)
                told(report, outdated(report))
                return
            if run is None:
                run = llm_runs.create(llm_candidates.plan(args.select), args.select)
            print("run:", run)
            left_out(row for row in llm_runs.read_plan(run)["plan"]["excluded"] if row["reason"] == "same_entity")
            try:
                local_backend_run.run(run)
            except BaseException as error:
                # Stopped, and the original model is back. Otherwise recovery comes first, then --publish.
                if getattr(error, "untouched", True) is False and not os.path.lexists(sw.ROOT / "restore.json"):
                    with suppress(Exception):       # the state tells; the reason for the stop is what is shown
                        publish_run(run)
                raise
            print("測定が終わり、元のモデルに戻りました")
            told(publish_run(run))
    except sw.Refused as refusal:
        left_out(getattr(refusal, "excluded", ()))
        if getattr(refusal, "code", None) == "llm_run_cancelled":
            print(refusal, file=sys.stderr)
            sys.exit(20)
        if getattr(refusal, "untouched", True):
            refuse(refusal)
        sys.exit(str(refusal))
    except Exception as error:                      # its text could quote a case or a path
        sys.exit(f"{llm_runs.RunRefused('llm_run_failed')} ({type(error).__name__})")


def main():
    if sys.argv[1:2] == ["series"]:
        series(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__, epilog="series --help: 登録した複数の候補を順に測定")
    parser.add_argument("action", choices=("qwen", "inkling", "compare", "auto", "recover"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--expected-preset", help="画面で確認した比較対象")
    parser.add_argument("--publish", action="store_true", help="更新した比較集計を管理画面に表示")
    args = parser.parse_args()
    if args.action != "compare" or args.publish:
        sys.path.insert(0, str(REPO / "mcs"))
        import _mcs_path  # noqa: F401
        import llm_operation
        import llm_switch as sw
        import llm_transition
    if args.action != "compare":
        try:
            with exclusive(sw, recovering=args.action == "recover"):
                if args.action in ("auto", "recover"):
                    supervised(sw, args.directory, args.action, expected_preset=args.expected_preset)
                else:
                    measure(args.directory, args.action)
        except llm_operation.OperationRefused as refusal:
            if args.action in ("auto", "recover"):
                atomic_record(args.directory / "refused.json", {"code": refusal.code})
            refuse(refusal)
        except llm_transition.TransitionRefused as refusal:
            if not refusal.untouched:
                sys.exit(str(refusal))
            atomic_record(args.directory / "refused.json", {"code": refusal.code})
            refuse(refusal)
        except ChangedPreset:
            sys.exit(21)
        except Cancelled:
            sys.exit(20)
        return
    left, right = [json.loads((args.directory / (key + ".json")).read_text())
                   for key in ("qwen", "inkling")]
    results = {name: compare(left[name], right[name]) for name in CORPORA}
    if args.publish:
        try:
            with llm_operation.operation(sw.ROOT):
                publish_summary(results, sw.ROOT, sw.read_profile())
        except llm_operation.OperationRefused as refusal:
            refuse(refusal)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(r["regressions"] or r["inkling"]["errors"] or r["inkling"]["forbidden"]
           or r["qwen"]["errors"] for r in results.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
