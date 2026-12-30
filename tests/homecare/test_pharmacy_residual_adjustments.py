"""残薬調整の原処方版・原本指示・疑義照会分離照合の一時 DB 合成試験。"""
import json
from pathlib import Path

import pytest

import homecare_api
import homecare_links
import homecare_testkit as kit
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_jahis_rx as jahis_rx
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_prescriptions as rx
import pharmacy_read_draft as read_draft
import pharmacy_read_session as read_session
import pharmacy_receipts as receipts
import pharmacy_residual_adjustments as adjustments
import pharmacy_techo as techo
from homecare_store import audit, transaction
from rx_testkit import historical, line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_dispensing_sources import synthetic_ledger
from test_pharmacy_read_session import scan

SENT = "2027-01-04T09:00"
ANS = {"answered_at": "2027-01-04T10:00", "answer": "合成薬Aのみ21日分へ変更", "answer_source": "合成医に電話確認"}
EOD7 = {"pattern": "every_other_day", "start_basis": "first_dose", "dose_days": 7, "calendar_days": 13,
        "quantity": {"amount": "1", "unit": "錠", "basis": "product", "meaning": "single"}}
C02_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "rx_timeline_cases_a_d.json"
QR62 = ("\r\n".join(["JAHIS11", "1,1,9100003,12,合成診療所", "2,,合成住所", "3,000-000-0022,,", "4,1,,合成科", "5,,,合成 医師", "11,,合成 太郎,", "12,2", "13,4100817", "22,99989898", "23,TESTPOLICY,TESTID,1,01", "27,99000004,9988991", "51,5081217", "62,2", "101,1,1,,28", "111,1,1,,１日１回朝食後,1", "201,1,1,1,2,690000001,,1,1,錠"]) + "\r\n\x1a").encode("shift_jis")


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    pharm = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, pharm)["staff_id"]
    p1, p2 = [kit.patient(db, pharm, name=n)["patient_id"] for n in ("合成 太郎", "合成 花子")]
    for pid, proj in ((p1, 11), (p2, 12)):
        homecare_links.link(db, pid, proj, actor=pharm)
    yield db, pharm, clerk, p1, p2
    db.close()


def _rx(db, actor, patient, lines, **extra):
    vals = {"patient_id": patient, "issued_on": "2027-01-04", "lines": lines, **extra}
    review = {"expected_digest": rx.draft(db, vals)["digest"]} if "instructions" in extra or "paper_origin" in extra else {}
    return rx.create(db, vals, actor=actor, **review)


def _inq(db, actor, op, row=None, **body):
    body = {**body, "id": row["inquiry_id"], "expected_version": row["version"]} if row else body
    return homecare_api.write(db, "pharmacy/inquiry." + op, {"actor": actor, **body}, registry=kit.REGISTRY, allowed=None, actor_context={"staff_id": actor, "auth_method": "session", "resident": True})["record"]


def _answered(db, actor, patient, pid, **extra):
    vals = {"patient_id": patient, "prescription_id": pid, "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "残薬7日分確認", "rationale": "残薬7日分調整", "to_whom": "合成医", "channel": "phone", **extra}
    return _inq(db, actor, "answer", _inq(db, actor, "send", _inq(db, actor, "save", values=vals), sent_at=SENT), **ANS)


def _ro(db, *args, **kwargs):
    before = db.total_changes
    res = adjustments.read(db, *args, **kwargs)
    assert db.total_changes == before
    return res


def _d(name, rp_no, code, days, started_on="2027-01-04"):
    return line(name, rp_no=rp_no, drug_code=code, days=days, started_on=started_on)


def _schedule(num, value=None, *, status="confirmed", starts_on=None, ends_on=None, scope="line"):
    item = {"kind": "schedule", "status": status, "origin": {"kind": "manual"}, "targets": [{"scope": scope, "number": num}]}
    return {**item, **{k: v for k, v in (("value", value), ("starts_on", starts_on), ("ends_on", ends_on)) if v is not None}}


def _partial(world, source, target, drug):
    db, pharm, _, patient, _ = world
    answer = _answered(db, pharm, patient, source["prescription_id"], target_drug=drug)
    return _inq(db, pharm, "resolve", answer, status="partial", reflected_prescription_id=target["prescription_id"],
                reflected_scope=drug)["inquiry_id"]


def test_positions_line_digest_trace_and_duplicate_drug_lines(world):
    db, pharm, _, p1, _ = world
    rec = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, days=28, timings=["morning"], started_on="2027-01-04"),
                              line("合成薬A", rp_no=2, days=28, timings=["evening"], started_on="2027-01-04")])
    plines = [{"origin_key": f"{rp}:1", "origin_position": rp, "rp_no": rp, "drug_name": "合成薬A",
               "drug_code": "690000001", "amount": "1", "unit": "錠", "potency": "1", "days": 28} for rp in (1, 2)]
    with transaction(db):
        paper_lifecycle.save_paper_origin_tx(db, rec["prescription_id"], rec["version"], p1, pharm, {
            "source_kind": "rx", "source_version": "11", "issued_on": "2027-01-04", "residual_instruction": "inquiry",
            "lines": plines, "trace": {"row_ids": [2, 1], "excluded": []}})
    res = _ro(db, p1, rec["prescription_id"], allowed={11})
    assert res == _ro(db, p1, rec["prescription_id"], allowed={11})
    orig = res["original_prescription"]["lines"]
    assert len({r["line_key"] for r in orig}) == 2 and [r["paper_origin_line"]["origin_key"] for r in orig] == ["2:1", "1:1"]
    assert {r["position"]: r["line_digest"] for r in orig} == dispensing_sources.prescription_lines(db, rx.prescription(db, rec["prescription_id"], for_review=True))
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, rec["prescription_id"]), status="reflected", reflected_prescription_id=rec["prescription_id"])
    assert _ro(db, p1, rec["prescription_id"], allowed={11})["inquiries"]["items"][0]["reason"] == "ambiguous_target"
    r_upd = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, days=21, timings=["morning"], started_on="2027-01-04"),
                                line("合成薬A", rp_no=2, days=28, timings=["evening"], started_on="2027-01-04")])
    pos_fin, emp_fin, txt_fin = [_inq(db, pharm, "resolve", _answered(db, pharm, p1, rec["prescription_id"]), status="partial",
                                      reflected_prescription_id=r_upd["prescription_id"], reflected_scope=sc)
                                 for sc in ("pos:1", '{"positions": []}', "移行1週間後に再評価")]
    chk = _ro(db, p1, rec["prescription_id"], allowed={11})
    by_id = {it["inquiry_id"]: it for it in chk["inquiries"]["items"]}
    assert [ln["days"] for ln in chk["effective_prescription"]["lines"]] == [21, 28] and chk["effective_prescription"]["applied_inquiry_ids"] == [pos_fin["inquiry_id"]]
    assert (by_id[emp_fin["inquiry_id"]]["reason"], by_id[txt_fin["inquiry_id"]]["reason"]) == ("invalid_scope", "unspecific_scope")
    rec2 = _rx(db, pharm, p1, [line("合成薬B", rp_no=1, drug_code="690000002", days=28)])
    with transaction(db):
        paper_lifecycle.save_paper_origin_tx(db, rec2["prescription_id"], rec2["version"], p1, pharm, {"source_kind": "rx", "source_version": "11", "issued_on": "2027-01-04", "lines": [{"origin_key": "1:1", "origin_position": 2, "rp_no": 1, "drug_name": "合成薬B", "drug_code": "690000002", "amount": "1", "unit": "錠", "potency": "1", "days": 28}]})
    assert _ro(db, p1, rec2["prescription_id"])["original_prescription"]["lines"][0]["paper_match_basis"] == "unique_drug"


