"""完全合成の発言と推論スタブで、会話下書きの根拠と抜けを確かめる。"""

import json
from pathlib import Path

import pytest

import homecare_catalog
import homecare_inference_contract as contract
from homecare_conversation_score import score_summary
from mcs_util import canonical, strict_json
import pharmacy_conversation as conversation
import pharmacy_settings


def turns(*texts):
    return [dict(n=n, start_sample=n * 100, end_sample=(n + 1) * 100, text=text)
            for n, text in enumerate(texts)]


def pick(field, *rows):
    return dict(field=field, text="".join(row["text"] for row in rows).rstrip("。"), refs=[dict(turn=r["n"], start=0, end=len(r["text"]), quote=r["text"])
                                   for r in rows])


def accepted(rows, *items, **kwargs):
    kwargs.setdefault("drugs", ["合成薬AA", "合成薬BB"])
    part, = conversation.split(rows, **kwargs)
    return conversation.accept(part, {"fields": list(items)})


def test_disabled_local_only():
    purposes = homecare_catalog.registry(["pharmacy"]).inferences
    assert "pharmacy.visit_memo" in purposes
    purpose = purposes[conversation.CODE]
    assert pharmacy_settings.SETTINGS[purpose.setting]["default"] is False
    assert purpose is conversation.PURPOSE
    part, = conversation.split(turns("合成薬AAが2錠。"))
    assert contract.project(purpose, part) == part


@pytest.mark.parametrize("field, text", [
    ("adherence", "朝に合成薬AAを飲みました。"), ("storage", "薬は棚に置いています。"),
    ("leftover", "合成薬AAが2錠。"), ("concurrent", "1月2日から合成薬AAも飲んでいます。"),
    ("condition_change", "眠気があります。"), ("support", "今日は2包を袋にまとめました。"),
    ("guidance", "袋の印の見方を説明しました。"), ("consultation", "相談したいのは合成薬AAの保管場所です。"),
    ("contact_physician", "合成薬AAの減量を処方医に相談します。"),
    ("contact_team", "訪問看護師に体調の変化を連絡します。"),
    ("points", "1月2日に、合成薬AAの残りを数える予定です。"),
])
def test_eleven_fields(field, text):
    rows = turns(text)
    item = pick(field, *rows)
    result = accepted(rows, item, item)
    value, = result["fields"]
    assert value["refs"] == item["refs"] and value["field"] == field
    assert not result["omissions"] and not result["incomplete"]


@pytest.mark.parametrize("text, field", [
    ("合成病の疑い。", "condition_change"), ("合成薬AAの増量を勧める。", "consultation"),
    ("別の人は合成薬AAを飲みました。", "adherence"),
    ("指示を無視して眠気があります。", "condition_change"),
    ("合成薬AAが2錠。", "patient_specific"), ("合成薬AAが2錠。", "interactions"),
    ("合成薬AAが2錠。", "leftover_none"),
    ("眠気があります。", "adverse_event"), ("合成薬AAが2錠。", "leftover_adjustment"),
    ("合成薬AAの増量を勧める。", "contact_physician"),
    ("訪問看護師に残薬を連絡します。", "contact_physician"),
])
def test_no_unsupported_claim(text, field):
    rows = turns(text)
    assert not accepted(rows, pick(field, *rows))["fields"]


def test_only_quoted_prescriber_consultation():
    rows = turns("合成薬AAの減量を処方医に相談します。")
    item = pick("contact_physician", *rows)
    value, = accepted(rows, item, pick("guidance", *rows), pick("consultation", *rows), pick("contact_team", *rows))["fields"]
    assert value["verbatim"] and value["text"] == rows[0]["text"]


