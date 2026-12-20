"""Copying prescriptions: fixed-format text with its output record, drafts from any row of the same patient only."""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子"):
    return records.create(db, "patient", {"name": name, "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _rx(db, patient, actor, issued_on="2026-11-20", lines=None, institution="合成病院", kind=""):
    return prescriptions.create(db, {"patient_id": patient, "issued_on": issued_on, "institution": institution,
                                     "prescription_kind": kind,
                                     "lines": lines or [{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]},
                                actor=actor)


def test_copy_review_checks_patient_selected_line_and_comparison_before_recording(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    older = _rx(db, patient, actor, "2026-10-31")
    rx = _rx(db, patient, actor, lines=[{"drug_name": "合成薬A"}, {"drug_name": "合成薬A", "usage": "夕"}])
    key = rx["prescription_id"]

    def count():
        return db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0]

    def review(fmt, position=None):
        info = pharmacy_api.read(db, "prescription-copy", {"id": str(key), "format": fmt, "position": position})
        assert "text" not in info and "lines" not in info
        assert info["version"] == rx["version"] and info["patient"]["patient_id"] == patient
        return info

    def output(fmt, info, position=None):
        return pharmacy_api.write(db, "prescription.copy-text", {
            "id": key, "format": fmt, "position": position, "expected_digest": info["digest"]},
            actor=actor, registry=REGISTRY)["record"]["text"]

    before = count()
    single = review("line", "2")
    with pytest.raises(homecare_store.Conflict):
        output("line", single, 1)
    with pytest.raises(homecare_store.Conflict):
        output("full", single)
    diff = review("diff")
    assert diff["previous"]["prescription_id"] == older["prescription_id"]
    _rx(db, patient, actor, "2026-11-02")
    with pytest.raises(homecare_store.Conflict):
        output("diff", diff)
    assert count() == before
    assert output("line", single, 2) == "患者名 合成 花子\n合成薬A 夕"
    records.update(db, "patient", patient, {"name": "合成 変更"}, expected_version=single["patient"]["version"],
                   actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        output("line", single, 2)
    fresh = review("line", "2")
    prescriptions.void(db, key, "duplicate", "", expected_version=rx["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict):
        output("line", fresh, 2)
    assert count() == before + 1
    text = output("line", copying.review(db, key, "line", 2), 2)
    assert text.startswith("患者名 合成 変更\n取消し済み（") and text.endswith("\n合成薬A 夕")


def test_draft_rejects_changes_to_reviewed_source_or_recipient(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    target = _patient(db, actor, "合成 花子")
    rx = _rx(db, patient, actor)
    original = prescriptions.void(db, rx["prescription_id"], "wrong_patient", "", expected_version=rx["version"], actor=actor)
    recipient = records.get(db, "patient", target)
    args = {"values": {"patient_id": target, "issued_on": "2026-11-30", "copied_from": rx["prescription_id"],
                       "lines": [{"drug_name": "合成薬A"}]},
            "expected_source_version": original["version"], "expected_patient_version": recipient["version"]}
    for change in ({"expected_source_version": rx["version"]}, {"expected_patient_version": 0}):
        with pytest.raises(homecare_store.Conflict):
            pharmacy_api.write(db, "prescription.create", args | change, actor=actor, registry=REGISTRY)
    assert not prescriptions.for_patient(db, target)
    # even a prescription voided as given to the wrong patient is entered again, never copied across (#1084)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        pharmacy_api.write(db, "prescription.create", args, actor=actor, registry=REGISTRY)
    assert not prescriptions.for_patient(db, target)


def test_preceding_comparison_follows_one_source_merge_and_checks_a_split(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    prior = _rx(db, patient, actor, "2026-09-15")
    other = _rx(db, patient, actor, "2026-10-15", institution="合成クリニック")
    current = _rx(db, patient, actor, "2026-11-15", institution="医療法人合成病院")
    key = current["prescription_id"]
    # before any merge the current source has no predecessor: nothing is compared, and the other-source
    # prescription is referenced as declined instead of silently used
    info = copying.review(db, key, "diff")
    assert info["previous"] is None and info["comparison_state"] == "no_same_source"
    assert info["unchosen"]["prescription_id"] == other["prescription_id"]
    merged = sources.merge(db, current["source_id"], prior["source_id"], "表記を確認", expected_version=1, actor=actor)
    info = copying.review(db, key, "diff")
    assert info["previous"]["prescription_id"] == prior["prescription_id"]
    assert info["comparison_state"] == "ok" and info["unchosen"] is None
    sources.unmerge(db, merged["source_id"], "別の処方元", expected_version=merged["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict):
        copying.copy_text(db, key, "diff", actor=actor, expected_digest=info["digest"])
    assert copying.review(db, key, "diff")["comparison_state"] == "no_same_source"


def test_cross_source_history_is_never_compared(db):
    """合成A1→B1→A2: A2 compares against A1. With A1 voided there is no comparison — never B1 (#630)."""
    actor = _staff(db)
    patient = _patient(db, actor)
    a1 = _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular",
             lines=[{"drug_name": "合成薬A", "dose": "1回1錠", "days": 14}])
    b1 = _rx(db, patient, actor, "2026-10-01", institution="合成Bクリニック", kind="regular",
             lines=[{"drug_name": "合成薬B", "dose": "1回1錠", "days": 7}])
    a2 = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
             lines=[{"drug_name": "合成薬A", "dose": "1回2錠", "days": 14}])
    info = copying.review(db, a2["prescription_id"], "diff")
    assert info["previous"]["prescription_id"] == a1["prescription_id"]
    text = copying.copy_text(db, a2["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成薬A" in text and "合成薬B" not in text  # B1 never makes discontinuation noise in A's course
    # voiding A1 leaves no same-source predecessor: comparison stops instead of falling back to B1
    a1_now = prescriptions.prescription(db, a1["prescription_id"])
    prescriptions.void(db, a1["prescription_id"], "duplicate", "", expected_version=a1_now["version"], actor=actor)
    info = copying.review(db, a2["prescription_id"], "diff")
    assert info["previous"] is None and info["comparison_state"] == "no_same_source"
    assert info["unchosen"]["prescription_id"] == b1["prescription_id"]
    text = copying.copy_text(db, a2["prescription_id"], "diff", actor=actor)["text"]
    assert "同じ処方元の前回の処方はありません" in text and "記載なし" not in text


def test_same_day_reissue_compares_the_earlier_same_day_prescription(db):
    """同日再発行: the same source's reissue of the same day compares against the earlier one (#931 A)."""
    actor = _staff(db)
    patient = _patient(db, actor)
    morning = _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular",
                  lines=[{"drug_name": "合成薬A", "dose": "1回1錠", "days": 14}])
    reissue = _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular",
                  lines=[{"drug_name": "合成薬A", "dose": "1回2錠", "days": 14}])
    info = copying.review(db, reissue["prescription_id"], "diff")
    assert info["previous"]["prescription_id"] == morning["prescription_id"]
    assert info["comparison_state"] == "ok"
    text = copying.copy_text(db, reissue["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成薬A" in text
    # voiding the morning prescription leaves no partner at all: the reissue reads as a first, never noise
    morning_now = prescriptions.prescription(db, morning["prescription_id"])
    prescriptions.void(db, morning["prescription_id"], "duplicate", "", expected_version=morning_now["version"], actor=actor)
    info = copying.review(db, reissue["prescription_id"], "diff")
    assert info["previous"] is None and info["comparison_state"] == "first"


def test_first_prescription_and_first_of_a_source_read_differently(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    first = _rx(db, patient, actor, "2026-09-01", institution="合成Bクリニック", kind="regular")
    info = copying.review(db, first["prescription_id"], "diff")
    assert info["comparison_state"] == "first" and info["unchosen"] is None
    text = copying.copy_text(db, first["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる前回の処方はありません" in text
    # a new source's first prescription is not the patient's first: say why instead of comparing across
    newer = _rx(db, patient, actor, "2026-10-01", institution="合成A院", kind="regular")
    info = copying.review(db, newer["prescription_id"], "diff")
    assert info["comparison_state"] == "no_same_source"
    assert info["unchosen"]["prescription_id"] == first["prescription_id"]


def test_unlinked_prescriptions_cannot_verify_their_source(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _rx(db, patient, actor, "2026-09-01", institution="合成Bクリニック", kind="regular")
    unlinked = _rx(db, patient, actor, "2026-10-01", institution="", kind="regular")
    assert unlinked["source_id"] is None
    info = copying.review(db, unlinked["prescription_id"], "diff")
    assert info["previous"] is None and info["comparison_state"] == "unlinked"
    text = copying.copy_text(db, unlinked["prescription_id"], "diff", actor=actor)["text"]
    assert "処方元が記録されていないため" in text and "記載なし" not in text


def test_temporary_prescriptions_are_neither_partner_nor_compared(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    regular1 = _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular",
                   lines=[{"drug_name": "合成薬A", "dose": "1回1錠", "days": 14}])
    _rx(db, patient, actor, "2026-10-01", institution="合成A院", kind="temporary",
        lines=[{"drug_name": "合成頓服薬", "days": 3}])
    regular2 = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
                   lines=[{"drug_name": "合成薬A", "dose": "1回2錠", "days": 14}])
    # the temporary in between is skipped: regular2 compares against regular1
    info = copying.review(db, regular2["prescription_id"], "diff")
    assert info["previous"]["prescription_id"] == regular1["prescription_id"]
    # a temporary prescription itself is not compared against the regular course
    temp = prescriptions.effective_for_patient(db, patient)[1]
    assert temp["prescription_kind"] == "temporary"
    info = copying.review(db, temp["prescription_id"], "diff")
    assert info["previous"] is None and info["comparison_state"] == "temporary"
    text = copying.copy_text(db, temp["prescription_id"], "diff", actor=actor)["text"]
    assert "臨時の処方は" in text and "記載なし" not in text


def test_unknown_kind_shrinkage_carries_the_wrong_partner_caution(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    many = [{"drug_name": f"合成薬{mark}", "dose": "1回1錠", "days": 14} for mark in "ABC"]
    _rx(db, patient, actor, "2026-09-01", institution="合成A院", lines=many)  # kind unknown
    current = _rx(db, patient, actor, "2026-11-01", institution="合成A院",
                  lines=[{"drug_name": "合成薬A", "dose": "1回1錠", "days": 14}])
    text = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる相手が違うためかもしれません" in text
    # when both kinds are filled in, the same diff carries no caution
    regular_prev = _rx(db, patient, actor, "2026-11-20", institution="合成A院", kind="regular", lines=many)
    regular_now = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                      lines=[{"drug_name": "合成薬A", "dose": "1回1錠", "days": 14}])
    assert copying.review(db, regular_now["prescription_id"], "diff")["previous"]["prescription_id"] == regular_prev["prescription_id"]
    text = copying.copy_text(db, regular_now["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる相手が違うためかもしれません" not in text


def test_reordered_identical_lines_are_no_difference(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    pair = [{"drug_name": "合成薬A", "dose": "1回1錠", "usage": "朝食後", "days": 14},
            {"drug_name": "合成薬A", "dose": "1回2錠", "usage": "夕食後", "days": 14}]
    _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular", lines=pair)
    reordered = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular", lines=list(reversed(pair)))
    text = copying.copy_text(db, reordered["prescription_id"], "diff", actor=actor)["text"]
    assert "前回から変わりはありません" in text
    # one real change among reordered duplicates is a single accurate change line, not noise
    changed = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                  lines=[{"drug_name": "合成薬A", "dose": "1回2錠", "usage": "夕食後", "days": 14},
                         {"drug_name": "合成薬A", "dose": "1回3錠", "usage": "朝食後", "days": 14}])
    text = copying.copy_text(db, changed["prescription_id"], "diff", actor=actor)["text"]
    assert text.count("変更 合成薬A") == 1 and "用量 1回1錠 → 1回3錠" in text
    assert "追加" not in text and "記載なし" not in text


def test_the_three_formats_are_fixed_and_repeatable(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    previous = _rx(db, patient, actor, "2026-10-01")
    current = _rx(db, patient, actor, "2026-11-01",
                  lines=[{"drug_name": "合成錠A", "dose": "1回2錠", "usage": "1日3回 朝昼夕食後", "days": 14},
                         {"drug_name": "合成錠B", "days": 7}])
    full = copying.copy_text(db, current["prescription_id"], "full", actor=actor)["text"]
    assert full == copying.copy_text(db, current["prescription_id"], "full", actor=actor)["text"]  # same every time
    assert "処方日 2026-11-01" in full and "合成病院" in full
    assert "合成錠A 1回1錠" not in full  # the new dose is in, the old is not
    assert "合成錠A 1回2錠 1日3回 朝昼夕食後 14日分" in full and "合成錠B 7日分" in full
    assert full.startswith("患者名 合成 花子\n")  # the copy says whose it is (#684 decision)
    diff = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成錠A" in diff and "1回1錠 → 1回2錠" in diff
    assert "追加 合成錠B" in diff
    first = copying.copy_text(db, previous["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる前回の処方はありません" in first
    line = copying.copy_text(db, current["prescription_id"], "line", position=2, actor=actor)["text"]
    assert line == "患者名 合成 花子\n合成錠B 7日分"
    # the output record carries ids, format, actor and time — never the text
    events = db.execute("SELECT * FROM output_events WHERE report='pharmacy.prescription.copy-text'").fetchall()
    assert len(events) == 5
    assert events[0]["fieldset"] in ("full", "diff", "line") and events[0]["actor_staff_id"] == actor
    assert full not in events[0]["scope_json"]


def test_voided_prescriptions_say_so_and_copies_dont_change_records(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    prescriptions.void(db, rx["prescription_id"], "wrong_patient", "別の患者", expected_version=1, actor=actor)
    after = prescriptions.prescription(db, rx["prescription_id"])
    text = copying.copy_text(db, rx["prescription_id"], "full", actor=actor)["text"]
    assert text.startswith("患者名 ") and "\n取消し済み（患者の取り違え）" in text
    # copying never moves the record
    assert prescriptions.prescription(db, rx["prescription_id"])["version"] == after["version"]
    with pytest.raises(RuntimeError):
        copying.copy_text_tx(db, rx["prescription_id"], "full", actor=actor)
    with pytest.raises(records.InvalidFields):
        copying.copy_text(db, rx["prescription_id"], "unknown", actor=actor)


def test_drafts_from_any_row_and_never_across_patients(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    other = _patient(db, actor, "合成 次郎")
    rx = _rx(db, patient, actor)
    # a draft inside the same patient carries the source id
    draft = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-25", "copied_from": rx["prescription_id"],
                                      "lines": [{"drug_name": "合成錠A"}]}, actor=actor)
    assert draft["copied_from"] == rx["prescription_id"]
    # never across patients, whatever the source's state (#1084: a wrong-patient void is entered again)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, {"patient_id": other, "issued_on": "2026-11-25", "copied_from": rx["prescription_id"],
                                  "lines": [{"drug_name": "合成錠A"}]}, actor=actor)
    prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, {"patient_id": other, "issued_on": "2026-11-25", "copied_from": rx["prescription_id"],
                                  "lines": [{"drug_name": "合成錠A"}]}, actor=actor)
    # restore then void as wrong_patient: the gate stays shut
    current = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.restore(db, rx["prescription_id"], "間違いだった", expected_version=current["version"], actor=actor)
    current = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.void(db, rx["prescription_id"], "wrong_patient", "別の患者に入れた", expected_version=current["version"], actor=actor)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, {"patient_id": other, "issued_on": "2026-11-25", "copied_from": rx["prescription_id"],
                                  "lines": [{"drug_name": "合成錠A"}]}, actor=actor)
    assert not prescriptions.for_patient(db, other)


def test_lines_of_the_same_drug_stay_apart(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _rx(db, patient, actor, "2026-10-01",
        lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14},
               {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "夕食後", "days": 14}])
    current = _rx(db, patient, actor, "2026-11-01",
                  lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14},
                         {"drug_name": "合成錠A", "dose": "1回2錠", "usage": "夕食後", "days": 14},
                         {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "夕食後", "days": 14}])
    diff = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    # the two carried-over lines pair exactly regardless of position; the one new line is the difference
    assert "追加 合成錠A 1回2錠 夕食後 14日分" in diff
    assert "変更" not in diff and "記載なし" not in diff
    # identical lines are each addressable by position; an out-of-range position is not found
    assert copying.line_text(current, 3) == "合成錠A 1回1錠 夕食後 14日分"
    with pytest.raises(ValueError, match="not_found"):
        copying.line_text(current, 4)


def _line(name, dose="1回1錠", usage="朝食後", days=14, code=None, system=None):
    line = {"drug_name": name, "dose": dose, "usage": usage, "days": days}
    if code:
        line["drug_code"], line["code_system"] = code, system or "mhlw_medicine"
    return line


def test_strength_and_form_changes_pair_as_changes_not_stop_and_add():
    # 規格の変更: the base of the surface is the same, the strength differs — never 中止+追加 (#630)
    rows = copying.compare_lines([_line("合成A錠2mg")], [_line("合成A錠4mg")])
    assert rows == ["変更 合成A錠2mg → 合成A錠4mg（規格の変更）"]
    # a form-only difference reads as a form change
    rows = copying.compare_lines([_line("合成A錠2mg")], [_line("合成Aカプセル2mg")])
    assert len(rows) == 1 and rows[0].startswith("変更 合成A錠2mg → 合成Aカプセル2mg（剤形の変更")
    # field differences ride along in the same line
    rows = copying.compare_lines([_line("合成A錠2mg")], [_line("合成A錠4mg", days=7)])
    assert rows == ["変更 合成A錠2mg → 合成A錠4mg（規格の変更、日数 14 → 7）"]
    # the fold stage pairs the right row first: a strength variant never steals a fold-identical partner
    rows = copying.compare_lines(
        [_line("合成A錠2mg"), _line("合成A錠4mg", usage="夕食後")],
        [_line("合成A錠4mg", usage="夕食後")])
    assert rows == ["今回の処方に記載なし 合成A錠2mg 1回1錠 朝食後 14日分"], rows


def test_brand_change_pairs_by_generic_name_only_with_a_working_dictionary():
    # 銘柄の変更: different product names and codes, same generic in the approved dictionary (#630)
    generics = {"111111": "ごうせいそちーむ", "222222": "ごうせいそちーむ"}
    rows = copying.compare_lines(
        [_line("先発錠X10mg", code="111111")],
        [_line("後発錠Y10mg", code="222222")],
        generics=generics.get)
    assert rows == ["変更 先発錠X10mg → 後発錠Y10mg（銘柄の変更）"], rows
    # without the dictionary the text stages alone cannot see a brand change: it reads as stop+add
    rows = copying.compare_lines(
        [_line("先発錠X10mg", code="111111")],
        [_line("後発錠Y10mg", code="222222")])
    assert rows == ["追加 後発錠Y10mg 1回1錠 朝食後 14日分", "今回の処方に記載なし 先発錠X10mg 1回1錠 朝食後 14日分"], rows
    # different generic names never pair
    other = {"111111": "ごうせいそちーむ", "222222": "べつのせいぶん"}
    rows = copying.compare_lines(
        [_line("先発錠X10mg", code="111111")],
        [_line("後発錠Y10mg", code="222222")],
        generics=other.get)
    assert rows[0].startswith("追加") and rows[1].startswith("今回の処方に記載なし"), rows
    # the dictionary is the mhlw master: a code of another system is opaque to it, however the strings overlap
    rows = copying.compare_lines(
        [_line("先発錠X10mg", code="111111", system="receipt")],
        [_line("後発錠Y10mg", code="222222")],
        generics=generics.get)
    assert rows[0].startswith("追加") and rows[1].startswith("今回の処方に記載なし"), rows


def test_code_and_fold_stages_pair_spelling_variants():
    # the same official code pairs even when the recorded spelling moved
    rows = copying.compare_lines(
        [_line("合成A錠 2mg", code="111111")],
        [_line("合成A錠2mg", code="111111")])
    assert rows == [], rows
    # cosmetic respelling without codes pairs at the fold stage and stays silent
    rows = copying.compare_lines([_line("合成A錠－2mg")], [_line("合成A錠-2mg")])
    assert rows == [], rows
    # a code pair with a real dose change reports the change once, with no add/remove noise
    rows = copying.compare_lines(
        [_line("合成A錠 2mg", dose="1回1錠", code="111111")],
        [_line("合成A錠2mg", dose="1回2錠", code="111111")])
    assert rows == ["変更 合成A錠2mg（用量 1回1錠 → 1回2錠）"], rows


def test_same_day_strength_mix_reorders_without_false_differences(db):
    # 同日・別規格・同名複数行の順序変更で偽差分を出さない（#630 完了条件）
    actor = _staff(db)
    patient = _patient(db, actor)
    pair = [_line("合成A錠2mg", usage="朝食後"), _line("合成A錠4mg", usage="夕食後")]
    _rx(db, patient, actor, "2026-10-01", institution="合成A院", kind="regular", lines=pair)
    reordered = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular", lines=list(reversed(pair)))
    text = copying.copy_text(db, reordered["prescription_id"], "diff", actor=actor)["text"]
    assert "前回から変わりはありません" in text
    # one strength step among them is one accurate change line
    stepped = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                  lines=[_line("合成A錠2mg", usage="朝食後"), _line("合成A錠8mg", usage="夕食後")])
    text = copying.copy_text(db, stepped["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成A錠4mg → 合成A錠8mg（規格の変更）" in text, text
    assert "追加" not in text and "記載なし" not in text

def test_comparison_preview_pairs_like_the_saved_comparison_and_writes_nothing(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    older = _rx(db, patient, actor, "2026-10-31",
                lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}])
    current = _rx(db, patient, actor, "2026-11-20",
                  lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}])

    def preview(values):
        return pharmacy_api.write(db, "comparison.preview", values, actor=None, registry=REGISTRY)

    fresh = _patient(db, actor, "合成 太郎")
    other = _patient(db, actor, "合成 次郎")
    stray = _rx(db, other, actor, "2026-11-01")
    other_source = _rx(db, patient, actor, "2026-11-10", institution="合成 分院")
    before = db.total_changes
    # A new prescription pairs with the newest of the source being entered — the pairing the
    # saved comparison will use — never with a different hospital's prescription.
    result = preview({"patient": str(patient), "institution": "合成病院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14},
        {"drug_name": "合成薬B", "dose": "1回2錠", "usage": "朝食後", "days": 14}]})
    assert result["basis"]["prescription_id"] == current["prescription_id"]
    assert result["basis"]["institution"] == "合成病院"
    assert any(row.startswith("追加") and "合成薬B" in row for row in result["rows"])
    # The partner is named even when nothing differs: the comparison is never silent.
    same = preview({"patient": str(patient), "institution": "合成病院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert same["rows"] == [] and same["basis"]["prescription_id"] == current["prescription_id"]
    # A different hospital being entered has no partner here — cross-source is never silent noise.
    cross = preview({"patient": str(patient), "institution": "合成 別の医院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert cross["basis"] is None and cross["rows"] == []
    # No institution entered at all pairs nothing either: the screen asks for the source first.
    unpaired = preview({"patient": str(patient), "lines": [{"drug_name": "合成錠A", "days": 7}]})
    assert unpaired["basis"] is None and unpaired["rows"] == []
    # The pairing follows the entered date: a backdated entry compares with what came before it.
    backdated = preview({"patient": str(patient), "institution": "合成病院", "issued_on": "2026-11-01", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert backdated["basis"]["prescription_id"] == older["prescription_id"]
    # A prescription being edited pairs with its own comparison partner, not with itself. The form
    # sends the entered spelling, pre-filled with the recorded one.
    edited = preview({"patient": str(patient), "exclude": str(current["prescription_id"]),
                      "institution": "合成病院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert edited["basis"]["prescription_id"] == older["prescription_id"]
    # The pairing follows the entered spelling while editing: reassigning the prescription to another
    # hospital pairs with that hospital's course, exactly as the save will.
    reassigned = preview({"patient": str(patient), "exclude": str(current["prescription_id"]),
                          "institution": "合成 分院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert reassigned["basis"]["prescription_id"] == other_source["prescription_id"]
    # A spelling no record has yet pairs nothing: the save would create the source, so nothing earlier shares it.
    unknown = preview({"patient": str(patient), "exclude": str(current["prescription_id"]),
                       "institution": "合成 新しい医院", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert unknown["basis"] is None
    # Same-day rows pair: a save sorts after every same-day row, so the day itself is not excluded.
    same_day = preview({"patient": str(patient), "institution": "合成病院", "issued_on": "2026-11-20", "lines": [
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert same_day["basis"]["prescription_id"] == current["prescription_id"]
    # A patient without prescriptions has no partner, and the answer says so.
    empty = preview({"patient": str(fresh), "institution": "合成病院", "lines": [{"drug_name": "合成錠A", "days": 7}]})
    assert empty["basis"] is None and empty["rows"] == []
    # Empty placeholder rows are not content; the save schema guards every other row.
    blank = preview({"patient": str(patient), "institution": "合成病院", "lines": [
        {"drug_name": "", "dose": "", "usage": "", "days": "", "comment": ""},
        {"drug_name": "合成錠A", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後", "days": 14}]})
    assert blank["rows"] == []
    with pytest.raises(records.InvalidFields):
        preview({"patient": str(patient), "lines": [{"drug_name": "X" * 101}]})
    with pytest.raises(records.InvalidFields):
        preview({"patient": str(patient), "lines": [{"drug_name": "合成錠A", "days": "abc"}]})
    with pytest.raises(records.InvalidFields):
        preview({"patient": str(patient), "lines": "not-a-list"})
    # An edited prescription of another patient is not found here.
    with pytest.raises(ValueError):
        preview({"patient": str(patient), "exclude": str(stray["prescription_id"]), "lines": []})
    assert before == db.total_changes

def test_comparison_preview_follows_the_entered_kind(db):
    # 入力中の区分が比較を決める: 臨時は比べず、保存後の答えと同じ状態が返る
    actor = _staff(db)
    patient = _patient(db, actor)
    _rx(db, patient, actor, "2026-10-31",
        lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14}])
    current = _rx(db, patient, actor, "2026-11-20",
                  lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14}])

    def preview(values):
        return pharmacy_api.write(db, "comparison.preview", values, actor=None, registry=REGISTRY)

    lines = [{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14}]
    # a temporary entry never compares — the answer the save would give, before anything is stored
    temporary = preview({"patient": str(patient), "institution": "合成病院",
                         "prescription_kind": "temporary", "lines": lines})
    assert temporary["basis"] is None and temporary["rows"] == [] and temporary["state"] == "temporary"
    # a regular entry of the same source pairs as before
    regular = preview({"patient": str(patient), "institution": "合成病院",
                       "prescription_kind": "regular", "lines": lines})
    assert regular["basis"]["prescription_id"] == current["prescription_id"]
    # editing: the entered kind replaces the saved one — a regular prescription switched to temporary
    # stops comparing, exactly as its save will
    switched = preview({"patient": str(patient), "exclude": str(current["prescription_id"]),
                        "institution": "合成病院", "prescription_kind": "temporary", "lines": lines})
    assert switched["basis"] is None and switched["state"] == "temporary"
    # unsent kind keeps the record's own: the answer for a regular record pairs normally
    kept = preview({"patient": str(patient), "exclude": str(current["prescription_id"]),
                    "institution": "合成病院", "lines": lines})
    assert kept["basis"] is not None and kept["state"] == "ok"
    with pytest.raises(records.InvalidFields):
        preview({"patient": str(patient), "institution": "合成病院", "prescription_kind": "odd", "lines": lines})


def test_comparison_preview_never_pairs_unlinked_rows(db):
    # 未リンクの旧処方は比較元にしない——保存後の比較が使わない相手を保存前に約束しない
    actor = _staff(db)
    patient = _patient(db, actor)
    legacy = _rx(db, patient, actor, "2026-10-31",
                 lines=[{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14}])
    db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id=?",
               (legacy["prescription_id"],))

    def preview(values):
        return pharmacy_api.write(db, "comparison.preview", values, actor=None, registry=REGISTRY)

    lines = [{"drug_name": "合成錠A", "dose": "1回1錠", "usage": "朝食後", "days": 14}]
    result = preview({"patient": str(patient), "institution": "合成病院", "lines": lines})
    assert result["basis"] is None and result["rows"] == [], "an unlinked past never pairs — the save compares inside the source only"
    # once the office's backfill links the row, the same spelling pairs again
    import pharmacy_sources
    pharmacy_sources.backfill(db, actor=actor)
    linked = preview({"patient": str(patient), "institution": "合成病院", "lines": lines})
    assert linked["basis"]["prescription_id"] == legacy["prescription_id"]


def test_group_keys_never_collide_across_delimiter_spellings():
    # 区切りを含む表記でも系列キーは別の組を区別する
    import pharmacy_sources
    assert pharmacy_sources.group_key(None, "合成A|B院", "内科") != pharmacy_sources.group_key(None, "合成A院", "B|内科")
    assert pharmacy_sources.group_key(None, "合成医院", "内科") == pharmacy_sources.group_key(None, "合成医院", "内科")