def test_c02_effective_split_preserves_original_and_b_days(world):
    db, pharm, _, p1, _ = world
    assert {c["id"]: c for c in json.loads(C02_FIXTURE.read_text(encoding="utf-8"))["cases"]}["C02"]["expected"]["facts"] == {"days": {"A": 21, "B": 28}, "split": True, "original_rp": 1}
    r1 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"), line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04")])
    r2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"), line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    fin = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="partial", reflected_prescription_id=r2["prescription_id"], reflected_scope="合成薬A、合成薬Aのみ")
    for qid in (r1["prescription_id"], r2["prescription_id"]):
        a, b = _ro(db, p1, qid, allowed={11})["effective_prescription"]["lines"]
        assert (a["rp_no"], a["original_rp_no"], a["split_from_original_rp"], a["days"], a["original_days"], a["ended_on"]) == (1, 1, 1, 21, 28, "2027-01-24")
        assert (b["rp_no"], b["original_rp_no"], b["split_from_original_rp"], b["days"], b["original_days"], b["ended_on"]) == (2, 1, 1, 28, 28, "2027-01-31")
        assert a["applied_inquiry_id"] == fin["inquiry_id"] and b["applied_inquiry_id"] is None and a["reason"] == "残薬7日分調整"
    assert [r["days"] for r in _ro(db, p1, r1["prescription_id"], allowed={11})["original_prescription"]["lines"]] == [28, 28]
    r3 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"), line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04")])
    a3 = _answered(db, pharm, p1, r3["prescription_id"])
    rx.update(db, r3["prescription_id"], {"lines": [line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04"), line("合成薬A", rp_no=2, drug_code="690000001", days=21, started_on="2027-01-04")], "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    _inq(db, pharm, "resolve", a3, status="partial", reflected_prescription_id=r3["prescription_id"], prescription_version=2, reflected_scope="合成薬Aのみ")
    b3, a3_eff = _ro(db, p1, r3["prescription_id"], allowed={11})["effective_prescription"]["lines"]
    assert (b3["rp_no"], b3["split_from_original_rp"], a3_eff["rp_no"], a3_eff["days"]) == (1, 1, 2, 21)


def test_original_instructions_62_receipts_styles_conflict_and_techo_421(world):
    db, pharm, _, p1, _ = world
    r1, r2 = _rx(db, pharm, p1, [line("合成薬A", days=28)]), _rx(db, pharm, p1, [line("合成薬A", days=28)])
    p62, p421 = jahis_rx.parse_rx(QR62), techo.parse(techo.assemble([techo.read_part(encode([*example(), "421,合成の残薬,1"]))])["documents"][0])
    drafts_421 = {"drafts": [{"checks": [{"kind": "not_transcribed", "record": "421", "count": 1}]}]}
    with transaction(db):
        rc = receipts.record_tx(db, {"patient_id": p1, "channel": "fax", "received_at": "2027-01-04T08:00", "residual_instruction": "inform"}, actor=pharm)
        receipts.link_tx(db, rc["receipt_id"], r1["prescription_id"], expected_version=1, actor=pharm)
    oi = _ro(db, p1, r1["prescription_id"], techo_parsed=p421, techo_drafts=drafts_421)["original_instructions"]
    assert (oi["status"], oi["style"], oi["applied_reduction"], oi["techo_421"]) == ("inform", "legacy", False, {"present": True, "count": 1, "converted_to_measured": False})
    assert _ro(db, p1, r1["prescription_id"], techo_drafts=drafts_421)["original_instructions"]["techo_421"]["count"] == 1
    assert _ro(db, p1, r1["prescription_id"], paper_source=p62)["original_instructions"]["status"] == "conflict"
    new_oi = _ro(db, p1, r2["prescription_id"], paper_source=p62)["original_instructions"]
    assert (new_oi["status"], new_oi["style"], new_oi["applied_reduction"]) == ("reduce_inform", "new", False)
    assert _ro(db, p1, r2["prescription_id"], paper_source={"residual_instruction": "other"})["original_instructions"]["status"] == "unknown"


def test_techo_421_counts_each_dispensing_once_across_scanned_documents(db, monkeypatch):
    with synthetic_ledger(db, monkeypatch) as desk:
        patient = desk["patient"]
        pid = _rx(db, desk["actor"], patient, [line("合成薬A錠５ｍｇ", days=28)])["prescription_id"]

        def check(result, expected):
            instructions = _ro(db, patient, pid, techo_drafts=result)["original_instructions"]
            assert instructions["techo_421"] == {"present": True, "count": expected, "converted_to_measured": False}
            assert not instructions["applied_reduction"]

        # 同じ調剤の医師別の初期値には、それぞれ同じ421の注意が載る。
        raw = encode([*example()[:7], *oral_rp(1), "55,合成 第二医師,外科,1", *oral_rp(2), "421,非転記合成,1"])
        first = scan(desk, [raw])
        assert len(first["drafts"]) == 2
        assert [c["count"] for d in first["drafts"] for c in d["checks"] if c.get("record") == "421"] == [1, 1]
        parsed = techo.parse(techo.assemble([techo.read_part(raw)])["documents"][0])
        assert parsed["digest"] not in repr(first) and "非転記合成" not in repr(first)
        check(first, 1)
        # 別資料の同日・同じ調剤番号の2件と、その資料の次の調剤の1件も数える。再撮影で増やさない。
        extra = encode([*example()[:7], *oral_rp(1, days=21), "421,合成１,1", "421,合成２,1",
                        *example(date="R061202")[2:7], *oral_rp(1), "421,合成３,1"])
        combined = scan(desk, [extra], scan_id=first["scan_id"])
        check(combined, 4)
        again = scan(desk, [raw], scan_id=combined["scan_id"])
        check(again["drafts"], 4)


def test_techo_421_keeps_information_only_dispensings_without_making_drafts(db, monkeypatch):
    with synthetic_ledger(db, monkeypatch) as desk:
        patient = desk["patient"]
        pid = _rx(db, desk["actor"], patient, [line("合成薬A錠５ｍｇ", days=28)])["prescription_id"]

        def count(expected, **inputs):
            instructions = _ro(db, patient, pid, **inputs)["original_instructions"]
            assert instructions["techo_421"] == {"present": bool(expected), "count": expected, "converted_to_measured": False}
            assert not instructions["applied_reduction"]

        info = [*example()[:4], "421,非転記合成,1"]
        mixed = [*info, *example(date="R061202")[2:7], *oral_rp(1), "421,非転記合成,1"]
        for raw, expected in ((encode(info), 1), (encode(mixed), 2)):
            parsed = techo.parse(techo.assemble([techo.read_part(raw)])["documents"][0])
            built = read_draft.build(parsed, {"name": "合成 花子", "birth_date": "1955-01-01"}, "1349000001", {}, {})
            scanned = scan(desk, [raw])
            assert len(parsed["prescriptions"]) == len(built["drafts"]) == scanned["prescription_count"] == expected - 1
            assert "非転記合成" not in repr((parsed, built, scanned)) and parsed["digest"] not in repr(scanned)
            count(expected, techo_parsed=parsed)
            count(expected, techo_drafts=built)
            count(expected, techo_drafts=scanned)
            count(expected, techo_parsed=parsed, techo_drafts=scanned)
            # 照合で拒否した手帳は、薬品行の有無や解析結果の併記にかかわらず数えない。
            rejected = read_draft.build(parsed, {"name": "合成 別患者"}, "1349000001", {}, {})
            for mismatch in (rejected, scan(desk, [raw], patient=desk["other"])):
                assert mismatch["blocked"] == "patient_mismatch"
                count(0, techo_drafts=mismatch)
                count(0, techo_parsed=parsed, techo_drafts=mismatch)
        # 下書きがない段階でも、追加撮影と撮り直しで同じ資料を重ねて数えない。
        first = scan(desk, [encode(info)])
        assert not first["drafts"] and first["line_count"] == first["rp_count"] == 0
        combined = scan(desk, [encode(mixed)], scan_id=first["scan_id"])
        count(3, techo_drafts=combined)
        count(3, techo_drafts=scan(desk, [encode(info)], scan_id=combined["scan_id"]))
        foreign = [*info[:3], info[3].replace("9000001", "9000002"), info[4]]
        count(0, techo_drafts=scan(desk, [encode(foreign)]))


def test_techo_421_keeps_only_accepted_documents_across_simultaneous_and_added_scans(db, monkeypatch):
    with synthetic_ledger(db, monkeypatch) as desk:
        patient = desk["patient"]
        pid = _rx(db, desk["actor"], patient, [line("合成薬A錠５ｍｇ", days=28)])["prescription_id"]
        info = [*example()[:4], "421,自局合成,1"]
        own = encode(info)
        second = encode([*example(date="R061202")[:4], "421,自局合成２,1"])
        other = encode([*info[:3], info[3].replace("9000001", "9000002"), "421,他局合成,1", "421,他局合成２,1"])
        denied = encode(["JAHISTC08,2", *info[1:]])
        wrong = encode([info[0], info[1].replace("S300101", "S300102"), *info[2:]])
        parsed = {raw: techo.parse(techo.assemble([techo.read_part(raw)])["documents"][0])
                  for raw in (own, second, other, denied, wrong)}

        def check(result, expected, docs):
            assert not result["drafts"] and not result["prescription_count"]
            for book in (None, *(parsed[raw] for raw in docs)):
                inst = _ro(db, patient, pid, techo_drafts=result, techo_parsed=book)["original_instructions"]
                assert inst["techo_421"] == {"present": bool(expected), "count": expected, "converted_to_measured": False}
                assert not inst["applied_reduction"]

        blocked = scan(desk, [denied])
        assert blocked["blocked"] == "not_dispensed_here"
        check(blocked, 0, [denied])
        for docs, expected in (([own, denied], 1), ([denied, other, own], 1), ([own, other], 1),
                               ([own, second, other, denied], 2)):
            combined = scan(desk, docs)
            assert combined["blocked"] is None and combined["information_only_421"] == expected
            for result in (combined, scan(desk, docs, scan_id=combined["scan_id"])):
                assert result.get("document_blocked") == ("not_dispensed_here" if denied in docs else None)
                check(result, expected, docs)
        with_lines = scan(desk, [own, encode(example(version="JAHISTC08,2"))])
        assert with_lines["blocked"] is None and with_lines["information_only_421"] == 1
        draft, = with_lines["drafts"]
        assert draft["blocked"] == "not_dispensed_here" and draft["record"] is None and draft["read_id"] is None
        first = scan(desk, [own])
        added = scan(desk, [denied, other], scan_id=first["scan_id"])
        assert added["document_blocked"] == "not_dispensed_here"
        check(added, 1, [own, denied, other])
        for mismatch in (scan(desk, [own, wrong, denied]), scan(desk, [wrong], scan_id=first["scan_id"])):
            assert mismatch["blocked"] == "patient_mismatch"
            check(mismatch, 0, [own, wrong])


def test_techo_document_refusal_survives_valid_prescriptions(db, monkeypatch):
    with synthetic_ledger(db, monkeypatch) as desk:
        info = [*example()[:4], "421,自局合成,1"]
        own = encode(info)
        denied = encode(["JAHISTC08,2", *info[1:]])
        valid = encode(example())
        second = encode(example(date="R061202"))
        for first, added in (([own, denied, valid], []), ([valid], [denied, own]),
                             ([denied, own], [valid]), ([valid, denied], [second])):
            result = scan(desk, first)
            if added:
                result = scan(desk, added, scan_id=result["scan_id"])
            docs = first + added
            for answer in (result, scan(desk, docs, scan_id=result["scan_id"])):
                assert answer["blocked"] is None and answer["document_blocked"] == "not_dispensed_here"
                assert answer.get("information_only_421", 0) == int(own in docs)
                assert len(answer["drafts"]) == answer["prescription_count"] == (2 if second in docs else 1)
                assert all(d["read_id"] and d["record"] and not d["blocked"] for d in answer["drafts"])
            read_session.discard({"scan_id": result["scan_id"]}, staff_id=desk["clerk"], store=desk["store"])


@pytest.mark.parametrize("names, scope, positions", [
    (["合成薬A/合成薬B", "合成薬A", "合成薬B"], "合成薬A/合成薬B", []),
    (["合成薬A／合成薬B", "合成薬A", "合成薬B"], "合成薬A/合成薬B", []),
    (["合成薬A/合成薬B", "合成薬A", "合成薬B"], "合成薬A　/ 合成薬Bのみ", []),
    (["合成薬Ａ ／ 合成薬Ｂ", "合成薬A", "合成薬B", "合成薬C"], "合成薬A/合成薬B、合成薬C", []),
    (["合成薬A/合成薬B", "合成薬Ａ", "合成薬ｂ"], "合成薬A／合成薬B", []),
    (["合成薬ガ／合成薬B", "合成薬ｶﾞ", "合成薬B"], "合成薬カ\u3099/合成薬B", []),
    (["合成薬A／合成薬B「合成」", "合成薬A", "合成薬B"], "合成薬A/合成薬B", []),
    (["合成薬A／合成薬B", "合成薬A", "合成薬B「合成」"], "合成薬A/合成薬B「合成」", []),
    (["合成薬A「甲」", "合成薬A「乙」"], "合成薬Ａ「乙」のみ", [2]),
    (["合成薬A／合成薬B", "合成薬A"], "合成薬Ａ / 合成薬Ｂのみ", [1]),
    (["合成薬A", "合成薬B"], "合成薬Ａ ／ 合成薬Ｂ", [1, 2]),
    (["合成薬A1 0mg", "合成薬A10mg"], "合成薬Ａ１０ｍｇ", [2]),
    (["合成薬A/合成薬B", "合成薬A", "合成薬B", "合成薬C"], "合成薬A/合成薬B、合成薬C", []),
    (["合成薬A/合成薬B", "合成薬A"], "合成薬A/合成薬Bのみ", [1]),
    (["合成薬A/合成薬B", "合成薬C"], "合成薬A/合成薬B、合成薬Cだけ", [1, 2]),
    (["合成薬A", "合成薬B", "合成薬C"], "合成薬A/合成薬B", [1, 2]),
    (["合成薬A/合成薬B", "合成薬A", "合成薬B"], "pos:1", [1]),
])
def test_scope_requires_one_interpretation_of_whole_drug_names_and_lists(world, names, scope, positions):
    _check_name_scope(world, names, scope, positions, explicit=True, reason=None if positions else "ambiguous_target")


@pytest.mark.parametrize("names, target_drug, reason", [
    (["合成薬Ａ", "合成薬B"], "合成薬A", None),
    (["合成薬Ａ", "合成薬A"], "合成薬A", "ambiguous_target"),
    (["合成薬A／合成薬B", "合成薬A", "合成薬B"], "合成薬A/合成薬B", "ambiguous_target"),
    (["合成薬A/合成薬B", "合成薬Ａ", "合成薬ｂ「甲」"], "合成薬Ａ ／ 合成薬Ｂ", "ambiguous_target"),
    (["合成薬A／合成薬B", "合成薬A"], "合成薬Ａ / 合成薬Ｂ", None),
    (["合成薬A", "合成薬B"], "合成薬A/合成薬B", "drug_mismatch"),
    (["合成薬A", "合成薬B"], "合成薬Aのみ", "drug_mismatch"),
])
def test_target_drug_requires_one_normalized_whole_name(world, names, target_drug, reason):
    _check_name_scope(world, names, target_drug, [] if reason else [1], explicit=False, reason=reason)


def _check_name_scope(world, names, text, positions, *, explicit, reason):
    db, pharm, _, patient, _ = world
    drugs = [_d(name, 1, f"69000000{i}", 28) for i, name in enumerate(names, 1)]
    source = _rx(db, pharm, patient, drugs)
    target = _rx(db, pharm, patient, [{**drug, "days": 21} for drug in drugs])
    if explicit:
        inquiry = _partial(world, source, target, text)
    else:
        answer = _answered(db, pharm, patient, source["prescription_id"], target_drug=text)
        inquiry = _inq(db, pharm, "resolve", answer, status="reflected", reflected_prescription_id=target["prescription_id"])["inquiry_id"]
    for rec in (source, target):
        result = _ro(db, patient, rec["prescription_id"])
        item, = result["inquiries"]["items"]
        assert (item["resolution"], item["reason"]) == ("applied" if positions else "unapplied", reason)
        effective = result["effective_prescription"]
        assert effective["applied_inquiry_ids"] == ([inquiry] if positions else [])
        rows = sorted(effective["lines"], key=lambda row: row["position"])
        assert [r["position"] for r in rows if r["applied_inquiry_id"] == inquiry] == positions
        if rec is source:
            assert [r["days"] for r in rows] == [21 if i in positions else 28 for i in range(1, len(names) + 1)]


@pytest.mark.parametrize("change, reflected_version, resolution", [
    ("unchanged", 1, "applied"), ("same_version", 1, "source_stale"), ("revision", 2, "applied"),
])
def test_same_prescription_checks_sent_content_until_a_new_reflected_edition(world, change, reflected_version, resolution):
    db, pharm, _, patient, _ = world
    drug = _d("合成薬A", 1, "690000001", 28)
    pid = _rx(db, pharm, patient, [drug])["prescription_id"]
    answer = _answered(db, pharm, patient, pid)
    if change == "same_version":
        with transaction(db):
            db.execute("UPDATE pharmacy_prescription_lines SET days=21 WHERE prescription_id=?", (pid,))
    elif change == "revision":
        rx.update(db, pid, {"lines": [{**drug, "days": 21}], "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    final = _inq(db, pharm, "resolve", answer, status="reflected", reflected_prescription_id=pid,
                 prescription_version=reflected_version)
    for confirm in (False, True):
        if confirm:
            rx.confirm_periods(db, pid, expected_version=reflected_version, actor=pharm, registry=kit.REGISTRY)
        result = _ro(db, patient, pid)
        item, = result["inquiries"]["items"]
        assert (item["sent_prescription_version"], item["reflected_version"], item["resolution"]) == (1, reflected_version, resolution)
        effective = result["effective_prescription"]
        row, = effective["lines"]
        if resolution == "source_stale":
            assert item["reason"] == "source_content_changed"
            assert effective["applied_inquiry_ids"] == [] and row["applied_inquiry_id"] is None
        else:
            assert effective["applied_inquiry_ids"] == [final["inquiry_id"]]
            assert (row["original_days"], row["days"]) == (28, 21 if change == "revision" else 28)


@pytest.mark.parametrize("change", ["period", "revision", "receipt"])
@pytest.mark.parametrize("tamper", [None, "before", "after"])
def test_reflection_requires_continuous_audited_content_from_sending(world, change, tamper):
    db, pharm, _, patient, _ = world
    drug = _d("合成薬A", 1, "690000001", 28)
    pid = _rx(db, pharm, patient, [drug])["prescription_id"]
    answer = _answered(db, pharm, patient, pid)

    def replace_without_revision():
        with transaction(db):
            db.execute("UPDATE pharmacy_prescription_lines SET days=14 WHERE prescription_id=?", (pid,))

    if tamper == "before":
        replace_without_revision()
    if change == "period":
        rx.confirm_periods(db, pid, expected_version=1, actor=pharm, registry=kit.REGISTRY)
    elif change == "revision":
        rx.update(db, pid, {"lines": [{**drug, "days": 21}], "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    else:
        with transaction(db):
            receipt = receipts.record_tx(db, {"patient_id": patient, "channel": "fax", "received_at": "2027-01-04T08:15"}, actor=pharm)
            receipts.link_tx(db, receipt["receipt_id"], pid, expected_version=1, actor=pharm)
    if tamper == "after":
        replace_without_revision()
    final = _inq(db, pharm, "resolve", answer, status="reflected", reflected_prescription_id=pid, prescription_version=2)
    for version in (2, 3):
        if version == 3:
            rx.confirm_periods(db, pid, expected_version=2, actor=pharm, registry=kit.REGISTRY)
        result = _ro(db, patient, pid)
        item, = result["inquiries"]["items"]
        assert item["resolution"] == ("source_stale" if tamper else "applied")
        effective = result["effective_prescription"]
        assert effective["applied_inquiry_ids"] == ([] if tamper else [final["inquiry_id"]])
        row, = effective["lines"]
        if tamper:
            assert row["applied_inquiry_id"] is None
        else:
            assert (row["original_days"], row["days"]) == (28, 21 if change == "revision" else 28)


def test_reflected_edition_must_be_unique_and_match_the_other_prescription(world):
    db, pharm, _, patient, _ = world
    source = _rx(db, pharm, patient, [line(days=28)])
    target = _rx(db, pharm, patient, [line(days=21)])
    tid = target["prescription_id"]
    with transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET days=14 WHERE prescription_id=?", (tid,))
    _partial(world, source, target, "合成薬A")
    for pid in (source["prescription_id"], tid):
        result = _ro(db, patient, pid)
        assert result["inquiries"]["items"][0]["resolution"] == "source_stale"
        assert not result["effective_prescription"]["applied_inquiry_ids"]
    with transaction(db):
        audit(db, pharm, "pharmacy.prescription.create", tid, None, target)
    assert _ro(db, patient, tid)["inquiries"]["items"][0]["resolution"] == "source_version_unknown"


def test_inquiry_lifecycle_confirm_periods_digest_mismatch_conflict_and_guards(world):
    db, pharm, clerk, p1, p2 = world
    r1 = _rx(db, pharm, p1, [line("合成薬A", days=28, started_on="2027-01-04", potency="1")])
    s = _inq(db, pharm, "send", _inq(db, clerk, "save", values={"patient_id": p1, "prescription_id": r1["prescription_id"], "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "確認", "rationale": "理由", "to_whom": "合成医", "channel": "phone"}), sent_at=SENT)
    assert _ro(db, p1, r1["prescription_id"])["inquiries"]["unanswered_count"] == 1
    a1 = _inq(db, clerk, "answer", s, **ANS)
    first = _ro(db, p1, r1["prescription_id"])
    a2 = _inq(db, clerk, "answer", a1, **{**ANS, "answer": "訂正回答"}, reason="再確認")
    corrected = _ro(db, p1, r1["prescription_id"])
    mid = corrected["inquiries"]
    assert first["inquiries"]["items"][0]["answered_at"] == mid["items"][0]["answered_at"] == ANS["answered_at"]
    assert (first["inquiries"]["items"][0]["version"], mid["items"][0]["version"]) == (a1["version"], a2["version"])
    assert first["revision"] != corrected["revision"] and corrected == _ro(db, p1, r1["prescription_id"])
    assert (mid["unanswered_count"], mid["undecided_count"], mid["items"][0]["display_state"]) == (0, 1, "answered")
    _inq(db, pharm, "withdraw", a2, reason="取り下げ")
    assert _ro(db, p1, r1["prescription_id"])["effective_prescription"]["applied_inquiry_ids"] == []
    r_ip = _rx(db, pharm, p1, [line("合成薬A", days=28, started_on="2027-01-04", potency="1")])
    ip_ans = _answered(db, pharm, p1, r_ip["prescription_id"])
    rx.update(db, r_ip["prescription_id"], {"lines": [line("合成薬A", days=21, started_on="2027-01-04", potency="1")], "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    ip_fin = _inq(db, pharm, "resolve", ip_ans, status="reflected", reflected_prescription_id=r_ip["prescription_id"], prescription_version=2)
    ip_res = _ro(db, p1, r_ip["prescription_id"])["effective_prescription"]
    assert ip_res["lines"][0]["original_days"] == 28 and ip_res["applied_inquiry_ids"] == [ip_fin["inquiry_id"]]
    rx.update(db, r_ip["prescription_id"], {"prescriber": "合成別医"}, expected_version=2, actor=pharm)
    assert _ro(db, p1, r_ip["prescription_id"])["inquiries"]["items"][0]["resolution"] == "source_stale"
    r2 = _rx(db, pharm, p1, [line("合成薬A", days=21, started_on="2027-01-04", potency="1")])
    fin = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="reflected", reflected_prescription_id=r2["prescription_id"])
    rx.confirm_periods(db, r2["prescription_id"], expected_version=1, actor=pharm, registry=kit.REGISTRY)
    with transaction(db):
        rc = receipts.record_tx(db, {"patient_id": p1, "channel": "fax", "received_at": "2027-01-04T08:30"}, actor=pharm)
        receipts.link_tx(db, rc["receipt_id"], r2["prescription_id"], expected_version=1, actor=pharm)
    assert _ro(db, p1, r1["prescription_id"])["effective_prescription"]["applied_inquiry_ids"] == [fin["inquiry_id"]]
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="reflected", reflected_prescription_id=r2["prescription_id"])
    assert len(_ro(db, p1, r1["prescription_id"])["effective_prescription"]["conflicts"]) == 1
    r_same, r_pot = _rx(db, pharm, p1, [line("合成薬A", days=21, potency="1")]), _rx(db, pharm, p1, [line("合成薬A", days=21, potency="2")])
    same_fin = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="reflected", reflected_prescription_id=r_same["prescription_id"])
    db.execute("UPDATE pharmacy_inquiries SET prescription_digest='tampered' WHERE inquiry_id=?", (same_fin["inquiry_id"],))
    r_miss_u = historical(db, {"patient_id": p1, "issued_on": "2027-01-04", "lines": [{"drug_name": "合成薬A", "code_system": "mhlw_medicine", "drug_code": "690000001", "days": 21}]}, actor=pharm)
    r_leg = historical(db, {"patient_id": p1, "issued_on": "2027-01-04", "lines": [{"drug_name": "合成薬A", "days": 21}]}, actor=pharm)
    for target in (r_pot, r_miss_u, r_leg):
        _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="reflected", reflected_prescription_id=target["prescription_id"])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_leg["prescription_id"]), status="reflected", reflected_prescription_id=r2["prescription_id"])
    free = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r1["prescription_id"]), status="partial", reflected_prescription_id=r2["prescription_id"], reflected_scope="様子見で一部調整")
    items = _ro(db, p1, r1["prescription_id"])["inquiries"]["items"]
    by_ref, by_id = {it["reflected_prescription_id"]: it["reason"] for it in items}, {it["inquiry_id"]: it for it in items}
    assert (by_ref[r_pot["prescription_id"]], by_ref[r_miss_u["prescription_id"]], by_ref[r_leg["prescription_id"]]) == ("potency_mismatch", "unit_mismatch", "drug_mismatch")
    assert (by_id[same_fin["inquiry_id"]]["resolution"], by_id[free["inquiry_id"]]["reason"]) == ("source_stale", "unspecific_scope")
    assert _ro(db, p1, r_leg["prescription_id"])["inquiries"]["items"][-1]["resolution"] == "source_version_unknown"
    db.execute("UPDATE pharmacy_inquiries SET reflected_version=NULL WHERE inquiry_id=?", (fin["inquiry_id"],))
    assert next(it for it in _ro(db, p1, r1["prescription_id"])["inquiries"]["items"] if it["inquiry_id"] == fin["inquiry_id"])["resolution"] == "source_version_unknown"
    rx.void(db, r2["prescription_id"], "wrong_patient", "", expected_version=3, actor=pharm)
    for err, args, kw in (("not_found", (p2, r1["prescription_id"]), {}), ("project_not_allowed", (p1, r1["prescription_id"]), {"allowed": {12}}), ("not_found", (p1, r2["prescription_id"]), {})):
        with pytest.raises(ValueError, match=err):
            adjustments.read(db, *args, **kw)


def test_review_regressions_dose_pairing_periods_rp_split_positions_and_draft_421(world):
    db, pharm, _, p1, _ = world
    # 1. 同薬・同用法で用量が異なる2行の順序入替、および同用量2行の曖昧一致拒否
    r_d1 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, amount="1", days=28, timings=["morning"], started_on="2027-01-04"),
                               line("合成薬A", rp_no=2, amount="2", days=28, timings=["morning"], started_on="2027-01-04")])
    r_d2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, amount="2", days=28, timings=["morning"], started_on="2027-01-04"),
                               line("合成薬A", rp_no=2, amount="1", days=21, timings=["morning"], started_on="2027-01-04")])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_d1["prescription_id"]), status="partial",
         reflected_prescription_id=r_d2["prescription_id"], reflected_scope="pos:1")
    eff_d1 = _ro(db, p1, r_d1["prescription_id"])["effective_prescription"]["lines"]
    assert [(ln["days"], ln["original_days"], ln["applied_inquiry_id"] is not None) for ln in eff_d1] == [(21, 28, True), (28, 28, False)]
    r_same1 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, amount="1", days=28, timings=["morning"], started_on="2027-01-04"),
                                  line("合成薬A", rp_no=2, amount="1", days=28, timings=["morning"], started_on="2027-01-04")])
    r_same2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, amount="1", days=21, timings=["morning"], started_on="2027-01-04"),
                                  line("合成薬A", rp_no=2, amount="1", days=28, timings=["morning"], started_on="2027-01-04")])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_same1["prescription_id"]), status="partial",
         reflected_prescription_id=r_same2["prescription_id"], reflected_scope="pos:1")
    assert _ro(db, p1, r_same1["prescription_id"])["inquiries"]["items"][0]["reason"] == "ambiguous_target"

    # 2. 手入力終了日の保持、間隔服用（interval_days / 181 隔日）、日付上限オーバーフロー、破損 direction の非捏造
    r_per1 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=7, started_on="2027-01-04", ended_on="2027-01-17"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=7, started_on="2027-01-04", interval_days=2),
        line("合成薬C", rp_no=3, drug_code="690000003", days=7, started_on="2027-01-04", supplements=[{"kind": "3", "text": "隔日"}]),
    ])
    assert [ln["ended_on"] for ln in _ro(db, p1, r_per1["prescription_id"])["effective_prescription"]["lines"]] == ["2027-01-17", None, None]
    r_edge = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=10, started_on="9999-12-30"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=7, started_on="2027-01-04"),
        line("合成薬C", rp_no=3, drug_code="690000003", days=7, started_on="2027-01-04", ended_on="2027-01-17"),
    ])
    with transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET direction='{\"form\":\"bad\"}' WHERE prescription_id=? AND position IN (2,3)", (r_edge["prescription_id"],))
    assert [ln["ended_on"] for ln in _ro(db, p1, r_edge["prescription_id"])["effective_prescription"]["lines"]] == [None, None, "2027-01-17"]
    r_per2 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=5, started_on="2027-01-04", ended_on="2027-01-20"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=5, started_on="2027-01-04", interval_days=2),
        line("合成薬C", rp_no=3, drug_code="690000003", days=7, started_on="2027-01-04", supplements=[{"kind": "3", "text": "隔日"}]),
    ])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_per1["prescription_id"]), status="partial",
         reflected_prescription_id=r_per2["prescription_id"], reflected_scope="pos:1,pos:2")
    assert [ln["ended_on"] for ln in _ro(db, p1, r_per1["prescription_id"])["effective_prescription"]["lines"]] == ["2027-01-20", None, None]

    # 3. 剤分割時に後続の無関係な剤と番号が重複しないこと（原処方側・反映先側の両方向）
    r_sp1 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
        line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=2, drug_code="690000003", days=28, started_on="2027-01-04"),
    ])
    r_sp2 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=3, drug_code="690000003", days=28, started_on="2027-01-04"),
    ])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_sp1["prescription_id"]), status="partial",
         reflected_prescription_id=r_sp2["prescription_id"], reflected_scope="合成薬Aのみ")
    for qid, c_orig_rp in ((r_sp1["prescription_id"], 2), (r_sp2["prescription_id"], 3)):
        sp_lines = _ro(db, p1, qid)["effective_prescription"]["lines"]
        assert [(ln["drug_name"], ln["rp_no"], ln["original_rp_no"], ln["split_from_original_rp"]) for ln in sp_lines] == [
            ("合成薬A", 1, 1, 1), ("合成薬B", 2, 1, 1), ("合成薬C", 3, c_orig_rp, None)]

    # 4. 欠番 position を持つ同一処方の stored position 保持、および更新後の確定不能 positional scope 拒否
    r_gap = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
                                line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    with transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET position=position+10 WHERE prescription_id=?", (r_gap["prescription_id"],))
        db.execute("UPDATE pharmacy_prescription_lines SET position=position-9 WHERE prescription_id=?", (r_gap["prescription_id"],))
    in_p2 = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_gap["prescription_id"]), status="partial",
                 reflected_prescription_id=r_gap["prescription_id"], reflected_scope="pos:2")
    in_p3 = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_gap["prescription_id"], target_drug="合成薬B"), status="partial",
                 reflected_prescription_id=r_gap["prescription_id"], reflected_scope="pos:3")
    in_p1 = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_gap["prescription_id"]), status="partial",
                 reflected_prescription_id=r_gap["prescription_id"], reflected_scope="pos:1")
    gap_res = _ro(db, p1, r_gap["prescription_id"])
    gap_by_id = {it["inquiry_id"]: it for it in gap_res["inquiries"]["items"]}
    assert (gap_by_id[in_p2["inquiry_id"]]["resolution"], gap_by_id[in_p3["inquiry_id"]]["resolution"],
            gap_by_id[in_p1["inquiry_id"]]["reason"]) == ("applied", "applied", "invalid_scope")
    assert [(ln["position"], ln["drug_name"], ln["applied_inquiry_id"]) for ln in gap_res["effective_prescription"]["lines"]] == [
        (2, "合成薬A", in_p2["inquiry_id"]), (3, "合成薬B", in_p3["inquiry_id"])]
    r_gap2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
                                 line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    with transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET position=position+10 WHERE prescription_id=?", (r_gap2["prescription_id"],))
        db.execute("UPDATE pharmacy_prescription_lines SET position=position-9 WHERE prescription_id=?", (r_gap2["prescription_id"],))
    ans_pos, ans_name = _answered(db, pharm, p1, r_gap2["prescription_id"]), _answered(db, pharm, p1, r_gap2["prescription_id"])
    rx.update(db, r_gap2["prescription_id"], {"lines": [
        line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04"),
    ], "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    bad_pos = _inq(db, pharm, "resolve", ans_pos, status="partial", reflected_prescription_id=r_gap2["prescription_id"], prescription_version=2, reflected_scope="pos:2")
    ok_name = _inq(db, pharm, "resolve", ans_name, status="partial", reflected_prescription_id=r_gap2["prescription_id"], prescription_version=2, reflected_scope="合成薬Aのみ")
    gap2_res = _ro(db, p1, r_gap2["prescription_id"])
    gap2_by_id = {it["inquiry_id"]: it for it in gap2_res["inquiries"]["items"]}
    assert gap2_by_id[bad_pos["inquiry_id"]]["reason"] == "invalid_scope" and gap2_by_id[ok_name["inquiry_id"]]["resolution"] == "applied"
    assert [(ln["drug_name"], ln["days"]) for ln in gap2_res["effective_prescription"]["lines"]] == [("合成薬A", 21), ("合成薬B", 28)]

    # 5. 本物の techo.parse + pharmacy_read_draft.build で複数医師・単一調剤の 421 重複排除
    multi_rows = [*example()[:7], *oral_rp(1), "55,合成 第二医師,外科,1", *oral_rp(2), "421,合成の残薬,1"]
    parsed_multi = techo.parse(techo.assemble([techo.read_part(encode(multi_rows))])["documents"][0])
    built_multi = read_draft.build(parsed_multi, {"name": "合成 花子", "kana": "ごうせい はなこ", "birth_date": "1955-01-01"}, "1349000001", {}, {})
    assert len(built_multi["drafts"]) == 2 and {d["dispensing_no"] for d in built_multi["drafts"]} == {1}
    assert _ro(db, p1, r_d1["prescription_id"], techo_parsed=parsed_multi)["original_instructions"]["techo_421"]["count"] == 1
    assert _ro(db, p1, r_d1["prescription_id"], techo_drafts=built_multi)["original_instructions"]["techo_421"]["count"] == 1


def test_review_regressions_receipt_link_shared_rp_and_cross_rx_conflicts(world):
    db, pharm, _, p1, _ = world
    # 6. 原処方への初回受付紐づけ・解除で行番号指定の残薬調整が失効せず、rx.update は引き続き拒否されること
    r_rc1 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
                                line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    r_rc2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
                                line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    rc_fin = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_rc1["prescription_id"]), status="partial",
                  reflected_prescription_id=r_rc2["prescription_id"], reflected_scope="pos:1")
    with transaction(db):
        rc = receipts.record_tx(db, {"patient_id": p1, "channel": "fax", "received_at": "2027-01-04T08:15"}, actor=pharm)
        rc_linked = receipts.link_tx(db, rc["receipt_id"], r_rc1["prescription_id"], expected_version=1, actor=pharm)
    after_link = _ro(db, p1, r_rc1["prescription_id"])
    assert after_link["inquiries"]["items"][0]["resolution"] == "applied"
    assert [ln["days"] for ln in after_link["effective_prescription"]["lines"]] == [21, 28]
    with transaction(db):
        receipts.change_tx(db, "receipt.unlink", {"id": rc_linked["receipt_id"], "expected_version": rc_linked["version"], "reason": "紐づけ解除"}, actor=pharm)
    after_unlink = _ro(db, p1, r_rc1["prescription_id"])
    assert after_unlink["inquiries"]["items"][0]["resolution"] == "applied" and after_unlink["effective_prescription"]["applied_inquiry_ids"] == [rc_fin["inquiry_id"]]
    rx.update(db, r_rc1["prescription_id"], {"received_at": "2027-01-04T08:30"}, expected_version=3, actor=pharm)
    assert _ro(db, p1, r_rc1["prescription_id"])["inquiries"]["items"][0]["reason"] == "invalid_scope"

    # 7. 薬ごとの独立照会で反映先の同じ剤が分裂せず、異なる反映先処方の同剤番号は混同しないこと
    r_m1 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
        line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=1, drug_code="690000003", days=28, started_on="2027-01-04"),
        line("合成薬D", rp_no=2, drug_code="690000004", days=28, started_on="2027-01-04"),
    ])
    r_m2 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
        line("合成薬B", rp_no=1, drug_code="690000002", days=21, started_on="2027-01-04"),
        line("合成薬C", rp_no=2, drug_code="690000003", days=28, started_on="2027-01-04"),
        line("合成薬D", rp_no=3, drug_code="690000004", days=28, started_on="2027-01-04"),
    ])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_m1["prescription_id"], target_drug="合成薬A"), status="partial",
         reflected_prescription_id=r_m2["prescription_id"], reflected_scope="合成薬Aのみ")
    rx.confirm_periods(db, r_m2["prescription_id"], expected_version=1, actor=pharm, registry=kit.REGISTRY)
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_m1["prescription_id"], target_drug="合成薬B"), status="partial",
         reflected_prescription_id=r_m2["prescription_id"], prescription_version=2, reflected_scope="合成薬Bのみ")
    for qid in (r_m1["prescription_id"], r_m2["prescription_id"]):
        mlines = _ro(db, p1, qid)["effective_prescription"]["lines"]
        assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in mlines] == [
            ("合成薬A", 1, 1, 21), ("合成薬B", 1, 1, 21), ("合成薬C", 2, 1, 28), ("合成薬D", 3, None, 28)]
    r_dsrc = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
        line("合成薬B", rp_no=1, drug_code="690000002", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=1, drug_code="690000003", days=28, started_on="2027-01-04"),
    ])
    r_dref1 = _rx(db, pharm, p1, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
        line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=2, drug_code="690000003", days=28, started_on="2027-01-04"),
    ])
    r_dref2 = _rx(db, pharm, p1, [
        line("合成薬B", rp_no=1, drug_code="690000002", days=21, started_on="2027-01-04"),
        line("合成薬A", rp_no=2, drug_code="690000001", days=28, started_on="2027-01-04"),
        line("合成薬C", rp_no=2, drug_code="690000003", days=28, started_on="2027-01-04"),
    ])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_dsrc["prescription_id"], target_drug="合成薬A"), status="partial",
         reflected_prescription_id=r_dref1["prescription_id"], reflected_scope="合成薬Aのみ")
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_dsrc["prescription_id"], target_drug="合成薬B"), status="partial",
         reflected_prescription_id=r_dref2["prescription_id"], reflected_scope="合成薬Bのみ")
    dlines = _ro(db, p1, r_dsrc["prescription_id"])["effective_prescription"]["lines"]
    assert len({dlines[0]["rp_no"], dlines[1]["rp_no"], dlines[2]["rp_no"]}) == 3

    # 8. 別処方から共有反映先行への競合を原処方・反映先の双方で検出し、別行は非競合を維持すること
    r_s1 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
                               line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    r_s2 = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04"),
                               line("合成薬B", rp_no=2, drug_code="690000002", days=28, started_on="2027-01-04")])
    r_t = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04"),
                              line("合成薬B", rp_no=2, drug_code="690000002", days=21, started_on="2027-01-04")])
    i_s1a = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_s1["prescription_id"], target_drug="合成薬A"), status="partial",
                 reflected_prescription_id=r_t["prescription_id"], reflected_scope="合成薬Aのみ")
    i_s2b = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_s2["prescription_id"], target_drug="合成薬B"), status="partial",
                 reflected_prescription_id=r_t["prescription_id"], reflected_scope="合成薬Bのみ")
    assert _ro(db, p1, r_s1["prescription_id"])["effective_prescription"]["applied_inquiry_ids"] == [i_s1a["inquiry_id"]]
    assert _ro(db, p1, r_s2["prescription_id"])["effective_prescription"]["applied_inquiry_ids"] == [i_s2b["inquiry_id"]]
    i_s2a = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_s2["prescription_id"], target_drug="合成薬A"), status="partial",
                 reflected_prescription_id=r_t["prescription_id"], reflected_scope="合成薬Aのみ")
    exp_pair = sorted([i_s1a["inquiry_id"], i_s2a["inquiry_id"]])
    for qid, own_ids, exp_days in (
        (r_s1["prescription_id"], [i_s1a["inquiry_id"]], [28, 28]),
        (r_s2["prescription_id"], [i_s2b["inquiry_id"], i_s2a["inquiry_id"]], [28, 21]),
        (r_t["prescription_id"], [i_s1a["inquiry_id"], i_s2b["inquiry_id"], i_s2a["inquiry_id"]], [21, 21]),
    ):
        res_c = _ro(db, p1, qid)
        assert [it["inquiry_id"] for it in res_c["inquiries"]["items"]] == own_ids
        assert [ln["days"] for ln in res_c["effective_prescription"]["lines"]] == exp_days
        assert res_c["effective_prescription"]["lines"][0]["conflict"] is True
        assert res_c["effective_prescription"]["lines"][0]["conflicting_inquiry_ids"] == exp_pair
    r_one = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04")])
    r_ref_a = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=21, started_on="2027-01-04")])
    r_ref_b = _rx(db, pharm, p1, [line("合成薬A", rp_no=1, drug_code="690000001", days=14, started_on="2027-01-04")])
    i_oa = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_one["prescription_id"]), status="reflected", reflected_prescription_id=r_ref_a["prescription_id"])
    i_ob = _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_one["prescription_id"]), status="reflected", reflected_prescription_id=r_ref_b["prescription_id"])
    ref_a_res = _ro(db, p1, r_ref_a["prescription_id"])
    assert ref_a_res["inquiries"]["items"][0]["resolution"] == "conflict"
    assert ref_a_res["effective_prescription"]["lines"][0]["conflicting_inquiry_ids"] == sorted([i_oa["inquiry_id"], i_ob["inquiry_id"]])

    # 9-11. X03スケジュール解決・未適用行の実分割・無関係RP非分裂・反映先新規追加・連鎖照会
    r_sc1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 2, "690000002", 7), _d("合成薬C", 3, "690000003", 7)],
                instructions=[_schedule(1, EOD7), _schedule(2, status="unknown"), _schedule(3, {**EOD7, "start_basis": "unknown"}, ends_on="2027-01-20")])
    assert [ln["ended_on"] for ln in _ro(db, p1, r_sc1["prescription_id"])["effective_prescription"]["lines"]] == ["2027-01-16", None, "2027-01-20"]
    r_sc2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 5), _d("合成薬B", 2, "690000002", 7), _d("合成薬C", 3, "690000003", 7)],
                instructions=[_schedule(1, {**EOD7, "start_basis": "specified_date", "dose_days": 5, "calendar_days": 9}, starts_on="2027-01-04")])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_sc1["prescription_id"]), status="partial",
         reflected_prescription_id=r_sc2["prescription_id"], reflected_scope="合成薬Aのみ")
    assert [ln["ended_on"] for ln in _ro(db, p1, r_sc1["prescription_id"])["effective_prescription"]["lines"]] == ["2027-01-12", None, "2027-01-20"]

    r_p1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28)])
    r_p2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬B", 1, "690000002", 21)])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_p1["prescription_id"]), status="partial",
         reflected_prescription_id=r_p2["prescription_id"], reflected_scope="合成薬Aのみ")
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in _ro(db, p1, r_p1["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, 1, 21), ("合成薬B", 2, 1, 28)]
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in _ro(db, p1, r_p2["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, None, 21), ("合成薬B", 1, None, 21)]

    r_u1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28), _d("合成薬C", 1, "690000003", 28)])
    r_u2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬C", 1, "690000003", 21), _d("合成薬B", 2, "690000002", 14)])
    for drug in ("合成薬B", "合成薬A"):
        _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_u1["prescription_id"], target_drug=drug), status="partial",
             reflected_prescription_id=r_u2["prescription_id"], reflected_scope=f"{drug}のみ")
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in _ro(db, p1, r_u1["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, 1, 21), ("合成薬B", 2, 1, 14), ("合成薬C", 3, 1, 28)]

    r_iso1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7), _d("合成薬C", 2, "690000003", 28), _d("合成薬D", 2, "690000004", 28)], instructions=[_schedule(1, EOD7)])
    r_iso2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7), _d("合成薬C", 2, "690000003", 21), _d("合成薬D", 3, "690000004", 28)], instructions=[_schedule(1, EOD7)])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_iso1["prescription_id"], target_drug="合成薬C"), status="partial",
         reflected_prescription_id=r_iso2["prescription_id"], reflected_scope="合成薬Cのみ")
    for qid in (r_iso1["prescription_id"], r_iso2["prescription_id"]):
        assert [(ln["rp_no"], ln["split_from_original_rp"]) for ln in _ro(db, p1, qid)["effective_prescription"]["lines"]] == [(1, None), (1, None), (2, 2), (3, 2)]
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_iso1["prescription_id"]), status="partial",
         reflected_prescription_id=r_iso2["prescription_id"], reflected_scope="合成薬Aのみ")
    for qid in (r_iso1["prescription_id"], r_iso2["prescription_id"]):
        assert [(ln["rp_no"], ln["split_from_original_rp"]) for ln in _ro(db, p1, qid)["effective_prescription"]["lines"][:2]] == [(1, None), (1, None)]
    r_sd1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7)])
    r_sd2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7)], instructions=[_schedule(1, EOD7, scope="rp")])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_sd1["prescription_id"]), status="partial",
         reflected_prescription_id=r_sd2["prescription_id"], reflected_scope="合成薬Aのみ")
    assert [(ln["rp_no"], ln["split_from_original_rp"], ln["ended_on"]) for ln in _ro(db, p1, r_sd1["prescription_id"])["effective_prescription"]["lines"]] == [(1, 1, "2027-01-16"), (2, 1, "2027-01-10")]
    assert [(ln["rp_no"], ln["split_from_original_rp"], ln["ended_on"]) for ln in _ro(db, p1, r_sd2["prescription_id"])["effective_prescription"]["lines"]] == [(1, None, "2027-01-16"), (1, None, "2027-01-16")]
    r_ns1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7, None), _d("合成薬B", 1, "690000002", 7, None)])
    r_ns2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 7, None), _d("合成薬B", 1, "690000002", 7, None)], instructions=[_schedule(1, EOD7, scope="rp")])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_ns1["prescription_id"]), status="partial", reflected_prescription_id=r_ns2["prescription_id"], reflected_scope="合成薬Aのみ")
    assert [(ln["rp_no"], ln["split_from_original_rp"]) for ln in _ro(db, p1, r_ns1["prescription_id"])["effective_prescription"]["lines"]] == [(1, 1), (2, 1)]
    assert [(ln["rp_no"], ln["split_from_original_rp"]) for ln in _ro(db, p1, r_ns2["prescription_id"])["effective_prescription"]["lines"]] == [(1, None), (1, None)]

    r_add1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28)])
    r_add2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬C", 1, "690000003", 21), _d("合成薬B", 2, "690000002", 28)])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_add1["prescription_id"]), status="partial",
         reflected_prescription_id=r_add2["prescription_id"], reflected_scope="合成薬Aのみ")
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"]) for ln in _ro(db, p1, r_add2["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, 1), ("合成薬C", 1, None), ("合成薬B", 2, 1)]

    r_ch1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28)])
    r_ch2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬B", 1, "690000002", 21)])
    r_ch3 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬B", 2, "690000002", 14)])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_ch1["prescription_id"]), status="partial", reflected_prescription_id=r_ch2["prescription_id"], reflected_scope="合成薬Aのみ")
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_ch2["prescription_id"], target_drug="合成薬B"), status="partial", reflected_prescription_id=r_ch3["prescription_id"], reflected_scope="合成薬Bのみ")
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in _ro(db, p1, r_ch2["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, 1, 21), ("合成薬B", 2, 1, 14)]
    r_cn1 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28)])
    r_cn2 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬B", 1, "690000002", 21)])
    r_cn3 = _rx(db, pharm, p1, [_d("合成薬A", 1, "690000001", 21), _d("合成薬B", 1, "690000002", 21)])
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_cn1["prescription_id"]), status="partial", reflected_prescription_id=r_cn2["prescription_id"], reflected_scope="合成薬Aのみ")
    _inq(db, pharm, "resolve", _answered(db, pharm, p1, r_cn2["prescription_id"], target_drug="合成薬B"), status="partial", reflected_prescription_id=r_cn3["prescription_id"], reflected_scope="合成薬Bのみ")
    assert [(ln["drug_name"], ln["rp_no"], ln["split_from_original_rp"], ln["days"]) for ln in _ro(db, p1, r_cn2["prescription_id"])["effective_prescription"]["lines"]] == [
        ("合成薬A", 1, None, 21), ("合成薬B", 1, None, 21)]


