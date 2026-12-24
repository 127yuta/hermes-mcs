"""文書種別・項目の共通契約（documents A02, #1100）の宣言検証と確定文書の読取り。完全合成。"""
import pytest

import homecare_document_contract as contract
from homecare_document_contract import Confirmation, Contract, ContractError, Field, Schema, Subject


def care_plan(version=1, generation="rule", fields=None):
    return Schema(
        kind="pharmacy.care_plan", version=version, generation=generation,
        fields=(
            Field("patient_name", "text"),
            Field("conditions", "multiline", required=False),
            Field("issued_on", "date"),
            Field("medications", "lines", required=False),
            Field("insurance_kind", "choice", required=False, choices=("medical", "care", "mixed")),
            Field("copay", "integer", required=False),
            Field("coverage_ratio", "number", required=False),
            Field("refrigerated", "boolean", required=False),
        ) if fields is None else fields,
        confirmation=Confirmation(qualification="pharmacy.pharmacist"),
    )


def reject(fn, code):
    with pytest.raises(ContractError) as err:
        fn()
    assert err.value.code == code, f"{err.value.code} != {code}"


# ---- 定義の拒否 ----

def test_duplicate_kind_version_is_refused():
    reject(lambda: Contract([care_plan(), care_plan()]), "duplicate_version")


def test_the_same_kind_may_hold_several_versions():
    c = Contract([care_plan(version=1), care_plan(version=2)])
    assert c.versions("pharmacy.care_plan") == [1, 2]


def test_duplicate_item_inside_a_schema_is_refused():
    fields = (Field("name", "text"), Field("name", "text"))
    reject(lambda: Contract([care_plan(fields=fields)]), "duplicate_item")


def test_invalid_field_type_is_refused():
    reject(lambda: Contract([care_plan(fields=(Field("x", "blob"),))]), "invalid_field_type")


def test_unknown_generation_method_is_refused():
    reject(lambda: Contract([care_plan(generation="magic")]), "unknown_generation")


def test_kind_without_a_namespace_is_refused():
    bad = Schema(kind="care_plan", version=1, generation="rule", fields=(Field("x", "text"),))
    reject(lambda: Contract([bad]), "invalid_document_kind")


def test_invalid_item_ids_and_versions_are_refused():
    reject(lambda: Contract([care_plan(fields=(Field("1st", "text"),))]), "invalid_item_id")
    reject(lambda: Contract([care_plan(version=0)]), "invalid_version")


def test_choice_without_choices_and_nonchoice_with_choices_are_refused():
    reject(lambda: Contract([care_plan(fields=(Field("x", "choice"),))]), "invalid_field")
    reject(lambda: Contract([care_plan(fields=(Field("x", "text", choices=("a",)),))]), "invalid_field")


def test_empty_fields_and_unknown_subject_kinds_are_refused():
    reject(lambda: Contract([care_plan(fields=())]), "invalid_schema")
    bad = Schema(kind="pharmacy.care_plan", version=1, generation="rule",
                 fields=(Field("x", "text"),), subjects=("planet",))
    reject(lambda: Contract([bad]), "unknown_subject_kind")


def test_confirmation_codes_must_be_namespaced():
    bad = care_plan()
    object.__setattr__(bad, "confirmation", Confirmation(qualification="pharmacist"))
    reject(lambda: Contract([bad]), "invalid_confirmation")


def test_a_version_cannot_be_changed_via_its_declaration_lists():
    choices, subjects = ["a", "b"], ["patient"]
    fields = [Field("kind", "choice", choices=choices)]
    schema = Schema("pharmacy.plan", 1, "manual", fields, subjects=subjects)
    c = Contract([schema])
    choices.clear()
    subjects.clear()
    fields.append(Field("new", "text"))
    assert schema.subjects == ("patient",)
    assert c.read_instance(schema.kind, 1, {"kind": "a"}) == {"kind": "a"}
    reject(lambda: c.read_instance(schema.kind, 1, {"kind": "a", "new": "x"}), "unknown_item")


