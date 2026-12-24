"""Fully synthetic sentences fixing what the generation-13 reader takes from a sentence, and that
a result stored by generation 12 keeps the reading it was made with."""
import pytest

import clinical_scope
import post_summary

PATIENT_NOW = ("patient", "current")

# (form, body, target, extra arguments, generation 12, generation 13)
CHANGED = [
    ("another resident", "別の入居者に嘔吐が続いています。", "嘔吐", {}, PATIENT_NOW, ("other", "current")),
    ("the next room", "隣室の方が夜間に咳き込んでいました。", "咳", {}, PATIENT_NOW, ("other", "current")),
    ("a counted group", "利用者2名に下痢が出ています。", "下痢", {}, PATIENT_NOW, ("other", "current")),
    ("the ones who have it", "下痢の方が2名出ています。", "下痢", {}, PATIENT_NOW, ("other", "current")),
    ("the writer themself", "私自身が今朝から喉の痛みがあります。", "痛み", {}, PATIENT_NOW, ("unknown", "current")),
    ("the writer's side", "当方も咳が出ています。", "咳", {}, PATIENT_NOW, ("unknown", "current")),
    ("a relayed self", "奥様より、ご自身が不眠で疲れているとの相談がありました。", "不眠", {},
     PATIENT_NOW, ("family", "current")),
    ("a relative's own medicine", "合成薬Aは奥様のものです。", "合成薬A", {"medication": True},
     PATIENT_NOW, ("family", "current")),
    ("before discharge", "退院前は食欲不振がありました。", "食欲不振", {}, PATIENT_NOW, ("patient", "past")),
    ("years ago", "3年前に腰痛がありました。", "腰痛", {}, PATIENT_NOW, ("patient", "past")),
    ("a use history", "合成薬Aの服用歴あり。", "合成薬A", {"medication": True}, PATIENT_NOW, ("patient", "past")),
    ("a sentence-final question", "夜間の咳は続いていますか。", "咳", {}, PATIENT_NOW, ("patient", "unknown")),
    ("a risk", "ふらつきが出るおそれがあります。", "ふらつき", {}, PATIENT_NOW, ("patient", "unknown")),
    ("an episodic precaution", "むせることがあるので注意。", "むせ", {}, PATIENT_NOW, ("patient", "unknown")),
    ("a precaution today", "本日も食事中にむせることがあるので注意。", "むせ", {}, PATIENT_NOW, ("patient", "unknown")),
    ("a warning heading", "注意事項：食事中にむせることがあります。", "むせ", {}, PATIENT_NOW, ("patient", "unknown")),
    ("a future possibility", "今後むせることがあります。", "むせ", {}, PATIENT_NOW, ("patient", "unknown")),
    ("the recipient after a clinician", "看護師が本人に合成薬Pを投与しました。", "合成薬P", {"medication": True},
     ("other", "current"), PATIENT_NOW),
    ("the recipient after a relative", "妻が本人に合成薬Pを投与しました。", "合成薬P", {"medication": True},
     ("family", "current"), PATIENT_NOW),
    ("a relative receiving a drug", "看護師Aが母本人に合成薬Pを投与しました。", "合成薬P", {"medication": True},
     PATIENT_NOW, ("family", "current")),
    ("another patient receiving a drug", "看護師Aが別の患者に合成薬Pを投与しました。", "合成薬P", {"medication": True},
     PATIENT_NOW, ("other", "current")),
    ("a named professional's own use", "看護師Aが合成薬Pを内服しました。", "合成薬P", {"medication": True},
     PATIENT_NOW, ("other", "current")),
    ("only a past start", "数年前に合成薬Pを開始しました。", "合成薬P", {"medication": True},
     PATIENT_NOW, ("patient", "past")),
    ("a different drug continues", "数年前に合成薬Pを開始して現在も合成薬Bを内服しています。", "合成薬P",
     {"medication": True}, PATIENT_NOW, ("patient", "past")),
    ("weighed, not given", "合成薬Aの導入を検討しています。", "合成薬A", {"medication": True},
     PATIENT_NOW, ("patient", "planned")),
    ("symptom before a planned visit", "咳がありますので受診を予定しています。", "咳", {},
     ("patient", "planned"), PATIENT_NOW),
    ("intensity before a planned visit", "咳が強く出ていますので受診を予定しています。", "咳", {},
     ("patient", "planned"), PATIENT_NOW),
    ("the plan concerns the drug", "咳があるので合成薬Aの追加を検討しています。", "合成薬A",
     {"medication": True}, PATIENT_NOW, ("patient", "planned")),
    ("the consideration is current", "合成薬Aの開始を現在検討中です。", "合成薬A",
     {"medication": True}, PATIENT_NOW, ("patient", "planned")),
    ("the current treatment belongs to someone else", "合成薬Aの開始を検討中ですが現在は妻が内服中です。",
     "合成薬A", {"medication": True}, PATIENT_NOW, ("patient", "planned")),
    ("another drug is still taken", "合成薬Aの開始を検討中ですが現在は合成薬Bを内服中です。",
     "合成薬A", {"medication": True}, PATIENT_NOW, ("patient", "planned")),
]