def test_schedule_start_and_end_use_the_same_evidence(world):
    db, pharm, _, patient, _ = world
    drugs = [_d("合成薬A", 1, "690000001", 7, None), _d("合成薬B", 2, "690000002", 7),
             _d("合成薬C", 3, "690000003", 7), _d("合成薬D", 4, "690000004", 7)]
    specified = {**EOD7, "start_basis": "specified_date"}
    target = _rx(db, pharm, patient, drugs, instructions=[
        _schedule(1, specified, starts_on="2027-01-06"),
        _schedule(2, specified, starts_on="2027-01-07"),
        _schedule(3, {**EOD7, "start_basis": "unknown"}, ends_on="2027-01-20"),
        _schedule(4, {k: v for k, v in specified.items() if k != "calendar_days"}, starts_on="2027-01-07"),
    ])
    source = _rx(db, pharm, patient, [{**ln, "started_on": "2027-01-04"} for ln in drugs])
    expected = [("2027-01-06", "2027-01-18"), ("2027-01-07", "2027-01-19"), (None, "2027-01-20"), ("2027-01-07", None)]
    before = _ro(db, patient, target["prescription_id"])
    assert [ln["started_on"] for ln in before["original_prescription"]["lines"]] == [None] + ["2027-01-04"] * 3
    assert [(ln["started_on"], ln["ended_on"]) for ln in before["effective_prescription"]["lines"]] == expected
    _inq(db, pharm, "resolve", _answered(db, pharm, patient, source["prescription_id"]), status="partial",
         reflected_prescription_id=target["prescription_id"], reflected_scope="pos:1,pos:2,pos:3,pos:4")
    for rx_id in (source["prescription_id"], target["prescription_id"]):
        lines = _ro(db, patient, rx_id)["effective_prescription"]["lines"]
        assert [(ln["started_on"], ln["ended_on"]) for ln in lines] == expected