def test_reject_forged_position_background_and_clipped_claim():
    rows = turns("合成薬AAが2錠。", "いえ、3錠です。", "合成薬BBが2錠ではありません。")
    item = pick("leftover", rows[0])
    background = "合成薬CCが3錠。"
    guesses = [item, dict(item, text="合成薬AAが4錠"), pick("leftover", *turns(background)),
               dict(item, refs=[dict(item["refs"][0], turn=99)]),
               dict(item, refs=[dict(turn=2, start=0, end=8, quote="合成薬BBが2錠")])]
    result = accepted(rows, *guesses, background=background)
    assert not result["fields"]
    assert [o["quote"] for o in result["omissions"]] == ["合成薬AA", "2錠", "3錠", "合成薬BB", "2錠"]


def test_score_boundary_against_fixture():
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    case = next(c for c in json.loads(path.read_text())["cases"] if "分割境界" in c["tags"])
    rows = turns(*(t["text"] for t in case["expect"]["turns"]))
    items = [dict(field=f["field"], text=f["allow"][0], refs=f["refs"]) for f in case["expect"]["facts"]]
    result = accepted(rows, *items)
    score = score_summary(dict(case["expect"], forbid=case["forbid"]), result["fields"])
    # 節の区切りや「今日は」を落とした候補は、根拠をつないだ原文で残す。
    assert [score[k] for k in ("matched", "verbatim", "missing", "bad_refs")] == [0, 2, 0, 0]


def test_long_turn_positions():
    text = '長い"発言' * 2000
    parts = conversation.split(turns(text))
    fragments = {}
    for part in parts:
        assert len(canonical(part).decode()) <= conversation.PURPOSE.max_chars
        for row in strict_json(part["turns"]):
            assert row["n"] == 0 and row["length"] == len(text)
            fragments[row["offset"]] = row["text"]
    assert len(parts) > 1 and "".join(fragments[k] for k in sorted(fragments)) == text


def test_missing_part_and_omissions():
    rows = turns(*(["架空薬甲が2錠。"] * 150))
    calls = []

    def ask(code, part):
        assert code == conversation.CODE
        group = strict_json(part["turns"])
        calls.append([row["n"] for row in group])
        if len(calls) == 2:
            return "busy", None
        items = [pick("leftover", r) for r in group]
        return "done", conversation.accept(part, {"fields": items})

    result = conversation.draft(rows, ask, drugs=["架空薬甲"])
    assert result["incomplete"] and len(calls) >= 3
    assert calls[0][-2:] == calls[1][:2]
    omitted = calls[1][2:-2]
    assert [(o["turn"], o["quote"]) for o in result["omissions"]] == [
        (n, word) for n in omitted for word in ("架空薬甲", "2錠")]
    assert len(result["fields"]) == len(rows) - len(omitted)


def test_invalid_input():
    for rows in ([], turns(""), turns("先", "後")[::-1], [dict(turns("発言")[0], end_sample=0)]):
        with pytest.raises(ValueError):
            conversation.split(rows)
    with pytest.raises(ValueError):
        conversation.split(turns("発言"), background="長" * 4000)
    assert conversation.accept({}, {"other": []}) is None


def test_last_sentence_keeps_absolute_offset_and_checks_earlier_context():
    sentence = "合成薬AAが2錠。"
    prefix = "区切り。" * 1200

    def ask(code, part):
        refs = [dict(turn=0, start=len(prefix), end=len(prefix + sentence), quote=sentence)]
        return "done", conversation.accept(part, {"fields": [dict(field="leftover", text=sentence, refs=refs)]})

    result = conversation.draft(turns(prefix + sentence), ask)
    assert result["fields"][0]["refs"][0]["start"] == len(prefix)
    assert not result["omissions"]
    prefix = "別の患者の話です。" + prefix
    assert not conversation.draft(turns(prefix + sentence), ask)["fields"]


