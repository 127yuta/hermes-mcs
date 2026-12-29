"""薬局QR 紙の院外処方箋 R06〜R09（#1626〜#1629）の完全合成テスト。"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

from homecare_records import InvalidFields
import homecare_registry
import homecare_settings
import homecare_store as store
from homecare_testkit import REGISTRY, connect, patient as create_patient, staff_and_patient
import pharmacy_copy
import pharmacy_dispensing as dispensing
import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper_rx
import pharmacy_paper_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as read_session
import pharmacy_read_sources as read_sources
import pharmacy_rx_products as products
import pharmacy_techo as techo
import rx_origin_cases as origin
from rx_testkit import line as rx_line
from test_pharmacy_jahis_rx import HEAD, RP, raw


@pytest.fixture(autouse=True)
def synthetic_master(monkeypatch):
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)


def _load_check_pharmacy_qr():
    script = Path(__file__).resolve().parents[2] / "scripts" / "development" / "check_pharmacy_qr.py"
    spec = importlib.util.spec_from_file_location("check_pharmacy_qr_r09", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_rx(db, actor, pid, held, *, lines=None, issued_on=origin.ISSUED):
    values = {
        "patient_id": pid,
        "issued_on": issued_on,
        "lines": lines or [rx_line("合成先発錠５ｍｇ", amount="2", usage=origin.USAGE,
                                   code="1012040400000000", drug_code="690000011", days=14)],
    }
    digest = prescriptions.draft(db, values, read=held)["digest"]
    with store.transaction(db):
        record = prescriptions.create_tx(db, values, actor=actor, read=held, expected_digest=digest)
        dispensing.from_registration_tx(db, record, actor)
        return record


# ---------------------------------------------------------------------------
# R06 (#1626): 版付き原指示保持・影響項目表・再確認対象判定
# ---------------------------------------------------------------------------


def test_r06_extract_paper_origin_excludes_private_and_keeps_structured_instructions():
    rows = [
        *HEAD,
        "52,5081224",
        "62,1",
        "63,3,1",
        "64,2",
        "81,1,1,一包化・自由文秘密メモ",
        "82,1,1234567890123456",
        "101,1,1,,42",
        "102,1,14,42",
        "111,1,1,,１日２回朝夕食後　服用,2",
        "201,1,1,1,2,690000001,,3,1,錠",
        "221,1,1,1,2,,,,,,,,",
        "281,1,1,1,3,後発品変更不可,",
        "281,1,1,2,8,先発医薬品患者希望,",
    ]
    parsed = paper_rx.parse_rx(raw(rows))
    origin_snap = lifecycle.extract_paper_origin(parsed)

    assert origin_snap["issued_on"] == "2026-12-17"
    assert origin_snap["expires_on"] == "2026-12-24"
    assert origin_snap["residual_instruction"] == "inquiry"
    assert origin_snap["split"] == {"total": 3, "current": 1}
    assert origin_snap["refill_count"] == 2
    assert origin_snap["note_prep"] == [{"seq": 1, "kind": "one_pack"}]
    first_line, = origin_snap["lines"]
    assert first_line["days"] == 14
    assert first_line["split_current"] == 14 and first_line["split_total"] == 42
    assert first_line["portions"] == ["1", "2"]
    assert first_line["change_restrictions"] == ["generic_prohibited"]
    assert first_line["brand_preference"] is True

    dumped = json.dumps(origin_snap, ensure_ascii=False)
    for forbidden in ("99989898", "TESTPOLICY", "TESTID", "1234567890123456", "合成住所", "自由文秘密メモ"):
        assert forbidden not in dumped


def test_r06_version_history_and_recheck_targets_impact_matrix():
    parsed = paper_rx.parse_rx(raw([
        *HEAD, "52,5081220", "62,1", "63,3,1", "64,2",
        "101,1,1,,42", "102,1,14,42", RP[1], RP[2],
        "281,1,1,1,3,後発品変更不可,",
    ]))
    history = lifecycle.append_version([], parsed, basis="rx_original")
    assert len(history) == 1 and history[0]["version"] == 1
    v1 = history[0]

    # 1. 再確認不要な変更のみ（52期限・受付・記録時刻・メモ・読取元）→ 再確認なし & 作業ダイジェスト不変
    meta_only = deepcopy(v1["snapshot"])
    meta_only.update(expires_on="2026-12-25", received_at="2026-12-17T09:00:00Z", note="受付確認済み")
    history = lifecycle.append_version(history, meta_only, basis="corrected", reason="期限確認のみ")
    assert history[1]["version"] == 2
    assert history[1]["work_digest"] == v1["work_digest"]
    meta_diff = lifecycle.recheck_targets(v1, history[1])
    assert meta_diff["recheck_required"] is False
    assert meta_diff["impact_summary"]["metadata_only"] is True
    assert any(c["field"] == "expires_on" for c in meta_diff["non_recheck_changes"])
    assert not meta_diff["affected_targets"]

    # 2. 作業に効く各変更（用量・用法・日数・変更制限・残薬・分割今回・リフィル・調剤方法）→ すべて再確認あり
    cases = [
        ("dosage", lambda s: s["lines"][0].update(amount="3")),
        ("usage", lambda s: s["lines"][0].update(usage="１日３回毎食後　服用")),
        ("days", lambda s: s["lines"][0].update(days=21)),
        ("change_restriction", lambda s: s["lines"][0].update(change_restrictions=[])),
        ("residual", lambda s: s.update(residual_instruction="reduce_inform")),
        ("split", lambda s: s["lines"][0].update(split_current=7)),
        ("refill", lambda s: s.update(refill_count=3)),
        ("prep", lambda s: s["lines"][0].update(prep=["one_pack"])),
    ]
    for expected_cat, mutator in cases:
        revised = deepcopy(v1["snapshot"])
        mutator(revised)
        diff = lifecycle.recheck_targets(v1["snapshot"], revised)
        assert diff["recheck_required"] is True, expected_cat
        assert diff["impact_summary"][expected_cat] is True, expected_cat
        assert lifecycle.dispensing_work_digest(revised) != v1["work_digest"], expected_cat


def test_r06_same_drug_morning_evening_and_position_move_do_not_confuse_lines():
    parsed = paper_rx.parse_rx(raw([
        *HEAD,
        "101,1,1,,14", "111,1,1,,１日１回朝食後　服用,1", "201,1,1,1,2,690000001,合成薬A錠,2,1,錠",
        "101,2,1,,14", "111,2,1,,１日１回夕食後　服用,1", "201,2,1,1,2,690000001,合成薬A錠,1,1,錠",
    ]))
    orig = lifecycle.extract_paper_origin(parsed)

    # 夕（2行目）だけ用量を変更 → 朝（1行目）は巻き込まれない
    evening_changed = deepcopy(orig)
    evening_changed["lines"][1]["amount"] = "2"
    diff = lifecycle.recheck_targets(orig, evening_changed)
    assert diff["recheck_required"] is True
    assert len(diff["line_changes"]) == 1
    assert diff["line_changes"][0]["origin_key"] == "2:1"
    assert diff["line_changes"][0]["fields"][0]["field"] == "amount"

    # 位置入れ替えのみ（origin_key 維持・内容不変）→ moved 扱い、再確認なし
    reordered = deepcopy(orig)
    reordered["lines"] = [reordered["lines"][1], reordered["lines"][0]]
    reordered["lines"][0]["position"] = 1
    reordered["lines"][1]["position"] = 2
    moved = lifecycle.recheck_targets(orig, reordered)
    assert moved["recheck_required"] is False
    assert {c["status"] for c in moved["line_changes"]} == {"moved"}


# ---------------------------------------------------------------------------
# R07 (#1627): 新方式読取キー paper_read_key_v2 と旧行互換照合・競合判定
# ---------------------------------------------------------------------------


def test_r07_paper_read_key_v2_distinguishes_52_62_63_64_and_normalizes_decimal():
    cases = origin.cases(raw)
    parsed_legacy = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["legacy"].symbols])
    parsed_expiry = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["expiry"].symbols])
    parsed_refill = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["refill"].symbols])
    parsed_residual = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["residual"].symbols])

    # 旧投影キーは legacy == expiry == refill
    leg_base = lifecycle.paper_legacy_read_key(parsed_legacy)
    assert leg_base == origin.legacy_key("legacy")
    assert leg_base == lifecycle.paper_legacy_read_key(parsed_expiry)
    assert leg_base == lifecycle.paper_legacy_read_key(parsed_refill)
    assert leg_base != lifecycle.paper_legacy_read_key(parsed_residual)

    # 新方式 v2 キーは 52/62/64 の違いをすべて区別する
    v2_keys = {
        lifecycle.paper_read_key_v2(parsed_legacy),
        lifecycle.paper_read_key_v2(parsed_expiry),
        lifecycle.paper_read_key_v2(parsed_refill),
        lifecycle.paper_read_key_v2(parsed_residual),
    }
    assert len(v2_keys) == 4

    # 63 分割回違い（1/3 vs 2/3）も区別
    s1 = paper_rx.parse_rx(raw([*HEAD, "63,3,1", "101,1,1,,42", "102,1,14,42", RP[1], RP[2]]))
    s2 = paper_rx.parse_rx(raw([*HEAD, "63,3,2", "101,1,1,,42", "102,1,14,42", RP[1], RP[2]]))
    assert lifecycle.paper_read_key_v2(s1) != lifecycle.paper_read_key_v2(s2)

    # 保険欄・82番号・連接分け方違いは v2 キー不変
    p_plain = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["paper"].symbols])
    p_joined = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["paper_joined"].symbols])
    assert lifecycle.paper_read_key_v2(p_plain) == lifecycle.paper_read_key_v2(p_joined)

    # 十進正規化（2.00 と 2 は同一キー）
    p_dec = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["decimal"].symbols])
    assert lifecycle.paper_read_key_v2(p_plain) == lifecycle.paper_read_key_v2(p_dec)

    # 文字化け（置換文字 \ufffd）は拒否
    corrupted = deepcopy(parsed_legacy)
    corrupted["prescriptions"][0]["prescriber"] = "合成\ufffd医師"
    with pytest.raises(InvalidFields):
        lifecycle.paper_read_key_v2(corrupted)


def test_r07_key_relation_and_db_conflict_between_legacy_and_v2_including_restore(tmp_path):
    cases = origin.cases(raw)
    p_legacy = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["legacy"].symbols])
    p_expiry = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["expiry"].symbols])
    k_legacy = lifecycle.paper_read_keys(p_legacy)
    k_expiry = lifecycle.paper_read_keys(p_expiry)
    old_row_key = {"read_key": k_legacy["legacy_read_key"], "read_key_version": None, "legacy_read_key": None}

    assert lifecycle.classify_key_relation(k_legacy, old_row_key) == "new_matches_legacy"
    assert lifecycle.classify_key_relation(old_row_key, k_legacy) == "legacy_matches_new"
    assert lifecycle.classify_key_relation(k_legacy, k_legacy) == "exact_v2"
    assert lifecycle.classify_key_relation(k_legacy, k_expiry) == "legacy_projection_only"

    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        other_pid = create_patient(db, actor, name="合成 別患者")["patient_id"]

        # 1. 旧行（read_key_version=NULL）を登録
        old_rx = _create_rx(db, actor, pid, {"read_key": k_legacy["legacy_read_key"], "dispensed_on": None, "terms": {}})

        # 2. 新方式 v2 で同じ紙を読取 → 旧行との競合でブロック（別患者へは内部詳細非開示）
        own_hit = lifecycle.check_paper_read_conflict(db, p_legacy, patient_id=pid)
        assert own_hit["status"] == "legacy_row" and own_hit["blocked"] is True and own_hit["own"] is True
        assert own_hit["shown"]["prescription_id"] == old_rx["prescription_id"]

        foreign_hit = lifecycle.check_paper_read_conflict(db, p_legacy, patient_id=other_pid)
        assert foreign_hit["status"] == "legacy_row" and foreign_hit["blocked"] is True
        assert foreign_hit["own"] is False and foreign_hit["shown"] is None
        dumped = json.dumps(foreign_hit)
        assert k_legacy["read_key"] not in dumped and k_legacy["legacy_read_key"] not in dumped

        with pytest.raises(store.Conflict, match="^read_registered$"):
            _create_rx(db, actor, pid, {**k_legacy, "terms": {}})

        # 3. 旧行取消 → 新方式 v2 登録 → 旧行復元は逆向きに拒否
        prescriptions.void(db, old_rx["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        v2_rx = _create_rx(db, actor, pid, {**k_legacy, "terms": {}})
        with pytest.raises(store.Conflict, match="^read_registered$"):
            prescriptions.restore(db, old_rx["prescription_id"], "合成理由", expected_version=2, actor=actor)

        # 4. 新対新：同一主キーは exact_v2 ブロック、52期限違い（旧投影のみ一致）は要選択の競合
        exact = lifecycle.check_paper_read_conflict(db, p_legacy, patient_id=pid)
        assert exact["status"] == "exact_v2" and exact["blocked"] is True
        assert exact["shown"]["prescription_id"] == v2_rx["prescription_id"]

        proj_only = lifecycle.check_paper_read_conflict(db, p_expiry, patient_id=pid)
        assert proj_only["status"] == "legacy_projection_only"
        assert proj_only["blocked"] is False and proj_only["requires_selection"] is True
        assert proj_only["shown"]["prescription_id"] == v2_rx["prescription_id"]

        # 5. 新行取消 → 競合なしに戻る
        prescriptions.void(db, v2_rx["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        cleared = lifecycle.check_paper_read_conflict(db, p_legacy, patient_id=pid)
        assert cleared["status"] == "available" and cleared["blocked"] is False


# ---------------------------------------------------------------------------
# R08 (#1628): 紙と手帳の3層表示（原指示・登録処方・調剤結果）分離投影
# ---------------------------------------------------------------------------


def test_r08_three_layer_view_separates_layers_across_all_arrival_orders():
    cases = origin.cases(raw)
    paper_parsed = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["paper"].symbols])
    book_doc, = techo.assemble([techo.read_part(cases["book"].symbols[0][0])])["documents"]
    book_parsed = techo.parse(book_doc)

    # 1. 同時撮影（紙＋手帳、未登録）
    sim = lifecycle.three_layer_view(paper_parsed, None, book_parsed)
    assert sim["workflow"]["mode"] == "simultaneous"
    assert sim["workflow"]["projected_counts"] == {"prescriptions": 1, "orders": 1, "dispensing_documents": 1}
    assert sim["layers"]["paper_origin"]["present"] is True
    assert sim["layers"]["registered"]["present"] is False
    assert sim["layers"]["dispensed"]["present"] is True
    assert sim["layers"]["paper_origin"]["lines"][0]["drug_name"] == "合成先発錠５ｍｇ"
    assert sim["layers"]["paper_origin"]["lines"][0]["days"] == 14
    assert sim["layers"]["dispensed"]["lines"][0]["drug_name"] == "合成後発錠５ｍｇ"
    assert sim["layers"]["dispensed"]["lines"][0]["days"] == 10
    assert sim["comparisons"]["origin_vs_dispensed"]["has_differences"] is True
    assert set(sim["comparisons"]["origin_vs_dispensed"]["rows"][0]["changed_fields"]) >= {"drug", "days"}

    # 2. 紙先行（未登録）
    pf = lifecycle.three_layer_view(paper_parsed, None, None)
    assert pf["workflow"]["mode"] == "paper_first"
    assert pf["workflow"]["projected_counts"] == {"prescriptions": 1, "orders": 1, "dispensing_documents": 0}

    # 3. 手帳先行（未登録）
    tf = lifecycle.three_layer_view(None, None, book_parsed)
    assert tf["workflow"]["mode"] == "techo_first"
    assert tf["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 1}

    # 4. 登録済み処方（手修正で 14日→12日）に対し 3 層すべてを表示
    registered = {
        "prescription_id": 101,
        "version": 2,
        "issued_on": origin.ISSUED,
        "issued_on_basis": "rx_51",
        "read_source_kind": "rx",
        "institution": "合成医療法人 合成病院",
        "department": "内科",
        "prescriber": "合成 医師",
        "lines": [{
            "origin_key": "1:1",
            "position": 1,
            "rp_no": 1,
            "drug_name": "合成先発錠５ｍｇ",
            "drug_code": "690000011",
            "code_system": "mhlw_medicine",
            "usage": origin.USAGE,
            "days": 12,
            "dosage": {"amount": "2", "unit": "錠", "potency": "1"},
        }],
    }
    both = lifecycle.three_layer_view(paper_parsed, registered, book_parsed)
    assert both["workflow"]["mode"] == "registered_with_both"
    assert both["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
    assert both["layers"]["paper_origin"]["lines"][0]["days"] == 14
    assert both["layers"]["registered"]["lines"][0]["days"] == 12
    assert both["layers"]["dispensed"]["lines"][0]["days"] == 10
    assert both["comparisons"]["origin_vs_registered"]["recheck_required"] is True
    assert both["comparisons"]["registered_vs_dispensed"]["has_differences"] is True

    # 5. 既存登録済みへの後着の紙 → 調剤資料化せず比較・訂正導線に限定（増分0）
    after_reg = lifecycle.three_layer_view(paper_parsed, registered, None)
    assert after_reg["workflow"]["mode"] == "paper_after_registered"
    assert after_reg["workflow"]["action"] == "compare_or_correct"
    assert after_reg["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}

    # 6. 既存登録済みへの後着の手帳 → 調剤資料のみ +1
    link_book = lifecycle.three_layer_view(None, registered, book_parsed)
    assert link_book["workflow"]["mode"] == "link_dispensed_to_existing"
    assert link_book["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 1}

    # 7. 閲覧のみ → 増分0
    view_only = lifecycle.three_layer_view(None, registered, None)
    assert view_only["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}


def test_r08_generic_one_line_to_two_strengths_dispensed():
    cases = origin.cases(raw)
    generic_paper = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["generic"].symbols])
    strengths_doc, = techo.assemble([techo.read_part(cases["strengths"].symbols[0][0])])["documents"]
    strengths_book = techo.parse(strengths_doc)

    view = lifecycle.three_layer_view(generic_paper, None, strengths_book)
    assert len(view["layers"]["paper_origin"]["lines"]) == 1
    assert len(view["layers"]["dispensed"]["lines"]) == 2
    comp = view["comparisons"]["origin_vs_dispensed"]
    assert comp["has_differences"] is True
    assert comp["line_count_diff"] == 1
    assert comp["rows"][1]["status"] == "dispensed_only"


def _split_registration():
    # 同じ薬が別の剤にもあり、最初の行は薬名を持たずレセプトコードだけ。
    parsed = paper_rx.parse_rx(raw([
        *HEAD, "52,5081224", "62,1", "63,3,1", "64,2",
        "101,1,1,,42", "102,1,14,42", RP[1], RP[2],
        "281,1,1,1,3,後発品変更不可,", "281,1,1,2,8,先発医薬品患者希望,",
        "201,1,2,1,2,690000002,合成薬B錠５ｍｇ,2,1,錠",
        "101,2,1,,30", "102,2,10,30", "111,2,1,,１日１回朝食後　服用,1",
        "201,2,1,1,2,690000001,合成薬A錠５ｍｇ,1,1,錠",
    ]))
    known = origin.lookup({"690000001", "690000002"})
    record = paper_rx.build(parsed, parsed["patient"], known, {})["drafts"][0]["record"]
    values = {key: record[key] for key in ("issued_on", "institution", "department", "prescriber", "lines")}
    return {**values, "paper_origin": lifecycle.extract_paper_origin(parsed)}


def test_r06_r08_only_current_registered_paper_fields_change_the_comparison(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, pid = staff_and_patient(db)
        values = {"patient_id": pid, **_split_registration()}
        preview = prescriptions.draft(db, values)
        saved = prescriptions.create(db, values, actor=actor, expected_digest=preview["digest"])
        rid, original = saved["prescription_id"], saved["paper_origin"]
        for field in (None, "expires_on", "split", "change_restrictions", "split_current", "restore"):
            current = deepcopy(original)
            if field == "expires_on":
                current["expires_on"] = "2026-12-25"
            elif field == "split":
                current["split"]["current"] = 2
            elif field == "change_restrictions":
                current["lines"][0]["change_restrictions"] = []
            elif field == "split_current":
                current["lines"][2]["split_current"] = 7
            if field is not None:
                edit = {"paper_origin": current}
                preview = prescriptions.draft(db, edit, prescription_id=rid, expected_version=saved["version"])
                saved = prescriptions.update(db, rid, edit, expected_version=saved["version"],
                                             expected_digest=preview["digest"], actor=actor)
            for view in (preview["three_layer"], prescriptions.three_layer_view(db, rid)):
                paper, registered = (view["layers"][key] for key in ("paper_origin", "registered"))
                assert paper["header"]["split"] == {"total": 3, "current": 1}
                assert paper["lines"][0]["change_restrictions"] == ["generic_prohibited"]
                assert paper["lines"][2]["split_current"] == 10
                for key in ("expires_on", "residual_instruction", "split", "refill_count"):
                    assert registered["header"][key] == current[key]
                for actual, expected in zip(registered["lines"], current["lines"], strict=True):
                    for key in ("origin_key", "change_restrictions", "brand_preference", "split_current", "split_total"):
                        assert actual[key] == expected[key]
                assert registered["lines"][2]["days"] == 10
                assert registered["lines"][0]["usage_code"] == "1012040400000000"
                diff = view["comparisons"]["origin_vs_registered"]
                assert diff["recheck_required"] is (field in ("split", "change_restrictions", "split_current"))
                if field in (None, "expires_on", "restore"):
                    assert not diff["affected_targets"]
                elif field == "split":
                    change, = diff["affected_targets"]
                    assert change["field"] == "split" and change["original"] == original["split"]
                    assert change["revised"] == {"total": 3, "current": 2}
                else:
                    change, = diff["affected_targets"]
                    assert change["origin_key"] == ("1:1" if field == "change_restrictions" else "2:1")
                    assert change["changed_fields"] == [field]
            if field == "split":
                voided = prescriptions.void(db, rid, "entry_error", "", expected_version=saved["version"], actor=actor)
                saved = prescriptions.restore(db, rid, "合成の復元", expected_version=voided["version"], actor=actor)
                view = prescriptions.three_layer_view(db, rid)
                assert view["layers"]["registered"]["header"]["version"] == saved["version"]
                assert view["layers"]["registered"]["header"]["split"] == current["split"]
                assert view["comparisons"]["origin_vs_registered"]["recheck_required"]
        assert lifecycle.original_paper_origin(db, rid) == original


def test_r08_registered_instructions_stay_with_the_target_drug_and_preserve_actual_edits():
    record = _split_registration()
    original = deepcopy(record["paper_origin"])
    first, second, third = record["lines"]
    record["lines"] = [second, first, third]
    view = lifecycle.three_layer_view(original, record, None)
    assert not view["comparisons"]["origin_vs_registered"]["recheck_required"]
    lines = view["layers"]["registered"]["lines"]
    assert [row["origin_key"] for row in lines] == ["1:2", "1:1", "2:1"]
    assert [row["change_restrictions"] for row in lines] == [[], ["generic_prohibited"], []]
    added = {**second, "drug_code": "690000012", "drug_name": "合成後発錠５ｍｇ"}
    record["lines"] = [added, first, second, third]
    view = lifecycle.three_layer_view(original, record, None)
    change, = view["comparisons"]["origin_vs_registered"]["affected_targets"]
    assert change["status"] == "added" and change["drug_name"] == added["drug_name"]
    assert view["layers"]["registered"]["lines"][0]["split_current"] is None

    record["lines"] = [first, second, third]
    first["dosage"]["amount"] = "3"
    first["days"] = None
    first["direction"]["code"] = "0X0XXXXXXXXX0000"
    # 同じ薬が別の剤にもある。日数・用量・用法が変わり原行を特定できなければ、制限を移さない。
    unresolved = lifecycle.three_layer_view(original, record, None)
    diff = unresolved["comparisons"]["origin_vs_registered"]
    assert diff["recheck_required"]
    assert {(item["origin_key"], item["status"]) for item in diff["affected_targets"]} == {
        ("1:1", "removed"), ("registered:1", "added")}
    unbound = unresolved["layers"]["registered"]["lines"][0]
    assert not unbound["change_restrictions"] and unbound["split_current"] is None

    # 対応が明示された同じ薬の訂正では、原行を維持して変更した項目だけを示す。
    first["origin_key"] = "1:1"
    view = lifecycle.three_layer_view(original, record, None)
    assert view["layers"]["registered"]["lines"][0]["change_restrictions"] == ["generic_prohibited"]
    changed, = view["comparisons"]["origin_vs_registered"]["affected_targets"]
    assert changed["origin_key"] == "1:1" and changed["changed_fields"] == ["amount", "days", "usage_code"]
    assert record["paper_origin"] == original


def test_r08_missing_or_ambiguous_registration_never_borrows_the_original_instructions():
    record = _split_registration()
    paper = record.pop("paper_origin")
    legacy = lifecycle.three_layer_view(paper, record, None)
    assert legacy["layers"]["registered"]["header"]["split"] is None
    assert legacy["layers"]["registered"]["lines"][0]["change_restrictions"] == []
    assert legacy["comparisons"]["origin_vs_registered"]["recheck_required"]
    record["paper_origin"] = deepcopy(paper)
    record["paper_origin"]["split"] = None
    first, second, third = record["lines"]
    other = {**first, "drug_code": "690000012", "drug_name": "合成後発錠５ｍｇ"}
    # 先頭の剤を削除して残りを繰り上げても、同一薬・別用法の指示を転用しない。
    renumbered = {**third, "rp_no": 1}
    for lines in ([other, second, third], [{**first, "drug_code": None}, second, third],
                  [first, first, third], [renumbered]):
        view = lifecycle.three_layer_view(paper, {**record, "lines": lines}, None)
        registered = view["layers"]["registered"]
        assert registered["header"]["split"] is None
        assert registered["lines"][0]["drug_code"] == (lines[0]["drug_code"] or "")
        assert registered["lines"][0]["split_current"] is None
        assert not any(row["change_restrictions"] or row["brand_preference"] for row in registered["lines"])
        assert view["comparisons"]["origin_vs_registered"]["recheck_required"]
        assert view["comparisons"]["origin_vs_registered"]["impact_summary"]["drug"]
    assert lifecycle.three_layer_view(None, record, None)["comparisons"]["origin_vs_registered"] is None


# ---------------------------------------------------------------------------
# R09 (#1629): 紙の合成印刷仕様（check_pharmacy_qr連携）と両形式の通し検証
# ---------------------------------------------------------------------------


def test_r09_check_pharmacy_qr_synthetic_print_manifest_and_dual_format_describe():
    qr = _load_check_pharmacy_qr()
    rx_bytes = qr._prescription_sample()
    book_bytes = qr.samples(1)[0]

    # 紙の合成印刷マニフェスト（大見本・0.25mm負荷例）
    large = qr._manifest("rx", 1, None, [57])
    stress = qr._manifest("rx", 1, 0.25, [57])
    assert large["schema"] == "synthetic-qr-1" and large["format"] == "rx"
    assert large["print"]["head"] == "JAHIS11" and large["print"]["profile"] == "large"
    assert stress["print"]["profile"] == "stress" and stress["print"]["cell_mm"] == 0.25
    assert large["counts"] == {"prescriptions": 1, "rps": 1, "drugs": 1}

    # 紙＋手帳の混在読取
    mixed = qr.describe([rx_bytes, book_bytes], 0)
    assert mixed["codes"] == 2 and mixed["other_codes"] == 0
    assert mixed["documents"] == [{"format": "techo", "read": True}, {"format": "rx", "read": True}]
    assert mixed["counts"] == {"prescriptions": 2, "rps": 2, "drugs": 2}

    # 構造的連接（2バイト文字途中分割）の復元
    joined_parts = origin.joined(rx_bytes)
    joined_report = qr.describe([p[0] for p in joined_parts], 0, appends=[p[1] for p in joined_parts])
    assert joined_report["documents"] == [{"format": "rx", "read": True}]
    assert joined_report["counts"] == {"prescriptions": 1, "rps": 1, "drugs": 1}

    # 非対応版 JAHIS10 はエラーとして分離検出（正常の紙と混在しても混同しない）
    bad_v10 = raw(["JAHIS10", *HEAD[1:], *RP])
    mixed_err = qr.describe([rx_bytes, bad_v10], 0)
    assert any(d == {"format": "rx", "read": True} for d in mixed_err["documents"])
    assert any(d.get("format") == "rx" and d.get("error") == "unsupported_version" for d in mixed_err["documents"])


def _enable_read(db, actor):
    with store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, actor, [
            {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
            {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
        ], reason="合成の理由", admin=True, resident=True)


def _scan_symbols(db, actor, pid, symbols, *, scan_id=None, store_obj=None):
    body = {"patient_id": pid, "scan_id": scan_id, "symbols": list(symbols), "unreadable": 0}
    return read_session.scan(db, REGISTRY, body, actor=actor, staff_id=actor, allowed=None, store=store_obj)


def test_r01_r07_same_scan_different_52_64_keeps_both_with_selection_conflict(tmp_path, monkeypatch):
    cases = origin.cases(raw)
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    session_store = read_session.Store()

    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, _ = staff_and_patient(db)
        pid = create_patient(db, actor, name="合成 花子", kana="ゴウセイ ハナコ", birth_date="1955-01-01")["patient_id"]
        _enable_read(db, actor)

        # 1. 同一撮影に 52 期限違い 2 枚 + 1 枚目の再撮影を混在 → mixed にならず論理 2 件 + 要選択競合
        sym_leg = cases["legacy"].symbols[0]
        sym_exp = cases["expiry"].symbols[0]
        sym_ref = cases["refill"].symbols[0]
        res_52 = _scan_symbols(db, actor, pid, [sym_leg, sym_exp, sym_leg], store_obj=session_store)
        assert res_52["reason"] == "complete"
        assert res_52["detected"] == 3 and res_52["prescription_count"] == 2
        assert len(res_52["drafts"]) == 2
        for draft in res_52["drafts"]:
            assert draft["blocked"] is None and draft["read_id"] is not None
            assert draft["paper_conflict"]["status"] == "same_scan_legacy_projection"
            assert draft["paper_conflict"]["requires_selection"] is True
            assert any(c["kind"] == "paper_conflict" for c in draft["checks"])

        # 64 リフィル違い 2 枚も同様に mixed 全体拒否にならず両方有効候補
        res_64 = _scan_symbols(db, actor, pid, [sym_leg, sym_ref], store_obj=session_store)
        assert res_64["reason"] == "complete" and len(res_64["drafts"]) == 2

        # 2. 1 枚目を verify → create_tx で登録（v2 キー＋旧互換キーを保存）
        first_draft = res_52["drafts"][0]
        values = {
            "patient_id": pid,
            "issued_on": first_draft["record"]["issued_on"],
            "institution": first_draft["record"]["institution"],
            "department": first_draft["record"]["department"],
            "prescriber": first_draft["record"]["prescriber"],
            "lines": first_draft["record"]["lines"],
        }
        verified = read_session.verify(
            db, REGISTRY, {"id": first_draft["read_id"], "row_ids": [1]}, values,
            staff_id=actor, allowed=None, store=session_store,
        )
        assert verified["read_key_version"] == 2 and verified["legacy_read_key"] == origin.legacy_key("legacy")
        assert verified["paper_origin"]["expires_on"] in ("2026-12-20", "2026-12-21")
        preview = prescriptions.draft(db, values, read=verified)
        with store.transaction(db):
            saved = prescriptions.create_tx(db, values, actor=actor, read=verified, expected_digest=preview["digest"])
            dispensing.from_registration_tx(db, saved, actor)
        read_session.consume(first_draft["read_id"], store=session_store)

        src_row = db.execute("SELECT read_key, read_key_version, legacy_read_key FROM pharmacy_read_sources").fetchone()
        assert src_row["read_key_version"] == 2 and src_row["legacy_read_key"] == origin.legacy_key("legacy")

        # 3. 登録済みと同じ紙の再スキャンは already_registered、52 期限違い紙は legacy_projection_only 要選択競合
        again = _scan_symbols(db, actor, pid, [sym_leg, sym_exp], store_obj=session_store)
        blocked_items = [d for d in again["drafts"] if d["blocked"] == "already_registered"]
        selectable_items = [d for d in again["drafts"] if d["blocked"] is None]
        assert len(blocked_items) == 1 and len(selectable_items) == 1
        sel = selectable_items[0]
        assert sel["paper_conflict"]["status"] == "legacy_projection_only"
        assert sel["paper_conflict"]["requires_selection"] is True
        assert sel["paper_conflict"]["shown"]["prescription_id"] == saved["prescription_id"]

        # 2 枚目は同日・同処方元競合があるため registration_choice なしでは自動登録されない
        v2 = read_session.verify(
            db, REGISTRY, {"id": sel["read_id"], "row_ids": [1]},
            {**values, "lines": sel["record"]["lines"]}, staff_id=actor, allowed=None, store=session_store,
        )
        p2 = prescriptions.draft(db, {**values, "lines": sel["record"]["lines"]}, read=v2)
        assert "registration" in p2
        with pytest.raises(InvalidFields), store.transaction(db):
            prescriptions.create_tx(db, {**values, "lines": sel["record"]["lines"]},
                                    actor=actor, read=v2, expected_digest=p2["digest"])


def test_r02_r03_r04_server_verify_rejects_ui_cleared_unresolved_fields(tmp_path, monkeypatch):
    known = {
        **origin.lookup(("690000011",)),
        "690000010": {"name": "合成点眼液", "unit": "mL", "form_code": "6", "generic_name": "", "generic": False},
    }
    monkeypatch.setattr(products, "_lookup", lambda codes: {c: known[c] for c in codes if c in known})
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    session_store = read_session.Store()

    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, _ = staff_and_patient(db)
        pid = create_patient(db, actor, name="合成 空", birth_date="1998-08-17")["patient_id"]
        _enable_read(db, actor)

        # R02: 剤形 9 未解決
        rx_form9 = raw([*HEAD, "101,1,9,貼付,5", "111,1,1,,合成用法,", "201,1,1,1,1,,合成貼付薬,2,1,枚"])
        d9 = _scan_symbols(db, actor, pid, [(rx_form9, None)], store_obj=session_store)["drafts"][0]
        held9 = session_store.read(d9["read_id"], staff_id=actor, patient_id=pid, allowed=None)
        assert held9.source_lines[0].form_unresolved is True
        line9 = deepcopy(d9["record"]["lines"][0])
        with pytest.raises(InvalidFields) as err9:
            read_session.verify(db, REGISTRY, {"id": d9["read_id"], "row_ids": [1]},
                                {"patient_id": pid, "lines": [line9]}, staff_id=actor, allowed=None, store=session_store)
        assert "lines.1.direction.form" in err9.value.fields and "lines.1.dosage.amount" in err9.value.fields
        line9["direction"].update(form="3", code="0X0XXXXXXXXX0000")
        line9["dosage"]["amount"] = "10"
        assert read_session.verify(db, REGISTRY, {"id": d9["read_id"], "row_ids": [1]},
                                   {"patient_id": pid, "lines": [line9]}, staff_id=actor, allowed=None,
                                   store=session_store)["read_key_version"] == 2

        # R03: 211 換算未解決（UI で conversion/standard_unit を空にしただけでは解除できない）
        rx_conv = raw([*HEAD, "101,1,3,,1", "111,1,1,,合成外用,",
                       "201,1,1,1,2,690000010,合成点眼液,3,1,容器", "211,1,1,0"])
        d_conv = _scan_symbols(db, actor, pid, [(rx_conv, None)], store_obj=session_store)["drafts"][0]
        held_c = session_store.read(d_conv["read_id"], staff_id=actor, patient_id=pid, allowed=None)
        assert held_c.source_lines[0].conversion_unresolved is True
        line_c = deepcopy(d_conv["record"]["lines"][0])
        line_c.update(
            drug_name="合成点眼液", code_system="mhlw_medicine", drug_code="690000010",
            selection_digest=products.selection_digest("mhlw_medicine", "690000010", known["690000010"]),
        )
        line_c["dosage"].update(standard_unit="", conversion="")
        with pytest.raises(InvalidFields) as err_c:
            read_session.verify(db, REGISTRY, {"id": d_conv["read_id"], "row_ids": [1]},
                                {"patient_id": pid, "lines": [line_c]}, staff_id=actor, allowed=None, store=session_store)
        assert err_c.value.fields == ["lines.1.dosage.conversion"]
        line_c["dosage"].update(standard_unit="mL", conversion="250")
        assert read_session.verify(db, REGISTRY, {"id": d_conv["read_id"], "row_ids": [1]},
                                   {"patient_id": pid, "lines": [line_c]}, staff_id=actor, allowed=None,
                                   store=session_store)["read_key_version"] == 2

        # R04: 221 内訳未解決（UI で portions を消して均等に見せかけても解除できない）
        rx_port = raw([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                       "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1.5,1.5,,,,,,,,"])
        d_port = _scan_symbols(db, actor, pid, [(rx_port, None)], store_obj=session_store)["drafts"][0]
        held_p = session_store.read(d_port["read_id"], staff_id=actor, patient_id=pid, allowed=None)
        assert held_p.source_lines[0].portions_unresolved is True
        line_p = deepcopy(d_port["record"]["lines"][0])
        line_p["dosage"].update(amount="2", portions=[])
        with pytest.raises(InvalidFields) as err_p:
            read_session.verify(db, REGISTRY, {"id": d_port["read_id"], "row_ids": [1]},
                                {"patient_id": pid, "lines": [line_p]}, staff_id=actor, allowed=None, store=session_store)
        assert err_p.value.fields == ["lines.1.dosage.portions"]
        line_p["dosage"].update(amount="2", portions=["1.5", "0.5"])
        assert read_session.verify(db, REGISTRY, {"id": d_port["read_id"], "row_ids": [1]},
                                   {"patient_id": pid, "lines": [line_p]}, staff_id=actor, allowed=None,
                                   store=session_store)["read_key_version"] == 2


def test_r06_0080_persistence_old_client_guard_copy_non_duplication_and_x03_schedule(tmp_path, monkeypatch):
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    session_store = read_session.Store()
    rows = [
        *HEAD,
        "52,5081224",
        "62,1",
        "63,3,1",
        "64,2",
        "101,1,1,,42",
        "102,1,14,42",
        "111,1,1,,１日２回朝夕食後　服用,2",
        "201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠",
        "281,1,1,1,3,後発品変更不可,",
    ]
    rx_bytes = raw(rows)

    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, _ = staff_and_patient(db)
        pid = create_patient(db, actor, name="合成 空", birth_date="1998-08-17")["patient_id"]
        _enable_read(db, actor)

        scanned = _scan_symbols(db, actor, pid, [(rx_bytes, None)], store_obj=session_store)["drafts"][0]
        rec = scanned["record"]
        line_val = deepcopy(rec["lines"][0])
        line_val["started_on"] = "2026-12-17"
        values = {
            "patient_id": pid,
            "issued_on": rec["issued_on"],
            "institution": rec["institution"],
            "department": rec["department"],
            "prescriber": rec["prescriber"],
            "lines": [line_val],
        }
        verified = read_session.verify(
            db, REGISTRY, {"id": scanned["read_id"], "row_ids": [1]}, values,
            staff_id=actor, allowed=None, store=session_store,
        )
        preview = prescriptions.draft(db, values, read=verified)
        assert preview["paper_origin"]["expires_on"] == "2026-12-24"
        assert preview["three_layer"]["layers"]["paper_origin"]["present"] is True
        assert not preview["three_layer"]["comparisons"]["origin_vs_registered"]["recheck_required"]
        with store.transaction(db):
            saved = prescriptions.create_tx(db, values, actor=actor, read=verified, expected_digest=preview["digest"])
        rid = saved["prescription_id"]
        assert not prescriptions.three_layer_view(db, rid)["comparisons"]["origin_vs_registered"]["recheck_required"]
        assert saved["paper_origin"]["expires_on"] == "2026-12-24"
        assert saved["paper_origin"]["split"] == {"total": 3, "current": 1}
        assert saved["paper_origin"]["refill_count"] == 2
        assert saved["paper_origin"]["lines"][0]["change_restrictions"] == ["generic_prohibited"]
        assert prescriptions.for_ids(db, [rid])[rid]["paper_origin"] == saved["paper_origin"]

        # append_only トリガー検証
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("UPDATE pharmacy_paper_prescriptions SET expires_on='2026-12-25' WHERE prescription_id=?", (rid,))
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("DELETE FROM pharmacy_paper_prescriptions WHERE prescription_id=?", (rid,))

        # 旧クライアント保護: 無関係変更（note のみ）では維持され、明細変更で paper_origin 欠落時は stale_client
        kept = prescriptions.update(db, rid, {"note": "受付確認済み"}, actor=actor, expected_version=1)
        assert kept["paper_origin"]["expires_on"] == "2026-12-24"
        with pytest.raises(ValueError, match="^stale_client$"):
            prescriptions.update(db, rid, {"lines": [line_val], "prep_groups": [], "mixes": []},
                                 actor=actor, expected_version=2)

        # 新クライアント: paper_origin + expected_digest で第2版を追記保存
        revised_origin = deepcopy(kept["paper_origin"])
        revised_origin["lines"][0]["days"] = 10
        revised_line = deepcopy(line_val)
        revised_line["days"] = 10
        edit_vals = {"lines": [revised_line], "prep_groups": [], "mixes": [], "paper_origin": revised_origin}
        edit_preview = prescriptions.draft(db, edit_vals, prescription_id=rid, expected_version=2)
        updated = prescriptions.update(db, rid, edit_vals, actor=actor, expected_version=2,
                                       expected_digest=edit_preview["digest"])
        assert updated["paper_origin"]["version"] == 3 and updated["paper_origin"]["basis"] == "corrected"
        assert len(lifecycle.history_for_prescription(db, rid)) == 2
        tl = prescriptions.three_layer_view(db, rid)
        assert tl["layers"]["paper_origin"]["lines"][0]["days"] == 14
        assert tl["layers"]["registered"]["lines"][0]["days"] == 10

        # コピー／前回Do: 当回期限・分割回・リフィル・原資料を複写しない & 明示複写も拒否
        copy_line = rx_line("合成先発錠５ｍｇ", amount="2", usage=origin.USAGE,
                            code="1012040400000000", drug_code="690000011", days=14, started_on="2026-12-24")
        copy_vals = {"patient_id": pid, "issued_on": "2026-12-24", "copied_from": rid,
                     "lines": [copy_line], "prep_groups": [], "mixes": []}
        copied = prescriptions.create(db, copy_vals, actor=actor, expected_source_version=updated["version"])
        assert "paper_origin" not in copied
        with pytest.raises(InvalidFields) as bad_copy:
            prescriptions.draft(db, {**copy_vals, "paper_origin": kept["paper_origin"]},
                                expected_source_version=updated["version"])
        assert bad_copy.value.fields == ["paper_origin"]

        # X03: confirm_periods 後に kind=="packing" の追加では維持、kind=="schedule" の変更で期間確認リセット
        confirmed = prescriptions.confirm_periods(db, copied["prescription_id"],
                                                  expected_version=1, actor=actor, registry=REGISTRY)
        assert confirmed["period_confirmed_by"] == actor
        pack_inst = [{"kind": "packing", "status": "confirmed", "origin": {"kind": "manual"},
                      "targets": [{"scope": "line", "number": 1}], "value": {"method": "one_pack"}}]
        p_pack = prescriptions.draft(db, {"instructions": pack_inst}, prescription_id=copied["prescription_id"],
                                     expected_version=confirmed["version"])
        after_pack = prescriptions.update(db, copied["prescription_id"], {"instructions": pack_inst},
                                          actor=actor, expected_version=confirmed["version"],
                                          expected_digest=p_pack["digest"])
        assert after_pack["period_confirmed_by"] == actor
        sched_inst = [*pack_inst, {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                                   "targets": [{"scope": "line", "number": 1}],
                                   "value": {"pattern": "every_other_day"}}]
        p_sched = prescriptions.draft(db, {"instructions": sched_inst}, prescription_id=copied["prescription_id"],
                                      expected_version=after_pack["version"])
        after_sched = prescriptions.update(db, copied["prescription_id"], {"instructions": sched_inst},
                                           actor=actor, expected_version=after_pack["version"],
                                           expected_digest=p_sched["digest"])
        assert after_sched["period_confirmed_by"] is None and after_sched["period_confirmed_at"] is None


def test_r09_end_to_end_paper_and_techo_db_values_and_counts(tmp_path, monkeypatch):
    cases = origin.cases(raw)
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    session_store = read_session.Store()
    paper_parsed = paper_rx.parse_rx([jahis.piece(d, a) for d, a in cases["paper"].symbols])
    book_doc, = techo.assemble([techo.read_part(cases["book"].symbols[0][0])])["documents"]
    book_parsed = techo.parse(book_doc)
    paper_keys = lifecycle.paper_read_keys(paper_parsed)

    with closing(connect(tmp_path / "homecare.db")) as db:
        actor, _ = staff_and_patient(db)
        pid = create_patient(db, actor, name="合成 花子", kana="ゴウセイ ハナコ", birth_date="1955-01-01")["patient_id"]
        _enable_read(db, actor)

        # 1. pharmacy_read_session.scan → verify → prescriptions.create_tx を通した紙の登録（v2 キー＋旧互換キー＋原指示）
        scanned = _scan_symbols(db, actor, pid, cases["paper"].symbols, store_obj=session_store)["drafts"][0]
        rec = scanned["record"]
        values = {
            "patient_id": pid,
            "issued_on": rec["issued_on"],
            "institution": rec["institution"],
            "department": rec["department"],
            "prescriber": rec["prescriber"],
            "lines": rec["lines"],
        }
        verified = read_session.verify(
            db, REGISTRY, {"id": scanned["read_id"], "row_ids": [1]}, values,
            staff_id=actor, allowed=None, store=session_store,
        )
        assert verified["read_key"] == paper_keys["read_key"]
        assert verified["read_key_version"] == 2 and verified["legacy_read_key"] == paper_keys["legacy_read_key"]
        digest = prescriptions.draft(db, values, read=verified)["digest"]
        with store.transaction(db):
            rx_record = prescriptions.create_tx(db, values, actor=actor, read=verified, expected_digest=digest)
            order = dispensing.from_registration_tx(db, rx_record, actor)
        read_session.consume(scanned["read_id"], store=session_store)
        rid = rx_record["prescription_id"]
        assert rx_record["issued_on"] == origin.ISSUED
        assert rx_record["issued_on_basis"] == "rx_51"
        assert rx_record["read_source_kind"] == "rx" and rx_record["read_source_version"] == "11"
        assert rx_record["paper_origin"]["issued_on"] == origin.ISSUED

        # 処方・調剤作業・読取元・紙原指示の件数がすべて 1
        assert db.execute("SELECT count(*) FROM pharmacy_prescriptions WHERE voided_at IS NULL").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders WHERE status!='cancelled'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pharmacy_read_sources WHERE released_at IS NULL").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pharmacy_paper_prescriptions").fetchone()[0] == 1

        # 2. 同じ紙の再読取は scan 段階で already_registered かつ DB でも二重登録拒否（件数不変）
        rescan = _scan_symbols(db, actor, pid, cases["paper"].symbols, store_obj=session_store)["drafts"][0]
        assert rescan["blocked"] == "already_registered"
        with pytest.raises(store.Conflict, match="^read_registered$"):
            _create_rx(db, actor, pid, {**paper_keys, "terms": {}})
        assert db.execute("SELECT count(*) FROM pharmacy_prescriptions WHERE voided_at IS NULL").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders WHERE status!='cancelled'").fetchone()[0] == 1

        # 3. 調剤オーダーに着手（packaging start で content_digest を記録）してから訂正を検証
        ctx = homecare_registry.context(registry=REGISTRY, actor=actor)
        started = dispensing.write(
            db, {"id": order["order_id"], "expected_version": order["version"], "step": "packaging", "action": "start"},
            "dispensing.step", ctx,
        )["record"]
        assert started["content_digest"] is not None and started["stale"] is False

        # メタ変更のみの更新 → 調剤作業の指紋・状態が不変（stale=False）
        before_digest = dispensing.content_digest(prescriptions.prescription(db, rid))
        edited_meta = prescriptions.update(db, rid, {"note": "受付確認のみ"}, actor=actor, expected_version=1)
        assert dispensing.content_digest(edited_meta) == before_digest
        orders_after_meta = dispensing.for_prescription(db, edited_meta)
        assert len(orders_after_meta) == 1 and orders_after_meta[0]["stale"] is False

        # 4. 日数訂正（14日→10日）→ 再確認対象かつ調剤作業 stale=True
        revised_lines = [rx_line("合成先発錠５ｍｇ", amount="2", usage=origin.USAGE,
                                 code="1012040400000000", drug_code="690000011", days=10)]
        edited_days = prescriptions.update(db, rid, {"lines": revised_lines, "prep_groups": [], "mixes": []},
                                           actor=actor, expected_version=2)
        assert dispensing.content_digest(edited_days) != before_digest
        orders_after_days = dispensing.for_prescription(db, edited_days)
        assert len(orders_after_days) == 1 and orders_after_days[0]["stale"] is True

        # 5. DB 保存済みの紙原指示・登録処方（訂正後）・手帳調剤結果の3層投影
        view = prescriptions.three_layer_view(db, rid, dispensed=book_parsed)
        assert view["layers"]["paper_origin"]["lines"][0]["days"] == 14
        assert view["layers"]["registered"]["lines"][0]["days"] == 10
        assert view["layers"]["dispensed"]["lines"][0]["days"] == 10
        assert view["comparisons"]["origin_vs_registered"]["recheck_required"] is True
        assert view["comparisons"]["origin_vs_registered"]["impact_summary"]["days"] is True
        assert view["comparisons"]["registered_vs_dispensed"]["rows"][0]["changed_fields"] == ["drug"]
        assert read_sources.registered(db, [paper_keys["read_key"]], patient_id=pid,
                                       legacy_keys={paper_keys["read_key"]: paper_keys["legacy_read_key"]})[0][
            paper_keys["read_key"]]["shown"]["prescription_id"] == rid
