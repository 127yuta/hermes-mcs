"""Copying prescriptions: fixed-format text with its output record, drafts from eligible rows of the same patient only."""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
from rx_testkit import line as rx_line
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
                                     "lines": lines or [rx_line("合成錠A", amount="3", single="1", per_day=3,
                                                               usage="1日3回 朝昼夕食後", days=14)]},
                                actor=actor)


def test_copy_review_checks_patient_selected_line_and_comparison_before_recording(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    older = _rx(db, patient, actor, "2026-10-31")
    rx = _rx(db, patient, actor, lines=[rx_line("合成薬A", days=7), rx_line("合成薬A", 2, usage="夕", days=7)])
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
    assert output("line", single, 2) == "患者名 合成 花子\n合成薬A［2行目］ 1日量 1錠 内服 夕 7日分"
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
    assert text.startswith("患者名 合成 変更\n取消し済み（") and text.endswith("\n合成薬A［2行目］ 1日量 1錠 内服 夕 7日分")


def test_draft_rejects_changes_to_reviewed_source_or_recipient(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    target = _patient(db, actor, "合成 花子")
    rx = _rx(db, patient, actor)
    original = prescriptions.void(db, rx["prescription_id"], "wrong_patient", "", expected_version=rx["version"], actor=actor)
    recipient = records.get(db, "patient", target)
    args = {"values": {"patient_id": target, "issued_on": "2026-11-30", "copied_from": rx["prescription_id"],
                       "prep_groups": [], "mixes": [], "lines": [rx_line("合成薬A", days=7)]},
            "expected_source_version": original["version"], "expected_patient_version": recipient["version"]}
    for change in ({"expected_source_version": rx["version"]}, {"expected_patient_version": 0}):
        with pytest.raises(homecare_store.Conflict):
            pharmacy_api.write(db, "prescription.create", args | change, actor=actor, registry=REGISTRY)
    assert not prescriptions.for_patient(db, target)
    # even a prescription voided as given to the wrong patient is entered again, never copied across (#1084)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        pharmacy_api.write(db, "prescription.create", args, actor=actor, registry=REGISTRY)
    assert not prescriptions.for_patient(db, target)


def test_wrong_patient_void_cannot_be_reused_for_the_patient_it_was_misfiled_under(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    key = rx["prescription_id"]
    voided = prescriptions.void(db, key, "wrong_patient", "", expected_version=rx["version"], actor=actor)
    values = {"patient_id": patient, "issued_on": "2026-11-25", "prescription_kind": "temporary",
              "copied_from": key,
              "prep_groups": [], "mixes": [], "lines": [rx_line("合成錠A", days=7, per_day=1)]}

    def write(op, **review):
        return pharmacy_api.write(db, op, {"values": values, **review}, actor=actor, registry=REGISTRY)

    for op in ("prescription.preview", "prescription.create"):
        with pytest.raises(homecare_store.Conflict):
            write(op, expected_source_version=rx["version"])
        for review in ({}, {"expected_source_version": voided["version"]}):
            with pytest.raises(ValueError, match="copy_not_allowed"):
                write(op, **review)
    assert prescriptions.for_patient(db, patient) == [voided]
    # A corrected cancellation restores eligibility, but the stale version still cannot be used.
    restored = prescriptions.restore(db, key, "取消しの訂正", expected_version=voided["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict):
        write("prescription.create", expected_source_version=voided["version"])
    assert write("prescription.preview", expected_source_version=restored["version"])["lines"]
    assert write("prescription.create", expected_source_version=restored["version"])["record"]["copied_from"] == key


@pytest.mark.parametrize("reason", ["duplicate", "entry_error", "reissued", "other"])
def test_other_void_reasons_still_allow_same_patient_drafts(db, reason):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    key = rx["prescription_id"]
    voided = prescriptions.void(db, key, reason, "合成の理由", expected_version=rx["version"], actor=actor)
    values = {"patient_id": patient, "issued_on": "2026-11-25", "copied_from": key,
              "prep_groups": [], "mixes": [], "lines": [rx_line("合成錠A", days=7, per_day=1)]}
    assert prescriptions.draft(db, values)["lines"]
    assert prescriptions.create(db, values, actor=actor, expected_source_version=voided["version"])["copied_from"] == key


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
             lines=[rx_line("合成薬A", amount="1", single="1", days=14)])
    b1 = _rx(db, patient, actor, "2026-10-01", institution="合成Bクリニック", kind="regular",
             lines=[rx_line("合成薬B", amount="1", single="1", days=7)])
    a2 = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
             lines=[rx_line("合成薬A", amount="2", single="2", days=14)])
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
                  lines=[rx_line("合成薬A", amount="1", single="1", days=14)])
    reissue = _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular",
                  lines=[rx_line("合成薬A", amount="2", single="2", days=14)])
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
                   lines=[rx_line("合成薬A", amount="1", single="1", days=14)])
    _rx(db, patient, actor, "2026-10-01", institution="合成A院", kind="temporary",
        lines=[rx_line("合成頓服薬", form="2", times=3)])
    regular2 = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
                   lines=[rx_line("合成薬A", amount="2", single="2", days=14)])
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
    many = [rx_line(f"合成薬{mark}", single="1", days=14, drug_code=f"69000000{i}") for i, mark in enumerate("ABC", 1)]
    _rx(db, patient, actor, "2026-09-01", institution="合成A院", lines=many)  # kind unknown
    current = _rx(db, patient, actor, "2026-11-01", institution="合成A院",
                  lines=[rx_line("合成薬A", amount="1", single="1", days=14)])
    text = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる相手が違うためかもしれません" in text
    caution = copying.timeline_events(db, patient)["items"][0]["comparison_caution"]
    assert caution and caution in text
    # when both kinds are filled in, the same diff carries no caution
    regular_prev = _rx(db, patient, actor, "2026-11-20", institution="合成A院", kind="regular", lines=many)
    regular_now = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                      lines=[rx_line("合成薬A", amount="1", single="1", days=14)])
    assert copying.review(db, regular_now["prescription_id"], "diff")["previous"]["prescription_id"] == regular_prev["prescription_id"]
    text = copying.copy_text(db, regular_now["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる相手が違うためかもしれません" not in text
    assert not copying.timeline_events(db, patient)["items"][0]["comparison_caution"]


def test_total_difference_survives_six_significant_digits():
    line = {"drug_name": "合成薬", "dose": "", "usage": "", "line_kind": "topical",
            "total_quantity": 1.000001, "total_unit": "g"}
    change, = copying.compare_lines([line], [{**line, "total_quantity": 1.000002}])
    assert "1.000001g" in change and "1.000002g" in change
    assert copying._line_text({**line, "total_quantity": 1e-7}).endswith("0.0000001g")
    assert copying._line_text({**line, "total_quantity": 10.0}).endswith("10g")


@pytest.mark.parametrize("quantity, shown", [
    (123456.5, "123456.5"), (1234567, "1234567"), (1234567.0, "1234567"), (998999999.99001, "998999999.99001"),
    (0.00001, "0.00001"), (1.5e-10, "0.00000000015"), (3, "3"), (0, "0"), (2.50, "2.5"), (10.0, "10"),
])
def test_copied_quantity_reads_as_the_number_that_was_entered(quantity, shown):
    """#1131: neither six significant digits nor an exponent may change the copied amount."""
    assert copying._quantity(quantity, "g") == f"{shown}g"


@pytest.mark.parametrize("amount, times, total", [
    ("999999.99999", 999, "998999999.99001"),  # the largest dose and count the entry accepts
    ("123456.5", 3, "370369.5"), ("0.00001", 3, "0.00003"),
])
def test_the_largest_and_smallest_entered_totals_are_copied_exactly(db, amount, times, total):
    actor = _staff(db)
    made = _rx(db, _patient(db, actor), actor, lines=[rx_line("合成頓用薬", form="2", amount=amount,
                                                                usage="合成疼痛時", times=times)])
    assert f"{times}回分（{total}錠）" in copying.full_text(made)


@pytest.mark.parametrize("amount", ["1234567", "0.000001"])
def test_a_dose_beyond_the_entry_digits_is_refused_before_any_copy(db, amount):
    actor = _staff(db)
    with pytest.raises(records.InvalidFields) as exc:
        _rx(db, _patient(db, actor), actor, lines=[rx_line("合成頓用薬", form="2", amount=amount,
                                                          usage="合成疼痛時", times=2)])
    assert "lines.1.dosage.amount" in exc.value.fields


def test_reordered_identical_lines_are_no_difference(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    pair = [rx_line("合成薬A", 1, amount="1", single="1", usage="朝食後", days=14),
            rx_line("合成薬A", 2, amount="2", single="2", usage="夕食後", days=14)]
    _rx(db, patient, actor, "2026-09-01", institution="合成A院", kind="regular", lines=pair)
    reordered = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
                    lines=[dict(pair[1], rp_no=1), dict(pair[0], rp_no=2)])
    text = copying.copy_text(db, reordered["prescription_id"], "diff", actor=actor)["text"]
    assert "前回から変わりはありません" in text
    # one real change among reordered duplicates is a single accurate change line, not noise
    changed = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                  lines=[rx_line("合成薬A", 1, amount="2", single="2", usage="夕食後", days=14),
                         rx_line("合成薬A", 2, amount="3", single="3", usage="朝食後", days=14)])
    text = copying.copy_text(db, changed["prescription_id"], "diff", actor=actor)["text"]
    assert text.count("変更 合成薬A") == 1 and "1回量 1錠 → 3錠" in text
    assert "追加" not in text and "記載なし" not in text


def test_the_three_formats_are_fixed_and_repeatable(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    previous = _rx(db, patient, actor, "2026-10-01")
    current = _rx(db, patient, actor, "2026-11-01",
                  lines=[rx_line("合成錠A", amount="6", single="2", usage="1日3回 朝昼夕食後", per_day=3, days=14),
                         rx_line("合成錠B", 2, days=7, drug_code="690000002")])
    full = copying.copy_text(db, current["prescription_id"], "full", actor=actor)["text"]
    assert full == copying.copy_text(db, current["prescription_id"], "full", actor=actor)["text"]  # same every time
    assert "処方日 2026-11-01" in full and "合成病院" in full
    assert "合成錠A 1日量 3錠" not in full  # the new dose is in, the old is not
    assert "合成錠A 1日量 6錠 1回量 2錠／内服 1日3回 朝昼夕食後 14日分" in full and "合成錠B 1日量 1錠／内服 合成用法 7日分" in full
    assert full.startswith("患者名 合成 花子\n")  # the copy says whose it is (#684 decision)
    diff = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成錠A" in diff and "1回量 1錠 → 2錠" in diff and "1日量 3錠 → 6錠" in diff
    assert "追加 合成錠B" in diff
    first = copying.copy_text(db, previous["prescription_id"], "diff", actor=actor)["text"]
    assert "比べる前回の処方はありません" in first
    line = copying.copy_text(db, current["prescription_id"], "line", position=2, actor=actor)["text"]
    assert line == "患者名 合成 花子\n合成錠B 1日量 1錠 内服 合成用法 7日分"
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


def test_drafts_never_cross_patients(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    other = _patient(db, actor, "合成 次郎")
    rx = _rx(db, patient, actor)
    # a draft inside the same patient carries the source id
    values = {"issued_on": "2026-11-25", "copied_from": rx["prescription_id"], "prep_groups": [], "mixes": [],
              "lines": [rx_line("合成錠A", days=7, per_day=1)]}
    draft = prescriptions.create(db, dict(values, patient_id=patient), actor=actor)
    assert draft["copied_from"] == rx["prescription_id"]
    # never across patients, whatever the source's state (#1084: a wrong-patient void is entered again)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, dict(values, patient_id=other), actor=actor)
    prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, dict(values, patient_id=other), actor=actor)
    # restore then void as wrong_patient: the gate stays shut
    current = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.restore(db, rx["prescription_id"], "間違いだった", expected_version=current["version"], actor=actor)
    current = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.void(db, rx["prescription_id"], "wrong_patient", "別の患者に入れた", expected_version=current["version"], actor=actor)
    with pytest.raises(ValueError, match="copy_not_allowed"):
        prescriptions.create(db, dict(values, patient_id=other), actor=actor)
    assert not prescriptions.for_patient(db, other)


def test_lines_of_the_same_drug_stay_apart(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _rx(db, patient, actor, "2026-10-01",
        lines=[rx_line("合成錠A", 1, amount="1", single="1", usage="朝食後", days=14),
               rx_line("合成錠A", 2, amount="1", single="1", usage="夕食後", days=14)])
    current = _rx(db, patient, actor, "2026-11-01",
                  lines=[rx_line("合成錠A", 1, amount="1", single="1", usage="朝食後", days=14),
                         rx_line("合成錠A", 2, amount="2", single="2", usage="夕食後", days=14),
                         rx_line("合成錠A", 3, amount="1", single="1", usage="夕食後", days=14)])
    diff = copying.copy_text(db, current["prescription_id"], "diff", actor=actor)["text"]
    # the two carried-over lines pair exactly regardless of position; the one new line is the difference
    assert "追加 合成錠A 1日量・1回量 2錠 内服 夕食後 14日分" in diff
    assert "変更" not in diff and "記載なし" not in diff
    # identical lines are each addressable by position; an out-of-range position is not found
    assert copying.line_text(current, 3) == "合成錠A［3行目］ 1日量・1回量 1錠 内服 夕食後 14日分"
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


def test_drug_number_groups_survive_comparison_and_duplicate_labels():
    split = _line("合成薬1 2mg", code="111111")
    wide = _line("合成薬１　 ２ｍｇ", code="111111")
    joined = _line("合成薬12mg", code="111111")
    assert copying.compare_lines([split], [wide]) == []
    assert copying.compare_lines([split], [joined]) == ["変更 合成薬1 2mg → 合成薬12mg"]
    assert copying.compare_lines([split, joined], [joined, wide]) == []
    labeled = copying._number_duplicates([split, joined, wide])
    assert [line["drug_name"] for line in labeled] == [
        "合成薬1 2mg［1行目］", "合成薬12mg", "合成薬１　 ２ｍｇ［3行目］"]


def test_same_name_with_a_different_product_code_is_not_unchanged():
    a = _line("合成液", code="900000001")
    b = _line("合成液", code="900000002")
    assert copying.compare_lines([a], [b]) == ["変更 合成液（薬品の変更）"]
    # A code absent on one side or from an unrelated system does not establish a product change.
    free = _line("合成液")
    assert copying.compare_lines([a], [free]) == []
    assert copying.compare_lines([free], [a]) == []
    assert copying.compare_lines([a], [{**b, "code_system": "receipt"}]) == []
    assert copying.compare_lines([free, a], [a, b]) == []
    for pair, position in (([free, b], 2), ([b, free], 1)):
        assert copying.compare_lines([free, a], pair) == [f"変更 合成液［今回{position}行目］（薬品の変更）"]
    assert copying.compare_lines([a, b], [b, a]) == []
    assert copying.compare_lines([a, b], [b]) == ["今回の処方に記載なし 合成液［前回1行目・同名の別薬品］ 1回1錠 朝食後 14日分"]
    # Match by code even when two products with identical names exchange their usages.
    assert copying.compare_lines([a, {**b, "usage": "夕食後"}], [b, {**a, "usage": "夕食後"}]) == [
        "変更 合成液［今回1行目・同名の別薬品］（用法 夕食後 → 朝食後）",
        "変更 合成液［今回2行目・同名の別薬品］（用法 朝食後 → 夕食後）"]


@pytest.mark.parametrize("code", [None, "900000003"])
def test_reordered_doses_pair_before_and_after_cosmetic_spelling_changes(code):
    morning = _line("合成錠 5mg", code=code)
    evening = {**morning, "usage": "夕食後"}
    current = [{**line, "drug_name": "合成錠５ｍｇ"} for line in (evening, morning)]
    assert copying.compare_lines([morning, evening], current) == []
    current[1]["dose"] = "1回2錠"
    assert copying.compare_lines([morning, evening], current) == ["変更 合成錠５ｍｇ（用量 1回1錠 → 1回2錠）"]


def test_same_day_strength_mix_reorders_without_false_differences(db):
    # 同日・別規格・同名複数行の順序変更で偽差分を出さない（#630 完了条件）
    actor = _staff(db)
    patient = _patient(db, actor)
    pair = [rx_line("合成A錠2mg", usage="朝食後", days=14),
            rx_line("合成A錠4mg", 2, usage="夕食後", days=14, drug_code="690000002")]
    _rx(db, patient, actor, "2026-10-01", institution="合成A院", kind="regular", lines=pair)
    reordered = _rx(db, patient, actor, "2026-11-01", institution="合成A院", kind="regular",
                    lines=[dict(pair[1], rp_no=1), dict(pair[0], rp_no=2)])
    text = copying.copy_text(db, reordered["prescription_id"], "diff", actor=actor)["text"]
    assert "前回から変わりはありません" in text
    # one strength step among them is one accurate change line
    stepped = _rx(db, patient, actor, "2026-12-01", institution="合成A院", kind="regular",
                  lines=[rx_line("合成A錠2mg", usage="朝食後", days=14),
                         rx_line("合成A錠8mg", 2, usage="夕食後", days=14, drug_code="690000003")])
    text = copying.copy_text(db, stepped["prescription_id"], "diff", actor=actor)["text"]
    assert "変更 合成A錠4mg → 合成A錠8mg（規格の変更）" in text, text
    assert "追加" not in text and "記載なし" not in text

def test_group_keys_never_collide_across_delimiter_spellings():
    # 区切りを含む表記でも系列キーは別の組を区別する
    import pharmacy_sources
    assert pharmacy_sources.group_key(None, "合成A|B院", "内科") != pharmacy_sources.group_key(None, "合成A院", "B|内科")
    assert pharmacy_sources.group_key(None, "合成医院", "内科") == pharmacy_sources.group_key(None, "合成医院", "内科")


def test_copy_keeps_structured_dosing_and_legacy_marks_separate_from_notes(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    line = rx_line("合成錠", days=14, usage_read="manual", per_day=1, interval_days=2, comment="合成コメント")
    rx = _rx(db, patient, actor, lines=[dict(line, rp_no=1, timings=["morning"], one_pack=True),
                                        dict(line, rp_no=2, timings=["evening"], mixing=True)])
    full = copying.full_text(rx)
    for pos, timing, mark in [(1, "朝", "一包化"), (2, "夕", "混合")]:
        single = copying.line_text(rx, pos)
        details = f"服用時点 {timing}、1日1回、間隔 2日"
        for text in (single, full):
            assert details in text and "1日量 1錠" in text and mark in text and "合成コメント" not in text
        for added in (True, False):
            lines = [rx["lines"][pos - 1]]
            diff = copying.compare_lines([], lines) if added else copying.compare_lines(lines, [])
            assert details in diff[0] and "1日量 1錠" in diff[0] and mark not in diff[0]
    assert "服用時点 夕" not in copying.line_text(rx, 1)
    assert "服用時点 朝" not in copying.line_text(rx, 2)


def test_copy_names_the_prepared_row_and_limits_single_line_scope(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    line = rx_line("合成錠", days=14)
    rx = prescriptions.create(db, {
        "patient_id": patient, "issued_on": "2026-12-15", "note": "処方メモ",
        "lines": [dict(line, rp_no=1, usage="朝食後", timings=["morning"]),
                  dict(line, rp_no=2, usage="夕食後", pack_exclusion="moisture"),
                  rx_line("合成軟膏A", 3, form="3", unit="g", mix_no=1, usage="塗布", drug_code="690000002"),
                  rx_line("合成軟膏B", 3, form="3", unit="g", mix_no=1, usage="塗布", drug_code="690000003")],
        "prep_groups": [{"group_no": 1, "kind": "one_pack", "label": "合成包", "timings": ["morning"],
                         "positions": [1], "note": "調剤メモ"}],
        "mixes": [{"mix_no": 1, "rp_no": 3, "ratio_text": "2:1", "note": "混合メモ"}]}, actor=actor)
    full = copying.full_text(rx)
    assert "Rp1 合成錠［1行目］" in full and "Rp2 合成錠［2行目］" in full
    assert "一包化: 合成包(朝) 合成錠［1行目］ 調剤メモ" in full and "包外: 合成錠［2行目］（吸湿）" in full
    assert copying.line_text(rx, 1) == "合成錠［1行目］［一包化1(朝)］ 1日量 1錠 内服 朝食後 14日分"
    assert copying.line_text(rx, 2) == "合成錠［2行目］［包外］ 1日量 1錠 内服 夕食後 14日分"
    assert copying.line_text(rx, 3) == "合成軟膏A［混合1］ 総量 1g 外用 塗布"


def test_copy_review_rejects_a_changed_reason_for_no_comparison(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    key = _rx(db, patient, actor)["prescription_id"]
    review = copying.review(db, key, "diff")
    assert review["comparison_state"] == "first"
    _rx(db, patient, actor, "2026-10-10", institution="合成別病院")
    updated = copying.review(db, key, "diff")
    assert updated["comparison_state"] == "no_same_source"
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        copying.copy_text(db, key, "diff", actor=actor, expected_digest=review["digest"])
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 0
    assert "同じ処方元の前回の処方はありません" in copying.copy_text(
        db, key, "diff", actor=actor, expected_digest=updated["digest"])["text"]


def test_course_mix_uses_matched_members_in_ratio_order(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [dict(_line("合成薬", code=code), mix_no=1) for code in ("A", "B", "C", "D")]
    mix = {"mix_no": 1, "ratio_text": "1:2", "note": "合成指示"}
    old = {"lines": lines[:2] + [dict(line, mix_no=2) for line in lines[2:]],
           "mixes": [mix, dict(mix, mix_no=2)]}
    for field, value in (("ratio_text", "2:1"), ("note", "別指示")):
        updated = dict(old, mixes=[dict(mix, **{field: value}), old["mixes"][1]])
        change, = copying.compare_course(old, updated)
        assert f"{mix[field]} → {value}" in change and "合成薬" in change
    a, b, c, d = old["lines"]
    assert len(copying.compare_course(old, dict(old, lines=[b, a, c, d]))) == 2
    assert len(copying.compare_course(old, dict(old, lines=[a, dict(b, mix_no=2), dict(c, mix_no=1), d]))) == 4
    renumbered = [dict(row, mix_no=3 - row["mix_no"]) for row in (c, d, a, b)]
    assert copying.compare_course(old, dict(old, lines=renumbered)) == []


def test_timeline_events_are_source_comparable_date_events(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    first = _rx(db, patient, actor, "2026-11-06")
    second = _rx(db, patient, actor, "2026-11-20",
                 lines=[rx_line("合成錠A", amount="6", single="2", per_day=3,
                                usage="1日3回 朝昼夕食後", days=14)])
    page = copying.timeline_events(db, patient)
    assert (page["total"], page["truncated"], page["limit"]) == (2, False, 14)
    assert [row["prescription_id"] for row in page["items"]] == [second["prescription_id"], first["prescription_id"]]
    newest, oldest = page["items"]
    assert newest["kind"] == "prescription" and newest["time_precision"] == "day"
    assert isinstance(newest["order_ts"], float) and newest["issued_on"] == "2026-11-20"
    assert newest["comparison_state"] == "ok"
    assert newest["previous"]["prescription_id"] == first["prescription_id"]
    assert newest["differences"] == ["変更 合成錠A（1回量 1錠 → 2錠、1日量 3錠 → 6錠）"]
    assert newest["lines"] == [] and newest["body_line_count"] == 1
    assert oldest["comparison_state"] == "first" and oldest["lines"][0].startswith("Rp1 合成錠A ")
    with pytest.raises(ValueError, match="bad_request"):
        copying.timeline_events(db, patient, limit=0)


def _pack(members, **fields):
    """A synthetic one-pack group over 1-based line positions."""
    return {"group_no": 1, "kind": "one_pack", "label": "", "timings": [], "note": "",
            "positions": list(members), **fields}


def test_course_prep_groups_pair_by_members_never_by_numbers(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    one_pack = _pack([1, 2])
    crush = {"group_no": 2, "kind": "crush", "label": "", "timings": [], "note": "", "positions": [1]}
    old = {"lines": lines, "prep_groups": [one_pack, crush], "mixes": []}
    # Group numbers are local to one prescription: reordered numbering of the same groups is no difference.
    reordered = [dict(one_pack, group_no=2), dict(crush, group_no=1)]
    assert copying.compare_course(old, dict(old, prep_groups=reordered)) == []
    # A kind never pairs with another kind over the same members.
    rows = copying.compare_course(old, dict(old, prep_groups=[dict(one_pack, kind="crush"), crush]))
    assert len(rows) == 2 and any(row.startswith("前回の一包化") for row in rows)
    assert any(row.startswith("今回の粉砕") for row in rows)


def test_course_prep_group_attribute_changes_are_differences(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    old = {"lines": lines, "prep_groups": [_pack([1, 2], timings=["morning"], note="合成メモ")], "mixes": []}
    for field, value, text in (("timings", ["evening"], "服用時点 朝 → 夕"),
                               ("note", "差し替え", "指示 合成メモ → 差し替え"),
                               ("label", "合成包", "名前 （空） → 合成包")):
        updated = dict(old, prep_groups=[dict(old["prep_groups"][0], **{field: value})])
        change, = copying.compare_course(old, updated)
        assert text in change and "1行目 合成薬A" in change


def test_course_prep_group_membership_change_is_not_silent(monkeypatch):
    # The reviewer scenario of #1131: only the one-pack grouping changed — never 「変わりなし」.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B"), _line("合成薬C")]
    old = {"lines": lines, "prep_groups": [_pack([1, 2])], "mixes": []}
    rows = copying.compare_course(old, dict(old, prep_groups=[_pack([1, 2, 3])]))
    assert len(rows) == 2
    assert rows[0].startswith("前回の一包化1　1行目 合成薬A・2行目 合成薬B")
    assert rows[1].startswith("今回の一包化1　1行目 合成薬A・2行目 合成薬B・3行目 合成薬C")
    unchanged = dict(old, prep_groups=[_pack([1, 2])])
    assert copying.compare_course(old, unchanged) == []


def test_course_prep_group_added_and_removed(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    old = {"lines": lines, "prep_groups": [], "mixes": []}
    added, = copying.compare_course(old, dict(old, prep_groups=[_pack([1, 2], timings=["morning"], note="合成メモ")]))
    assert added == "今回の一包化1　1行目 合成薬A・2行目 合成薬B　服用時点 朝　指示 合成メモ"
    removed, = copying.compare_course(dict(old, prep_groups=[_pack([1], note="合成メモ")]), old)
    assert removed == "前回の一包化1　1行目 合成薬A　指示 合成メモ"


def test_course_prep_groups_follow_lines_when_positions_shift(monkeypatch):
    # A line inserted before the members shifts every position — the unchanged grouping must stay silent,
    # so the pairing has to follow the matched lines, never the positions.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    old = {"lines": [_line("合成薬A"), _line("合成薬B")], "prep_groups": [_pack([1, 2])], "mixes": []}
    new = {"lines": [_line("合成薬X"), _line("合成薬A"), _line("合成薬B")],
           "prep_groups": [_pack([2, 3])], "mixes": []}
    rows = copying.compare_course(old, new)
    assert not any("一包化" in row for row in rows)
    assert any("合成薬X" in row for row in rows)


def test_course_prep_group_member_replacement_never_invents_a_change(monkeypatch):
    # A member replaced by another drug: the keys differ, so removal + addition — never an attribute arrow.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    old = {"lines": [_line("合成薬A"), _line("合成薬B")], "prep_groups": [_pack([1, 2], timings=["morning"])],
           "mixes": []}
    new = {"lines": [_line("合成薬A"), _line("合成薬C")], "prep_groups": [_pack([1, 2], timings=["morning"])],
           "mixes": []}
    rows = copying.compare_course(old, new)
    assert any(row.startswith("前回の一包化") and "合成薬B" in row for row in rows)
    assert any(row.startswith("今回の一包化") and "合成薬C" in row for row in rows)
    assert not any("一包化" in row and "→" in row for row in rows)


def test_course_prep_groups_sharing_members_pair_conservatively(monkeypatch):
    # Two groups can share kind and members (a morning pack and an evening pack over the same lines).
    # They must not collapse into one another: removing or adding one surfaces exactly once.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    morning = _pack([1, 2], group_no=1, timings=["morning"])
    evening = _pack([1, 2], group_no=2, timings=["evening"])
    old = {"lines": lines, "prep_groups": [morning, evening], "mixes": []}
    assert copying.compare_course(old, dict(old, prep_groups=[dict(morning), dict(evening)])) == []
    rows = [row for row in copying.compare_course(old, dict(old, prep_groups=[dict(evening)])) if "一包化" in row]
    assert len(rows) == 1 and rows[0].startswith("前回の一包化1") and "服用時点 朝" in rows[0]
    rows = [row for row in copying.compare_course(dict(old, prep_groups=[dict(morning)]), old) if "一包化" in row]
    assert len(rows) == 1 and rows[0].startswith("今回の一包化2") and "服用時点 夕" in rows[0]


def test_course_prep_groups_exact_then_unique_remainder_pairs_as_a_change(monkeypatch):
    # Exact groups pair first; when exactly one group with the same kind+members remains on each side,
    # it is the same group with edited attributes — the arrow shows, never removal+addition.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    morning = _pack([1, 2], group_no=1, timings=["morning"])
    evening = _pack([1, 2], group_no=2, timings=["evening"])
    noon = _pack([1, 2], group_no=2, timings=["noon"])
    old = {"lines": lines, "prep_groups": [morning, evening], "mixes": []}
    rows = [row for row in copying.compare_course(old, dict(old, prep_groups=[dict(morning), noon])) if "一包化" in row]
    assert len(rows) == 1 and "服用時点 夕 → 昼" in rows[0], rows
    assert not any(row.startswith(("前回の", "今回の")) for row in rows)


def test_course_prep_groups_duplicated_keys_never_invent_arrows(monkeypatch):
    # Both sides keep two groups over the same members: no exact match, and the key is not unique —
    # the output is removals and additions, never a guessed attribute arrow.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    morning = _pack([1, 2], group_no=1, timings=["morning"])
    evening = _pack([1, 2], group_no=2, timings=["evening"])
    noted_morning = dict(morning, note="指示メモ")
    noted_evening = dict(evening, note="指示メモ")
    old = {"lines": lines, "prep_groups": [morning, evening], "mixes": []}
    rows = [row for row in copying.compare_course(old, dict(old, prep_groups=[noted_morning, noted_evening]))
            if "一包化" in row]
    assert len(rows) == 4 and not any("→" in row for row in rows), rows
    assert sum(row.startswith("前回の") for row in rows) == 2
    assert sum(row.startswith("今回の") for row in rows) == 2


def test_course_prep_group_heads_always_show_the_kind(monkeypatch):
    # A labeled group still reads as its kind: 一包化 → 粉砕 never collapses into two lookalike label lines.
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬B")]
    old = {"lines": lines, "prep_groups": [_pack([1, 2], label="合成包")], "mixes": []}
    rows = copying.compare_course(old, dict(old, prep_groups=[_pack([1, 2], kind="crush", group_no=2, label="合成包")]))
    removal, addition = [row for row in rows if "合成包" in row]
    assert removal.startswith("前回の一包化1［合成包］")
    assert addition.startswith("今回の粉砕2［合成包］")


def test_course_prep_groups_with_identical_twin_lines_are_never_settled(monkeypatch):
    # Two lines identical in every compared field pair interchangeably. When the line outside the
    # pack is the one removed, which twin remains is unknowable — the pack reads as uncertain,
    # never as a settled removal and addition (Devin Review on #1250).
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    lines = [_line("合成薬A"), _line("合成薬A")]
    old = {"lines": lines, "prep_groups": [_pack([2], timings=["morning"])], "mixes": []}
    new = {"lines": [_line("合成薬A")], "prep_groups": [_pack([1], timings=["morning"])], "mixes": []}
    rows = [row for row in copying.compare_course(old, new) if "一包化" in row]
    assert len(rows) == 2 and all("（対応未確定）" in row for row in rows), rows
    # Without twins the same shapes pair exactly: nothing is reported at all.
    distinct_old = {"lines": [_line("合成薬A"), _line("合成薬B"), _line("合成薬C")],
                    "prep_groups": [_pack([2], timings=["morning"])], "mixes": []}
    distinct_new = {"lines": [_line("合成薬B"), _line("合成薬C")],
                    "prep_groups": [_pack([1], timings=["morning"])], "mixes": []}
    rows = [row for row in copying.compare_course(distinct_old, distinct_new) if "一包化" in row]
    assert rows == [], rows


def test_prep_diff_groups_marks_uncertain_members():
    # A group whose member pairing is unresolved says so instead of reading as settled.
    rows = [_line("合成薬A"), _line("合成薬B")]
    entries = copying._prep_diff_groups(rows, [_pack([1, 2])], [0, 1], {1})
    assert entries[0]["head"].endswith("（対応未確定）")
    entries = copying._prep_diff_groups(rows, [_pack([1, 2])], [0, 1], set())
    assert "（対応未確定）" not in entries[0]["head"]


def test_copy_diff_text_reports_a_pack_only_change(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    lines = [dict(rx_line("合成錠A", days=14), rp_no=1), dict(rx_line("合成錠B", days=14), rp_no=1)]

    def create(issued_on, positions):
        return prescriptions.create(db, {"patient_id": patient, "issued_on": issued_on, "institution": "合成病院",
                                         "lines": [dict(line) for line in lines],
                                         "prep_groups": [{"group_no": 1, "kind": "one_pack", "label": "",
                                                          "timings": [], "note": "", "positions": positions}],
                                         "mixes": []}, actor=actor)

    create("2026-11-06", [1])
    second = create("2026-11-20", [1, 2])
    text = copying.copy_text(db, second["prescription_id"], "diff", actor=actor)["text"]
    assert "前回から変わりはありません" not in text
    assert "前回の一包化1　1行目 合成錠A" in text
    assert "今回の一包化1　1行目 合成錠A・2行目 合成錠B" in text
    same = create("2026-11-25", [1, 2])
    assert "前回から変わりはありません" in copying.copy_text(db, same["prescription_id"], "diff", actor=actor)["text"]
