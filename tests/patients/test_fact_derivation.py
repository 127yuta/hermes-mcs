"""#2081 派生文の出所と利用制限の伝播の検証。"""
import pytest

import fact_derivation as fd


def test_recording_and_nsips_never_carry_an_external_route():
    for kind in ("transcript", "nsips"):
        leaf = fd.leaf(kind, "s1", "v1")
        assert "external_inference" not in leaf.routes
        assert not fd.external_permitted(leaf)
    # 手入力・投稿は外部を許す構成では経路を持つ
    manual = fd.leaf("manual_entry", "m1", "v1")
    assert fd.external_permitted(manual)


def test_edits_concatenation_and_copies_keep_the_intersection_only():
    audio = fd.leaf("transcript", "a1", "v2")
    manual = fd.leaf("manual_entry", "m1", "v1")
    mixed = fd.derive([audio, manual])  # 録音由来の一部を手で整えた文
    assert "external_inference" not in mixed.routes  # 許可の共通範囲のみ
    assert "local_inference" in mixed.routes
    assert not fd.external_permitted(mixed)
    # さらにコピー・保存再開しても制限は失われない
    copy = fd.derive([mixed])
    assert not fd.external_permitted(copy)
    assert {src[1] for src in copy.sources} == {"a1", "m1"}


def test_consent_withdrawal_closes_external_use_but_keeps_manual_parts():
    leaf = fd.leaf("chat_post", "p1", "v1", consent_generation=1)
    assert fd.external_permitted(leaf, consent_generation=1)
    # 同意が撤回され世代が進むと外へは出せない
    assert not fd.external_permitted(leaf, consent_generation=2)
    # ローカル推論・検索などの経路は世代で閉じない（人の確認経路は残る）


def test_unknown_origin_never_goes_external():
    assert not fd.external_permitted(None)
    assert not fd.external_permitted("not a derivation")
    unknown = fd.unknown_origin()
    assert "external_inference" not in unknown.routes
    assert not fd.external_permitted(unknown)


def test_inference_and_human_provision_are_separate_questions():
    audio = fd.leaf("transcript", "a1", "v1")
    verdict = fd.inference_vs_provision(audio)
    assert verdict["inference"]  # ローカル推論は可
    manual = fd.leaf("manual_entry", "m1", "v1")
    both = fd.inference_vs_provision(manual)
    assert both["document_provision"]
    assert fd.inference_vs_provision(None) == {"inference": False, "document_provision": False}


def test_roundtrip_and_malformed_inputs():
    leaf = fd.leaf("ocr_document", "d1", "v3", purpose="document")
    assert fd.frozen(leaf.definition()) == leaf
    for bad in (None, {}, {"sources": []}, {"sources": [["x", "y"]], "consent_generation": 0, "routes": []}):
        assert fd.frozen(bad) is None
    with pytest.raises(ValueError):
        fd.derive([])
    with pytest.raises(ValueError):
        fd.Derivation((("invented", "s", "v"),), 0, frozenset({"local_inference"}))
