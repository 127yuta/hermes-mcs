"""#2085 所在別の照合の検証。合成の変更だけを使う。"""
import intransit_change_reconcile as ir


def change(**kw):
    base = {"source_version": "v1", "prescription_line": "l1", "applied_from": "2027-01-01",
            "instruction_version": "i1", "package_id": "pkg1", "location": "in_transit",
            "recipient": "患者A", "receipt_state": "pending"}
    base.update(kw)
    return base


def test_reconciliation_requires_all_keys():
    assert ir.reconcile_keys(change())["complete"] is True
    out = ir.reconcile_keys(change(source_version=None))
    assert out["complete"] is False and "source_version" in out["missing"]


def test_notice_stages_route_differently():
    assert ir.route_for({"stage": "advance_notice"}) == "original_review"
    out = ir.route_for({"stage": "confirmed_instruction"})
    assert "re_audit" in out and "old_package_reconcile" in out


def test_locations_are_never_mixed_and_unknown_whereabouts_is_pending():
    assert ir.location_of({"delivered": True, "whereabouts_unknown": True}) == "receipt_pending"
    assert ir.location_of({"delivered": True}) == "delivered"
    assert ir.location_of({"carried_back": True}) == "carried_back"
    assert ir.location_of({"returned": True}) == "returned"
    assert ir.location_of({}) == "receipt_pending"


def test_only_involved_matters_are_updated():
    matters = [{"id": "m1"}, {"id": "m2"}]
    out = ir.affected_matters(matters, {"involved_matter_ids": ["m1"]})
    assert [m["id"] for m in out] == ["m1"]  # 無関係な用件を作らない


def test_contacted_is_not_implemented():
    assert ir.contacted_vs_implemented({"contacted": True}) == "contacted"
    assert ir.contacted_vs_implemented({"contacted": True, "implemented": True}) == "implemented"
    assert ir.contacted_vs_implemented({}) == "open"