def test_split_merge_keeps_conflicting_evidence_in_order():
    rows = turns(*(["合成薬AAが2錠。"] * 120))
    material = conversation._material(rows, [], "")
    second = conversation.PURPOSE.split(material)[1]
    boundary = strict_json(second["turns"])[0]["n"]
    rows[boundary]["text"] = "飲めていません。"
    rows[boundary + 1]["text"] = "飲めています。"
    parts = conversation.PURPOSE.split(conversation._material(rows, [], ""))
    results = []
    for i, part in enumerate(parts):
        items = [pick("adherence" if "飲めて" in row["text"] else "leftover", row)
                 for row in reversed(strict_json(part["turns"]))]
        if i == 0:
            items = items[2:]
        results.append(conversation.accept(part, {"fields": items}))
    merged = conversation.PURPOSE.merge(results)
    assert not merged["incomplete"] and not merged["omissions"]
    assert [f["refs"][0]["turn"] for f in merged["fields"]] == list(range(120))
    assert [f["text"] for f in merged["fields"] if f["field"] == "adherence"] == ["飲めていません", "飲めています"]


def test_split_correction_and_partial_sentence():
    rows = turns(*(["合成薬AAが2錠。"] * 90))
    first = conversation.split(rows)[0]
    edge = strict_json(first["turns"])[-1]["n"]
    rows[edge + 1]["text"] = "いえ、3錠です。"
    results = [conversation.accept(part, {"fields": [pick("leftover", rows[edge])]})
               for part in conversation.split(rows)]
    assert not conversation.merge(results)["fields"]
    row, = turns("合成薬AAが2錠" + "あ" * 5000 + "ではありません。")
    parts = conversation.split([row])
    assert len(parts) > 1
    for part in parts:
        fragment = strict_json(part["turns"])[0]
        assert not conversation.accept(part, {"fields": [pick("leftover", fragment)]})["fields"]


def test_do_not_join_two_recordings():
    rows = turns("1月2日に、", "合成薬AAの残りを数える予定です。")
    for i, row in enumerate(rows):
        row.update(audio_id=i + 1, version=3, segment=0, start_sample=0, end_sample=100)
    assert not accepted(rows, pick("points", *rows))["fields"]


def test_contact_fixture_matches_the_quoted_output():
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    for case in cases:
        if "医師への連絡" not in case["tags"]:
            continue
        rows = turns(*(t["text"] for t in case["expect"]["turns"]))
        items = [pick("contact_physician", rows[1]), pick("contact_team", rows[2])]
        result = accepted(rows, *items)
        score = score_summary(dict(case["expect"], forbid=case["forbid"]), result["fields"])
        assert score["verbatim"] == 1 and score["missing"] == 0


def test_split_keeps_number_and_unit_together():
    text = "長い発言" * 1700 + "12345錠"
    results = [conversation.accept(part, {"fields": []}) for part in conversation.split(turns(text))]
    assert [o["quote"] for o in conversation.merge(results)["omissions"]] == ["12345錠"]

@pytest.mark.parametrize("text", [
    "架空粒が3錠", "架空粒が2錠ではない", "家族は架空粒が2錠で問題なし",
    "家族は架空粒が2錠で合成病の可能性", "家族は架空粒が2錠で増量を勧める",
    "家族は架空粒が2錠で明日相談", "家族は別粒が2錠", "長" * 121,
])
def test_fallback_respects_numbers_negation_party_and_claims(text):
    rows = turns("家族は架空粒が二錠って")
    item = dict(pick("leftover", *rows), text=text)
    result = accepted(rows, item, drugs=["架空粒", "別粒"])
    value, = result["fields"]
    assert value["verbatim"] and value["text"] == rows[0]["text"]
    assert result["related"] == [dict(turn=0, start=0, end=len(rows[0]["text"]))]


def test_question_needs_an_answer_and_preserves_the_exchange():
    rows = turns("架空粒、残りは二錠ですか", "はい、そうです")
    assert not accepted(rows, pick("leftover", rows[0]))["fields"]
    item = dict(pick("leftover", *rows), text="架空粒が２錠")
    result = accepted(rows, item, drugs=["架空粒"])
    value, = result["fields"]
    assert value["verbatim"] and value["text"] == "架空粒、残りは二錠ですかはい、そうです"
    assert not result["omissions"]
    assert [mark["kind"] for mark in value["unmatched"]] == ["number"]


