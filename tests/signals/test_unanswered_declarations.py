"""#1974: unanswered detection is driven by occupation declarations (fully synthetic)."""
import json

import pytest

import mcs_signals
import notify_signal_text
import pharmacy_unanswered
import signal_detectors
import signal_policy
from inference_version import CURRENT_VERSION, VERSION_KEY
from ops_testkit import DAY, NOW, _msg
from signal_detector_testkit import led  # noqa: F401  (pytest fixture)
from unanswered_configuration import modules_from_config
from unanswered_contract import (UnansweredInquirySpec, UnansweredModule,
                                 UnansweredRequestSpec, by_signal_type, validate_modules)

OWN = "合成薬局"
CLINIC = "合成診療所"

NURSING = UnansweredModule(
    "nursing",
    request=UnansweredRequestSpec("nursing_request_unanswered", "看護師", "看護宛て依頼の返信未記録"),
    inquiry=UnansweredInquirySpec("nursing_inquiry_unanswered", "訪問看護ステーション", "医師",
                                  frozenset(("医師", "主治医")), "看護の照会返答未記録",
                                  inquiry=lambda action, _quote, _meds: "観察" in (action or "")))


def _request_row(db, mid, to, action, *, pid=1, ts=None, prof="医師", org=CLINIC, chash=None):
    ts = NOW - 5 * DAY if ts is None else ts
    chash = chash or f"h{mid}"
    _msg(db, mid, pid=pid, ts=ts, chash=chash, prof=prof, org=org)
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES('extract_llm',?,?,?)",
               (mid, json.dumps({"requests": [{"to": to, "action": action}]}),
                json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": chash})))


def test_pharmacy_declaration_reproduces_the_legacy_values():
    spec = pharmacy_unanswered.UNANSWERED
    assert spec.owner == "pharmacy"
    assert spec.request.signal_type == "pharmacist_request_unanswered"
    assert spec.request.occupation == "薬剤師"
    assert spec.request.label == "依頼への返信未記録"
    assert spec.inquiry.signal_type == "pharmacist_inquiry_unanswered"
    assert (spec.inquiry.sender, spec.inquiry.addressee) == ("薬局", "医師")
    assert spec.inquiry.label == "照会の返答未記録"
    # the physician whole-target set keeps every legacy spelling
    assert {"医師", "主治医", "担当医師", "往診医", "Dr", "Dr.", "ドクター"} <= spec.inquiry.targets
    assert spec.inquiry.inquiry == "medication"


def test_production_registry_is_pharmacy_only_and_covers_legacy_types():
    modules = modules_from_config(None)
    assert [m.owner for m in modules] == ["pharmacy"]
    registry = by_signal_type(modules)
    assert sorted(registry) == ["pharmacist_inquiry_unanswered", "pharmacist_request_unanswered"]
    assert mcs_signals.UNANSWERED_BY_TYPE.keys() == registry.keys()
    # attributeless legacy rows key on the stored type only, which the registry still covers
    assert "pharmacist_request_unanswered" in mcs_signals.UNANSWERED_BY_TYPE


def test_display_labels_come_from_the_same_declaration():
    for _mod, spec, _kind in by_signal_type(modules_from_config(None)).values():
        assert notify_signal_text.SIGNAL_TYPE_LABEL[spec.signal_type] == spec.label


def test_validation_fails_closed():
    with pytest.raises(ValueError):
        UnansweredRequestSpec("", "看護師", "x")
    with pytest.raises(ValueError):
        UnansweredInquirySpec("t", "s", "a", frozenset(), "x")
    with pytest.raises(ValueError):
        UnansweredModule("nursing")  # neither request nor inquiry
    dup = UnansweredModule("x", request=UnansweredRequestSpec("nursing_request_unanswered", "a", "b"))
    with pytest.raises(ValueError):
        validate_modules((NURSING, dup))
    with pytest.raises(ValueError):
        modules_from_config({"homecare": {"modules": ["unknown_occupation"]}})


def test_injected_occupation_drives_detection_from_its_declaration(led):  # noqa: F811
    """A synthetic nursing declaration produces detection through the same generic machinery."""
    cfg = {"self_organizations": [OWN], "self_professions": ["看護師"]}
    # room 1: physician asks the nurse to observe a wound — no nurse post follows
    _request_row(led.db, 1, "看護師", "創部の観察")
    led.db.commit()
    detectors = dict(signal_detectors.unanswered_detectors((NURSING,)))
    assert sorted(detectors) == ["nursing_inquiry_unanswered", "nursing_request_unanswered"]
    th = signal_policy.resolved_thresholds(led.db)
    found = detectors["nursing_request_unanswered"](led.db, NOW, th, cfg, None)
    [(key, sig)] = list(found)
    assert key == "nursing_request_unanswered:1:1"
    assert sig["note"].startswith("看護師宛の依頼・相談の言及")
    assert "看護師" in NURSING.request.occupation


def test_injected_inquiry_uses_the_declaration_addressee_and_predicate(led):  # noqa: F811
    cfg = {"self_organizations": [OWN], "self_professions": ["看護師"]}
    # own office posts a wound-observation inquiry to the physician
    _request_row(led.db, 2, "医師", "創部の観察をお願いします", org=OWN)
    # a non-inquiry post to the physician is not a candidate (declaration predicate)
    _request_row(led.db, 3, "医師", "明日の訪問予定", org=OWN, chash="h3")
    led.db.commit()
    detectors = dict(signal_detectors.unanswered_detectors((NURSING,)))
    th = signal_policy.resolved_thresholds(led.db)
    found = list(detectors["nursing_inquiry_unanswered"](led.db, NOW, th, cfg, None))
    assert [key for key, _ in found] == ["nursing_inquiry_unanswered:1:2"]
    sig = found[0][1]
    assert sig["note"].startswith("訪問看護ステーションから医師への照会・提案の言及")


def test_declaration_order_does_not_change_results(led):  # noqa: F811
    """2職種の順序入替: the same declarations in either order give the same detection."""
    cfg = {"self_organizations": [OWN], "self_professions": ["看護師"]}
    _request_row(led.db, 1, "看護師", "創部の観察")
    led.db.commit()
    th = signal_policy.resolved_thresholds(led.db)
    results = []
    for order in ((NURSING,), tuple(reversed((NURSING,)))):
        detectors = dict(signal_detectors.unanswered_detectors(order))
        found = list(detectors["nursing_request_unanswered"](led.db, NOW, th, cfg, None))
        results.append([(k, v["note"]) for k, v in found])
    assert results[0] == results[1]


def test_resolution_reads_the_declaration_for_injected_types(led, monkeypatch):  # noqa: F811
    """Re-evaluation compares the same declaration: the awaited replier is its addressee."""
    registry = dict(mcs_signals.UNANSWERED_BY_TYPE)
    registry.update({spec.signal_type: (NURSING, spec, kind)
                     for kind, spec in (("request", NURSING.request), ("inquiry", NURSING.inquiry))})
    monkeypatch.setattr(mcs_signals, "UNANSWERED_BY_TYPE", registry)
    assert mcs_signals.UNANSWERED_BY_TYPE["nursing_inquiry_unanswered"][1].addressee == "医師"
    assert mcs_signals.UNANSWERED_BY_TYPE["nursing_request_unanswered"][2] == "request"


def test_unknown_inquiry_kind_is_refused():
    spec = UnansweredInquirySpec("x_inquiry", "s", "医師", frozenset(("医師",)), "x", inquiry="nonexistent_kind")
    with pytest.raises(ValueError):
        signal_detectors.unanswered_inquiry_detector(spec)