def test_invalid_declaration_types_raise_contract_errors():
    for field in (Field("x", "choice", choices="abc"), Field("x", "choice", choices=(["a"],)),
                  Field("x", "text", required=0), Field("x", "text", max_length=True)):
        reject(lambda: Contract([care_plan(fields=(field,))]), "invalid_field")
    for item in (None, "x\n"):
        reject(lambda: Contract([care_plan(fields=(Field(item, "text"),))]), "invalid_item_id")
    reject(lambda: Contract([care_plan(fields=iter([Field("x", "text")]))]), "invalid_schema")
    reject(lambda: Contract([Schema(None, 1, "manual", ())]), "invalid_document_kind")
    reject(lambda: Contract([Schema("pharmacy.plan", 1, "manual", (Field("x", "text"),),
                                    confirmation=Confirmation(role=[]))]), "invalid_confirmation")


def test_a_label_or_group_must_be_one_short_line_of_text():
    for bad in ({"label": 1}, {"label": "合成\n名前"}, {"group": None}, {"group": "見" * 101}):
        reject(lambda: Contract([care_plan(fields=(Field("x", "text", **bad),))]), "invalid_field")
    assert Contract([care_plan(fields=(Field("x", "text", label="合成の名前", group="合成の見出し"),))])


def test_the_paper_layout_is_one_of_three_and_only_explicit_manual_or_candidate_items_stay_off_paper():
    assert Contract([care_plan(fields=(Field("x", "multiline", generation="llm_candidate", checks=("core.excerpt",),
                                            paper="none"),))])
    for bad in ({"paper": ""}, {"paper": "side"}, {"paper": None}, {"paper": "none"}, {"paper": "none", "generation": "rule"}):
        reject(lambda: Contract([care_plan(fields=(Field("x", "text", **bad),))]), "invalid_field")
    assert Contract([care_plan(fields=(Field("x", "text", paper="lead"), Field("y", "text", paper="none",
                                                                                generation="manual")))])


def test_the_form_lists_the_given_items_in_schema_order_with_their_method():
    schema = care_plan(fields=(Field("issued_on", "date", label="発行日"),
                               Field("kind", "choice", required=False, choices=("あり", "なし"), generation="manual",
                                     label="区分", group="合成の見出し"),
                               Field("memo", "multiline", max_length=80, generation="manual")))
    assert schema.form(("memo", "issued_on")) == [
        {"item": "issued_on", "label": "発行日", "group": "", "type": "date", "required": True, "choices": [],
         "max_length": 500, "method": "rule", "paper": "row", "qualification": ""},
        {"item": "memo", "label": "", "group": "", "type": "multiline", "required": True, "choices": [],
         "max_length": 80, "method": "manual", "paper": "row", "qualification": ""}]
    assert schema.form(("kind",))[0]["choices"] == ["あり", "なし"]
    assert schema.form(()) == []


# ---- 確定文書の読取り ----

def test_unknown_kind_version_and_item_are_refused_when_reading():
    c = Contract([care_plan()])
    reject(lambda: c.schema("nurse.record", 1), "unknown_document_kind")
    reject(lambda: c.schema("pharmacy.care_plan", 9), "unknown_version")
    values = {"patient_name": "合成 花子", "issued_on": "2026-12-20", "smuggled": "x"}
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, values), "unknown_item")


def test_only_integer_versions_can_resolve_a_recorded_schema():
    c = Contract([care_plan()])
    for version in (True, 1.0, []):
        reject(lambda: Contract([care_plan(version=version)]), "invalid_version")
        reject(lambda: c.schema("pharmacy.care_plan", version), "invalid_version")
    reject(lambda: c.versions([]), "unknown_document_kind")
    reject(lambda: c.schema([], 1), "unknown_document_kind")
    reject(lambda: contract.validate_subject(Subject("patient", True)), "invalid_subject")


def test_a_boolean_does_not_match_an_integer_choice():
    c = Contract([care_plan(fields=(Field("x", "choice", choices=[1]),))])
    assert c.read_instance("pharmacy.care_plan", 1, {"x": 1}) == {"x": 1}
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {"x": True}), "invalid_instance")


def test_date_spelling_and_single_line_text_match_the_document_contract():
    c = Contract([care_plan()])
    values = {"patient_name": "合成", "issued_on": "2024-02-29", "conditions": "甲\r乙"}
    assert c.read_instance("pharmacy.care_plan", 1, values) == values
    for date in ("20240101", "2024-W01-1", "2025-02-29"):
        reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**values, "issued_on": date}), "invalid_instance")
    for name in ("甲\r乙", "甲\u2028乙", "甲\n"):
        reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**values, "patient_name": name}), "invalid_instance")


