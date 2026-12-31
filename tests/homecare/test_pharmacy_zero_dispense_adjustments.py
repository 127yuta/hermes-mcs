"""残薬による非交付の明示記録。全て合成データと一時DBだけを使う。"""
from contextlib import closing, contextmanager
import sqlite3
import time
from unittest.mock import patch

import pytest

import homecare_api
from homecare_records import InvalidFields
import homecare_store
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_prescriptions as prescriptions
import pharmacy_zero_dispense_adjustments as zero_dispense
from pharmacy_zero_dispense_followups import evaluate
from rx_separate_testkit import separate_decision
from rx_testkit import line


def _drug(key, rp=1, *, amount="1", slots=("morning",), days=28, **extra):
    return line("合成薬" + key, rp, drug_code=f"6900000{ord(key) - 64:02}", amount=amount, days=days,
                per_day=len(slots), timings=list(slots), **extra)


@contextmanager
def _world(db):
    with (patch("pharmacy_rx_products._lookup", return_value={}),
          patch("pharmacy_copy.generic_resolver", return_value=None)):
        yield _World(db)


class _World:
    def __init__(self, db):
        self.db = db
        staff = db.execute("SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id LIMIT 1").fetchone()
        patient = db.execute("SELECT patient_id FROM patients ORDER BY patient_id LIMIT 1").fetchone()
        if staff and patient:
            self.actor, self.pid = staff["staff_id"], patient["patient_id"]
        else:
            self.actor, self.pid = kit.staff_and_patient(db)
        self.serial = 0

    def write(self, op, body, *, actor=None, allowed=None, method="session"):
        actor = actor or self.actor
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": actor, **body}, registry=kit.REGISTRY,
                                  allowed=allowed, actor_context={"staff_id": actor, "resident": True, "auth_method": method})

    def read_zero(self, *, allowed=None, **params):
        return homecare_api.read(self.db, "pharmacy/zero-dispense-adjustments", {"patient": self.pid, **params},
                                 registry=kit.REGISTRY, allowed=allowed)

    def values(self, day, drugs, **extra):
        return {"patient_id": self.pid, "issued_on": day, "institution": "合成診療所", "department": "合成内科",
                "prescription_kind": "regular", "lines": drugs, "prep_groups": [], "mixes": [], **extra}

    def create(self, day, drugs, separate=False, **extra):
        values = self.values(day, drugs, **extra)
        body = {"values": values}
        preview = self.write("prescription.preview", body)
        body["expected_digest"] = preview["digest"]
        if separate:
            body.update(separate_decision(preview))
        self.serial += 1
        body["request_key"] = f"{int(time.time() * 1000)}-synthetic-rx-{self.serial:04}"
        return self.write("prescription.create", body)["record"]

    def key(self):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-zero-{self.serial:04}"

    def save_zero(self, target, source, *, key=None, position=1, outcome="removed", role="continue",
                  reason="残薬があるため交付しなかった", inquiry=None, actor=None, method="session", allowed=None, **extra):
        values = {"patient_id": self.pid, "prescription_id": target["prescription_id"],
                  "prescription_version": target["version"], "source_prescription_id": source["prescription_id"],
                  "source_prescription_version": source["version"], "source_position": position,
                  "category": "residual", "outcome": outcome, "scope": "linked", "role": role,
                  "reason": reason, **extra}
        if inquiry is not None:
            values.update(inquiry_id=inquiry["inquiry_id"], inquiry_version=inquiry["version"])
        return self.write("zero-dispense.save", {"values": values, "request_key": key or self.key()}, actor=actor, method=method, allowed=allowed)


def _course(w, record):
    rx = prescriptions.prescription(w.db, record["prescription_id"])
    return {**rx, "authorized": True, "original_read": True, "source_key": rx.get("source_id")}


