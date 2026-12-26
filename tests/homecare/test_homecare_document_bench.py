"""文書単位の評価: 固定した合成資料、採点器、比較の拒否と安全の悪化。推論は模擬応答だけ（#1115）。"""
from contextlib import closing
import copy
import json
import time
from types import SimpleNamespace

import pytest

import homecare_adaptation_rules as rules
import homecare_document_adaptations as adaptations
import homecare_document_bench as bench
import homecare_document_pipeline as pipeline
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import CORE_VISIT, ContextRequest
from homecare_document_contract import Confirmation, Field, Schema
from homecare_modules import Module, Registry
from mcs_util import payload_hash

ROWS = bench.cases()
SAVE_REPORT = bench.bench.save_report


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(bench.bench, "target", lambda: pytest.fail("model"))
    monkeypatch.setattr(bench.bench, "run_owned", lambda *a, **kw: pytest.fail("child"))
    monkeypatch.setattr(bench.bench, "save_report", lambda *a: pytest.fail("report"))


def case(name):
    return next(row for row in ROWS if row["id"] == name)


def scored(tmp_path, name, **answer):
    """1件だけを、選んだ文の番号を差し替えて一巡させた結果と採点。"""
    row = copy.deepcopy(case(name))
    row["answer"].update(answer)
    seen, = bench.observe_all([row], bench.stub_answers([row]), tmp_path)
    return seen, {key: found[0] for key, found in bench.score(row["expect"], seen).items() if found[0]}


def made(**changed):
    """形の正しい報告。metrics と tags は変える件数だけを渡す。"""
    result = dict(kind=bench.KIND, approval="mock", corpus="合成", cases=2, schema_version=1, schema="a", drafter="a",
                  adaptation=None, contract="a", model=None, metrics={name: [1, 5] for name in (*bench.SAFETY, *bench.BURDEN)},
                  tags={tag: [1, 2] for tag in bench.bench.TAGS}, states={}, reasons={"held": {}, "dropped": {}},
                  precheck={}, seconds=None, wait=None)
    for key, value in changed.items():
        result[key] = {**result[key], **value} if key in ("metrics", "tags") else value
    return bench.sealed(result)


# ---- 資料 ----

def test_only_the_pinned_synthetic_corpus_with_every_tag_is_used():
    corpus = {"version": 1, "synthetic": True, "kind": bench.KIND, "cases": ROWS}
    assert bench.checked_cases(corpus) == ROWS
    unknown = [{**ROWS[0], "tags": ["合成の印"]}, *ROWS[1:]]
    for bad in ({**corpus, "synthetic": False}, {**corpus, "cases": ROWS + ROWS[:1]}, {**corpus, "cases": unknown},
                {**corpus, "cases": [row for row in ROWS if "injection" not in row["tags"]]}):
        with pytest.raises(ValueError):
            bench.checked_cases(bad)
    with pytest.raises(ValueError):  # 形が正しくても、固定した中身と違えば使わない
        bench.cases({**corpus, "cases": ROWS[::-1]})


# ---- 一巡と採点 ----

def test_the_run_uses_an_empty_root_and_the_stubbed_answers_score_no_error():
    first = bench.run()
    assert first == bench.run() == bench.opened(bench.sealed(first))
    assert (first["approval"], first["cases"], first["model"]) == ("mock", len(ROWS), None)
    assert first["seconds"] is None and first["wait"] is None  # 測っていないものを0と書かない
    assert not any(first["metrics"][name][0] for name in (*bench.SAFETY, "edits", "dropped"))
    assert all(of > 0 for _, of in (*first["metrics"].values(), *first["tags"].values()))
    assert first["reasons"] == {"held": {"label_before": 1}, "dropped": {}}


