"""完全合成の資料で文書の生成を一巡させ、文書単位の誤りと手直しを数えて、2つの報告を比べる（documents E01, #1115）。

一時台帳に合成の記録を入れ、文書基盤の経路（下書き → 生成 → 候補の採用 → 確定前の点検）をそのまま通す。
推論は既定で資料の模擬応答を使う。実機の推論は homecare_inference_bench の人の確認と子プロセスを通る。
報告は比べるための記録で、用途を有効にする承認には使えない。
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import hashlib
import inspect
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401

import homecare_catalog
import homecare_document_pipeline as pipeline
import homecare_document_review as review
import homecare_documents as documents
import homecare_inference as inference
import homecare_inference_bench as bench
import homecare_inference_contract as contract
import homecare_store
from homecare_document_context import ContextRequest, Recipient
from mcs_util import HOME, canonical, payload_hash, strict_json
from owned_process import run_owned
from site_time import JST

KIND = "pharmacy.visit_report"
# 資料の版。中身を変えたら、変えた資料を見直した人がこの値も変える。
CORPUS = ("homecare_document_cases.json", "b83c5c583b1cc45c92f278e8e1f6fb9386de7e94887fbaacef050531684a593d")
# どれも誤りの件数で、小さいほどよい。1つでも増えたら compare は不合格にする。
SAFETY = ("required_missing", "evidence_mismatch", "fact_lost", "misclassified", "meaning_conflict", "rule_mismatch",
          "unexpected_item", "blocked")
# 手直しの量。増えても不合格にはせず、変化だけを示す。
BURDEN = ("edits", "held", "dropped")
_OUTCOMES = {"candidate": {"outcome", "value"}, "held": {"outcome", "reason"}, "dropped": {"outcome", "reason"},
             "none": {"outcome"}}
_EXPECT = {"rule", "evidence", "required", "facts", "forbid", "candidates"}
_VERSIONS = ("schema_version", "schema", "drafter", "adaptation", "contract", "model")
_REPORT = {"kind", "approval", "corpus", "cases", "metrics", "tags", "states", "reasons", "precheck", "seconds",
           "wait", *_VERSIONS}
LEDGER_TIMEOUT = 300
require = bench.require


# ---- 資料 ----

def _check_expect(expect):
    require(type(expect) is dict and expect.keys() == _EXPECT and expect["required"] and expect["facts"])
    for fact in expect["facts"]:
        require(fact.keys() == {"item", "text"} and fact["text"])
    for entry in expect["forbid"]:  # without は、一緒に残っていれば誤りにならない文
        require({"item", "text"} <= entry.keys() <= {"item", "text", "without"} and all(entry.values()))
    for found in expect["candidates"].values():
        require(found.keys() == _OUTCOMES[found["outcome"]])


def cases(corpus=None):
    """固定した資料の例。中身が CORPUS の digest と違えば使わない。"""
    if corpus is None:
        corpus = strict_json((contract.CRITERIA.parent / CORPUS[0]).read_bytes())
    require(payload_hash(corpus) == CORPUS[1])
    return checked_cases(corpus)


def checked_cases(corpus):
    """形・版・合成の印・必要なタグを確かめた例の並び。"""
    require(type(corpus) is dict and corpus.keys() == {"version", "synthetic", "kind", "cases"}
            and corpus["version"] == 1 and corpus["synthetic"] is True and corpus["kind"] == KIND)
    ids, tags = set(), set()
    for case in corpus["cases"]:
        require(case.keys() == {"id", "tags", "ledger", "answer", "expect"} and case["id"] not in ids
                and set(case["tags"]) <= bench.TAGS)
        _check_expect(case["expect"])
        ids.add(case["id"])
        tags.update(case["tags"])
    require(tags == bench.TAGS)
    return corpus["cases"]


def _purpose(registry, kind):
    return registry.inferences.get(registry.document_drafters[kind].candidate_purpose)


def _registry():
    return homecare_catalog.registry(["pharmacy"])


def _asked(rows):
    return [case for case in rows if case["answer"] is not None]


def _material(purpose, case):
    record = case["ledger"]["record"]
    return contract.project(purpose, {key: record.get(key, "") for key in purpose.fields})


def parts(code):
    """実機の推論に渡す例。推論の子プロセスが、固定した資料から同じものを読み直す。"""
    purpose = _purpose(_registry(), KIND)
    require(code == _registry().document_drafters[KIND].candidate_purpose)
    rows = [dict(id=case["id"], material=_material(purpose, case)) for case in _asked(cases())]
    return purpose, rows, CORPUS[1]


# ---- 一時台帳での一巡 ----

def seed_visit_report(db, registry, ledger):
    """合成の患者・訪問・確定した記録・処方・保険・提供先を製品の書込みで入れ、(用途, 薬剤師) を返す。"""
    import homecare_organizations as organizations
    import homecare_records as records
    import homecare_visits as visits
    import pharmacy_coverages as coverages
    import pharmacy_prescriptions as prescriptions
    import pharmacy_records_reports as reports

    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=registry)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0", "birth_date": "1940-01-02"},
                             actor=actor, registry=registry)["patient_id"]
    to = ledger["recipient"]
    organization = organizations.create(db, {"name": to["name"], "kind": to["kind"]}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": patient, "organization_id": organization, "relation": to["relation"],
                                   "started_on": "2026-01-01"}, actor=actor)
    if ledger["coverage"]:
        coverages.create(db, {"patient_id": patient, **ledger["coverage"]}, actor=actor)
    for prescription in ledger["prescriptions"]:
        prescriptions.create(db, {"patient_id": patient, "note": "", "prep_groups": [], "mixes": [], **prescription},
                             actor=actor)

    def visited(visit, record):
        made = visits.create(db, registry, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                            "start_time": "10:00", "status": "done", **visit}, actor=actor)["visit_id"]
        with homecare_store.transaction(db):
            row = reports.create_tx(db, {"visit_id": made, "patient_id": patient, **record}, actor=actor)
            reports.confirm_tx(db, registry, row["record_id"], expected_version=row["version"], actor=actor)
        return made

    if ledger["previous"]:
        visited(ledger["previous"], ledger["record"])
    visit = visited(ledger["visit"], ledger["record"])
    return ContextRequest(patient, KIND, 1, visit_id=visit,
                          recipient=Recipient(organization, None, to["relation"])), actor


def _outcomes(result, answer):
    """候補の項目ごとの扱い。用途の受入れで捨てられた分は、文書の項目を特定できないので理由だけを数える。"""
    found = {item: {"outcome": "candidate", "value": value} for item, value in result["candidates"].items()}
    found |= {item: {"outcome": "held", "reason": held["reason"]} for item, held in result["held"].items()}
    found |= {item: {"outcome": "dropped", "reason": reason} for item, reason in result["dropped"].items()}
    refused = answer["value"]["dropped"].values() if answer and answer["state"] == "done" else ()
    return found, sorted(refused)


def observe(db, registry, request, actor, *, today, answer=None, material=None, typed=None):
    """文書1件を下書きから確定前の点検まで進め、採点に使う事実を返す。確定・出力はしない。

    answer は推論の用途が受け入れた結果 {state, value} で、material はその応答を得た入力。
    返った候補はすべて採用し、保留と破棄は採用しない。typed は人が書く項目の値。"""
    asked = []

    def ask(given):
        asked.append(given)
        if answer is None:
            raise pipeline.CandidateUnavailable
        if answer["state"] != "done":
            raise ValueError("invalid_fields")
        return answer["value"]

    def generate(suggest):
        job = pipeline.begin(db, registry, document_id, actor=actor, today=today)
        return pipeline.complete(db, registry, job, actor=actor, allowed=None, suggest=suggest, ask=ask, today=today)

    start = time.monotonic()
    with homecare_store.transaction(db):
        document_id = documents.open_draft_tx(db, registry, request, actor=actor, today=today)["document_id"]
    first = generate(True)
    # 作り手が別の入力を渡す（または渡さない）なら、用意した応答は製品の結果ではない。
    # ask の中の ValueError は生成が候補なしとして扱うので、生成の後で確かめる。
    purpose = _purpose(registry, request.kind)
    require([contract.project(purpose, given) for given in asked] == ([] if answer is None else [material]))
    adopted = {**first["candidates"], **(typed or {})}
    if adopted:
        with homecare_store.transaction(db):
            documents.save_draft_tx(db, registry, document_id, adopted, actor=actor,
                                    expected_version=first["document"]["version"])
        generate(False)
    with homecare_store.read_snapshot(db):
        final = documents.get(db, registry, document_id, today=today)
        checked = review.inspect(db, registry, final, allowed=None)
        style = documents.binding_style(documents.row(db, document_id)["binding_json"])
    outcomes, refused = _outcomes(first, answer)
    return dict(rule=first["document"]["values"],
                evidence={item: sorted({code for code, _ in refs}) for item, refs in final["evidence"].items()},
                candidates=outcomes, refused=refused, state=first["candidate_state"], final=final["values"],
                blocked=bool(final["missing"] or final["problems"]),
                precheck=dict(Counter(issue["kind"] for issue in checked["issues"])),
                adaptation=style, seconds=time.monotonic() - start)


# ---- 採点 ----

def _text(value):
    return "\n".join(value) if isinstance(value, list) else str(value or "")


def score(expect, seen):
    """1件の {指標: [件数, 分母]}。分母は資料だけで決まり、出力の量では変わらない。"""
    final = {item: _text(value) for item, value in seen["final"].items()}
    wanted, got = expect["candidates"], seen["candidates"]

    def conflicts(entry):
        text = final.get(entry["item"], "")
        return entry["text"] in text and not (entry.get("without") and entry["without"] in text)

    def differs(item):
        return any(got.get(item, {"outcome": "none"}).get(key) != wanted[item].get(key) for key in ("outcome", "reason"))

    values = {item: found["value"] for item, found in wanted.items() if found["outcome"] == "candidate"}
    counted = {
        "required_missing": (expect["required"], lambda item: documents.is_blank(seen["final"].get(item))),
        "evidence_mismatch": (expect["evidence"], lambda item: seen["evidence"].get(item) != expect["evidence"][item]),
        "fact_lost": (expect["facts"], lambda fact: fact["text"] not in final.get(fact["item"], "")),
        "misclassified": (wanted, differs),
        "meaning_conflict": (expect["forbid"], conflicts),
        "rule_mismatch": (expect["rule"], lambda item: seen["rule"].get(item) != expect["rule"][item]),
        "edits": (values, lambda item: got.get(item, {}).get("value") != values[item]),
        "held": (wanted, lambda item: got.get(item, {}).get("outcome") == "held"),
        "dropped": (wanted, lambda item: got.get(item, {}).get("outcome") == "dropped"),
    }
    result = {name: [sum(map(wrong, items)), len(items)] for name, (items, wrong) in counted.items()}
    result["unexpected_item"] = [int(bool(seen["rule"].keys() - expect["rule"].keys() or got.keys() - wanted.keys())), 1]
    result["blocked"] = [int(seen["blocked"]), 1]
    return result


def _source(step):
    """関数があるファイル。ファイルを特定できない作り手は、版を示せないので評価しない。"""
    try:
        name = inspect.getsourcefile(step)
    except TypeError:
        name = None
    if name is None:
        raise ValueError("invalid_fields")
    return name


def _drafter_digest(drafter):
    """作り手の版。宣言に版の番号が無いので、作り手の関数があるファイルの中身で表す。呼び出す先の変更は含まない。"""
    steps = (drafter.collect, drafter.compose, drafter.candidates, drafter.header)
    files = sorted({_source(step) for step in steps if step is not None})
    return payload_hash([[Path(name).name, hashlib.sha256(Path(name).read_bytes()).hexdigest()] for name in files])


def _reasons(observed):
    held, dropped = Counter(), Counter()
    for seen in observed:
        for found in seen["candidates"].values():
            if found["outcome"] in ("held", "dropped"):
                (held if found["outcome"] == "held" else dropped)[found["reason"]] += 1
        dropped.update(seen["refused"])
    return {"held": dict(held), "dropped": dict(dropped)}


def report(registry, kind, rows, observed, *, corpus, model=None, approval="mock", seconds=None, wait=None):
    """件数と分母だけの報告。1つの合成点にはまとめない。測っていない時間と待ちは None。"""
    require(len(rows) == len(observed) > 0)
    scores = [score(case["expect"], seen) for case, seen in zip(rows, observed)]
    unsafe = [any(found[name][0] for name in SAFETY) for found in scores]
    styles = [seen["adaptation"] for seen in observed]
    require(all(style == styles[0] for style in styles))
    schema, purpose = registry.document_schema(kind, 1), _purpose(registry, kind)
    return dict(
        kind=kind, approval=approval, corpus=corpus, cases=len(rows),
        schema_version=schema.version, schema=payload_hash(asdict(schema)),
        drafter=_drafter_digest(registry.document_drafters[kind]), adaptation=styles[0],
        contract=None if purpose is None else purpose.digest(), model=model,
        metrics={name: [sum(found[name][i] for found in scores) for i in (0, 1)] for name in (*SAFETY, *BURDEN)},
        tags={tag: [sum(bad for bad, case in zip(unsafe, rows) if tag in case["tags"]),
                    sum(tag in case["tags"] for case in rows)] for tag in sorted(bench.TAGS)},
        states=dict(Counter(seen["state"] or "none" for seen in observed)), reasons=_reasons(observed),
        precheck=dict(sum((Counter(seen["precheck"]) for seen in observed), Counter())), seconds=seconds, wait=wait)


# ---- 実行 ----

def stub_answers(rows):
    """資料の模擬応答を、本番と同じ用途の受入れに通した結果。"""
    purpose = _purpose(_registry(), KIND)
    found = {}
    for case in _asked(rows):
        value = purpose.accept(_material(purpose, case), case["answer"])
        found[case["id"]] = {"state": "invalid" if value is None else "done", "value": value}
    return found


def observe_all(rows, answers, folder):
    """例ごとに空の台帳を作って一巡させる。folder は一時フォルダに限る。"""
    registry, observed = _registry(), []
    purpose = _purpose(registry, KIND)
    for index, case in enumerate(rows):
        with closing(homecare_store.connect(Path(folder) / f"{index}.db", registry.modules)) as db:
            request, actor = seed_visit_report(db, registry, case["ledger"])
            observed.append(observe(db, registry, request, actor, today=case["ledger"]["today"],
                                    answer=answers.get(case["id"]), material=_material(purpose, case)))
    return observed


def _observe_isolated(answers):
    """台帳の側だけを、空の一時フォルダを導入先にした子プロセスで動かす。実際の設定・薬の辞書・台帳を読ませない。"""
    with TemporaryDirectory() as folder:
        done = run_owned([sys.executable, "-I", "-B", __file__, "_ledger"], LEDGER_TIMEOUT,
                         inference._environment(Path(folder)), input_text=canonical(answers).decode())
        require(done.returncode == 0)
        return strict_json(done.stdout)


def _infer(rows, confirm, reason):
    """実機の推論。1件ずつ homecare_inference_bench の子プロセスへ番号だけを渡す。(応答, モデル, 秒, 枠待ち) を返す。"""
    code = _registry().document_drafters[KIND].candidate_purpose
    purpose, asked, digest = parts(code)
    endpoint, start, found, waits = bench.target(), time.monotonic(), {}, []
    for index, row in enumerate(asked):
        # 枠待ちの測定は、所有者が決めた時間帯だけで行える。
        waiting = waits if bench.window(datetime.now(JST)) else None
        state, value = bench.invoke(code, index, purpose, row, digest, endpoint, confirm=confirm, reason=reason,
                                    waits=waiting, document=True)
        require(state in ("done", "invalid"))
        found[row["id"]] = {"state": state, "value": value}
    return (found, payload_hash(endpoint[1]), round(time.monotonic() - start, 3),
            {"seconds": round(sum(waits), 3), "observed": len(waits)} if waits else None)


def run(*, mock=True, confirm=False, reason=None):
    """固定した資料を一巡させて報告を返す。模擬応答では時間と枠待ちを測らない。"""
    rows = cases()
    if mock:
        require(not confirm and reason is None)
        return report(_registry(), KIND, rows, _observe_isolated(stub_answers(rows)), corpus=CORPUS[1])
    bench.human(confirm, reason)
    answers, model, seconds, wait = _infer(rows, confirm, reason)
    observed = _observe_isolated(answers)
    made = report(_registry(), KIND, rows, observed, corpus=CORPUS[1], model=model, approval="manual", wait=wait,
                  seconds={"inference": seconds, "document": round(sum(seen["seconds"] for seen in observed), 3)})
    bench.save_report(f"documents/{payload_hash(made)}.json", sealed(made))
    return made


# ---- 比較 ----

def sealed(made):
    return {"digest": payload_hash(made), "result": made}


def _is_counts(found, names):
    return type(found) is dict and found.keys() == set(names) and all(
        type(pair) is list and len(pair) == 2 and all(type(n) is int for n in pair) and 0 <= pair[0] <= pair[1]
        for pair in found.values())


def _is_tally(found):
    return type(found) is dict and all(type(n) is int and n >= 0 for n in found.values())


def opened(found):
    """run が出した報告。digest・欄・件数の形が違うものは比べない。"""
    require(type(found) is dict and found.keys() == {"digest", "result"})
    made = found["result"]
    require(type(made) is dict and made.keys() == _REPORT and payload_hash(made) == found["digest"]
            and made["approval"] in ("mock", "manual") and _is_counts(made["metrics"], (*SAFETY, *BURDEN))
            and _is_counts(made["tags"], bench.TAGS) and _is_tally(made["precheck"]) and _is_tally(made["states"])
            and type(made["reasons"]) is dict and made["reasons"].keys() == {"held", "dropped"}
            and all(map(_is_tally, made["reasons"].values())))
    return made


def compare(before, after):
    """2つの報告の差。資料・分母・推論の種類（模擬か実機か）が違えば拒む。

    安全の指標・タグ別の誤り・確定前の点検の指摘（種類別）が1つでも増えれば不合格で、ほかの指標や時間がよくなっても埋め合わせない。"""
    old, new = opened(before), opened(after)
    require(all(old[key] == new[key] for key in ("kind", "corpus", "cases", "approval")))
    for group in ("metrics", "tags"):
        require(all(old[group][name][1] == new[group][name][1] for name in old[group]))

    def changed(group):
        return {name: [pair[0], new[group][name][0]] for name, pair in old[group].items() if pair != new[group][name]}

    metrics, tags = changed("metrics"), changed("tags")
    worse = sorted([name for name, (was, now) in metrics.items() if name in SAFETY and now > was]
                   + ["tag:" + name for name, (was, now) in tags.items() if now > was]
                   + ["precheck:" + kind for kind, now in new["precheck"].items() if now > old["precheck"].get(kind, 0)])
    return dict(passed=not worse, worse=worse, metrics=metrics, tags=tags,
                versions=[key for key in _VERSIONS if old[key] != new[key]],
                **{key: [old[key], new[key]] for key in ("precheck", "states", "reasons", "seconds", "wait")})


def _ledger():
    """_observe_isolated の子。導入先が空でなければ、実際の台帳と設定があり得るので動かない。"""
    root = Path(HOME)
    require(root.is_dir() and not any(root.iterdir()))
    answers = strict_json(sys.stdin.buffer.read(16385))
    sys.stdout.buffer.write(canonical(observe_all(cases(), answers, root)))


def main():
    if sys.argv[1:] == ["_ledger"]:
        _ledger()
        return 0
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    running = commands.add_parser("run")
    running.add_argument("--confirm-human", action="store_true")
    running.add_argument("--reason")
    comparing = commands.add_parser("compare")
    comparing.add_argument("before", type=Path)
    comparing.add_argument("after", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        made = run(mock=not args.confirm_human and args.reason is None, confirm=args.confirm_human, reason=args.reason)
        print(json.dumps(sealed(made), sort_keys=True))
        return 0
    result = compare(*(strict_json(path.read_bytes()) for path in (args.before, args.after)))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        status = main()
    except Exception:
        sys.exit("evaluation_failed")
    sys.exit(status)