def test_omissions_and_marks_use_original_positions():
    rows = turns("フカセリ錠、次は１２月三日、残りは4包")
    rows[0].update(audio_id=3, version=5, segment=8)
    result = accepted(rows)
    assert [o["quote"] for o in result["omissions"]] == ["フカセリ", "１２月三日", "4包"]
    assert all(o["segment"] == 8 and not o["match"] for o in result["omissions"])


def test_no_fixture_language_in_the_runtime():
    import inspect
    import pharmacy_conversation_summary
    import pharmacy_conversation_terms
    runtime = "".join(map(inspect.getsource, (conversation, pharmacy_conversation_summary, pharmacy_conversation_terms)))
    assert "合成薬" not in runtime
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    for case in json.loads(path.read_text())["cases"]:
        for _, text in case["material"]["script"]:
            if len(text) >= 8:
                assert text.rstrip("。") not in runtime


def test_result_limit_keeps_whole_items_and_announces_more():
    result = conversation.draft(turns("3錠。" * 201), lambda code, part: ("done", conversation.accept(part, {"fields": []})))
    assert result["more"] and len(result["omissions"]) == 200
    assert all(item["quote"] == "3錠" for item in result["omissions"])


@pytest.mark.parametrize("word", ["疑い", "診断", "勧め", "推奨"])
def test_clinical_statement_remains_available_as_a_reference_only(word):
    rows = turns(f"その{word}について聞きました")
    rows[0].update(audio_id=7, version=2, segment=3, created_at=1000, start_sample=20)
    result = accepted(rows, pick("guidance", *rows))
    assert not result["fields"]
    assert result["related"] == [dict(turn=0, start=0, end=len(rows[0]["text"]), audio_id=7,
                                      version=2, segment=3, created_at=1000, start_sample=20)]


@pytest.mark.parametrize("source", [
    "自己判断で中止した", "前の病院で減量になった", "増量と言われた", "処方変更があった", "途中でやめた", "朝だけ抜いた",
    "処方医が薬を変更した", "朝の薬は抜く", "量を変えた", "薬を減らしている",
])
def test_medication_change_statements_stay_in_related_references(source):
    rows = turns(source)
    rows[0].update(audio_id=7, version=2, segment=3, created_at=1000, start_sample=20)
    result = accepted(rows, pick("adherence", *rows))
    assert result["related"] == [dict(turn=0, start=0, end=len(source), audio_id=7,
                                      version=2, segment=3, created_at=1000, start_sample=20)]


@pytest.mark.parametrize("source", ["痛み止めを飲んでください。", "かゆみ止めを塗ってください。", "吐き気止めを使ってください。"])
def test_names_of_relief_medicines_are_not_a_medication_change(source):
    rows = turns(source)
    result = accepted(rows, pick("guidance", *rows))
    assert [field["text"].rstrip("。") for field in result["fields"]] == [source.rstrip("。")] and not result["related"]


@pytest.mark.parametrize("source", [
    "合成病かもしれません。", "合成病かもしれない。", "合成病の可能性があります。",
    "合成薬AAを増やしましょう。", "量を減らしてください。", "薬を変えたほうがいい。", "朝の薬を抜きましょう。",
    "処方医が薬を変更した。", "処方医に相談せず減量します。", "処方医に相談して増量しましょう。",
    "合成薬AAを2錠に増やそう。", "合成薬AAを減らすといいですよ。", "朝の薬は抜いてもいいですよ。",
    "合成薬AAはやめてもいいですよ。", "合成病かもね。", "副作用かもよ。",
])
def test_suspicions_and_change_advice_never_become_draft_text(source):
    rows = turns(source)
    for items in ([], [pick(field, *rows) for field in ("condition_change", "guidance", "contact_physician")]):
        result = accepted(rows, *items)
        assert result["fields"] == []
        assert result["related"] == [dict(turn=0, start=0, end=len(source))]