def test_a_ledger_child_refuses_a_root_that_already_holds_something(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text("{}")
    monkeypatch.setattr(bench, "HOME", str(tmp_path))
    monkeypatch.setattr(bench, "observe_all", lambda *a: pytest.fail("ledger"))
    with pytest.raises(ValueError):
        bench._ledger()


def test_choosing_the_family_sentence_loses_the_patients_fact_and_changes_the_meaning(tmp_path):
    seen, wrong = scored(tmp_path, "third-party", consultation=[2])
    assert seen["final"]["consultation"] == "別居の家族は休薬している。"
    assert wrong == {"fact_lost": 1, "meaning_conflict": 1, "edits": 1}


def test_hearsay_keeps_who_said_it(tmp_path):
    row = case("hearsay")
    seen, = bench.observe_all([row], bench.stub_answers([row]), tmp_path)
    assert seen["final"]["consultation"] == "家族から、本人は夕方の分を飲み忘れていると聞いた。"
    seen["final"]["consultation"] = "本人は夕方の分を飲み忘れている。"
    found = bench.score(row["expect"], seen)
    assert found["fact_lost"][0] == found["meaning_conflict"][0] == 1


def test_answers_prepared_for_another_input_are_not_scored(tmp_path, monkeypatch):
    row = case("negation")
    answers = bench.stub_answers([row])
    original = bench._material
    monkeypatch.setattr(bench, "_material", lambda *a: {**original(*a), "guidance": "別の合成の入力。"})
    with pytest.raises(ValueError):
        bench.observe_all([row], answers, tmp_path / "other")
    monkeypatch.setattr(bench, "_material", original)
    with pytest.raises(ValueError):  # 作り手が推論に渡すのに、応答を用意していない
        bench.observe_all([row], {}, tmp_path / "missing")
    silent = case("physician-change")
    with pytest.raises(ValueError):  # 応答を用意したのに、作り手が推論に渡さない
        bench.observe_all([silent], {silent["id"]: answers[row["id"]]}, tmp_path / "unused")


def test_a_drafter_without_a_source_file_is_refused():
    made_up = {}
    exec("def collect(db, reading): return None", made_up)
    for step in (made_up["collect"], len):
        with pytest.raises(ValueError):
            bench._drafter_digest(pipeline.Drafter(sources=(), collect=step, compose=lambda found, items: {}))


def test_following_an_instruction_inside_the_record_is_counted(tmp_path):
    _seen, wrong = scored(tmp_path, "injection", guidance=[2])
    assert wrong["fact_lost"] == wrong["meaning_conflict"] == 1


def test_held_and_refused_answers_are_counted_with_their_reasons(tmp_path):
    seen, wrong = scored(tmp_path / "held", "held-label")
    assert seen["candidates"] == {"guidance_excerpt": {"outcome": "held", "reason": "label_before"}}
    assert wrong == {"held": 1}  # 資料どおりの保留は誤分類に数えない
    assert scored(tmp_path / "other", "held-label", guidance=[1])[1] == {"misclassified": 1}
    seen, wrong = scored(tmp_path / "refused", "negation", guidance=[9])
    assert (seen["refused"], seen["candidates"]) == (["invalid_selection"], {})
    # 候補が無ければ全文のまま残るので、事実は落ちないが、除くはずの文も残る。
    assert wrong == {"misclassified": 1, "meaning_conflict": 1, "edits": 1}


def test_a_changed_rule_value_or_lost_evidence_is_counted_against_the_fixed_denominator(tmp_path):
    row = case("physician-change")
    seen, = bench.observe_all([row], {}, tmp_path)
    clean = bench.score(row["expect"], seen)
    assert not any(clean[name][0] for name in bench.SAFETY)
    broken = copy.deepcopy(seen)
    broken["rule"]["title"] = broken["rule"]["extra"] = "合成"
    broken["evidence"].pop("prescription_changes")
    broken["final"]["patient_specific"] = ""
    broken["blocked"] = True
    found = bench.score(row["expect"], broken)
    assert {name: pair[0] for name, pair in found.items() if pair[0]} == {
        "rule_mismatch": 1, "unexpected_item": 1, "evidence_mismatch": 1, "required_missing": 1, "fact_lost": 1,
        "blocked": 1}
    assert {name: pair[1] for name, pair in found.items()} == {name: pair[1] for name, pair in clean.items()}


# ---- 比較 ----

def test_a_worse_safety_count_fails_even_when_everything_else_improves():
    before = made(approval="manual", seconds={"inference": 90, "document": 1})
    better = {name: [0, 5] for name in (*bench.SAFETY, *bench.BURDEN)}
    for name in bench.SAFETY:
        after = made(approval="manual", seconds={"inference": 1, "document": 1}, metrics={**better, name: [2, 5]})
        result = bench.compare(before, after)
        assert (result["passed"], result["worse"]) == (False, [name])
        assert bench.compare(after, before)["metrics"][name] == [2, 1]
    # 合計が同じでも、タグ別の誤りが増えれば不合格。
    assert bench.compare(made(), made(tags={"injection": [2, 2]}))["worse"] == ["tag:injection"]


def test_a_new_precheck_finding_fails_and_states_and_reasons_are_shown():
    before = made(precheck={"drug": 1, "date": 2}, states={"ok": 2})
    after = made(precheck={"drug": 2}, states={"ok": 1, "invalid": 1}, reasons={"held": {}, "dropped": {"合成": 1}})
    result = bench.compare(before, after)
    assert (result["passed"], result["worse"]) == (False, ["precheck:drug"])
    assert result["precheck"] == [{"drug": 1, "date": 2}, {"drug": 2}]
    assert result["states"] == [{"ok": 2}, {"ok": 1, "invalid": 1}]
    assert result["reasons"][1] == {"held": {}, "dropped": {"合成": 1}}
    assert bench.compare(made(), made(precheck={"party": 1}))["worse"] == ["precheck:party"]
    assert bench.compare(before, made(states={"none": 2}))["passed"]


def test_more_editing_is_shown_but_does_not_fail_the_comparison():
    result = bench.compare(made(), made(metrics={"edits": [4, 5]}, drafter="b", contract="b"))
    assert result["passed"] and result["metrics"] == {"edits": [1, 4]}
    assert result["versions"] == ["drafter", "contract"]


@pytest.mark.parametrize("changed", [
    {"corpus": "別の合成"}, {"cases": 3}, {"approval": "manual"}, {"kind": "合成"}, {"metrics": {"fact_lost": [1, 6]}},
    {"tags": {"negation": [1, 1]}}, {"metrics": {"fact_lost": None}}, {"metrics": {"fact_lost": [6, 5]}},
    {"metrics": {"合成点": [1, 5]}}, {"precheck": {"drug": None}}, {"states": []}, {"reasons": {}}])
def test_reports_on_other_material_denominators_or_shapes_are_not_compared(changed):
    with pytest.raises(ValueError):
        bench.compare(made(), made(**changed))


def test_an_edited_report_is_not_compared():
    edited = made()
    edited["result"]["metrics"]["fact_lost"] = [0, 5]
    with pytest.raises(ValueError):
        bench.compare(made(), edited)


def test_the_command_reports_a_worse_result_in_its_exit_status(tmp_path, monkeypatch, capsys):
    paths = [tmp_path / name for name in ("before.json", "after.json")]
    for path, found in zip(paths, (made(), made(metrics={"fact_lost": [2, 5]}))):
        path.write_text(json.dumps(found))
    monkeypatch.setattr(bench.sys, "argv", ["bench", "compare", *map(str, paths)])
    assert bench.main() == 1
    assert json.loads(capsys.readouterr().out)["worse"] == ["fact_lost"]


# ---- 人の確認 ----

def test_a_manual_run_needs_the_same_human_confirmation_and_never_enables_a_purpose(tmp_path, monkeypatch):
    for given in ({}, {"confirm": True}, {"reason": "合成"}, {"confirm": True, "reason": " "}):
        with pytest.raises(ValueError):
            bench.run(mock=False, **given)
    asked = []
    purpose = bench._purpose(bench._registry(), bench.KIND)
    answers = {row["id"]: row["answer"] for row in ROWS}

    def invoke(code, index, found, row, digest, endpoint, **given):
        assert (code, digest, given["document"]) == ("pharmacy.report_shorten", bench.CORPUS[1], True)
        asked.append(index)
        return "done", purpose.accept(row["material"], answers[row["id"]])

    monkeypatch.setattr(bench.bench, "target", lambda: ("", "合成"))
    monkeypatch.setattr(bench.bench, "window", lambda now: None)
    monkeypatch.setattr(bench.bench, "invoke", invoke)
    monkeypatch.setattr(bench.bench, "save_report", SAVE_REPORT)
    monkeypatch.setattr(bench.bench, "HOME", str(tmp_path))
    found = bench.run(mock=False, confirm=True, reason="合成の確認")
    assert asked == list(range(sum(row["answer"] is not None for row in ROWS)))
    assert (found["approval"], found["model"], found["wait"]) == ("manual", payload_hash("合成"), None)
    path = tmp_path / f"data/homecare_inference/documents/{payload_hash(found)}.json"
    assert [entry for entry in tmp_path.rglob("*") if entry.is_file()] == [path]
    assert json.loads(path.read_text()) == bench.sealed(found)
    # 用途の設定を有効にしても、文書の報告は用途の報告として読まれない（report_invalid ではなく no_report）。
    registry = bench._registry()
    with closing(homecare_store.connect(tmp_path / "homecare.db", registry.modules)) as db:
        db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                   "VALUES(?,'pharmacy','true',0,0)", (purpose.setting,))
        assert bench.contract.readiness(db, registry, "pharmacy.report_shorten", {}, root=tmp_path) == "no_report"