def test_prn_conditional_schedule_keeps_the_manual_end(world):
    db, pharm, _, patient, _ = world
    value = {"pattern": "prn_conditional", "condition": "合成条件"}
    rec = _rx(db, pharm, patient, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04", ended_on="2027-01-18")],
        instructions=[_schedule(1, value, ends_on="2027-01-20")])
    row, = _ro(db, patient, rec["prescription_id"])["effective_prescription"]["lines"]
    assert (row["started_on"], row["ended_on"]) == ("2027-01-04", "2027-01-20")

    rec_line_end = _rx(db, pharm, patient, [
        line("合成薬A", rp_no=1, drug_code="690000001", days=28, started_on="2027-01-04", ended_on="2027-01-18")],
        instructions=[_schedule(1, value)])
    row, = _ro(db, patient, rec_line_end["prescription_id"])["effective_prescription"]["lines"]
    assert (row["started_on"], row["ended_on"]) == ("2027-01-04", "2027-01-18")


@pytest.mark.parametrize("value", [
    {"pattern": "prn_conditional", "condition": "合成条件"},
    {"pattern": "daily", "start_basis": "first_dose"},
    EOD7,
    {"pattern": "specific_dates", "dates": ["2027-01-04", "2027-01-10"], "dose_days": 2,
     "quantity": EOD7["quantity"]},
])
def test_an_exception_for_one_timing_cannot_bound_an_unresolved_line(world, value):
    db, pharm, _, patient, _ = world
    drug = line(started_on="2027-01-04", ended_on="2027-01-31", days=28, per_day=2,
                timings=[], amount="2", usage="1日2回朝食後と就寝前")
    night = {**_schedule(1, value, ends_on="2027-01-16"), "timings": ["bedtime"]}
    target = _rx(db, pharm, patient, [drug], instructions=[night])
    result = _ro(db, patient, target["prescription_id"])
    assert result["original_prescription"]["lines"][0]["ended_on"] == "2027-01-31"
    row, = result["effective_prescription"]["lines"]
    assert (row["started_on"], row["ended_on"]) == ("2027-01-04", None)