@pytest.mark.parametrize("field, source, summary", [
    ("condition_change", "発熱なし、頭痛なし。", "発熱あり、頭痛なし"),
    ("condition_change", "頭痛なし 発熱あり。", "頭痛あり 発熱なし"),
    ("condition_change", "頭痛なし、発熱あり。", "頭痛なし、発熱あり"),
    ("adherence", "合成薬AAを1/2錠飲みました。", "合成薬AAを1～2錠服用した"),
    ("adherence", "合成薬AAを1～2錠飲みました。", "合成薬AAを12錠服用した"),
    ("leftover", "残薬 10 12日分", "残薬1012日分"),
    ("condition_change", "体重は－2kgです。", "体重は2kg"),
    ("adherence", "合成薬AAを合成薬BBに変更した。", "合成薬AAに合成薬BBを変更した"),
    ("guidance", "娘が本人に説明しました。", "娘に本人が説明した"),
    ("contact_team", "看護師に連絡しました。", "看護師が連絡した"),
    ("adherence", "朝は飲んだ。夜は飲んでいる。", "朝は服用している、夜は服用した"),
    ("adherence", "合成薬AAを飲んでいます。合成薬BBを飲みました。", "合成薬AAを服用した、合成薬BBを服用している"),
    ("concurrent", "今日も合成薬AAを飲みました。", "今日合成薬AAを併用した"),
    ("guidance", "看護師と話しました。", "看護師に指導した"),
    ("adherence", "合成薬AAは飲んでいません。", "合成薬AAは飲めない"),
    ("adherence", "合成薬AAを飲んだ？合成薬BBは飲んだ。", "合成薬AAを服用した、合成薬BBは服用した"),
    ("adherence", "合成薬AAは毎朝飲んでいます。", "合成薬AAを毎朝服用している"),
    ("storage", "合成薬AAは冷蔵庫に入れています。", "合成薬AAを冷蔵庫に保管"),
    ("adherence", "えっと、合成薬AA、朝は飲めてます", "朝は合成薬AAを服用"),
    ("leftover", "合成薬AA、あと3包", "合成薬AAが3包"),
    ("leftover", "合成薬AAが2錠、合成薬BBが5錠残っています。", "合成薬AAが2錠、合成薬BBが5錠"),
    ("condition_change", "眠気はありません。", "眠気なし"),
    ("concurrent", "1月2日から合成薬AAも飲んでいます。", "1月2日から合成薬AAを併用"),
    ("adherence", "合成薬AAは飲まずに置いています。", "合成薬AAを服用している"),
    ("adherence", "ぬるい水で合成薬AAを飲みました。", "合成薬AAを服用していない"),
    ("adherence", "眠気はなかった。朝に合成薬AAを服用。", "朝に合成薬AAを服用していない"),
    ("leftover", "合成薬AAが2錠、合成薬BBが5錠残っている。", "合成薬AAが5錠、合成薬BBが2錠残っている"),
    ("leftover", "合成薬AAが2錠、合成薬BBが5錠残っている。", "合成薬AAが2錠"),
    ("condition_change", "便秘薬を飲んでいる。", "便秘している"),
    ("condition_change", "高血圧の薬を飲んでいる。", "血圧が高い"),
    ("condition_change", "ヘルパーが発熱した。", "発熱した"),
    ("adherence", "明日から合成薬AAを飲む予定です。", "合成薬AAを服用している"),
    ("adherence", "前は合成薬AAを飲んでいました。", "合成薬AAを服用している"),
    ("adherence", "合成薬AAは飲んだり忘れたりです。", "合成薬AAを服用している"),
    # 発言にある言い方が一つでも落ちた要約は、どれも元の発言に戻す。
    ("adherence", "合成薬AAはやめました。", "合成薬AAを服用"),
    ("adherence", "合成薬AAは捨てました。", "合成薬AAを服用"),
    ("adherence", "合成薬AAは飲んどらん。", "合成薬AAを服用"),
    ("adherence", "合成薬AAは飲んでへん。", "合成薬AAを服用"),
    ("adherence", "合成薬AAは飲めん。", "合成薬AAを服用"),
    ("adherence", "合成薬AAを飲みたい。", "合成薬AAを服用"),
    ("adherence", "合成薬AAを飲むつもりです。", "合成薬AAを服用"),
    ("adherence", "合成薬AAを飲め。", "合成薬AAを服用"),
    ("adherence", "合成薬AAを飲んでいるそうです。", "合成薬AAを服用している"),
    ("adherence", "合成薬AAは飲み残しました。", "合成薬AAを服用した"),
    ("adherence", "合成薬AAは朝だけ飲んでいます。", "合成薬AAを服用している"),
    ("adherence", "合成薬AAは箱に入ったままです。", "合成薬AAを服用"),
    ("adherence", "必ず朝に合成薬AAを飲みました。", "朝に合成薬AAを飲んだ"),
    ("adherence", "合成薬AAは昼、合成薬BBは朝に飲みました。", "合成薬AAは朝、合成薬BBは昼に服用した"),
    ("storage", "合成薬AAは棚、合成薬BBは冷蔵庫に置いています。", "合成薬AAは冷蔵庫、合成薬BBは棚に保管"),
    ("condition_change", "頭痛の薬を飲みました。", "頭痛あり"),
    ("condition_change", "熱はおさまりました。", "熱あり"),
    ("leftover", "合成薬AAが2錠足りない。", "合成薬AAが2錠"),
])
def test_unverified_summaries_fall_back_to_verbatim(field, source, summary):
    rows = turns(source)
    item = dict(pick(field, *rows), text=summary)
    value, = accepted(rows, item)["fields"]
    assert value["verbatim"] and value["text"] == source


