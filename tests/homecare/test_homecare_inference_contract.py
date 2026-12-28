"""合成の用途で項目の境界と評価報告の失効を確かめる。"""
from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_inference_contract as contract
from homecare_modules import Module, Registry
from mcs_util import payload_hash

CODE = "sample.sort"
PURPOSE = contract.Purpose("合成", "sample.enabled", {"number": int}, int, dict, "番号を返す",
                           {"type": "object"}, 50, 100, 1, lambda data, answer: answer)


def module(purpose=PURPOSE, code=CODE, default=False):
    return Module("sample", "合成", api=SimpleNamespace(INFERENCES={code: purpose}),
                  settings={"sample.enabled": {"type": "bool", "default": default, "label": "合成"}})


def test_registry():
    inferences = Registry([], bundled=[module()]).inferences
    assert CODE not in inferences and set(inferences) == {"core.meeting_summary"}
    for bad in (module(code="other.sort"), module(code="sample../sort"), module(default=True),
                module(replace(PURPOSE, setting="sample.absent")), module(replace(PURPOSE, max_tokens=1400)),
                module(replace(PURPOSE, max_chars=4001)), module(replace(PURPOSE, accept=None))):
        with pytest.raises(ValueError):
            Registry([], bundled=[bad])


def test_split_cases_need_a_pinned_corpus():
    corpus = ("cases.json", payload_hash(1))
    assert contract.InferenceContract(corpus=corpus, split_cases=True).split_cases
    for params in (dict(split_cases=True), dict(corpus=corpus, split_cases=1), dict(visit_script=True, split_cases=True)):
        with pytest.raises(ValueError):
            contract.InferenceContract(**params)


def test_only_declared_scalars():
    private = dict(name="合成 花子", address="合成町", phone="合成", keyperson_phone="合成",
                   contact_phone="合成", contact_note="合成", access_note="合成", keyperson_note="合成")
    row = dict(private, number=1, body="合成の全文", nested={"number": 1})
    assert contract.project(PURPOSE, row) == {"number": 1}
    for bad in (None, {}, {"number": True}, {"number": "1"}, {"number": row}, {"number": [row]}):
        with pytest.raises(ValueError):
            contract.project(PURPOSE, bad)
    p = replace(PURPOSE, fields={"number": int, **dict.fromkeys(private, str)})
    assert contract.project(p, row)["phone"] == "合成"
    with pytest.raises(TypeError):
        contract.project(p, row, destination="cloud")


def test_readiness(tmp_path, monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE homecare_settings(key, value_json)")
    registry = Registry([module()])
    monkeypatch.setattr(contract.local_llm, "resolve", lambda cfg: ("", "合成"))
    criteria = tmp_path / "criteria.json"
    monkeypatch.setattr(contract, "CRITERIA", criteria)
    path = tmp_path / "data/homecare_inference" / (CODE + ".json")
    path.parent.mkdir(parents=True)

    def state():
        return contract.readiness(db, registry, CODE, {}, root=tmp_path)

    assert state() == "off"
    db.execute("INSERT INTO homecare_settings VALUES (?, 'true')", (PURPOSE.setting,))
    assert state() == "no_report"
    level = dict(corpus=payload_hash(1), cases=10, maximum=dict.fromkeys(contract.METRICS, 0))
    record = dict(purpose=CODE, destination="local", approval="owner_manual", cases=10, seconds=1,
                  metrics=level["maximum"], model=payload_hash("合成"), contract=PURPOSE.digest(),
                  corpus=level["corpus"], criteria=payload_hash(level))
    def install(report):
        path.write_text(json.dumps(report))
        digest = payload_hash(report)
        receipt = path.parent / "receipts" / (digest + ".json")
        receipt.parent.mkdir(exist_ok=True)
        receipt.write_text(json.dumps(dict(report=digest, reason=payload_hash("合成"), at=1)))
        receipt.chmod(0o600)
    install(record)
    path.chmod(0o600)
    criteria.write_text("{}")
    assert state() == "below_level"
    criteria.write_text(json.dumps({CODE: level}))
    assert state() == "ready"
    criteria.write_text(json.dumps({CODE: dict(level, max_age_days=1)}))
    assert state() == "expired"
    criteria.write_text(json.dumps({CODE: level}))
    path.chmod(0o644)
    assert state() == "report_invalid"
    path.chmod(0o600)
    for change, expected in [
        (dict(approval="mock"), "report_invalid"), (dict(body="合成"), "report_invalid"),
        (dict(metrics=dict(record["metrics"], note="合成")), "report_invalid"),
        (dict(model=payload_hash("別")), "model_changed"),
        (dict(contract=replace(PURPOSE, version=2).digest()), "contract_changed"),
        (dict(corpus=payload_hash(2)), "corpus_changed"),
        (dict(criteria=payload_hash(3)), "below_level"),
        (dict(metrics=dict(record["metrics"], error=0.1)), "below_level"),
    ]:
        install({**record, **change})
        assert state() == expected
    db.close()


def test_closed_ledger(tmp_path):
    db = sqlite3.connect(":memory:")
    db.close()
    assert contract.readiness(db, Registry([module()]), CODE, {}, root=tmp_path) == "unavailable"


def test_split_and_merge_are_one_contract():
    for params in (dict(split=list), dict(merge=list), dict(split=True, merge=list)):
        with pytest.raises(ValueError):
            contract.declarations(module(replace(PURPOSE, **params)))
    purpose = replace(PURPOSE, split=list, merge=list)
    assert contract.declarations(module(purpose))[CODE] is purpose
    assert purpose.digest() != PURPOSE.digest()