# Neighbours of the forms above that both generations read as the patient's present fact.
KEPT = [
    ("the symptom prompting a plan", "咳があるので合成薬Aの追加を検討しています。", "咳", {}),
    ("today's symptom with intensity", "咳が本日も強く出ていますので受診を予定しています。", "咳", {}),
    ("reported use despite a proposed stop", "合成薬Aの中止を検討中ですが現在も内服中です。", "合成薬A",
     {"medication": True}),
    ("since before discharge", "退院前から食欲不振があります。", "食欲不振", {}),
    ("since years ago", "3年前から腰痛があります。", "腰痛", {}),
    ("a recurrent finding today", "本日も食事中にむせることがあります。", "むせ", {}),
    ("an intermittent finding", "食事中にむせることがあります。", "むせ", {}),
    ("intermittent without polite ending", "時々むせることがある。", "むせ", {}),
    ("a named nurse giving a drug", "看護師Aが本人に合成薬Pを投与しました。", "合成薬P", {"medication": True}),
    ("still taking a drug", "数年前に合成薬Pを開始して現在も内服しています。", "合成薬P", {"medication": True}),
    ("after the turn of a past clause", "退院前は食欲不振がありましたが、咳が続いています。", "咳", {}),
    ("after a concession on a past clause", "退院前は眠れていたものの、不眠が続いています。", "不眠", {}),
    ("after the turn of a past use", "退院前は合成薬Bを使っていましたが、合成薬Aを内服しています。", "合成薬A",
     {"medication": True}),
    ("a reason, not a question", "咳が出ていますから、受診を勧めました。", "咳", {}),
    ("the writer who visited", "当方が訪問した際、咳が出ていました。", "咳", {}),
    ("the writer who set the medicine", "当方が合成薬Aをセットしました。", "合成薬A", {"medication": True}),
    ("the patient named in a relayed clause", "奥様より、本人が不眠で疲れているとの相談がありました。", "不眠", {}),
    ("a signature field", "担当看護師：合成看護師A\n咳が続いています。", "咳", {"provider_fields": True}),
    ("a plain sentence", "咳が続いています。", "咳", {}),
]


def _axes(body, target, version, extra):
    start = body.index(target)
    return clinical_scope.source_axes(body, start, start + len(target), axis_version=version, **extra)


@pytest.mark.parametrize(("body", "target", "extra", "before", "after"),
                         [row[1:] for row in CHANGED], ids=[row[0] for row in CHANGED])
def test_generation_13_reads_the_owner_and_time_the_sentence_states(body, target, extra, before, after):
    assert _axes(body, target, 12, extra) == before
    assert _axes(body, target, 13, extra) == after


@pytest.mark.parametrize(("body", "target", "extra"), [row[1:] for row in KEPT], ids=[row[0] for row in KEPT])
def test_generation_13_keeps_the_neighbouring_forms(body, target, extra):
    assert _axes(body, target, 12, extra) == _axes(body, target, 13, extra) == PATIENT_NOW


def test_the_writer_owns_a_finding_but_not_a_medicine_they_only_name():
    # 私が… was read as the writer's own before generation 13 too; the new forms follow the same line.
    assert _axes("当方が腰痛で動けません。", "腰痛", 13, {}) == ("unknown", "current")
    assert _axes("当方が合成薬Aを内服しています。", "合成薬A", 13, {"medication": True}) == PATIENT_NOW
    assert _axes("私自身も合成薬Aを内服しています。", "合成薬A", 13, {"medication": True}) == ("unknown", "current")


def test_a_signature_field_is_an_owner_only_where_the_caller_reads_provider_fields_as_owners():
    body = "担当看護師：合成看護師A\n咳が続いています。"
    assert _axes(body, "咳", 13, {}) != PATIENT_NOW
    assert _axes(body, "咳", 13, {"provider_fields": True}) == PATIENT_NOW


def test_the_reader_version_follows_the_generation_that_made_the_result():
    assert [clinical_scope.axis_version_for_extraction(version) for version in (None, 11, 12, 13)] == [11, 11, 12, 13]


def test_a_result_stored_by_generation_12_keeps_its_reading_in_the_summary():
    body = "別の入居者に嘔吐が続いています。"
    stored = {"patient_context": [{"category": "observations", "text": "嘔吐が続いている",
                                   "evidence": "嘔吐が続いています", "subject": "patient"}]}

    def verification(extract_version):
        summary = post_summary.post_summary_from_documents(llm=stored, body=body, extract_version=extract_version)
        (row,) = [row for group in summary.groups for row in group.rows]
        return row.state["verification"]

    assert verification(12) == "confirmed"
    assert verification(13) == "candidate"
