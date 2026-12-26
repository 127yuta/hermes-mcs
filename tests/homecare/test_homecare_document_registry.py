"""文書種別の職種 Registry への登録と解決（documents A03, #1101）。完全合成。

A02 の契約語彙を職種モジュールが宣言し、Registry が登録と解決を統一する検証:
未登録・無効・重複・権限外の拒否と、無効化したモジュールの文書の読み方が残ること。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

import homecare_document_checks as document_checks
import homecare_modules
import pharmacy_module
from homecare_document_contract import Confirmation, ContractError, Field, Schema
from homecare_modules import Module, Role


def care_plan(version=1, confirmation=None):
    return Schema(
        kind="pharmacy.care_plan", version=version, generation="rule",
        fields=(Field("patient_name", "text"), Field("issued_on", "date")),
        confirmation=Confirmation(qualification="pharmacy.pharmacist") if confirmation is None else confirmation)


def nursing_module(**kwargs):
    return Module("nursing", "合成職種",
                  qualifications={"nursing.nurse": "合成看護職"},
                  roles={"nursing.lead": Role("合成リーダー", ("nursing.nurse",))},
                  **kwargs)


def pharmacy_like(**kwargs):
    return Module("pharmacy", "合成薬局",
                  qualifications={"pharmacy.pharmacist": "薬剤師"},
                  roles={"pharmacy.primary_pharmacist": Role("担当薬剤師", ("pharmacy.pharmacist",))},
                  **kwargs)


# ---- 登録と解決の統一 ----

def test_declared_documents_resolve_through_the_registry_contract():
    registry = homecare_modules.Registry([pharmacy_like(documents=(care_plan(), care_plan(version=2)))])
    assert registry.document_contract.versions("pharmacy.care_plan") == [1, 2]
    schema = registry.document_contract.schema("pharmacy.care_plan", 1)
    assert [f.item for f in schema.fields] == ["patient_name", "issued_on"]


def test_a_registry_without_document_declarations_resolves_nothing():
    registry = homecare_modules.Registry([pharmacy_like()])
    assert registry.document_contract.kinds() == []
    with pytest.raises(ContractError) as err:
        registry.document_contract.versions("pharmacy.care_plan")
    assert err.value.code == "unknown_document_kind"


def test_describe_lists_the_enabled_kinds_and_their_versions():
    registry = homecare_modules.Registry([pharmacy_like(documents=(care_plan(), care_plan(version=2)))])
    assert registry.describe()["documents"] == {"pharmacy.care_plan": [1, 2]}


def test_describe_names_the_subjects_of_each_enabled_kinds_newest_version():
    monthly = replace(care_plan(version=2), subjects=("patient", "period"))
    registry = homecare_modules.Registry([pharmacy_like(documents=(monthly, care_plan()))])
    assert registry.describe()["document_subjects"] == {"pharmacy.care_plan": ["patient", "period"]}
    disabled = homecare_modules.Registry([nursing_module()], bundled=[pharmacy_like(documents=(care_plan(),))])
    assert disabled.describe()["document_subjects"] == {}


def test_describe_of_a_registry_without_documents_is_empty():
    assert homecare_modules.Registry([pharmacy_like()]).describe()["documents"] == {}


# ---- 未登録を拒否 ----

def test_unknown_kinds_and_versions_are_refused_at_resolution():
    registry = homecare_modules.Registry([pharmacy_like(documents=(care_plan(),))])
    with pytest.raises(ContractError) as err:
        registry.document_contract.schema("nursing.daily", 1)
    assert err.value.code == "unknown_document_kind"
    with pytest.raises(ContractError) as err:
        registry.document_contract.schema("pharmacy.care_plan", 9)
    assert err.value.code == "unknown_version"


# ---- 無効な宣言を拒否 ----

def test_a_document_kind_outside_the_modules_namespace_is_refused():
    with pytest.raises(ValueError, match="namespace"):
        pharmacy_like(documents=(Schema(kind="nursing.daily", version=1, generation="rule",
                                        fields=(Field("x", "text"),)),))


def test_a_declaration_that_is_not_a_schema_is_refused():
    with pytest.raises(ValueError, match="not a schema"):
        pharmacy_like(documents=({"pharmacy.care_plan": "計画書"},))


def test_the_browser_and_resolver_keep_the_same_versions_after_a_list_edit():
    documents = [care_plan()]
    registry = homecare_modules.Registry([pharmacy_like(documents=documents)])
    documents.append(care_plan(version=2))
    assert registry.describe()["documents"] == {"pharmacy.care_plan": [1]}
    assert registry.document_contract.versions("pharmacy.care_plan") == [1]
    for invalid in (iter(documents), "", None):
        with pytest.raises(ValueError, match="document schemas"):
            pharmacy_like(documents=invalid)


def test_invalid_confirmation_is_refused_before_registry_looks_up_qualifications():
    bad = Schema("pharmacy.plan", 1, "manual", (Field("x", "text"),), confirmation=None)
    with pytest.raises(ContractError) as err:
        homecare_modules.Registry([pharmacy_like(documents=(bad,))])
    assert err.value.code == "invalid_confirmation"


def test_a_structurally_invalid_schema_is_refused_at_registration():
    bad = Schema(kind="pharmacy.care_plan", version=1, generation="magic", fields=(Field("x", "text"),))
    with pytest.raises(ContractError) as err:
        homecare_modules.Registry([pharmacy_like(documents=(bad,))])
    assert err.value.code == "unknown_generation"


# ---- 重複を拒否 ----

def test_the_same_kind_version_twice_in_one_module_is_refused():
    with pytest.raises(ContractError) as err:
        homecare_modules.Registry([pharmacy_like(documents=(care_plan(), care_plan()))])
    assert err.value.code == "duplicate_version"


def test_a_second_schema_of_the_same_kind_version_is_refused():
    collision = Schema(kind="pharmacy.care_plan", version=1, generation="manual",
                       fields=(Field("x", "text"),))
    # 名前空間の検査で別モジュールは同じ種別を宣言できないので、重複は1つのモジュールの内側でだけ起こりうる。
    with pytest.raises(ContractError) as err:
        homecare_modules.Registry([pharmacy_like(documents=(care_plan(), collision))])
    assert err.value.code == "duplicate_version"


# ---- 権限外を拒否 ----

def test_confirmation_with_an_unknown_qualification_is_refused():
    bad = care_plan(confirmation=Confirmation(qualification="nursing.nurse"))
    with pytest.raises(ValueError, match="unknown qualification"):
        homecare_modules.Registry([pharmacy_like(documents=(bad,))])


def test_confirmation_with_an_unknown_role_is_refused():
    bad = care_plan(confirmation=Confirmation(role="nursing.lead"))
    with pytest.raises(ValueError, match="unknown role"):
        homecare_modules.Registry([pharmacy_like(documents=(bad,))])


def test_confirmation_may_name_a_qualification_another_bundled_module_declares():
    schema = care_plan(confirmation=Confirmation(qualification="nursing.nurse"))
    registry = homecare_modules.Registry([pharmacy_like(documents=(schema,)), nursing_module()])
    assert registry.document_contract.versions("pharmacy.care_plan") == [1]


def test_field_qualification_must_be_declared_by_a_bundled_module():
    schema = Schema("pharmacy.memo", 1, "manual",
                    (Field("memo", "multiline", qualification="nursing.nurse"),))
    with pytest.raises(ValueError, match="unknown qualification"):
        homecare_modules.Registry([pharmacy_like(documents=(schema,))])
    with pytest.raises(ValueError, match="unknown qualification"):
        homecare_modules.Registry([Module("clinic", "合成の別職種")], bundled=[pharmacy_like(documents=(schema,))])
    registry = homecare_modules.Registry([pharmacy_like(documents=(schema,)), nursing_module()])
    assert registry.document_contract.schema("pharmacy.memo", 1).fields[0].qualification == "nursing.nurse"


# ---- 無効化しても読み方は残る ----

def test_a_disabled_modules_documents_stay_resolvable_but_leave_describe():
    pharmacy = pharmacy_like(documents=(care_plan(),))
    registry = homecare_modules.Registry([nursing_module()], bundled=[pharmacy, nursing_module()])
    # 解決（確定済み文書の読み方）は無効化後も残る: データは消えない。
    assert registry.document_contract.versions("pharmacy.care_plan") == [1]
    # 新しく書ける種別の一覧（describe）には無効なモジュールの種別は出ない。
    assert registry.describe()["documents"] == {}


def test_a_disabled_modules_confirmation_still_validates_against_bundled_declarations():
    pharmacy = pharmacy_like(documents=(care_plan(),))
    registry = homecare_modules.Registry([nursing_module()], bundled=[pharmacy, nursing_module()])
    assert registry.document_contract.schema("pharmacy.care_plan", 1).confirmation.qualification == "pharmacy.pharmacist"


# ---- 下書きの作り手（#1104）----

def drafter(**steps):
    return SimpleNamespace(**({"sources": (), "collect": lambda db, reading: None,
                               "compose": lambda materials, items: {}} | steps))


def drafting(made, /, **kwargs):
    """作り手 made を api に持つモジュール。documents・drafters の宣言は kwargs で置きかえられる。"""
    values = {"documents": (care_plan(),), "drafters": {"pharmacy.care_plan": "計画書の下書き"}} | kwargs
    return pharmacy_like(api=SimpleNamespace(DRAFTERS=made), **values)


def test_an_enabled_modules_drafter_is_available_by_kind():
    plan = drafter()
    registry = homecare_modules.Registry([drafting({"pharmacy.care_plan": plan})])
    assert registry.document_drafters == {"pharmacy.care_plan": plan}
    assert homecare_modules.Registry([pharmacy_like()]).document_drafters == {}


def test_a_drafter_for_an_undeclared_document_is_refused():
    with pytest.raises(ValueError, match="does not declare"):
        homecare_modules.Registry([drafting({"pharmacy.care_plan": drafter()}, documents=())])


def test_a_drafter_missing_from_the_drafters_declaration_is_refused():
    with pytest.raises(ValueError, match="does not declare"):
        homecare_modules.Registry([drafting({"pharmacy.care_plan": drafter()}, drafters={})])


@pytest.mark.parametrize("wrong", [{"collect": None}, {"compose": None}, {"sources": None}, {"sources": []},
                                   {"sources": ("core.visit",)}, {"candidates": "合成"},
                                   {"header": "合成"}])
def test_a_malformed_drafter_is_refused_even_in_a_disabled_module(wrong):
    """根拠の読み手の組（符号だけを並べたものは読み手でない）・2つの段が無い作り手と、呼べない candidates・header を持つ作り手。"""
    broken = drafting({"pharmacy.care_plan": drafter(**wrong)})
    with pytest.raises(ValueError, match="malformed drafter"):
        homecare_modules.Registry([nursing_module()], bundled=[broken])


def test_a_drafter_may_offer_candidates():
    offering = drafter(candidates=lambda materials, items: {})
    registry = homecare_modules.Registry([drafting({"pharmacy.care_plan": offering})])
    assert registry.document_drafters == {"pharmacy.care_plan": offering}


def test_a_disabled_modules_drafter_is_not_used():
    registry = homecare_modules.Registry([nursing_module()], bundled=[drafting({"pharmacy.care_plan": drafter()})])
    assert registry.document_drafters == {}


def test_a_schema_for_writing_needs_an_enabled_module():
    pharmacy = pharmacy_like(documents=(care_plan(),))
    enabled = homecare_modules.Registry([pharmacy])
    assert enabled.document_schema("pharmacy.care_plan", 1) is pharmacy.documents[0]
    with pytest.raises(ContractError) as err:
        enabled.document_schema("pharmacy.care_plan", 2)
    assert err.value.code == "unknown_version"
    disabled = homecare_modules.Registry([nursing_module()], bundled=[pharmacy])
    with pytest.raises(ValueError, match="module_disabled"):
        disabled.document_schema("pharmacy.care_plan", 1)


# ---- 候補の検査の登録（#1105）----

def passing(value, texts):
    return None


def checking(declared, *names):
    """declared を検査として登録し、names を名指しする項目を持つモジュール。"""
    schema = Schema("pharmacy.memo", 1, "llm_candidate", (Field("memo", "multiline", checks=names or ("core.excerpt",)),))
    return pharmacy_like(documents=(schema,), api=SimpleNamespace(DOCUMENT_CHECKS=declared))


def test_an_enabled_modules_checks_join_the_core_checks():
    module = checking({"pharmacy.dose": passing}, "core.excerpt", "pharmacy.dose")
    registry = homecare_modules.Registry([module])
    assert registry.document_checks == {**document_checks.CORE_CHECKS, "pharmacy.dose": passing}
    assert homecare_modules.Registry([pharmacy_like()]).document_checks == document_checks.CORE_CHECKS
    disabled = homecare_modules.Registry([nursing_module()], bundled=[module])
    assert disabled.document_checks == document_checks.CORE_CHECKS


def refuse_checks(module, match, *others):
    """有効なモジュールでも、同梱だけの無効なモジュールでも拒む。"""
    with pytest.raises(ValueError, match=match):
        homecare_modules.Registry([module, *others])
    with pytest.raises(ValueError, match=match):
        homecare_modules.Registry(list(others), bundled=[module])


def test_a_schema_may_not_name_an_unregistered_check():
    refuse_checks(checking({}, "pharmacy.dose"), "unregistered check")
    refuse_checks(checking({}, "core.unknown"), "unregistered check")
    refuse_checks(checking(None, "pharmacy.dose"), "unregistered check")


def test_a_schema_may_not_name_another_modules_check():
    other = nursing_module(api=SimpleNamespace(DOCUMENT_CHECKS={"nursing.any": passing}))
    refuse_checks(checking({}, "nursing.any"), "unregistered check", other)


@pytest.mark.parametrize("declared,match", [
    ({"nursing.any": passing}, "namespace"), ({"core.excerpt": passing}, "namespace"), ({"dose": passing}, "namespace"),
    ({1: passing}, "namespace"),
    # 項目が挙げられない形の名前は、登録もできない。
    ({"pharmacy.": passing}, "namespace"), ({"pharmacy.Dose": passing}, "namespace"), ({"pharmacy.a.b": passing}, "namespace"),
    ({"pharmacy.dose": None}, "callable"), ({"pharmacy.dose": "合成"}, "callable"),
    ([], "dict of document checks"), (("pharmacy.dose",), "dict of document checks"),
])
def test_a_malformed_check_declaration_is_refused(declared, match):
    refuse_checks(checking(declared), match)


# ---- 同梱の種別の表示名 ----

def test_every_shipped_document_item_has_a_label_for_paper():
    """紙面と画面は項目の符号を出さない。同梱の職種が宣言する種別は、どの項目にも表示名を持つ。
    合成の種別を使うテストが多いので Registry では強制せず、出荷する宣言だけをここで確かめる。"""
    for schema in pharmacy_module.MODULE.documents:
        for field in schema.fields:
            assert field.label.strip(), (schema.kind, schema.version, field.item)