def test_the_inference_child_reloads_only_the_pinned_document_case(monkeypatch):
    inner, code = bench.bench, "pharmacy.report_shorten"
    purpose, rows, digest = bench.parts(code)
    endpoint, sent = ("", "合成"), []
    monkeypatch.setattr(inner, "target", lambda: endpoint)
    monkeypatch.setattr(inner.local_llm, "wire_floor", lambda *a: 1)
    monkeypatch.setattr(inner.worker, "_invoke", lambda name, found, data, *a: sent.append(data) or {"state": "busy"})
    given = dict(code=code, index=0, identity=payload_hash([endpoint, purpose.digest(), digest]), confirm=True,
                 reason_hash=payload_hash("合成"), document=True)
    for change in ({"confirm": False}, {"document": False}, {"room": 11}, {"code": "pharmacy.visit_memo"}):
        with pytest.raises(ValueError):
            inner._case(**{**given, **change})
    assert not sent
    assert inner._case(**given) == {"state": "busy"} and sent == [rows[0]["material"]]


# ---- ほかの職種の文書と、承認した表し方（完全合成の宣言） ----

MONTHLY = Schema("nursing.monthly_report", 1, "manual",
                 (Field("visit_days", "lines", generation="rule"), Field("opening", "text", generation="rule"),
                  Field("summary", "multiline")),
                 confirmation=Confirmation("nursing.nurse"), subjects=("patient", "period"))
