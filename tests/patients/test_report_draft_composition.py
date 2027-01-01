"""#2067 初稿の再構成の検証。合成の事実だけを使う。"""
import report_draft_composition as rd


def fact(i, section="prescription_course", visit="v1", adopted=True, permitted=True):
    return {"id": f"f{i}", "section": section, "visit_id": visit,
            "adopted": adopted, "permitted": permitted}


def test_facts_are_fixed_to_the_target_visit():
    facts = [fact(1), fact(2, visit="v2")]
    assert len(rd.fix_visit(facts, "v1")) == 1  # 対象訪問に固定


def test_physician_and_care_manager_drafts_differ():
    facts = [fact(1, section="prescription_course"), fact(2, section="living_points")]
    phys = rd.draft_for("physician", facts)
    cm = rd.draft_for("care_manager", facts)
    assert len(phys["body"]["prescription_course"]) == 1
    assert "living_points" not in phys["body"]  # 医師には生活の要点を出さない
    assert len(cm["body"]["living_points"]) == 1
    assert rd.draft_for("stranger", facts) is None


def test_unadopted_and_unpermitted_are_excluded_with_reasons_separate():
    facts = [fact(1, adopted=False), fact(2, permitted=False)]
    out = rd.admissible_facts(facts)
    assert out["adopted"] == []
    reasons = {x["reason"] for x in out["excluded"]}
    assert reasons == {"not_adopted", "not_permitted"}  # 不足・除外理由は本文と分離


def test_unverifiable_candidates_fall_back_to_template_or_empty():
    source = {"date": "2027-01-01", "quantity": 10, "negation": False, "subject": "本人"}
    ok = rd.verify_against_source(dict(source), source)
    assert ok["usable"] is True
    bad = rd.verify_against_source({**source, "quantity": 20}, source)
    assert bad["usable"] is False and bad["fallback"] == "template"  # 数値の不一致
    none_source = rd.verify_against_source({"x": 1}, None)
    assert none_source["fallback"] == "empty"


def test_stages_are_separate_operations():
    stages = rd.stage_transitions()
    assert stages["draft"] == ["confirmed"] and stages["confirmed"] == ["provided"]
    assert rd.report_done_is_not_full_provision() is True