def test_a_valid_instance_reads_back_in_schema_order():
    c = Contract([care_plan()])
    values = {"patient_name": "合成 花子", "issued_on": "2026-12-20", "insurance_kind": "care",
              "medications": ["合成薬A 5mg 1日1回"], "copay": 3, "coverage_ratio": 0.9, "refrigerated": False}
    read = c.read_instance("pharmacy.care_plan", 1, values)
    assert read["patient_name"] == "合成 花子"
    assert list(read) == [f.item for f in care_plan().fields if f.item in values]


def test_missing_required_and_wrong_types_are_refused():
    c = Contract([care_plan()])
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {"issued_on": "2026-12-20"}), "invalid_instance")
    base = {"patient_name": "合成 花子", "issued_on": "2026-12-20"}
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**base, "copay": "3割"}), "invalid_instance")
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**base, "refrigerated": 1}), "invalid_instance")
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**base, "insurance_kind": "unknown"}), "invalid_instance")
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**base, "issued_on": "12/20"}), "invalid_instance")


def test_optional_fields_may_be_absent():
    c = Contract([care_plan()])
    read = c.read_instance("pharmacy.care_plan", 1, {"patient_name": "合成 花子", "issued_on": "2026-12-20"})
    assert "conditions" not in read


def test_an_old_version_stays_readable_after_a_newer_one_is_added():
    """確定版の旧スキーマを読める契約: 版を足しても、記録した版で読む限り読み方は変わらない。"""
    v2 = care_plan(version=2, fields=(*care_plan().fields, Field("pharmacist_note", "multiline", required=False)))
    c = Contract([care_plan(version=1), v2])
    old = {"patient_name": "合成 花子", "issued_on": "2026-12-20"}
    assert c.read_instance("pharmacy.care_plan", 1, old)["patient_name"] == "合成 花子"
    # v1 には無い項目を v1 の文書へ混ぜることはできない（過去の読み方は新版に引きずられない）。
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**old, "pharmacist_note": "x"}), "unknown_item")
    assert c.read_instance("pharmacy.care_plan", 2, {**old, "pharmacist_note": "合成メモ"})["pharmacist_note"] == "合成メモ"


# ---- 厳密化（#1207）----

def test_bool_is_never_a_valid_patient_ident_or_version():
    reject(lambda: contract.validate_subject(Subject("patient", True)), "invalid_subject")
    reject(lambda: Contract([care_plan(version=True)]), "invalid_version")
    c = Contract([care_plan()])
    reject(lambda: c.schema("pharmacy.care_plan", True), "invalid_version")
    reject(lambda: c.schema("pharmacy.care_plan", 1.0), "invalid_version")


def test_identifiers_reject_a_trailing_newline():
    reject(lambda: Contract([care_plan(fields=(Field("name\n", "text"),))]), "invalid_item_id")
    reject(lambda: Contract([Schema(kind="pharmacy.care_plan\n", version=1, generation="rule",
                                    fields=(Field("a", "text"),))]), "invalid_document_kind")
    with_newline_confirmation = Schema(kind="pharmacy.care_plan", version=1, generation="rule",
                                       fields=(Field("a", "text"),),
                                       confirmation=Confirmation(qualification="pharmacy.pharmacist\n"))
    reject(lambda: Contract([with_newline_confirmation]), "invalid_confirmation")


def test_date_fields_accept_only_strict_iso_shape():
    c = Contract([care_plan()])
    base = {"patient_name": "合成", "issued_on": "2026-12-20"}
    assert c.read_instance("pharmacy.care_plan", 1, base)["issued_on"] == "2026-12-20"
    for loose in ("20261220", "2026-W51-7", "2026-12-20\n", "26-12-20"):
        reject(lambda loose=loose: c.read_instance("pharmacy.care_plan", 1, {**base, "issued_on": loose}),
               "invalid_instance")
    reject(lambda: c.read_instance("pharmacy.care_plan", 1, {**base, "issued_on": "2026-02-30"}),
           "invalid_instance")