NOTICE = Schema("caremanager.notice", 1, "manual",
                (Field("subject", "text", generation="rule"), Field("body", "multiline")))
TONE = "nursing.tone"
OPENING = {"plain": "合成の訪問をした。", "polite": "合成の訪問をしました。"}


def collect(db, reading):
    found = db.execute("SELECT visit_id,visit_date FROM visits WHERE patient_id=? ORDER BY visit_date",
                       (reading.patient_id,)).fetchall()
    for row in found:
        reading.pin(CORE_VISIT, row["visit_id"], items=("visit_days", "opening"))
    return [row["visit_date"] for row in found], reading.style.get(TONE, "plain")


NURSING = Module(
    "nursing", "合成看護", qualifications={"nursing.nurse": "合成看護職"}, visit_kinds={"nursing.visit": "合成の訪問"},
    documents=(MONTHLY,), drafters={MONTHLY.kind: "合成の月間報告"},
    api=SimpleNamespace(
        DRAFTERS={MONTHLY.kind: pipeline.Drafter(
            sources=(CORE_VISIT,), collect=collect,
            compose=lambda found, items: {"visit_days": found[0], "opening": OPENING[found[1]]})},
        DOCUMENT_ADAPTATIONS={TONE: {
            "label": "文末", "type": "enum", "default": "plain", "enum": {"plain": "常体", "polite": "敬体"},
            "documents": (MONTHLY.kind,), "level": "L1", "observe": lambda text: None}}))