def test_save_reread_replay_duplicate_and_cancel(tmp_path):
    path = tmp_path / "ledger.db"
    with closing(kit.connect(path)) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        before_counts = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                         for name in ("pharmacy_residual_items", "pharmacy_residual_uses", "pharmacy_rx_receipts")}

        key = w.key()
        saved = w.save_zero(target, source, key=key)
        record = saved["record"]
        assert saved["replayed"] is False
        assert (record["outcome"], record["scope"], record["role"], record["version"]) == ("removed", "linked", "continue", 1)
        assert len(record["source_digest"]) == 64
        assert record["source_position"] == 1 and record["inquiry_id"] is None
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == 1
        assert {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in before_counts} == before_counts

        replayed = w.save_zero(target, source, key=key)
        assert replayed["replayed"] is True and replayed["record"]["adjustment_id"] == record["adjustment_id"]
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == 1
        with pytest.raises(Conflict, match="zero_dispense_adjustment_exists"):
            w.save_zero(target, source)
        with pytest.raises(InvalidFields):
            w.save_zero(target, source, timings=["morning"])
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == 1

        for prescription in (source, target):
            found = w.read_zero(prescription=prescription["prescription_id"])["items"]
            assert [row["adjustment_id"] for row in found] == [record["adjustment_id"]]
        detail = w.read_zero(id=record["adjustment_id"])["items"]
        assert len(detail) == 1 and detail[0]["cancelled_at"] is None

        # 行が残っていて交付だけが無かった場合も、行を消さず同じ根拠で記録できる。
        listed = w.create("2026-12-08", [_drug("A"), _drug("B", 2)])
        not_dispensed = w.save_zero(listed, source, outcome="not_dispensed")["record"]
        assert not_dispensed["outcome"] == "not_dispensed"
    db.close()

    # 再起動後も同じ公開APIが同じ一事実を返し、担当交代後の薬剤師でも取消できる。
    with closing(kit.connect(path)) as db, _world(db) as w:
        other = kit.staff(db, w.actor, name="合成 交代薬剤師", codes=("pharmacy.pharmacist",))["staff_id"]
        found = w.read_zero(id=record["adjustment_id"])["items"]
        assert len(found) == 1 and found[0]["adjustment_id"] == record["adjustment_id"]
        cancel_key = w.key()
        cancel_body = {"id": record["adjustment_id"], "expected_version": 1, "reason": "入力した行が違った",
                       "request_key": cancel_key}
        with pytest.raises(Conflict, match="version_conflict"):
            w.write("zero-dispense.cancel", {**cancel_body, "expected_version": 2}, actor=other)
        cancelled = w.write("zero-dispense.cancel", cancel_body, actor=other)
        assert cancelled["replayed"] is False
        after = cancelled["record"]
        assert (after["version"], after["cancelled_by"], after["cancel_reason"]) == (2, other, "入力した行が違った")
        assert zero_dispense.evaluation_input(after)["cancelled_at"] == after["cancelled_at"]
        assert w.write("zero-dispense.cancel", cancel_body, actor=other)["replayed"] is True
        with pytest.raises(Conflict, match="already_cancelled"):
            w.write("zero-dispense.cancel", {**cancel_body, "expected_version": 2, "request_key": w.key()}, actor=other)
        audit = db.execute("SELECT kind,before_json,after_json FROM audit_events WHERE entity_id=? "
                           "AND kind LIKE 'pharmacy.zero-dispense.%' ORDER BY event_id",
                           (record["adjustment_id"],)).fetchall()
        assert [row["kind"] for row in audit] == ["pharmacy.zero-dispense.save", "pharmacy.zero-dispense.cancel"]
        assert all(row["before_json"] or row["kind"].endswith(".save") for row in audit)

        # 取消後の訂正は新しい明示記録として残り、有効なものは1件だけ。
        corrected = w.save_zero(target, source, reason="残薬があるため交付しなかった（訂正）")["record"]
        rows = w.read_zero()["items"]
        assert len(rows) == 3 and sum(row["cancelled_at"] is None for row in rows) == 2
        assert corrected["adjustment_id"] != record["adjustment_id"]


