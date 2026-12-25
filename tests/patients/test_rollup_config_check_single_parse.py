"""Synthetic: rollup config check parses content once, skips on meta mismatch, and caches config_generation."""
import copy
import json

import pytest

from common_testkit import ledger_fixture
import extract_llm
import inference_version as inference
import rollup_builder
import rollup_coverage
import rollup_scan
from drug_map import KIND as REF_KIND, generation_signature
from mcs_util import strict_json
from rollup_source_signature import _REF_SIG_SQL, _message_source_signature
from semantic_projection import PROJECTION_VERSION

NOW = 1_790_000_000.0
CFG = {"local_llm": {"model": "synthetic-rollup-model"}}

db = ledger_fixture(name="db", patients=(1, 2, 3))


def _insert_rollup(ledger, project_id, *, cfg_gen, meta_overrides=None, content_overrides=None):
    content = {
        inference.VERSION_KEY: inference.CURRENT_VERSION,
        "generated_at": NOW - 60.0,
        "_next_med_period_check": NOW + 3600.0,
        "project_id": project_id,
        "summary": {"label": f"合成まとめ{project_id}", "count": project_id, "ok": True, "empty": None},
    }
    if content_overrides:
        content.update(content_overrides)
    msg_sig = _message_source_signature(ledger.db, project_id, NOW)
    ref_sig = ledger.db.execute(_REF_SIG_SQL.format(pid="?"), (REF_KIND, project_id)).fetchone()[0]
    meta = {
        inference.VERSION_KEY: inference.CURRENT_VERSION,
        "generated_at": NOW - 60.0,
        "message_sig": msg_sig,
        "config_generation": cfg_gen,
        "valid_until": NOW + 3600.0,
        "content_fingerprint": rollup_coverage.content_fingerprint(content),
        "period_check_version": rollup_builder.PERIOD_CHECK_VERSION,
        "projection_version": PROJECTION_VERSION,
        "next_med_period_check": content.get("_next_med_period_check"),
        "med_ref_sig": ref_sig,
        "med_ref_generation": generation_signature(ledger.db),
    }
    if meta_overrides:
        meta.update(meta_overrides)
    ledger.db.execute(
        "INSERT INTO artifacts(kind, project_id, message_id, content, model, meta, created_at) VALUES(?,?,?,?,?,?,?)",
        (rollup_builder.KIND, project_id, None, json.dumps(content, ensure_ascii=False),
         "rules-v1", json.dumps(meta, ensure_ascii=False), NOW - 60.0),
    )


def test_content_fingerprint_parsed_matches_default_and_does_not_mutate(monkeypatch):
    samples = [
        {
            "generated_at": 1_790_000_000.5,
            "ints": [0, 1, -1, 42, 10**15],
            "floats": [0.0, -0.0, 1.0, 36.5, 1e-10, 123456.789],
            "bools": [True, False],
            "none": None,
            "jp": "合成テキスト：血圧120/80、服薬継続中（朝・夕）",
            "nested": {"b": [1, True, None, {"z": "日本語", "a": 0.5}], "a": {}},
        },
        {
            "without_generated_at": True,
            "nested": {"generated_at": 12345, "items": [False, None, 0, 0.0]},
        },
    ]
    for raw in samples:
        parsed = strict_json(json.dumps(raw, ensure_ascii=False, allow_nan=False))
        before = copy.deepcopy(parsed)
        expected = rollup_coverage.content_fingerprint(parsed)

        strict_calls = 0
        dumps_calls = 0
        orig_sj = rollup_coverage.strict_json
        orig_dumps = rollup_coverage.json.dumps

        def count_sj(*args, **kwargs):
            nonlocal strict_calls
            strict_calls += 1
            return orig_sj(*args, **kwargs)

        def count_dumps(*args, **kwargs):
            nonlocal dumps_calls
            dumps_calls += 1
            return orig_dumps(*args, **kwargs)

        monkeypatch.setattr(rollup_coverage, "strict_json", count_sj)
        monkeypatch.setattr(rollup_coverage.json, "dumps", count_dumps)
        actual = rollup_coverage.content_fingerprint(parsed, parsed=True)
        monkeypatch.undo()

        assert actual == expected
        assert parsed == before
        assert ("generated_at" in parsed) == ("generated_at" in before)
        assert strict_calls == 0
        assert dumps_calls == 1

    with pytest.raises(TypeError):
        rollup_coverage.content_fingerprint(["not-a-dict"], parsed=True)


