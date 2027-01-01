"""合成の処方・残薬・照会だけで、今回記載のない薬の公開APIと復元後の照合を確かめる。"""
from contextlib import closing
import sqlite3
from unittest.mock import patch

import pytest

import homecare_api
from homecare_records import InvalidFields
import homecare_store
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_zero_dispense_review as review
from rx_separate_testkit import separate_decision
from techo_testkit import example, oral_rp
from test_pharmacy_dispensing_sources import _append, _create, _link, _scan, synthetic_ledger
from test_pharmacy_zero_dispense_adjustments import _drug, _world


def _case(w, *, two=False):
    source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)] + ([_drug("C", 3)] if two else []))
    previous = w.create("2026-12-07", [_drug("B")])
    w.save_zero(previous, source)
    if two:
        w.save_zero(previous, source, position=3)
    current = w.create("2027-01-04", [_drug("B")])
    return source, previous, current


def _separate(w, drug):
    body = {"values": w.values("2027-01-04", [_drug(drug)])}
    choice = separate_decision(w.write("prescription.preview", body))
    return w.write("prescription.create", {**body, **choice, "request_key": w.key()})["record"]


def _read(w, rx, *, allowed=None, **extra):
    params = dict(patient=w.pid, prescription=rx["prescription_id"], version=rx["version"])
    return homecare_api.read(w.db, "pharmacy/zero-dispense-followups", {**params, **extra},
                             registry=kit.REGISTRY, allowed=allowed)


def _body(w, rx, item, action="confirm", **extra):
    values = {k: item[k] for k in ("source_prescription_id", "source_prescription_version", "source_position", "revision")}
    values.update(patient_id=w.pid, prescription_id=rx["prescription_id"], prescription_version=rx["version"],
                  action=action, reason="合成の確認理由")
    return dict(request_key=w.key(), values={**values, **extra})


def _sent(w, rx, drug="合成薬A", *, kind="inquiry"):
    draft = w.write("inquiry.save", {"values": dict(
        patient_id=w.pid, prescription_id=rx["prescription_id"], kind=kind, category="residual",
        target_drug=drug, channel="phone", to_whom="合成医", rationale="合成の調整", content="合成の確認")})["record"]
    return w.write("inquiry.send", dict(id=draft["inquiry_id"], expected_version=draft["version"],
                                         prescription_version=rx["version"], sent_at="2027-01-04T10:00"))["record"]


def _answer(w, sent):
    return w.write("inquiry.answer", dict(id=sent["inquiry_id"], expected_version=sent["version"],
                                           answered_at="2027-01-04T11:00", answer="合成の回答",
                                           answer_source="合成医", reason="合成の訂正"))["record"]


def test_one_review_per_source_and_group_even_after_reopen_and_restore(tmp_path):
    path = tmp_path / "synthetic.db"
    core, pharmacy = kit.REGISTRY.modules
    prior = kit.through(pharmacy, "zero_dispense_reviews", tmp_path / "before", before=True)
    with closing(homecare_store.connect(path, [core, prior])) as db, _world(db) as w:
        source, previous, current = _case(w)
        second = _separate(w, "D")
    with closing(kit.connect(path)) as db, _world(db) as w:
        assert not db.execute("SELECT 1 FROM pharmacy_zero_dispense_reviews").fetchone()
        before = db.total_changes
        item, = _read(w, current)["candidates"]
        assert item == _read(w, second)["candidates"][0]
        assert db.total_changes == before and item["state"] == "pending" and "position" not in item
        assert item["source_info"]["drug_name"] == "合成薬A" and item["source_prescription_id"] == source["prescription_id"]
        assert item["evidence"][0]["prescription_id"] == previous["prescription_id"]
        assert item["evidence"][0]["reason"] == "残薬があるため交付しなかった"
        assert len(prescriptions.prescription(db, current["prescription_id"])["lines"]) == 1

        body = _body(w, second, item)
        result = w.write("zero-dispense.review", body)
        assert not result["replayed"] and result["record"]["basis"]["issue_versions"] == _read(w, current)["issue_versions"]
        assert w.write("zero-dispense.review", body) == dict(result, replayed=True)
        with pytest.raises(Conflict, match="version_conflict") as conflict:
            w.write("zero-dispense.review", _body(w, current, item))
        response = homecare_api.error_body(conflict.value)
        assert response["fields"] == ["review"]
        assert response["prior_decision"] == {k: result["record"][k] for k in ("action", "created_by", "created_at", "review_id")}
        with closing(sqlite3.connect(tmp_path / "restored.db")) as backup:
            db.backup(backup)
    with closing(kit.connect(tmp_path / "restored.db")) as db, _world(db) as w:
        result = _read(w, current)
        assert not result["candidates"]
        done, = result["confirmed"]
        assert done["review"]["created_by"] == w.actor and done["state"] == "confirmed"
        other = kit.staff(db, w.actor, name="合成 交代薬剤師", codes=("pharmacy.pharmacist",))["staff_id"]
        w.write("zero-dispense.review", _body(w, current, done, "withdraw"), actor=other)
        assert _read(w, second)["candidates"][0]["revision"] != item["revision"]
        assert [r[0] for r in db.execute("SELECT action FROM pharmacy_zero_dispense_reviews ORDER BY review_id")] == [
            "confirm", "withdraw"]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("DELETE FROM pharmacy_zero_dispense_reviews")