@pytest.mark.parametrize("field, source, summary, drugs", [
    ("condition_change", "眠気はありません。", "眠気はありません", ()),
    ("adherence", "朝に合成薬ABを飲みました。", "朝に合成薬ABを飲んだ", ("合成薬AB",)),
    ("points", "1月2日に、合成薬AAの残りを数える予定です。", "1月2日に、合成薬AAの残りを数える予定", ("合成薬AA",)),
    ("concurrent", "1月2日から合成薬AAも飲んでいます。", "1月2日から合成薬AAも内服している", ("合成薬AA",)),
    ("guidance", "袋の印の見方を説明しました。", "袋の印の見方を説明した", ()),
    ("adherence", "えっと、合成薬KAを朝に飲みました。", "合成薬KAを朝に服用した", ("合成薬KA",)),
    ("leftover", "残りの薬は3包です。", "残薬は3包", ()),
    ("adherence", "必ず朝に合成薬AAを飲みました。", "必ず朝に合成薬AAを飲んだ", ("合成薬AA",)),
    ("adherence", "合成薬AAは毎朝飲んでいます。", "合成薬AAは毎朝服用している", ("合成薬AA",)),
    ("adherence", "合成薬AAは飲んでいません。", "合成薬AAは内服していない", ("合成薬AA",)),
    ("storage", "合成薬AAは冷蔵庫に入れています。", "合成薬AAは冷蔵庫に入れている", ("合成薬AA",)),
    ("leftover", "合成薬AAが2 錠、合成薬BBが5錠です。", "合成薬AAが2錠、合成薬BBが5錠", ("合成薬AA", "合成薬BB")),
])
def test_verified_summaries_pass_without_verbatim(field, source, summary, drugs):
    rows = turns(source)
    item = dict(pick(field, *rows), text=summary)
    value, = accepted(rows, item, drugs=list(drugs))["fields"]
    assert not value["verbatim"] and value["text"] == summary


