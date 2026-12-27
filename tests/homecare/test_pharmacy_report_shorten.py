"""確定記録の文だけを使う報告候補。外部のモデルを使わない。"""
import pytest

import homecare_inference_bench as bench
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_records_reports as records
import pharmacy_report_shorten as short


def test_confirmed_record_and_only_three_columns(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-10", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        record = records.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": patient,
            "guidance": "合成の説明。", "patient_specific": "合成の個別確認", "interactions": "合成の確認"}, actor=actor)
    ids = {"id": record["record_id"]}
    assert short.subject(db, ids) == patient
    with pytest.raises(ValueError, match="not_confirmed"):
        short.collect(db, ids)
    with homecare_store.transaction(db):
        records.confirm_tx(db, kit.REGISTRY, ids["id"], expected_version=1, actor=actor)
    data, versions = short.collect(db, ids)
    assert data == {"guidance": "合成の説明。", "consultation": "", "points": ""}
    assert versions == [ids["id"], 2, visit["version"]]
    db.close()


def test_only_exact_sentences_and_originals_survive_held_or_dropped():
    original = {"guidance": "12月3日に合成薬A錠5mgを中止していない。用紙を整理。",
                "consultation": "合成。合成。", "points": "次回に確認。別紙あり。"}
    materials = {"record": {**original, "interactions": "対象外"}}

    result = short.accept(original, {"guidance": [1], "consultation": [1], "points": ["次回に変更。"]})

    def ask(data):
        assert data == original
        return result

    assert short.candidates(materials, short.EXCERPTS.values(), ask=ask) == {
        "guidance_excerpt": "12月3日に合成薬A錠5mgを中止していない。", "consultation_excerpt": "合成。"}
    assert short.candidates(materials, original, ask=lambda _: pytest.fail("医師あて")) == {}
    assert result["candidates"] == {"guidance": "12月3日に合成薬A錠5mgを中止していない。"}
    assert result["held"]["consultation"]["reason"] == "ambiguous_source"
    assert result["dropped"] == {"points": "invalid_selection"}
    assert materials["record"] == {**original, "interactions": "対象外"}
    for bad in ([True], [0], [3], [2, 1], [1, 1], "1"):
        assert not short.accept(original, dict(guidance=bad, consultation=[], points=[]))["candidates"]


def test_synthetic_selection_and_default():
    purpose, rows, _, level = bench.load(short.CODE)
    assert purpose is kit.REGISTRY.inferences[short.CODE] and level is None
    for row in rows:
        result = purpose.accept(row["material"], dict(guidance=[1], consultation=[], points=[]))
        assert purpose.evaluation(result) == row["expect"]
        assert row["forbid"]["guidance"] in purpose.prompt_text(row["material"])


def test_shortening_must_preserve_dates_names_doses_and_negation_and_be_compared():
    first = "12月3日、合成薬A錠5mgを中止していない。"
    text = first + "合成の追記。"

    class Reading:
        items = {"guidance_excerpt"}

        def pin(self, source, record_id, *, items, text):
            assert (source, record_id, items) == ("record", 3, ("guidance_excerpt",))

        def choice(self, item):
            return self.value

        def chosen_against(self, *args, **kwargs):
            return self.compared

    reading = Reading()
    record = {"record_id": 3, "guidance": text}
    reading.compared = True
    for reading.value in (first.replace("3日", "4日"), first.replace("A", "B"), first.replace("5mg", "10mg"),
                          first.replace("していない", "した"), text, "", None):
        assert short.selections(reading, "record", record) == {}
    reading.value = first
    assert short.selections(reading, "record", record) == {"guidance": first}
    reading.compared = False
    assert short.selections(reading, "record", record) == {}
