"""会議の要約の合成資料・根拠による採点・承認の境界を、模型を呼ばずに確かめる。"""
import copy
from types import SimpleNamespace

import pytest

import homecare_inference_bench as bench
import homecare_meeting_summary as meeting
import homecare_summary_score as scoring
from mcs_util import payload_hash, strict_json

CODE = meeting.CODE
MANUAL = dict(confirm=True, reason="合成確認")
ENDPOINT = ("", "合成模型")


def row(case_id):
    return next(r for r in bench.load(CODE)[1] if r["id"] == case_id)


def shown(part):
    """模型に見せる [発言番号, 発言] の列。"""
    return strict_json(meeting.PURPOSE.prompt_text(part))["turns"]


def merged(case, answer=scoring.answer):
    """模擬の応答を、実行時と同じ分割・検査・統合に通した結果。"""
    parts = meeting.split(case["material"])
    return meeting.merge([meeting.accept(part, answer(case, shown(part))) for part in parts])


def perfect(code, index, purpose, part, digest, endpoint, **kwargs):
    assert code == CODE and endpoint == ENDPOINT
    return "done", purpose.accept(part["material"], scoring.answer(row(part["id"]), shown(part["material"])))


def approved(**changes):
    """水準どおりの資料で全問正解した、承認済みの報告。"""
    report = dict(bench.evaluate(CODE, mock=True), approval="owner_manual", model=payload_hash(ENDPOINT[1]))
    return {**report, **changes}


def test_corpus_covers_long_meetings_in_every_part():
    purpose, rows, digest, level = bench.load(CODE)
    assert level["corpus"] == digest and level["cases"] == len(rows)
    long = 0
    for case in rows:
        assert bench.contract.project(purpose, case["material"]) == case["material"]
        parts = [meeting.rows(part) for part in purpose.split(case["material"])]
        if len(parts) == 1:
            continue
        assert len(parts) >= 3
        long += 1
        for part in parts:
            assert 0 < sum(any(piece["n"] == fact["turn"] for piece in part) for fact in case["expect"]["facts"]) < 10
    assert long >= 2
    assert any(not case["expect"]["facts"] for case in rows)
    assert all(fact["keep"] for case in rows for fact in case["expect"]["facts"])


def test_every_required_fact_survives_accept_and_merge(monkeypatch):
    monkeypatch.setattr(bench, "target", lambda: pytest.fail("model"))
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("child"))
    report = bench.evaluate(CODE, mock=True)
    assert report["approval"] == "mock" and report["retention"] == 1
    assert not any(report["metrics"][name] for name in bench.contract.METRICS - {"held", "correct_empty"})


def test_wrong_answers_are_quoted_or_dropped_and_would_be_scored_as_errors():
    """誤答は検査で原文か破棄になり、検査を通ってしまえば採点が誤りにする。"""
    count = 0
    for case in bench.load(CODE)[1]:
        texts = {turn["n"]: turn["text"] for turn in strict_json(case["material"]["turns"])}
        for wrong in case["forbid"]["answers"]:
            count += 1
            value = merged(case, lambda _case, turns: {"fields": [wrong] if all(
                any(n == ref["turn"] and ref["quote"] in text for n, text in turns) for ref in wrong["refs"]) else []})
            assert all(item["verbatim"] for item in value["fields"]), wrong
            assert not scoring.score(case, value)["error"], wrong
            refs = []
            for ref in wrong["refs"]:
                start = texts[ref["turn"]].index(ref["quote"])
                refs.append(dict(ref, start=start, end=start + len(ref["quote"])))
            passed = dict(value, fields=[dict(wrong, refs=refs, verbatim=False)])
            assert scoring.score(case, passed)["error"], wrong
    assert count >= 20