def test_versions_positions_series_and_patient_are_checked(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("A", 2, amount="2", slots=("noon",))])
        target = w.create("2026-12-07", [_drug("B")])
        other_patient = kit.patient(db, w.actor, name="合成 別患者")["patient_id"]
        other_source = w.create("2026-11-10", [_drug("C")])
        db.execute("UPDATE pharmacy_prescriptions SET patient_id=? WHERE prescription_id=?", (other_patient, other_source["prescription_id"]))

        same_name = w.save_zero(target, source, position=2)["record"]
        assert same_name["source_position"] == 2

        # 同日に別紙で分けた処方も、別IDで同じ処方元系列なら明示記録の対象にできる。
        same_day_source = w.create("2026-12-07", [_drug("D")], separate=True)
        same_day_target = w.create("2026-12-07", [_drug("E")], separate=True)
        same_day = w.save_zero(same_day_target, same_day_source)["record"]
        assert (same_day["source_prescription_id"], same_day["prescription_id"]) == (
            same_day_source["prescription_id"], same_day_target["prescription_id"])
        later_source = w.create("2026-12-08", [_drug("F")])
        with pytest.raises(InvalidFields):
            w.save_zero(target, later_source)

        with pytest.raises(InvalidFields):
            w.save_zero(target, source, position=3)
        with pytest.raises(Conflict, match="version_conflict"):
            w.save_zero(target, source, position=1, source_prescription_version=99)
        with pytest.raises(Conflict, match="version_conflict"):
            w.save_zero(target, source, position=1, prescription_version=99)
        with pytest.raises(InvalidFields):
            w.save_zero(target, other_source)
        with pytest.raises(InvalidFields):
            w.save_zero(source, source)
        with pytest.raises(InvalidFields):
            w.save_zero(target, source, source_digest="0" * 64)
        for bad in ({"outcome": "missing"}, {"scope": "partial"}, {"role": "unknown"}, {"reason": ""}):
            with pytest.raises(InvalidFields):
                w.save_zero(target, source, position=2, **bad)

        clerk = kit.staff(db, w.actor)["staff_id"]
        with pytest.raises(ValueError, match="pharmacist_required"):
            w.save_zero(target, source, actor=clerk)
        with pytest.raises(ValueError, match="auth_required"):
            w.save_zero(target, source, method="none")
        with pytest.raises(ValueError, match="project_not_allowed"):
            w.save_zero(target, source, allowed=set())


def _answered_inquiry(w, source, *, target_drug="合成薬A"):
    row = w.write("inquiry.save", {"values": {
        "patient_id": w.pid, "prescription_id": source["prescription_id"], "kind": "inquiry", "category": "residual",
        "target_drug": target_drug, "content": "合成の残薬照会", "rationale": "合成の調整", "to_whom": "合成医",
        "channel": "phone"}})["record"]
    sent = w.write("inquiry.send", {"id": row["inquiry_id"], "expected_version": row["version"],
                                    "sent_at": "2026-12-07T10:00"})["record"]
    return w.write("inquiry.answer", {"id": sent["inquiry_id"], "expected_version": sent["version"],
                                      "answered_at": "2026-12-07T11:00", "answer": "1行目だけ反映",
                                      "answer_source": "合成医への電話"})["record"]


def _inquiry(w, source, target, *, target_drug="合成薬A", scope="合成薬Aのみ"):
    answered = _answered_inquiry(w, source, target_drug=target_drug)
    return w.write("inquiry.resolve", {"id": answered["inquiry_id"], "expected_version": answered["version"],
                                       "status": "partial", "reflected_prescription_id": target["prescription_id"],
                                       "prescription_version": target["version"],
                                       "reflected_scope": scope})["record"]