# ---- 文書対象 ----

def test_only_a_single_patient_subject_is_allowed_initially():
    contract.validate_subject(Subject("patient", 42))
    reject(lambda: contract.validate_subject(Subject("facility", 1)), "unsupported_subject")
    reject(lambda: contract.validate_subject(Subject("planet", 1)), "unknown_subject_kind")
    reject(lambda: contract.validate_subject(Subject("patient", 0)), "invalid_subject")


def test_number_fields_reject_nan_and_infinity():
    c = Contract([care_plan()])
    base = {"patient_name": "合成", "issued_on": "2026-12-20"}
    for bad in (True, float("nan"), float("inf"), float("-inf")):
        reject(lambda bad=bad: c.read_instance("pharmacy.care_plan", 1, {**base, "coverage_ratio": bad}),
               "invalid_instance")
    assert c.read_instance("pharmacy.care_plan", 1, {**base, "coverage_ratio": 0.1})["coverage_ratio"] == 0.1
    assert c.read_instance("pharmacy.care_plan", 1, {**base, "coverage_ratio": 10 ** 309})["coverage_ratio"] == 10 ** 309


def test_subject_errors_never_embed_input_values():
    try:
        contract.validate_subject(Subject("patient", "患者 花子"))
    except ContractError as err:
        assert "花子" not in str(err), "a mistaken name must not reach the message"
    else:
        raise AssertionError("expected invalid_subject")
    try:
        contract.validate_subject({"kind": "patient", "ident": "患者 花子"})
    except ContractError as err:
        assert "花子" not in str(err), "a mistaken dict must not reach the message"
    else:
        raise AssertionError("expected unknown_subject_kind")


def test_lines_values_are_copied_not_shared():
    c = Contract([care_plan()])
    lines = ["1行目"]
    read = c.read_instance("pharmacy.care_plan", 1,
                           {"patient_name": "合成", "issued_on": "2026-12-20", "medications": lines})
    lines.append("2行目")
    assert read["medications"] == ["1行目"], "the read result is detached from the caller's list"


# ---- 項目ごとの生成方式・提供先の項目の組・下書きの読取り（#1104）----

def letter(audiences=(), fields=None):
    return Schema("nursing.letter", 1, "manual",
                  (Field("visit_day", "date", generation="rule"), Field("memo", "multiline"),
                   Field("count", "integer", required=False)) if fields is None else fields, audiences=audiences)


def test_an_item_uses_its_own_generation_or_the_schemas():
    schema = Contract([letter()]).schema("nursing.letter", 1)
    assert (schema.method("visit_day"), schema.method("memo")) == ("rule", "manual")
    reject(lambda: schema.method("unknown"), "unknown_item")
    for method in ("magic", None):
        reject(lambda: Contract([letter(fields=(Field("x", "text", generation=method),))]), "unknown_generation")


def test_audiences_are_kept_as_ordered_pairs_detached_from_the_declaration():
    declared = {"physician": ["visit_day", "memo"], "caremanager": ("memo",)}
    schema = letter(declared)
    declared["physician"].append("count")
    assert schema.audiences == (("caremanager", ("memo",)), ("physician", ("visit_day", "memo")))
    assert letter([["physician", ["memo"]]]).audiences == (("physician", ("memo",)),)
    assert Contract([schema]).schema("nursing.letter", 1).provided_items("physician") == ("visit_day", "memo")
    assert schema.provided_items("nursing") is None
    assert letter().provided_items("physician") is None


@pytest.mark.parametrize("audiences", [
    None, "physician", iter(()), ("physician",), (("physician", "memo"),), (("physician", ("memo",), "x"),),
    {"Physician": ("memo",)}, {1: ("memo",)}, {"physician\n": ("memo",)},
    (("physician", ("memo",)), ("physician", ("count",))),
    {"physician": ()}, {"physician": ("memo", "memo")}, {"physician": ("unknown",)}, {"physician": (["memo"],)},
])
def test_a_malformed_audience_is_refused(audiences):
    reject(lambda: Contract([letter(audiences)]), "invalid_audience")