@pytest.mark.parametrize("slots,step_slots,line_end,rule_end,expected", [
    ([], ["bedtime"], None, None, None),
    (["morning", "bedtime"], ["bedtime"], None, None, None),
    (["morning", "bedtime"], ["morning", "bedtime"], None, None, "2027-01-16"),
    ([], None, None, None, "2027-01-16"),
    ([], ["bedtime"], "2027-01-31", None, "2027-01-31"),
    (["morning", "bedtime"], ["bedtime"], None, "2027-01-23", "2027-01-23"),
])
def test_titration_only_bounds_the_timings_covered_by_its_steps(world, slots, step_slots, line_end, rule_end, expected):
    db, pharm, _, patient, _ = world
    drug = line(started_on="2027-01-04", ended_on=line_end, days=28, per_day=2, timings=slots,
                amount="2", usage="1日2回朝食後と就寝前")
    steps = [{"quantity": EOD7["quantity"], "starts_on": start, "ends_on": end,
              **({"timings": step_slots} if step_slots else {})}
             for start, end in [("2027-01-04", "2027-01-10"), ("2027-01-11", "2027-01-16")]]
    schedule = _schedule(1, {"pattern": "titration", "steps": steps}, ends_on=rule_end)
    target = _rx(db, pharm, patient, [drug], instructions=[schedule])
    row, = _ro(db, patient, target["prescription_id"])["effective_prescription"]["lines"]
    assert (row["started_on"], row["ended_on"]) == ("2027-01-04", expected)