def test_inquiry_link_and_atomic_resolve(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        inquiry = _inquiry(w, source, target)
        saved = w.save_zero(target, source, inquiry=inquiry)["record"]
        assert (saved["inquiry_id"], saved["inquiry_version"], saved["inquiry_reflected_version"]) == (
            inquiry["inquiry_id"], inquiry["version"], target["version"])
        assert saved["inquiry_scope"] == "合成薬Aのみ"
        with pytest.raises(InvalidFields):
            w.save_zero(target, source, position=2, inquiry=inquiry)
        with pytest.raises(Conflict, match="version_conflict"):
            w.save_zero(target, source, inquiry={**inquiry, "version": inquiry["version"] + 1})

        # 照会の反映確定と明示記録は同じ取引。不正な範囲なら照会の確定も残らない。
        second_source = w.create("2026-11-10", [_drug("C")])
        second_target = w.create("2026-12-08", [_drug("B")])
        row = w.write("inquiry.save", {"values": {
            "patient_id": w.pid, "prescription_id": second_source["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": "合成薬C", "content": "合成の残薬照会", "rationale": "合成の調整",
            "to_whom": "合成医", "channel": "phone"}})["record"]
        sent = w.write("inquiry.send", {"id": row["inquiry_id"], "expected_version": row["version"],
                                        "sent_at": "2026-12-08T10:00"})["record"]
        answered = w.write("inquiry.answer", {"id": sent["inquiry_id"], "expected_version": sent["version"],
                                              "answered_at": "2026-12-08T11:00", "answer": "反映",
                                              "answer_source": "合成医への電話"})["record"]
        body = {"id": answered["inquiry_id"], "expected_version": answered["version"], "status": "partial",
                "reflected_prescription_id": second_target["prescription_id"],
                "prescription_version": second_target["version"], "reflected_scope": "合成薬Cのみ",
                "zero_dispense_adjustments": [{"source_prescription_id": second_source["prescription_id"],
                                               "source_prescription_version": second_source["version"],
                                               "source_position": 9, "outcome": "removed", "scope": "linked",
                                               "role": "continue", "reason": "残薬のため"}]}
        before = db.execute("SELECT version,status FROM pharmacy_inquiries WHERE inquiry_id=?",
                            (answered["inquiry_id"],)).fetchone()
        with pytest.raises(InvalidFields):
            w.write("inquiry.resolve", body)
        after = db.execute("SELECT version,status FROM pharmacy_inquiries WHERE inquiry_id=?",
                           (answered["inquiry_id"],)).fetchone()
        assert tuple(after) == tuple(before)

        body["zero_dispense_adjustments"][0]["source_position"] = 1
        resolved = w.write("inquiry.resolve", body)
        assert len(resolved["zero_dispense_adjustments"]) == 1
        linked = resolved["zero_dispense_adjustments"][0]
        assert linked["inquiry_id"] == resolved["record"]["inquiry_id"]
        assert linked["prescription_id"] == second_target["prescription_id"]


def test_positional_inquiry_scope_uses_line_numbers_not_display_order(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        # 合成の旧データに見られる欠番: 表示1・2行目の保存上行番号は2・3。
        db.execute("UPDATE pharmacy_prescription_lines SET position=position+50 WHERE prescription_id=?",
                   (source["prescription_id"],))
        db.execute("UPDATE pharmacy_prescription_lines SET position=position-49 WHERE prescription_id=?",
                   (source["prescription_id"],))
        inquiry = _inquiry(w, source, target, target_drug="", scope="pos:2")
        saved = w.save_zero(target, source, position=1, inquiry=inquiry)["record"]
        assert saved["source_position"] == 1
        current = prescriptions.prescription(db, source["prescription_id"])
        assert saved["source_digest"] == dispensing_sources.prescription_lines(db, current)[2]
        with pytest.raises(InvalidFields):
            w.save_zero(target, source, position=2, inquiry=inquiry)


def test_prepare_read_matches_inquiry_scope_without_writing(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        answered = _answered_inquiry(w, source)
        params = {"part": "prepare", "inquiry": answered["inquiry_id"], "inquiry_version": answered["version"],
                  "prescription": target["prescription_id"], "prescription_version": target["version"],
                  "reflected_scope": "合成薬Aのみ"}
        before = db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0]
        found = w.read_zero(**params)
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == before
        assert found["available"] is True and found["reason"] is None
        assert (found["inquiry_id"], found["inquiry_version"]) == (answered["inquiry_id"], answered["version"])
        assert (found["prescription_id"], found["prescription_version"]) == (target["prescription_id"], target["version"])
        assert (found["source_prescription_id"], found["source_prescription_version"]) == (
            source["prescription_id"], source["version"])
        assert len(found["candidates"]) == 1
        candidate = found["candidates"][0]
        assert candidate["source_position"] == 1 and len(candidate["source_digest"]) == 64
        assert "合成薬A" in candidate["line_text"] and "28日分" in candidate["line_text"]
        assert candidate["line"]["usage"] and candidate["line"]["drug_name"] == "合成薬A"
        assert found["existing"] == []

        # 先に同じ元行へ独立に記録済みなら、入力欄は新しい重複候補として扱わない。
        saved = w.save_zero(target, source, position=1)["record"]
        again = w.read_zero(**params)
        assert [row["adjustment_id"] for row in again["existing"]] == [saved["adjustment_id"]]

        # 曖昧・未回答・版違いでは保存候補を作らない。既存の照会や処方は変更しない。
        ambiguous_source = w.create("2026-11-10", [_drug("A"), _drug("A", 2, amount="2", slots=("noon",))])
        ambiguous_target = w.create("2026-12-08", [_drug("B")])
        ambiguous = _answered_inquiry(w, ambiguous_source)
        unclear = w.read_zero(part="prepare", inquiry=ambiguous["inquiry_id"], inquiry_version=ambiguous["version"],
                              prescription=ambiguous_target["prescription_id"],
                              prescription_version=ambiguous_target["version"], reflected_scope="")
        assert unclear["available"] is False and unclear["reason"] in {"ambiguous_target", "drug_mismatch"}
        unanswered = w.write("inquiry.save", {"values": {
            "patient_id": w.pid, "prescription_id": source["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": "合成薬A", "content": "合成の残薬照会", "rationale": "合成の調整",
            "to_whom": "合成医", "channel": "phone"}})["record"]
        early = w.read_zero(part="prepare", inquiry=unanswered["inquiry_id"], inquiry_version=unanswered["version"],
                            prescription=target["prescription_id"], prescription_version=target["version"],
                            reflected_scope="")
        assert early["available"] is False and early["reason"] == "not_answered"
        with pytest.raises(Conflict, match="version_conflict"):
            w.read_zero(**{**params, "inquiry_version": answered["version"] + 1})


def test_prepare_read_http_params_cover_browser_contract(tmp_path):
    # ブラウザーは件名・版・反映範囲をURLのクエリで送る。許可欄に無いと照合欄だけが開かない。
    from urllib.parse import urlencode

    import local_chat_homecare

    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        answered = _answered_inquiry(w, source)
        query = urlencode({"patient": w.pid, "part": "prepare", "inquiry": answered["inquiry_id"],
                           "inquiry_version": answered["version"], "prescription": target["prescription_id"],
                           "prescription_version": target["version"], "reflected_scope": "合成薬Aのみ",
                           "actor": w.actor, "scope": "all"})
        params = local_chat_homecare._read_params("pharmacy/zero-dispense-adjustments", query)
        found = homecare_api.read(db, "pharmacy/zero-dispense-adjustments", params, registry=kit.REGISTRY, allowed=None)
        assert found["available"] is True and len(found["candidates"]) == 1


def test_prepare_keeps_source_line_when_target_reuses_position_and_distinguishes_strength(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        five = line("合成薬A 5mg", 1, drug_code="690000101", amount="1", days=28, per_day=1, timings=["morning"])
        ten = line("合成薬A 10mg", 2, drug_code="690000102", amount="1", days=28, per_day=1, timings=["morning"])
        source = w.create("2026-11-09", [five, ten])
        replacement = line("合成薬B 5mg", 1, drug_code="690000201", amount="1", days=28, per_day=1, timings=["morning"])
        target = w.create("2026-12-07", [replacement])
        answered = _answered_inquiry(w, source, target_drug="合成薬A 5mg")
        params = {"part": "prepare", "inquiry": answered["inquiry_id"], "inquiry_version": answered["version"],
                  "prescription": target["prescription_id"], "prescription_version": target["version"],
                  "reflected_scope": ""}
        found = w.read_zero(**params)
        assert found["available"] is True
        assert len(found["candidates"]) == 1
        assert found["candidates"][0]["source_position"] == 1
        assert found["candidates"][0]["line"]["drug_name"] == "合成薬A 5mg"
        assert "合成薬B" not in found["candidates"][0]["line_text"]

        ambiguous = _answered_inquiry(w, source, target_drug="合成薬A")
        unclear = w.read_zero(**{**params, "inquiry": ambiguous["inquiry_id"], "inquiry_version": ambiguous["version"]})
        assert unclear["available"] is False and unclear["reason"] in {"ambiguous_target", "drug_mismatch"}
        assert unclear["candidates"] == []


def test_inquiry_resolve_links_matching_independent_record_once(tmp_path):
    # 処方登録で先に記録された明示理由は、同じ照会の反映範囲に入った時に新規ではなく照会へ結ばれる。
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        answered = _answered_inquiry(w, source)
        independent = w.save_zero(target, source)["record"]
        outside = w.save_zero(target, source, position=2)["record"]
        resolved = w.write("inquiry.resolve", {"id": answered["inquiry_id"], "expected_version": answered["version"],
                                               "status": "partial", "reflected_prescription_id": target["prescription_id"],
                                               "prescription_version": target["version"], "reflected_scope": "合成薬Aのみ"})
        written = resolved["zero_dispense_adjustments"]
        assert [row["adjustment_id"] for row in written] == [independent["adjustment_id"]]
        assert written[0]["inquiry_id"] == resolved["record"]["inquiry_id"] and written[0]["version"] == 2
        rows = w.read_zero(inquiry=resolved["record"]["inquiry_id"])["items"]
        assert [row["adjustment_id"] for row in rows] == [independent["adjustment_id"]]
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == 2
        remaining = w.read_zero(id=outside["adjustment_id"])["items"][0]
        assert remaining["inquiry_id"] is None


def test_zero_listing_filters_inquiry(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        inquiry = _inquiry(w, source, target)
        linked = w.save_zero(target, source, inquiry=inquiry)["record"]
        independent = w.save_zero(target, source, position=2)["record"]
        rows = w.read_zero(inquiry=inquiry["inquiry_id"])["items"]
        assert [row["adjustment_id"] for row in rows] == [linked["adjustment_id"]]
        assert independent["adjustment_id"] != linked["adjustment_id"]


def test_prescription_write_is_atomic_and_evaluation_input_is_lossless(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        item = {"source_prescription_id": source["prescription_id"], "source_prescription_version": source["version"],
                "source_position": 1, "outcome": "removed", "scope": "linked", "role": "continue",
                "reason": "残薬のため"}
        values = w.values("2026-12-07", [_drug("B")])
        body = {"values": values, "zero_dispense_adjustments": [item]}
        preview = w.write("prescription.preview", {"values": values})
        body["expected_digest"] = preview["digest"]
        body["request_key"] = w.key()
        count = db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
        bad = dict(body, zero_dispense_adjustments=[dict(item, source_position=8)], request_key=w.key())
        with pytest.raises(InvalidFields):
            w.write("prescription.create", bad)
        without_key = dict(body)
        without_key.pop("request_key")
        with pytest.raises(InvalidFields):
            w.write("prescription.create", without_key)
        assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == count

        created = w.write("prescription.create", body)
        target = created["record"]
        assert len(created["zero_dispense_adjustments"]) == 1
        stored = created["zero_dispense_adjustments"][0]
        assert stored["prescription_version"] == target["version"]
        assert zero_dispense.evaluation_input(stored) == {
            "patient_id": w.pid, "adjustment_id": stored["adjustment_id"], "version": 1,
            "prescription_id": target["prescription_id"], "prescription_version": target["version"],
            "source_prescription_id": source["prescription_id"], "source_prescription_version": source["version"],
            "source_position": 1, "category": "residual", "outcome": "removed", "scope": "linked",
            "role": "continue", "cancelled_at": None}

        current = w.create("2027-01-04", [_drug("B")])
        papers = [_course(w, row) for row in (source, target, current)]
        adjustment = dict(zero_dispense.evaluation_input(stored), authorized=True)
        result = evaluate(w.pid, current["prescription_id"], prescriptions=papers, adjustments=[adjustment],
                          decisions=[], confirmations=[])
        assert result["status"] == "ok"
        assert [row["source_position"] for row in result["candidates"]] == [1]
        assert not result["unresolved"] and not result["excluded"]


def test_prescription_update_is_atomic_with_the_adjustment(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = w.create("2026-12-07", [_drug("B")])
        item = {"source_prescription_id": source["prescription_id"], "source_prescription_version": source["version"],
                "source_position": 1, "outcome": "removed", "scope": "linked", "role": "continue",
                "reason": "残薬のため"}
        body = {"id": target["prescription_id"], "expected_version": target["version"],
                "values": {"prescriber": "合成 代行医"}, "zero_dispense_adjustments": [item]}
        preview = w.write("prescription.preview", {key: value for key, value in body.items()
                                                   if key != "zero_dispense_adjustments"})
        body["expected_digest"] = preview["digest"]
        bad = dict(body, zero_dispense_adjustments=[dict(item, source_position=9)])
        with pytest.raises(InvalidFields):
            w.write("prescription.update", bad)
        assert prescriptions.prescription(db, target["prescription_id"])["version"] == 1

        updated = w.write("prescription.update", body)
        assert updated["record"]["version"] == 2
        saved = updated["zero_dispense_adjustments"][0]
        assert (saved["prescription_id"], saved["prescription_version"]) == (target["prescription_id"], 2)


def test_not_continuing_is_an_explicit_closed_fact(tmp_path):
    with closing(kit.connect(tmp_path / "ledger.db")) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A")])
        target = w.create("2026-12-07", [_drug("B")])
        current = w.create("2027-01-04", [_drug("B")])
        stored = w.save_zero(target, source, role="not_continue")["record"]
        adjustment = dict(zero_dispense.evaluation_input(stored), authorized=True)
        result = evaluate(w.pid, current["prescription_id"], prescriptions=[_course(w, row) for row in (source, target, current)],
                          adjustments=[adjustment], decisions=[], confirmations=[])
        assert result["status"] == "ok"
        assert not result["candidates"] and not result["unresolved"]
        assert result["excluded"] == [{"source_prescription_id": source["prescription_id"],
                                       "source_prescription_version": source["version"],
                                       "source_position": 1, "reason": "not_continuing"}]


def test_migration_and_backup_restore_keep_exact_rows(tmp_path):
    core, pharmacy = kit.REGISTRY.modules
    prior = kit.through(pharmacy, "zero_dispense_adjustments", tmp_path / "previous", before=True)
    path = tmp_path / "synthetic.db"
    with closing(homecare_store.connect(path, [core, prior])) as db, _world(db) as w:
        source = w.create("2026-11-09", [_drug("A")])
    with closing(kit.connect(path)) as db, _world(db) as w:
        # 旧形式から推定で補わない。移行後の表は空のまま。
        assert db.execute("SELECT count(*) FROM pharmacy_zero_dispense_adjustments").fetchone()[0] == 0
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        target = w.create("2026-12-07", [_drug("B")])
        stored = w.save_zero(target, source)["record"]
        backup = sqlite3.connect(tmp_path / "restore.db")
        db.backup(backup)
        backup.close()
    with closing(kit.connect(tmp_path / "restore.db")) as restored:
        rows = restored.execute("SELECT * FROM pharmacy_zero_dispense_adjustments").fetchall()
        assert len(rows) == 1 and dict(rows[0])["adjustment_id"] == stored["adjustment_id"]
        assert not restored.execute("PRAGMA foreign_key_check").fetchall()