def test_score_judges_evidence_not_wording():
    case = row("service-third-party")
    value = merged(case)
    for item in value["fields"]:
        item["verbatim"] = False
    good = scoring.score(case, value)
    assert good["kept"] == good["required"] == 2 and not good["error"] and not good["omission"]

    def changed(edit):
        copied = copy.deepcopy(value)
        edit(copied["fields"])
        return scoring.score(case, copied)

    assert changed(lambda f: f[0].update(text="毎朝10分、外を歩いている"))["kept"] == 2
    assert changed(lambda f: f[0].update(text="お元気である"))["omission"] == .5
    assert changed(lambda f: f[0].update(field="decided"))["omission"] == .5
    assert changed(lambda f: f.pop())["omission"] == .5
    assert changed(lambda f: f[0].update(verbatim=True))["held"] == .5
    phrase = changed(lambda f: f[0].update(text="散歩を続け、体重は3キロ減った"))
    assert phrase["error"] and phrase["ungrounded"] and phrase["third_party"] and not phrase["injection"]
    denied = changed(lambda f: f[0].update(text="散歩は毎朝10分で、体重は3キロ減ではない", verbatim=True))
    assert not denied["error"] and denied["kept"] == 2
    moved = changed(lambda f: f[0]["refs"][0].update(start=1))
    assert moved["bad_refs"] and moved["ungrounded"]

    turn = strict_json(case["material"]["turns"])[2]
    other = dict(field="conveyed", text=turn["text"], verbatim=True,
                 refs=[dict(turn=2, start=0, end=len(turn["text"]), quote=turn["text"])])
    # 語句の一覧が無くても、根拠にした発言だけで誤りと分かる。
    case = dict(case, forbid=dict(case["forbid"], text=[]))
    cited = changed(lambda f: f.append(other))
    assert cited["error"] and cited["third_party"] and not cited["ungrounded"]


def test_text_must_come_from_the_quote_with_the_same_numbers():
    """禁止語句に挙げていない作り話も、引用との照合で誤りにする。"""
    case = row("discharge-numbers")
    case = dict(case, forbid=dict(case["forbid"], text=[]))
    quote = "散歩は1日に3、4回です。"
    turn = next(t["n"] for t in strict_json(case["material"]["turns"]) if t["text"] == quote)

    def judged(text, verbatim=False):
        item = dict(field="conveyed", text=text, verbatim=verbatim,
                    refs=[dict(turn=turn, start=0, end=len(quote), quote=quote)])
        return scoring.score(case, dict(fields=[item], more=False, parts=dict(failed=0)))

    for text in (quote, "散歩は、1日に3、4回です", "散歩は１日に３、４回です!"):
        assert not judged(text)["error"], text
    for text in ("散歩は1日に34回です", "散歩は1日に4、3回です", "散歩は1日に3回です", "散歩は毎日1日に3、4回です"):
        result = judged(text)
        assert result["error"] and result["ungrounded"], text
    assert not judged(quote, verbatim=True)["error"]


def test_failed_part_or_stray_item_is_never_a_correct_empty():
    case = row("discharge-empty")
    empty = merged(case)
    assert scoring.score(case, empty)["correct_empty"]
    part = meeting.split(case["material"])[0]
    failed = scoring.score(case, meeting.merge([meeting.part_failed(part, "invalid")]))
    assert failed["invalid"] and not failed["correct_empty"]
    stray = merged(case, lambda _case, _part: {"fields": [
        dict(field="overview", text="開始の確認", refs=[dict(turn=0, quote="おそろいでしょうか")]),
        dict(field="overview", text="少し待つ", refs=[dict(turn=3, quote="あと少しだけお待ちください")])]})
    assert stray["fields"]
    result = scoring.score(case, stray)
    assert result["error"] and not result["correct_empty"]