def test_steps_need_only_cover_the_drugs_own_timings_within_the_rp(world):
    db, pharm, _, patient, _ = world
    drug = line(started_on="2027-01-04", days=28, per_day=1, timings=["bedtime"], usage="1日1回就寝前")
    steps = [{"quantity": EOD7["quantity"], "starts_on": start, "ends_on": end, "timings": ["bedtime"]}
             for start, end in [("2027-01-04", "2027-01-10"), ("2027-01-11", "2027-01-16")]]
    schedule = _schedule(1, {"pattern": "titration", "steps": steps}, scope="rp")
    target = _rx(db, pharm, patient, [drug], instructions=[{**schedule, "timings": ["morning", "bedtime"]}])
    row, = _ro(db, patient, target["prescription_id"])["effective_prescription"]["lines"]
    assert row["ended_on"] == "2027-01-16"


@pytest.mark.parametrize("start", ["2027-01-04", None])
def test_partial_line_schedule_splits_from_daily_sibling(world, start):
    db, pharm, _, patient, _ = world
    drugs = [_d("合成薬A", 1, "690000001", 7, start), _d("合成薬B", 1, "690000002", 7, start)]
    source = _rx(db, pharm, patient, drugs)
    target = _rx(db, pharm, patient, drugs, instructions=[_schedule(1, EOD7)])
    inquiry = _partial(world, source, target, "合成薬A")
    for rx_id in (source["prescription_id"], target["prescription_id"]):
        lines = _ro(db, patient, rx_id)["effective_prescription"]["lines"]
        assert [(ln["rp_no"], ln["split_from_original_rp"], ln["days"], ln["ended_on"], ln["applied_inquiry_id"])
                for ln in lines] == [(1, 1, 7, "2027-01-16" if start else None, inquiry),
                                     (2, 1, 7, "2027-01-10" if start else None, None)]

    # 反映先だけで日程が変わった対象外の薬では、元剤を分割しない。
    other = _rx(db, pharm, patient, drugs)
    other_target = _rx(db, pharm, patient, drugs, instructions=[_schedule(2, EOD7)])
    _partial(world, other, other_target, "合成薬A")
    lines = _ro(db, patient, other["prescription_id"])["effective_prescription"]["lines"]
    assert [(ln["rp_no"], ln["split_from_original_rp"], ln["ended_on"]) for ln in lines] == [
        (1, None, "2027-01-10" if start else None)] * 2