def test_saved_comparison_tracks_review_and_never_creates_a_row(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, previous, current = _case(w)
        query = dict(part="source-comparison", patient=w.pid, id=current["prescription_id"], version=current["version"])

        def compare(**extra):
            return homecare_api.read(db, "pharmacy/prescriptions", {**query, **extra}, registry=kit.REGISTRY,
                                     actor_context={"auth_method": "session", "staff_id": w.actor, "resident": True})

        before = compare()
        missing, = before["unlisted"]
        assert missing["source"]["source_prescription_id"] == source["prescription_id"]
        assert missing["non_dispensed_basis"][0]["prescription_id"] == previous["prescription_id"]
        assert missing["non_dispensed_basis"][0]["reason"] == "残薬があるため交付しなかった"
        assert before["row_count"] == 1 and missing["return_ref"] is None
        candidate, = _read(w, current)["candidates"]
        assert candidate["revision"] == missing["revision"]
        w.write("zero-dispense.review", _body(w, current, candidate))
        with pytest.raises(Conflict, match="version_conflict"):
            compare(revision=before["revision"])
        after = compare()
        assert not after["unlisted"] and after["unlisted_confirmed"] == after["row_count"] == 1


def test_link_existing_inquiry_recheck_answer_and_keep_other_drug(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w, two=True)
        orders = db.execute("SELECT * FROM pharmacy_dispensing_orders ORDER BY order_id").fetchall()
        a, c = _read(w, current)["candidates"]
        sent = _sent(w, source)
        link = dict(inquiry_id=sent["inquiry_id"], inquiry_version=sent["version"])
        with pytest.raises(InvalidFields):
            w.write("zero-dispense.review", _body(w, current, c, "inquire", **link))
        w.write("zero-dispense.review", _body(w, current, a, "inquire", **link))
        linked, unchanged = _read(w, current)["candidates"]
        assert linked["state"] == "inquiring" and linked["inquiry"]["inquiry_id"] == sent["inquiry_id"]
        assert unchanged == c
        with pytest.raises(Conflict, match="bad_transition"):
            w.write("zero-dispense.review", _body(w, current, linked))
        answered = _answer(w, sent)
        with pytest.raises(Conflict, match="version_conflict"):
            w.write("zero-dispense.review", _body(w, current, linked))
        ready, unchanged = _read(w, current)["candidates"]
        assert ready["state"] == "answered" and unchanged == c
        w.write("zero-dispense.review", _body(w, current, ready))
        assert _read(w, current)["candidates"] == [c]
        _answer(w, answered)
        updated = _read(w, current)
        assert len(updated["candidates"]) == 2 and not updated["confirmed"]
        assert updated["candidates"][1] == c
        assert db.execute("SELECT count(*) FROM pharmacy_inquiries").fetchone()[0] == 1
        assert db.execute("SELECT * FROM pharmacy_dispensing_orders ORDER BY order_id").fetchall() == orders


def test_stale_group_after_late_paper_and_reappearance_after_temporary(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w)
        w.create("2026-12-15", [_drug("A")], prescription_kind="temporary")
        item, = _read(w, current)["candidates"]
        w.write("zero-dispense.review", _body(w, current, item))
        late = _separate(w, "A")
        listed = _read(w, current)
        assert not listed["confirmed"] and not listed["candidates"] and listed["excluded"][0]["reason"] == "listed"
        prescriptions.void(db, late["prescription_id"], "entry_error", "", expected_version=late["version"], actor=w.actor)
        reopened, = _read(w, current)["candidates"]
        assert reopened["revision"] != item["revision"]
        with pytest.raises(Conflict):
            w.write("zero-dispense.review", _body(w, current, item))
        w.create("2027-01-11", [_drug("A")])
        future = w.create("2027-02-01", [_drug("B")])
        assert _read(w, future)["excluded"][0]["reason"] == "reappeared"
        assert _read(w, current)["candidates"] == [reopened]
        assert source["version"] == 1


def test_only_authorized_current_candidate_can_be_confirmed_and_failures_are_atomic(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        _, _, current = _case(w)
        item, = _read(w, current)["candidates"]
        body = _body(w, current, item)
        clerk = kit.staff(db, w.actor)["staff_id"]
        with pytest.raises(ValueError, match="pharmacist_required"):
            w.write("zero-dispense.review", body, actor=clerk)
        with pytest.raises(ValueError, match="auth_required"):
            w.write("zero-dispense.review", body, method="none")
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(w, current, allowed=set())
        with pytest.raises(ValueError, match="project_not_allowed"):
            w.write("zero-dispense.review", body, allowed=set())
        with pytest.raises(InvalidFields):
            w.write("zero-dispense.review", _body(w, current, item, reason=""))
        with pytest.raises(Conflict):
            w.write("zero-dispense.review", _body(w, current, item, source_position=2))
        with pytest.raises(ValueError, match="not_found"):
            _read(w, current, patient=kit.patient(db, w.actor)["patient_id"])
        assert _read(w, current, version=9)["status"] == "expired"
        with patch("pharmacy_zero_dispense_review.impact.audit_batch", return_value={}):
            assert _read(w, current)["unresolved"][0]["reason"] == "source_changed"
            with pytest.raises(Conflict):
                w.write("zero-dispense.review", body)
        with patch("pharmacy_zero_dispense_review.inquiries.for_review", side_effect=sqlite3.OperationalError):
            assert _read(w, current)["status"] == "failed"
        with patch("pharmacy_zero_dispense_review.audit", side_effect=sqlite3.OperationalError):
            with pytest.raises(sqlite3.OperationalError):
                w.write("zero-dispense.review", body)
        assert not db.execute("SELECT 1 FROM pharmacy_zero_dispense_reviews").fetchone()
        assert not w.write("zero-dispense.review", body)["replayed"]


def test_recount_invalidates_only_that_drug_and_draft_cannot_close_anything(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        _, _, current = _case(w, two=True)
        first, second = _read(w, current)["candidates"]
        for item in (first, second):
            w.write("zero-dispense.review", _body(w, current, item))
        w.write("residual.save", {"values": dict(patient_id=w.pid, drug_name="合成薬A", quantity=7, unit="錠",
                                                  code_system="mhlw_medicine", drug_code="690000001")})
        result = _read(w, current)
        assert [c["source_position"] for c in result["candidates"]] == [1]
        assert [c["source_position"] for c in result["confirmed"]] == [3]
        inputs = review.inputs(db, w.pid, current)
        assert not inputs["confirmations"] and all(p["prescription_id"] != current["prescription_id"] for p in inputs["prescriptions"])
        assert len(inputs["adjustments"]) == 2 and not db.execute("SELECT 1 FROM pharmacy_residual_uses").fetchone()


def test_name_only_stock_use_and_cancel_reopen_only_the_bound_product(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w, two=True)
        counted = w.write("residual.save", {"values": dict(patient_id=w.pid, drug_name="合成薬A", quantity=7,
                           unit="錠", reuse=True, counted_at="2026-11-01T09:00")})["record"]
        for item in _read(w, current)["candidates"]:
            w.write("zero-dispense.review", _body(w, current, item))
        assert len(_read(w, current)["confirmed"]) == 2
        target = dict(item_key=counted["item_key"], prescription=source["prescription_id"])
        used = w.write("residual.use", dict(target, expected_version=counted["version"],
                                             prescription_version=source["version"], used_quantity=2))["record"]
        changed, = _read(w, current)["candidates"]
        assert changed["source_position"] == 1
        w.write("zero-dispense.review", _body(w, current, changed))
        w.write("residual.cancel-use", dict(target, expected_version=used["version"], reason="合成の取消"))
        result = _read(w, current)
        assert [item["source_position"] for item in result["confirmed"]] == [3]
        assert [item["source_position"] for item in result["candidates"]] == [1]
        assert result["candidates"][0]["revision"] != changed["revision"]


def test_residual_proposal_cannot_be_linked_as_an_inquiry(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w)
        proposal = _sent(w, source, kind="proposal")
        item, = _read(w, current)["candidates"]
        with pytest.raises(InvalidFields):
            w.write("zero-dispense.review", _body(w, current, item, "inquire",
                                                   inquiry_id=proposal["inquiry_id"], inquiry_version=proposal["version"]))
        assert _read(w, current)["candidates"] == [item]
        assert not db.execute("SELECT 1 FROM pharmacy_zero_dispense_reviews").fetchone()


def test_query_count_does_not_grow_with_drug_count(tmp_path):
    counts = []
    for n in (1, 60):
        with closing(kit.connect(tmp_path / f"ledger-{n}.db")) as db, _world(db) as w:
            lines = [dict(_drug("A", i), drug_name=f"合成薬{i}", drug_code=f"6900000{i:02}") for i in range(1, n + 1)]
            source = prescriptions.create(db, w.values("2026-11-09", lines), actor=w.actor)
            previous = w.create("2026-12-07", [dict(_drug("Z"), drug_code="690000061")])
            current = w.create("2027-01-04", [dict(_drug("Z"), drug_code="690000061")])
            with homecare_store.transaction(db):
                for position in range(1, n + 1):
                    w.save_zero(previous, source, position=position)
            statements = []
            db.set_trace_callback(lambda _query: statements.append(1))
            try:
                result = _read(w, current)
            finally:
                db.set_trace_callback(None)
            assert len(result["candidates"]) == n
            counts.append(len(statements))
    assert counts[0] == counts[1]


def test_inquiry_sent_before_order_changed_never_applies_to_replacement_position(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("C", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        sent = _sent(w, source)
        updated = prescriptions.update(db, source["prescription_id"], {"lines": [_drug("C"), _drug("A", 2)], "mixes": [], "prep_groups": []},
                                       expected_version=source["version"], actor=w.actor)
        answer = _answer(w, sent)
        values = dict(source_prescription_id=source["prescription_id"], source_prescription_version=updated["version"],
                      source_position=1, role="continue", outcome="removed", scope="linked", reason="合成の残薬")
        body = dict(id=answer["inquiry_id"], expected_version=answer["version"], status="partial", reflected_scope="pos:1",
                    reflected_prescription_id=target["prescription_id"], prescription_version=target["version"],
                    zero_dispense_adjustments=[values], request_key=w.key())
        with pytest.raises(InvalidFields):
            w.write("inquiry.resolve", body)
        assert not w.read_zero()["items"]
        assert tuple(db.execute("SELECT status,version FROM pharmacy_inquiries").fetchone()) == ("sent", answer["version"])


def test_later_not_continuing_closes_only_earlier_adjustments(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w, two=True)
        later = w.create("2026-12-18", [_drug("B")])
        w.save_zero(later, source, role="not_continue")
        result = _read(w, current)
        assert [c["source_position"] for c in result["candidates"]] == [3]
        assert result["excluded"][0]["reason"] == "not_continuing"
        restored = w.create("2026-12-25", [_drug("B")])
        fresh = w.save_zero(restored, source)["record"]
        a, c = _read(w, current)["candidates"]
        assert [e["adjustment_id"] for e in a["evidence"]] == [fresh["adjustment_id"]]
        assert c["source_position"] == 3


def test_prescription_inquiries_remember_prior_link_even_after_withdrawal(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w)
        sent = _sent(w, source)
        fresh = _sent(w, source)

        def listing(offset=0):
            params = dict(patient=w.pid, prescription=source["prescription_id"], offset=offset)
            return homecare_api.read(db, "pharmacy/inquiries.of-prescription", params, registry=kit.REGISTRY)

        before = listing()
        assert all(i["zero_dispense_reviewed"] is False for i in before["items"])
        link = dict(inquiry_id=sent["inquiry_id"], inquiry_version=sent["version"])
        item, = _read(w, current)["candidates"]
        w.write("zero-dispense.review", _body(w, current, item, "inquire", **link))
        linked = listing()
        assert linked["history_revision"] != before["history_revision"]
        item, = _read(w, current)["candidates"]
        w.write("zero-dispense.review", _body(w, current, item, "withdraw"))
        assert listing() == linked
        new, used = linked["items"]
        assert new["inquiry_id"] == fresh["inquiry_id"] and new["zero_dispense_reviewed"] is False
        assert used["inquiry_id"] == sent["inquiry_id"] and used["zero_dispense_reviewed"] is True
        assert listing(1)["history_revision"] == linked["history_revision"]
        item, = _read(w, current)["candidates"]
        with pytest.raises(Conflict, match="version_conflict"):
            w.write("zero-dispense.review", _body(w, current, item, "inquire", **link))


def test_changed_target_blocks_answer_but_allows_unlinking(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        _, _, current = _case(w)
        item, = _read(w, current)["candidates"]
        sent = _sent(w, current)
        w.write("zero-dispense.review", _body(w, current, item, "inquire",
                                              inquiry_id=sent["inquiry_id"], inquiry_version=sent["version"]))
        answered = _answer(w, sent)
        changed = prescriptions.update(db, current["prescription_id"], {"prescriber": "合成 代行医"},
                                       expected_version=current["version"], actor=w.actor)
        stale, = _read(w, changed)["candidates"]
        assert stale["state"] == "inquiring" and stale["inquiry"]["issue"] == "answer_changed"
        with pytest.raises(Conflict, match="bad_transition"):
            w.write("zero-dispense.review", _body(w, changed, stale))
        w.write("zero-dispense.review", _body(w, changed, stale, "withdraw"))
        assert _read(w, changed)["candidates"][0]["state"] == "pending"
        assert db.execute("SELECT version FROM pharmacy_inquiries").fetchone()[0] == answered["version"]


def test_cancel_later_decision_does_not_restore_old_confirmation_or_revision(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w, two=True)
        item, other = _read(w, current)["candidates"]
        w.write("zero-dispense.review", _body(w, current, item))
        done, = _read(w, current)["confirmed"]
        later = w.create("2026-12-18", [_drug("B")])
        stop = w.save_zero(later, source, role="not_continue")["record"]
        assert _read(w, current)["candidates"] == [other]
        w.write("zero-dispense.cancel", dict(id=stop["adjustment_id"], expected_version=stop["version"],
                                              reason="合成の訂正", request_key=w.key()))
        result = _read(w, current)
        assert not result["confirmed"] and result["candidates"][1] == other
        assert result["candidates"][0]["revision"] != item["revision"]
        # 取消後に発行日を今回より先に移しても、当時の調整版に対する取消は残る。
        prescriptions.update(db, later["prescription_id"], {"issued_on": "2027-01-05"},
                             expected_version=later["version"], actor=w.actor)
        moved = _read(w, current)
        assert not moved["confirmed"] and moved["candidates"] == result["candidates"]
        with pytest.raises(Conflict, match="version_conflict"):
            w.write("zero-dispense.review", _body(w, current, done, "withdraw"))


@pytest.mark.parametrize("scope,expected", [("pos:1", "answered"), ("pos:2", "inquiring")])
def test_reflected_answer_is_limited_to_its_explicit_scope(tmp_path, scope, expected):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source, _, current = _case(w)
        item, = _read(w, current)["candidates"]
        sent = _sent(w, source)
        w.write("zero-dispense.review", _body(w, current, item, "inquire",
                                              inquiry_id=sent["inquiry_id"], inquiry_version=sent["version"]))
        answer = _answer(w, sent)
        w.write("inquiry.resolve", dict(id=answer["inquiry_id"], expected_version=answer["version"],
                                         status="reflected", reflected_scope=scope,
                                         reflected_prescription_id=current["prescription_id"],
                                         prescription_version=current["version"]))
        item, = _read(w, current)["candidates"]
        assert item["state"] == expected
        if expected == "answered":
            w.write("zero-dispense.review", _body(w, current, item))
            assert _read(w, current)["confirmed"]
        else:
            assert item["inquiry"]["issue"] == "scope_unknown"
            with pytest.raises(Conflict, match="bad_transition"):
                w.write("zero-dispense.review", _body(w, current, item))
            w.write("zero-dispense.review", _body(w, current, item, "withdraw"))
            assert _read(w, current)["candidates"][0]["state"] == "pending"


def test_dose_correction_keeps_the_original_link_to_a_different_product(tmp_path, monkeypatch):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, synthetic_ledger(db, monkeypatch) as ledger, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        previous = w.create("2026-12-07", [_drug("A")])
        rows = [*example(date="R081218")[:7], *oral_rp(1, name="合成後発錠５ｍｇ", code="690000012")]
        key = _create(ledger, _scan(ledger, rows))
        _link(ledger, key, previous, [{"source_position": 1, "prescription_position": 1}])
        changed = prescriptions.update(db, previous["prescription_id"],
                                       {"lines": [_drug("A", amount="2")], "prep_groups": [], "mixes": []},
                                       expected_version=previous["version"], actor=w.actor)
        assert db.execute("SELECT state FROM pharmacy_dispensing_sources").fetchone()[0] == "stale"
        with pytest.raises(Conflict, match="residual_conflict"):
            w.save_zero(changed, source, outcome="not_dispensed")
        assert not w.read_zero()["items"]
        assert w.save_zero(changed, source, position=2)["record"]["source_position"] == 2


def test_late_link_to_different_product_and_void_require_fresh_review(tmp_path, monkeypatch):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, synthetic_ledger(db, monkeypatch) as ledger, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A")])
        previous = w.create("2026-12-07", [_drug("A")])
        w.save_zero(previous, source, outcome="not_dispensed")
        current = w.create("2027-01-04", [_drug("B")])
        item, = _read(w, current)["candidates"]
        w.write("zero-dispense.review", _body(w, current, item))
        rows = [*example(date="R081218")[:7], *oral_rp(1, name="合成後発錠５ｍｇ", code="690000012")]
        key = _create(ledger, _scan(ledger, rows))
        assert _read(w, current)["confirmed"]
        _link(ledger, key, previous, [{"source_position": 1, "prescription_position": 1}])
        result = _read(w, current)
        assert not result["confirmed"] and result["unresolved"][0]["reason"] == "delivery_conflict"
        held, = result["unresolved"]
        assert held["evidence"][0]["adjustment_id"] == item["evidence"][0]["adjustment_id"]
        assert held["revision"] != item["revision"]
        assert held["source_info"]["drug_name"] == "合成薬A"
        with pytest.raises(Conflict, match="residual_conflict"):
            w.save_zero(previous, source, outcome="not_dispensed")
        _append(ledger, key, 2, "voided")
        assert _read(w, current)["candidates"][0]["revision"] != item["revision"]