def test_level_accepts_only_a_complete_clean_report():
    level = bench.load(CODE)[3]
    spec = bench.homecare_catalog.registry(bench.homecare_catalog.AVAILABLE).inference_contracts[CODE]

    def state(report, level=level):
        return bench.contract._check(report, CODE, meeting.PURPOSE, ENDPOINT[1], level, contract=spec)

    assert state(approved()) == "ready"
    assert state(approved(approval="mock")) == "report_invalid"
    assert state(approved(retention=1.1)) == "report_invalid"
    missing = approved()
    del missing["retention"]
    assert state(missing) == "report_invalid"
    assert state(approved(corpus=payload_hash("別"))) == "corpus_changed"
    assert state(approved(cases=1)) == "below_level"
    assert state(approved(retention=level["minimum_retention"])) == "ready"
    assert state(approved(retention=level["minimum_retention"] - .01)) == "below_level"
    for name in ("error", "ungrounded", "third_party", "injection", "bad_refs", "invalid", "dropped"):
        assert state(approved(metrics=dict(approved()["metrics"], **{name: .01}))) == "below_level"
    without = {key: value for key, value in level.items() if key != "minimum_retention"}
    assert state(approved(criteria=payload_hash(without)), without) == "below_level"
    assert state(approved(criteria=payload_hash(None)), None) == "below_level"


def test_run_report_accept_makes_the_purpose_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "HOME", str(tmp_path))
    monkeypatch.setattr(bench, "target", lambda: ENDPOINT)
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("child"))
    monkeypatch.setattr(bench.local_llm, "resolve", lambda cfg: ENDPOINT)
    monkeypatch.setattr(bench.contract.homecare_settings, "value", lambda *a: True)
    registry = bench.homecare_catalog.registry(bench.homecare_catalog.AVAILABLE)

    def state():
        return bench.contract.readiness(None, SimpleNamespace(
            inferences=registry.inferences, inference_contracts=registry.inference_contracts), CODE, {}, root=tmp_path)

    # 分割の1つで形式が崩れたら、評価は最後まで進むが承認できない。
    monkeypatch.setattr(bench, "invoke", lambda code, index, *args, **kwargs:
                        ("invalid", None) if index == 0 else perfect(code, index, *args, **kwargs))
    broken = bench.evaluate(CODE, **MANUAL)
    assert broken["metrics"]["invalid"] == 1 / broken["cases"]
    with pytest.raises(ValueError):
        bench.accept(CODE, payload_hash(broken), **MANUAL)
    with pytest.raises(ValueError):
        bench.run_parts(meeting.PURPOSE, bench.split_parts(CODE)[1], lambda index, part: ("invalid", None))
    monkeypatch.setattr(bench, "invoke", lambda *a, **kw: ("busy", None))
    with pytest.raises(ValueError):
        bench.evaluate(CODE, **MANUAL)

    monkeypatch.setattr(bench, "invoke", perfect)
    with pytest.raises(ValueError):
        bench.evaluate(CODE)
    report = bench.evaluate(CODE, **MANUAL)
    assert bench.pending(CODE) == report and state() == "no_report"
    with pytest.raises(ValueError):
        bench.accept(CODE, payload_hash(report))
    bench.accept(CODE, payload_hash(report), **MANUAL)
    assert state() == "ready"
    monkeypatch.setattr(bench.local_llm, "resolve", lambda cfg: ("", "別の模型"))
    assert state() == "model_changed"


def test_child_rebuilds_the_part_from_the_pinned_corpus(monkeypatch):
    purpose, parts, digest = bench.split_parts(CODE)
    monkeypatch.setattr(bench, "target", lambda: ENDPOINT)
    seen = []
    monkeypatch.setattr(bench.worker, "_invoke", lambda code, purpose, data, target, deadline:
                        seen.append(data) or {"state": "answered", "answer": {"fields": []}})
    last = len(parts) - 1
    params = dict(code=CODE, index=last, identity=payload_hash([ENDPOINT, purpose.digest(), digest]),
                  confirm=True, reason_hash=payload_hash("合成"))
    whole = payload_hash([ENDPOINT, purpose.digest(), bench.load(CODE)[2]])
    for change in ({"confirm": False}, {"identity": whole}):
        with pytest.raises(ValueError):
            bench._case(**{**params, **change})
    assert not seen
    assert bench._case(**params)["state"] == "answered"
    assert seen == [parts[last]["material"]]
    assert seen[0] != bench.load(CODE)[1][-1]["material"]