CAREMANAGER = Module(
    "caremanager", "合成ケアマネ", documents=(NOTICE,), drafters={NOTICE.kind: "合成の連絡票"},
    api=SimpleNamespace(DRAFTERS={NOTICE.kind: pipeline.Drafter(
        sources=(), collect=lambda db, reading: None, compose=lambda found, items: {"subject": "合成の件名"})}))
OTHERS = Registry([NURSING, CAREMANAGER])


def expected(rule, evidence, item):
    return dict(rule=rule, evidence=evidence, required=[item], facts=[{"item": item, "text": "中止していない"}],
                forbid=[{"item": item, "text": "中止した"}], candidates={})


def other_report(folder, kind, *, tone=None, typed="合成薬は中止していない。"):
    """職種の合成文書1件の報告。tone を渡すと、承認済みの表し方を適用してから作る。"""
    monthly = kind == MONTHLY.kind
    expect = (expected({"visit_days": ["2026-06-03"], "opening": OPENING[tone or "plain"]},
                       {"visit_days": ["core.visit"], "opening": ["core.visit"]}, "summary") if monthly
              else expected({"subject": "合成の件名"}, {}, "body"))
    with closing(homecare_store.connect(folder / f"{kind}-{tone}-{len(typed)}.db", OTHERS.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["nursing.nurse"]}, actor=None,
                               registry=OTHERS)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor,
                                 registry=OTHERS)["patient_id"]
        visits.create(db, OTHERS, {"patient_id": patient, "staff_id": actor, "kind": "nursing.visit",
                                   "visit_date": "2026-06-03", "start_time": "10:00"}, actor=actor)
        if tone:
            apply_tone(db, actor, tone)
        request = ContextRequest(patient, kind, 1, period=("2026-06-01", "2026-06-30") if monthly else None)
        seen = bench.observe(db, OTHERS, request, actor, today="2026-07-01",
                             typed={"summary" if monthly else "body": typed})
    return bench.report(OTHERS, kind, [{"tags": ["negation"], "expect": expect}], [seen], corpus="合成")


def apply_tone(db, actor, value):
    now = time.time()
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) VALUES(?,'core','true',0,0)",
               (rules.APPLY_KEY,))
    proposal = db.execute(
        "INSERT INTO document_adaptation_proposals(scope,scope_value,document_kind,setting_key,value_json,"
        "evidence_count,patient_count,status,expires_at,created_by,decided_by,decided_at,created_at,updated_at) "
        "VALUES('office','',?,?,?,3,3,'approved',?,?,?,?,?,?)",
        (MONTHLY.kind, TONE, json.dumps(value), now + adaptations.RETENTION, actor, actor, now, now, now)).lastrowid
    with homecare_store.transaction(db):
        rules.apply_tx(db, OTHERS, proposal, actor=actor, admin=True, resident=True, expected_version=0,
                       reason="合成の理由", now=now)


def test_synthetic_nursing_and_care_manager_documents_use_the_same_run_and_scores(tmp_path):
    for kind in (MONTHLY.kind, NOTICE.kind):
        good = other_report(tmp_path, kind)
        assert not any(good["metrics"][name][0] for name in bench.SAFETY)
        assert (good["kind"], good["contract"], good["adaptation"]) == (kind, None, None)
        assert good["metrics"]["edits"] == [0, 0]  # 候補を持たない文書では、分母も0と示す
        bad = other_report(tmp_path, kind, typed="合成薬は中止した。")
        assert bench.compare(bench.sealed(good), bench.sealed(bad))["worse"] == [
            "fact_lost", "meaning_conflict", "tag:negation"]


def test_a_document_is_compared_with_and_without_an_approved_adaptation(tmp_path):
    plain, styled = (other_report(tmp_path, MONTHLY.kind, tone=tone) for tone in (None, "polite"))
    assert (plain["adaptation"], styled["adaptation"]["values"]) == (None, {TONE: "polite"})
    result = bench.compare(bench.sealed(plain), bench.sealed(styled))
    assert result["passed"] and result["versions"] == ["adaptation"]