def test_scan_dirty_projects_caches_config_generation_and_parses_content_once(db, monkeypatch):
    cfg_gen = rollup_coverage.config_generation(CFG)
    for pid in (1, 2, 3):
        _insert_rollup(db, pid, cfg_gen=cfg_gen)
    db.db.commit()

    scan_sj_calls = 0
    cov_sj_calls = 0
    cfg_calls = 0
    orig_scan_sj = rollup_scan.strict_json
    orig_cov_sj = rollup_coverage.strict_json
    orig_cfg = rollup_scan.config_generation

    def count_scan_sj(*args, **kwargs):
        nonlocal scan_sj_calls
        scan_sj_calls += 1
        return orig_scan_sj(*args, **kwargs)

    def count_cov_sj(*args, **kwargs):
        nonlocal cov_sj_calls
        cov_sj_calls += 1
        return orig_cov_sj(*args, **kwargs)

    def count_cfg(*args, **kwargs):
        nonlocal cfg_calls
        cfg_calls += 1
        return orig_cfg(*args, **kwargs)

    monkeypatch.setattr(rollup_scan, "strict_json", count_scan_sj)
    monkeypatch.setattr(rollup_coverage, "strict_json", count_cov_sj)
    monkeypatch.setattr(rollup_scan, "config_generation", count_cfg)

    scan = rollup_scan.scan_dirty_projects(db, now=NOW, cfg=CFG)
    assert scan.dirty == ()
    assert scan.scanned == 3
    assert cfg_calls == 1
    assert scan_sj_calls == 6  # 1x meta + 1x content per patient
    assert cov_sj_calls == 0


@pytest.mark.parametrize("meta_overrides", [
    {"config_generation": "synthetic-other-generation"},
    {"generated_at": "not-a-number"},
    {"content_fingerprint": None},
])
def test_config_current_skips_content_parse_on_meta_mismatch(db, monkeypatch, meta_overrides):
    cfg_gen = rollup_coverage.config_generation(CFG)
    _insert_rollup(db, 1, cfg_gen=cfg_gen, meta_overrides=meta_overrides)
    db.db.commit()

    scan_sj_calls = 0
    orig_scan_sj = rollup_scan.strict_json

    def count_scan_sj(*args, **kwargs):
        nonlocal scan_sj_calls
        scan_sj_calls += 1
        return orig_scan_sj(*args, **kwargs)

    monkeypatch.setattr(rollup_scan, "strict_json", count_scan_sj)
    assert rollup_scan._config_current(db.db, 1, CFG, shared={}) is False
    assert scan_sj_calls == 1  # meta only; content was never parsed


def test_scan_dirty_projects_invalid_cfg_returns_dirty_without_crashing(db, monkeypatch):
    cfg_gen = rollup_coverage.config_generation(CFG)
    for pid in (1, 2, 3):
        _insert_rollup(db, pid, cfg_gen=cfg_gen)
    db.db.commit()

    monkeypatch.setattr(extract_llm, "resolved_model", lambda _cfg: "")
    with pytest.raises(ValueError, match="rollup_model_unverified"):
        rollup_coverage.config_generation(CFG)

    shared = {}
    assert rollup_scan._config_current(db.db, 1, CFG, shared=shared) is False
    assert "config_generation" not in shared

    scan = rollup_scan.scan_dirty_projects(db, now=NOW, cfg=CFG)
    assert scan.dirty == (1, 2, 3)
    assert not scan.unknown