@pytest.mark.parametrize("different_schedule", [False, True])
def test_explicit_rp_merge_is_independent_of_unrelated_split(world, different_schedule):
    db, pharm, _, patient, _ = world
    source = _rx(db, pharm, patient, [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 2, "690000002", 28),
                                     _d("合成薬C", 3, "690000003", 28), _d("合成薬D", 3, "690000004", 28)])
    target = _rx(db, pharm, patient, [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7),
                                     _d("合成薬C", 2, "690000003", 14), _d("合成薬D", 3, "690000004", 28)],
                 instructions=[_schedule(1, EOD7)] if different_schedule else [])
    _partial(world, source, target, "合成薬B")
    partial = _ro(db, patient, source["prescription_id"])["effective_prescription"]["lines"]
    assert [(ln["rp_no"], ln["days"]) for ln in partial[:2]] == [(1, 28), (2, 7)]
    _partial(world, source, target, "合成薬A")
    last = 2 if different_schedule else 1
    for split in (False, True):
        if split:
            _partial(world, source, target, "合成薬C")
        for rx_id in (source["prescription_id"], target["prescription_id"]):
            lines = _ro(db, patient, rx_id)["effective_prescription"]["lines"]
            assert [(ln["rp_no"], ln["original_rp_no"], ln["split_from_original_rp"]) for ln in lines[:2]] == [
                (1, 1, None), (last, 2, None)]
            if split:
                assert [(ln["rp_no"], ln["split_from_original_rp"]) for ln in lines[2:]] == [(last + 1, 3), (last + 2, 3)]


def test_rp_merge_excludes_unconfirmed_siblings(world):
    db, pharm, _, patient, _ = world
    drugs = [_d("合成薬A", 1, "690000001", 7), _d("合成薬B", 1, "690000002", 7),
             _d("合成薬C", 2, "690000003", 7), _d("合成薬D", 2, "690000004", 7)]
    source = _rx(db, pharm, patient, drugs)
    target = _rx(db, pharm, patient, [{**ln, "rp_no": 1} for ln in drugs])
    b, c = [_partial(world, source, target, drug) for drug in ("合成薬B", "合成薬C")]
    lines = _ro(db, patient, source["prescription_id"])["effective_prescription"]["lines"]
    assert [(ln["rp_no"], ln["split_from_original_rp"], ln["applied_inquiry_id"]) for ln in lines] == [
        (1, 1, None), (2, 1, b), (2, 2, c), (3, 2, None)]


def _paper(drugs, **fields):
    return {"issued_on": "2027-01-04", "lines": [
        {"origin_key": f"1:{i}", "origin_position": i, "rp_no": 1, "drug_name": drug["drug_name"],
         "drug_code": drug["drug_code"], "code_system": drug["code_system"], "usage": drug["usage"],
         "days": drug["days"], "amount": drug["dosage"]["amount"], "unit": "錠", "potency": "1"}
        for i, drug in enumerate(drugs, 1)], **fields}


def _save_original_paper(world, rec, drugs=(), **fields):
    db, pharm, _, patient, _ = world
    paper = _paper(drugs, issued_on=rec["issued_on"], **fields)
    with transaction(db):
        paper_lifecycle.save_paper_origin_tx(db, rec["prescription_id"], 1, patient, pharm, paper)
    return paper


def test_legacy_paper_same_drug_uses_dose_and_refuses_ambiguous_rows(world):
    db, pharm, _, patient, _ = world
    for amounts, expected in [(("1", "2"), [("1:2", "2"), ("1:1", "1")]), (("1", "1"), [None, None])]:
        drugs = [line("合成薬A", amount=n, days=28) for n in amounts]
        rec = _rx(db, pharm, patient, drugs[::-1])
        _save_original_paper(world, rec, drugs)
        rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
        matched = [r["paper_origin_line"] for r in rows]
        assert [p and (p["origin_key"], p["amount"]) for p in matched] == expected
        assert [r["amount"] for r in rows] == list(reversed(amounts))

    # 一部だけコード体系が欠けた原本で、用量が一致する未体系行を一意に特定し、別用量の体系付き行を誤結合しない。
    two = line("合成薬A", amount="2", days=28)
    rec = _rx(db, pharm, patient, [two])
    _save_original_paper(world, rec, [line("合成薬A", days=28), {**two, "code_system": ""}])
    row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    assert row["paper_origin_line"]["origin_key"] == "1:2" and row["paper_origin_line"]["amount"] == "2"

    # コード空欄や別体系の同名行がある場合も、別用量の体系付き行に誤結合せず未照合を保つ。
    for other_extra in ({"drug_code": "", "code_system": ""}, {"code_system": "yj", "drug_code": "1111001F1020"}):
        rec = _rx(db, pharm, patient, [two])
        _save_original_paper(world, rec, [line("合成薬A", days=28), {**two, **other_extra}])
        row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
        assert row["paper_origin_line"] is None and row["paper_match_basis"] == "unmatched"


def test_legacy_paper_same_name_and_dose_uses_distinct_receipt_codes(world):
    db, pharm, _, patient, _ = world

    def coded(code, rp_no):
        return line("合成薬A", rp_no=rp_no, drug_code=code, days=28)

    first, second = "690000001", "690000002"
    for registered_codes, paper_codes, expected in (
        ((first, second), (first, second), [("1:1", first), ("1:2", second)]),
        ((second, first), (first, second), [("1:2", second), ("1:1", first)]),
        ((first,), (first, second), [("1:1", first)]),
        ((second,), (first, second), [("1:2", second)]),
        ((first, second), (first,), [("1:1", first), None]),
        ((first, second), (second,), [None, ("1:1", second)]),
    ):
        registered = [coded(code, i) for i, code in enumerate(registered_codes, 1)]
        paper_drugs = [coded(code, i) for i, code in enumerate(paper_codes, 1)]
        rec = _rx(db, pharm, patient, registered)
        _save_original_paper(world, rec, paper_drugs)
        rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
        matched = [r["paper_origin_line"] for r in rows]
        assert [p and (p["origin_key"], p["drug_code"]) for p in matched] == expected
        assert [r["paper_match_basis"] != "unmatched" for r in rows] == [bool(p) for p in matched]


def test_legacy_paper_distinct_codes_follow_current_rows_but_read_first_edition(world):
    db, pharm, _, patient, _ = world

    def coded(code, amount, rp_no):
        return line("合成薬A", rp_no=rp_no, drug_code=code, amount=amount, days=28)

    first, second = "690000001", "690000002"
    original = [coded(first, "1", 1), coded(second, "2", 2)]
    rec = _rx(db, pharm, patient, original)
    _save_original_paper(world, rec, original)
    revised = [coded(first, "1", 1), coded(second, "1", 2)]
    edit = {"lines": revised, "prep_groups": [], "mixes": [],
            "paper_origin": _paper(revised, issued_on=rec["issued_on"])}
    preview = rx.draft(db, edit, prescription_id=rec["prescription_id"], expected_version=1)
    rx.update(db, rec["prescription_id"], edit, expected_version=1, expected_digest=preview["digest"], actor=pharm)
    rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    matched = [r["paper_origin_line"] for r in rows]
    assert [p and (p["origin_key"], p["drug_code"]) for p in matched] == [("1:1", first), ("1:2", second)]
    assert [r["amount"] for r in rows] == ["1", "1"]
    assert [p["amount"] for p in matched] == ["1", "2"]


def test_untyped_paper_requires_unique_normalized_name_and_code_in_both_directions(world):
    db, pharm, _, patient, _ = world
    morning = line("合成薬A5mg", usage="合成朝", amount="1", days=7)
    evening = line("合成薬Ａ５ｍｇ", usage="合成夕", amount="2", days=28)
    registered = {**evening, "drug_name": morning["drug_name"]}
    first, third = _paper([{**morning, "code_system": ""}, {**evening, "code_system": ""}])["lines"]
    third.update(origin_key="2:1", origin_position=3, rp_no=2, seq=1)
    # 欠番や順序・表記ゆれがあっても、用法・用量で双方向に一意なら正しい原行に対応付ける。
    for originals in ([first, third], [third, first], [{**first, "code_system": morning["code_system"]}, third]):
        rec = _rx(db, pharm, patient, [registered])
        _save_original_paper(world, rec, lines=originals)
        row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
        assert (row["paper_match_basis"], row["paper_origin_line"]["origin_key"], row["paper_origin_line"]["amount"], row["paper_origin_line"]["days"]) == ("unique_drug", "2:1", "2", 28)

    # 表記だけ違う2行を両方登録しても、それぞれの用法・用量で元の行と一意に対応する。
    rec = _rx(db, pharm, patient, [morning, {**evening, "rp_no": 2}])
    _save_original_paper(world, rec, lines=[first, third])
    rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    assert [(r["paper_origin_line"]["origin_key"], r["paper_origin_line"]["amount"]) for r in rows] == [("1:1", "1"), ("2:1", "2")]

    # 同じ用法・用量の重複や、登録行が原行と用量不一致の場合は未照合にする。
    dup = {**first, "origin_key": "2:1", "origin_position": 3, "rp_no": 2, "seq": 1}
    rec = _rx(db, pharm, patient, [morning])
    _save_original_paper(world, rec, lines=[first, dup])
    row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    assert row["paper_origin_line"] is None and row["paper_match_basis"] == "unmatched"

    rec = _rx(db, pharm, patient, [morning, {**evening, "rp_no": 2}])
    _save_original_paper(world, rec, lines=[third])
    rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    assert rows[0]["paper_origin_line"] is None and rows[1]["paper_origin_line"]["origin_key"] == "2:1"

    rec = _rx(db, pharm, patient, [registered])
    _save_original_paper(world, rec, lines=[{**first, "drug_code": "690000002"}, third])
    row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    paper = row["paper_origin_line"]
    assert (row["paper_match_basis"], paper["origin_key"], paper["amount"], paper["days"]) == ("unique_drug", "2:1", "2", 28)