def test_a_partial_reading_only_forgives_missing_items():
    c = Contract([letter()])
    assert c.read_instance("nursing.letter", 1, {"memo": "合成"}, partial=True) == {"memo": "合成"}
    assert c.read_instance("nursing.letter", 1, {}, partial=True) == {}
    reject(lambda: c.read_instance("nursing.letter", 1, {"count": "1"}, partial=True), "invalid_instance")
    reject(lambda: c.read_instance("nursing.letter", 1, {"unknown": 1}, partial=True), "unknown_item")
    reject(lambda: c.read_instance("nursing.letter", 1, {"memo": "合成"}), "invalid_instance")


# ---- 候補の検査の名指し（#1105）----

def checked(checks, generation="manual"):
    return letter(fields=(Field("memo", "multiline", generation=generation, checks=checks),))


def test_a_field_names_its_checks():
    names = ["core.excerpt", "nursing.dose"]
    schema = Contract([checked(names, "llm_candidate")]).schema("nursing.letter", 1)
    names.append("core.figures")
    assert schema.fields[0].checks == ("core.excerpt", "nursing.dose")
    assert Contract([checked(("core.excerpt",))]).schema("nursing.letter", 1).fields[0].checks == ("core.excerpt",)


@pytest.mark.parametrize("checks", [
    "core.excerpt", None, {"core.excerpt"}, ("excerpt",), ("core.excerpt\n",), ("Core.excerpt",), (1,), (["core.excerpt"],),
    ("core.excerpt", "core.excerpt"),
])
def test_malformed_checks_are_refused(checks):
    reject(lambda: Contract([checked(checks)]), "invalid_field")


def test_a_rule_item_takes_no_checks():
    reject(lambda: Contract([checked(("core.excerpt",), "rule")]), "invalid_field")
    inherited = Schema("nursing.letter", 1, "rule", (Field("memo", "multiline", checks=("core.excerpt",)),))
    reject(lambda: Contract([inherited]), "invalid_field")


def test_an_llm_candidate_item_must_name_a_check():
    reject(lambda: Contract([checked((), "llm_candidate")]), "candidate_checks_required")
    inherited = Schema("nursing.letter", 1, "llm_candidate", (Field("memo", "multiline"),))
    reject(lambda: Contract([inherited]), "candidate_checks_required")


def test_field_qualification_requires_a_qualified_name_and_manual_method():
    assert Contract([care_plan(generation="rule", fields=(
        Field("memo", "multiline", generation="manual", qualification="pharmacy.pharmacist"),))])
    assert Contract([care_plan(generation="manual", fields=(
        Field("memo", "multiline", qualification="pharmacy.pharmacist"),))])
    for schema in (
        care_plan(generation="rule", fields=(Field("memo", "multiline", qualification="pharmacy.pharmacist"),)),
        care_plan(generation="manual", fields=(
            Field("memo", "multiline", generation="rule", qualification="pharmacy.pharmacist"),)),
        care_plan(generation="manual", fields=(
            Field("memo", "multiline", generation="llm_candidate", checks=("core.excerpt",),
                  qualification="pharmacy.pharmacist"),)),
        care_plan(generation="manual", fields=(Field("memo", "multiline", qualification="pharmacist"),)),
        care_plan(generation="manual", fields=(Field("memo", "multiline", qualification="pharmacy.Pharmacist"),)),
        care_plan(generation="manual", fields=(Field("memo", "multiline", qualification="pharmacy.pharmacist\n"),)),
        care_plan(generation="manual", fields=(Field("memo", "multiline", qualification=1),)),
    ):
        reject(lambda schema=schema: Contract([schema]), "invalid_field")


def test_contract_read_errors_never_echo_untrusted_inputs():
    c = Contract([care_plan()])
    for call, code in (
        (lambda: c.versions("患者 花子"), "unknown_document_kind"),
        (lambda: c.schema("患者 花子", 1), "unknown_document_kind"),
        (lambda: c.schema("pharmacy.care_plan", "患者 花子"), "invalid_version"),
        (lambda: c.schema("pharmacy.care_plan", 99999), "unknown_version"),
        (lambda: c.read_instance("pharmacy.care_plan", 1, {"患者 花子": "x"}), "unknown_item"),
    ):
        with pytest.raises(ContractError) as err:
            call()
        assert err.value.code == code
        assert "花子" not in str(err.value) and "99999" not in str(err.value)