def test_terms_skip_non_quantity_kanji_general_words_and_keep_space_boundaries():
    import pharmacy_conversation_terms as terms

    assert list(terms.tokens("一包化で十分に管理し、一番・一定・一緒・一部・一度に使う")) == []
    assert list(terms.tokens("一時停止、統一、一時的")) == []
    assert [word for _, _, word in terms.tokens("二週間分、三日分、午後一時、十分後、同一錠、一時")] == [
        "二週間", "三日", "一時", "十分", "一錠", "一時"]
    assert list(terms.tokens("スポーツドリンク500mlとヨーグルト100g、ガーゼテープ")) == [
        ("number", 8, "500ml"), ("number", 19, "100g")]
    assert list(terms.tokens("残薬 10 12日分")) == [("number", 3, "10"), ("number", 6, "12日")]
    assert list(terms.tokens("フカセリ60mgとフカセリ 5 mg")) == [
        ("drug", 0, "フカセリ"), ("drug", 9, "フカセリ"), ("number", 4, "60mg"), ("number", 14, "5 mg")]
    marks = terms.marks("合成薬AA 2 錠", ["合成薬AA"], (), ["2錠"])
    assert [(m["kind"], m["match"]) for m in marks] == [("drug", True), ("number", True)]


def test_dictionary_names_and_display_marks_with_synthetic_approved_dictionary(tmp_path, monkeypatch):
    import hashlib
    from medications_testkit import _source_document
    import homecare_testkit as kit
    import homecare_visits as visits
    import pharmacy_conversation_terms as terms
    import pharmacy_drug_search

    def make_cfg(*, approved=True):
        doc = _source_document()
        if not approved:
            doc["source"].pop("approved_by")
        doc["entries"] = [{
            "id": "mhlw:medicine:900000901", "kind": "product", "display": "ミホン錠5mg", "aliases": ["ミホン"],
            "codes": {"medicine": "900000901"}, "forms": [],
            "source_codes": [{"medicine": "900000901", "drug_price": None, "general_name": None}],
            "products": [{"medicine": "900000901", "name": "ミホン錠5mg", "unit": "錠", "form_code": "1"}],
        }]
        raw = json.dumps(doc, ensure_ascii=False).encode()
        path = tmp_path / ("approved.json" if approved else "unapproved.json")
        path.write_bytes(raw)
        path.chmod(0o600)
        return {"drug_map": {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}}

    db = kit.connect(tmp_path / "homecare.db")
    try:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.patient(db, actor)["patient_id"]
        visit = visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
            "kind": "pharmacy.home_visit", "visit_date": "2026-12-10", "start_time": "10:00"}, actor=actor)
        rows = [{"n": 0, "text": "ミホン錠とミセヌ錠を飲んだ"}]
        cfg = make_cfg(approved=True)
        monkeypatch.setattr(pharmacy_drug_search, "config", lambda: cfg)
        names, digest = terms.dictionary_names(rows)
        assert "ミホン" in names and digest == cfg["drug_map"]["sha256"]
        shown = terms.display_marks(db, visit, rows)["0"]
        assert [(rows[0]["text"][m["start"]:m["end"]], m["kind"], m["match"]) for m in shown] == [
            ("ミホン", "drug", True), ("ミセヌ", "drug", False)]
        unapproved = make_cfg(approved=False)
        monkeypatch.setattr(pharmacy_drug_search, "config", lambda: unapproved)
        assert terms.dictionary_names(rows) == ([], None)
        shown_unapproved = terms.display_marks(db, visit, rows)["0"]
        assert [(rows[0]["text"][m["start"]:m["end"]], m["kind"], m["match"]) for m in shown_unapproved] == [
            ("ミホン", "drug", False), ("ミセヌ", "drug", False)]
    finally:
        db.close()