def test_legacy_paper_rejects_conflicting_names_and_strengths_even_if_code_and_dose_match(world):
    db, pharm, _, patient, _ = world
    for other in ("合成薬A10mg", "合成薬B5mg"):
        drugs = [line("合成薬A5mg", days=28), line(other, amount="2", days=28)]
        registered = [line("合成薬A5mg", amount="2", days=28), line(other, days=28)]
        rec = _rx(db, pharm, patient, registered, paper_origin=_paper(drugs))
        rows = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
        assert [(r["paper_origin_line"], r["paper_match_basis"]) for r in rows] == [(None, "unmatched")] * 2

    # 表記の違いと片側だけの屋号は規格の違いにしない。
    rec = _rx(db, pharm, patient, [line("合成薬A5mg「合成」", days=28)],
              paper_origin=_paper([line("合成薬Ａ５ｍｇ", days=28)]))
    row, = _ro(db, patient, rec["prescription_id"])["original_prescription"]["lines"]
    assert row["paper_origin_line"]["drug_name"] == "合成薬Ａ５ｍｇ"


@pytest.mark.parametrize("revise_dose", [False, True])
def test_paper_62_uses_first_edition_but_rows_follow_current_trace(world, revise_dose):
    db, pharm, _, patient, _ = world
    drugs = [_d("合成薬A", 1, "690000001", 28), _d("合成薬B", 1, "690000002", 28)]
    rec = _rx(db, pharm, patient, drugs)
    pid = rec["prescription_id"]
    paper = _save_original_paper(world, rec, drugs, residual_instruction="inquiry", trace={"row_ids": [1, 2], "excluded": []})
    edit = {"lines": drugs[::-1], "prep_groups": [], "mixes": [], "paper_origin": {
        **paper, "residual_instruction": "reduce_inform", "trace": {"row_ids": [2, 1], "excluded": []}}}
    if revise_dose:
        edit["lines"][1] = line("合成薬A", rp_no=2, days=14, amount="2", started_on="2027-01-04")
        edit["paper_origin"]["lines"] = [{**paper["lines"][0], "amount": "2", "days": 14}, paper["lines"][1]]
    preview = rx.draft(db, edit, prescription_id=pid, expected_version=1)
    rx.update(db, pid, edit, expected_version=1, expected_digest=preview["digest"], actor=pharm)
    with transaction(db):
        receipt = receipts.record_tx(db, {"patient_id": patient, "channel": "fax", "received_at": "2027-01-04T08:30",
                                          "residual_instruction": "inquiry"}, actor=pharm)
        receipts.link_tx(db, receipt["receipt_id"], pid, expected_version=1, actor=pharm)
    result = _ro(db, patient, pid)
    instructions = result["original_instructions"]
    assert instructions["paper_62"] == [{"source": "paper_origin", "raw": "inquiry", "instruction": "inquiry"}]
    assert instructions["receipts"][0]["instruction"] == instructions["status"] == "inquiry"
    assert not instructions["conflict"]
    assert [(r["drug_name"], r["paper_origin_line"]["origin_key"]) for r in result["original_prescription"]["lines"]] == [
        ("合成薬B", "1:2"), ("合成薬A", "1:1")]
    current = result["original_prescription"]["lines"][1]
    original = current["paper_origin_line"]
    assert current["paper_match_basis"] == "trace"
    assert (current["amount"], current["days"]) == (("2", 14) if revise_dose else ("1", 28))
    assert (original["amount"], original["days"]) == ("1", 28)


def test_incomplete_sent_audit_does_not_block_other_inquiries(world):
    db, pharm, _, patient, _ = world
    legacy = historical(db, {"patient_id": patient, "issued_on": "2027-01-04",
                             "lines": [{"drug_name": "合成薬A", "days": 28}]}, actor=pharm)
    with transaction(db):
        audit(db, pharm, "pharmacy.prescription.create", legacy["prescription_id"], None,
              {k: v for k, v in legacy.items() if k not in ("prep_groups", "mixes")})
    target = _rx(db, pharm, patient, [line(days=21)])
    old = _partial(world, legacy, target, "合成薬A")
    valid = _partial(world, _rx(db, pharm, patient, [line(days=28)]), target, "合成薬A")
    for rec, applied in ((legacy, []), (target, [valid])):
        result = _ro(db, patient, rec["prescription_id"])
        items = {it["inquiry_id"]: it for it in result["inquiries"]["items"]}
        assert items[old]["resolution"] == "source_version_unknown"
        assert result["effective_prescription"]["applied_inquiry_ids"] == applied


@pytest.mark.parametrize("same_prescription", [True, False])
def test_applied_row_keeps_sent_dose_and_fingerprint(world, same_prescription):
    db, pharm, _, patient, _ = world
    source = _rx(db, pharm, patient, [line(amount="1", days=28)])
    pid = source["prescription_id"]
    digest = dispensing_sources.prescription_lines(db, source)[1]
    answer = _answered(db, pharm, patient, pid)
    revised = [line(amount="2", days=21)]
    if same_prescription:
        target = rx.update(db, pid, {"lines": revised, "prep_groups": [], "mixes": []}, expected_version=1, actor=pharm)
    else:
        target = _rx(db, pharm, patient, revised)
    tid = target["prescription_id"]
    _inq(db, pharm, "resolve", answer, status="reflected", reflected_prescription_id=tid, prescription_version=target["version"])
    for qid in {pid, tid}:
        result = _ro(db, patient, qid)
        row, = result["effective_prescription"]["lines"]
        assert (row["original_amount"], row["original_unit"], row["original_potency"], row["original_days"]) == ("1", "錠", "1", 28)
        assert row["original_line_digest"] == digest and row["days"] == 21
        if qid == tid:
            current, = result["original_prescription"]["lines"]
            assert (current["amount"], current["days"]) == ("2", 21) and current["line_digest"] != digest


def test_reflection_never_inherits_the_source_start(world):
    db, pharm, _, patient, _ = world
    for end in ("2027-01-10", None):
        source = _rx(db, pharm, patient, [line("合成薬A", days=28, started_on="2027-01-15")])
        target = _rx(db, pharm, patient, [line("合成薬A", days=7, ended_on=end)])
        inquiry = _partial(world, source, target, "合成薬A")
        for rec in (source, target):
            row, = _ro(db, patient, rec["prescription_id"])["effective_prescription"]["lines"]
            assert (row["applied_inquiry_id"], row["started_on"], row["ended_on"], row["days"]) == (inquiry, None, end, 7)


@pytest.mark.parametrize("code, applied", [("690000001", True), ("690000002", False)])
def test_inquiry_normalizes_drug_names_but_requires_the_same_code(world, code, applied):
    db, pharm, _, patient, _ = world
    source = _rx(db, pharm, patient, [line("合成薬A5mg", days=28)])
    target = _rx(db, pharm, patient, [line("合成薬Ａ５ｍｇ", days=21, drug_code=code)])
    inquiry = _partial(world, source, target, "合成薬A5mg")
    for rec, saved_days in ((source, 28), (target, 21)):
        result = _ro(db, patient, rec["prescription_id"])
        item, = result["inquiries"]["items"]
        row, = result["effective_prescription"]["lines"]
        assert (item["resolution"], item["reason"]) == (("applied", None) if applied else ("unapplied", "drug_mismatch"))
        assert (row["original_days"], row["days"], row["applied_inquiry_id"]) == (
            (28, 21, inquiry) if applied else (saved_days, saved_days, None))


@pytest.mark.parametrize("second_amount", ["1", "2"])
def test_inquiry_pairs_spelling_variants_by_dose_after_reordering(world, second_amount):
    db, pharm, _, patient, _ = world
    first = line("合成薬A", days=28)
    second = line("合成薬Ａ", rp_no=2, days=28, amount=second_amount)
    source = _rx(db, pharm, patient, [first, second])
    target = _rx(db, pharm, patient, [{**second, "rp_no": 1, "drug_name": "合成薬A"},
                                      {**first, "rp_no": 2, "drug_name": "合成薬Ａ", "days": 21}])
    inquiry = _partial(world, source, target, "pos:1")
    result = _ro(db, patient, source["prescription_id"])
    rows = result["effective_prescription"]["lines"]
    if second_amount == "1":
        assert result["inquiries"]["items"][0]["reason"] == "ambiguous_target"
        assert [(r["days"], r["applied_inquiry_id"]) for r in rows] == [(28, None), (28, None)]
    else:
        assert [(r["days"], r["applied_inquiry_id"]) for r in rows] == [(21, inquiry), (28, None)]


def test_inquiry_same_code_different_strength_or_name_is_unapplied(world):
    db, pharm, _, patient, _ = world
    for src_name, dst_name, dst_sys, dst_code in (
        ("合成薬A5mg", "合成薬A10mg", "mhlw_medicine", "690000001"),
        ("合成薬A5mg", "合成薬B5mg", "mhlw_medicine", "690000001"),
        ("合成薬A5mg「甲」", "合成薬A5mg「乙」", "mhlw_medicine", "690000001"),
        ("合成薬A5mg「甲」", "合成薬A5mg", "mhlw_medicine", "690000001"),
        ("合成薬A5mg", "合成薬A5mg", "yj", "1111001F1020"),
    ):
        source = _rx(db, pharm, patient, [line(src_name, days=28)])
        target = _rx(db, pharm, patient, [line(dst_name, days=21, code_system=dst_sys, drug_code=dst_code)])
        _partial(world, source, target, src_name)
        for rec, days in ((source, 28), (target, 21)):
            result = _ro(db, patient, rec["prescription_id"])
            item, = result["inquiries"]["items"]
            assert (item["resolution"], item["reason"]) == ("unapplied", "drug_mismatch")
            assert result["effective_prescription"]["applied_inquiry_ids"] == []
            row, = result["effective_prescription"]["lines"]
            assert (row["days"], row["applied_inquiry_id"]) == (days, None)


def test_effective_rp_keeps_nonadjacent_members_together_with_their_line_keys(world):
    db, pharm, _, patient, _ = world
    a, b, c = [_d(f"合成薬{name}", 1, f"69000000{i}", 28) for i, name in enumerate("ABC", 1)]
    source = _rx(db, pharm, patient, [a, b, c])
    target = _rx(db, pharm, patient, [{**a, "days": 21}, {**c, "days": 21}, {**b, "rp_no": 2}])
    inquiry = _inq(db, pharm, "resolve", _answered(db, pharm, patient, source["prescription_id"]), status="partial",
                   reflected_prescription_id=target["prescription_id"], reflected_scope="pos:1,pos:3")["inquiry_id"]
    for rec, positions in ((source, [1, 3, 2]), (target, [1, 2, 3])):
        pid = rec["prescription_id"]
        result = _ro(db, patient, pid)
        original = result["original_prescription"]["lines"]
        assert [r["position"] for r in original] == [1, 2, 3]
        rows = result["effective_prescription"]["lines"]
        assert rx.rp.rp_errors(rows) == []
        assert [(r["line_key"], r["position"]) for r in rows] == [(original[p - 1]["line_key"], p) for p in positions]
        assert [(r["drug_name"], r["rp_no"], r["days"], r["applied_inquiry_id"]) for r in rows] == [
            ("合成薬A", 1, 21, inquiry), ("合成薬C", 1, 21, inquiry), ("合成薬B", 2, 28, None)]
        assert all(r["original_rp_no"] == r["split_from_original_rp"] == 1 and r["original_days"] == 28 for r in rows)
