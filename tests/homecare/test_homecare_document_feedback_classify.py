"""推論の候補の修正の分類（documents D02, #1112）。文面・薬名・診断名はすべて合成で、一時台帳だけを使う。"""
import json

import pytest

import homecare_document_checks as checks
import homecare_document_feedback as feedback
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_store
from homecare_document_contract import Field
from test_homecare_document_pipeline import get, registry_with, save, world as world

FIELD = Field("assessment", "multiline", required=False, generation="llm_candidate", checks=("core.excerpt",))
WORDS = ("合成薬A", "合成薬B", "合成肺炎", "重症", "軽症")


def terms(text):
    return [word for word in WORDS if word in text]


def registry_reading(declared, before="痛みはない。"):
    """before を候補に返し、declared を api.DOCUMENT_TERMS に登録した職種。"""
    registry = registry_with(candidates=lambda materials, items: {"assessment": before})
    next(module for module in registry.modules if module.name == "nursing").api.DOCUMENT_TERMS = declared
    return registry


STYLE = [
    ("痛みはない。", "痛みはありません。"),
    ("副作用はなかった。", "副作用はありませんでした。"),
    ("合成薬Aを1日3回、1回5mg服用している。", "合成薬Aを1日3回、1回5mg服用しています。"),
    ("服用していなかった。", "服用していませんでした。"),
    ("残薬を確認した。", "残薬を確認しました。"),
    ("注意が必要である。", "注意が必要です。"),
    ("残薬を確認した。", "・残薬を確認しました"),  # 書式も一緒に変えたものは文体に数える
]
FORMAT = [
    ("残薬なし。", "残薬なし"),
    ("残薬なし。発熱あり。", "・残薬なし\n・発熱あり"),
    ("残薬なし。発熱あり。", "残薬なし。\n\n発熱あり。"),
    ("残薬なし。発熱あり。咳あり。", "・残薬なし。発熱あり\n・咳あり"),
]
# 文体や書式だけの変更に見せかけた、意味の変わる修正。
DISGUISED = [
    ("合成薬Aを5mg服用している。", "合成薬Aを10mg服用しています。", "figures"),
    ("1.5錠を服用している。", "1。5錠を服用しています。", "figures"),
    ("合成薬Aを5mg服用している。", "合成薬Aを5g服用しています。", "units"),
    ("5錠を服用している。", "5包を服用しています。", "units"),
    ("合成薬Aを服用している。", "合成薬Bを服用しています。", "terms"),
    ("合成肺炎である。", "重症です。", "terms"),
    ("軽症だ。", "重症です。", "terms"),
    ("痛みはない。", "痛みはあります。", "negation"),
    ("痛みはない。", "痛みはなさそうです。", "negation"),
    ("痛みがある。", "痛みがあるようです。", "certainty"),
    ("本人が管理している。", "家族が管理しています。", "subject"),
    ("明日服用する。", "服用します。", "period"),
]
UNDECIDED = [
    ("服用している。", "服用していました。", "unlisted"),  # 時制
    ("一日二回服用している。", "一日三回服用しています。", "unlisted"),
    ("長女が管理している。", "次女が管理しています。", "unlisted"),
    ("合成薬を飲んだ。", "合成薬を飲んである。", "unlisted"),
    ("薬をさします。", "薬をさする。", "unlisted"),
    ("発熱あり。咳あり。", "咳あり。発熱あり。", "unlisted"),
    ("- 5mg", "5mg", "unlisted"),  # 負の数かもしれない
    ("痛みはある。", "痛みはありますか？", "unreadable"),
    ("発熱\nなし", "発熱。\nなし。", "unreadable"),  # 行をまたぐ文かもしれない
    ("家族：痛みあり。発熱あり。", "家族：痛みあり。\n発熱あり。", "unreadable"),  # 見出しの掛かる範囲
    # 箇条書きの上の、記号の無い行も見出しかもしれない。
    ("昨日\n・転倒あり\n・発熱なし", "・昨日\n・転倒あり\n・発熱なし", "unreadable"),
    ("家族より\n・痛みあり\n・発熱なし", "家族より。痛みあり。発熱なし。", "unreadable"),
    ("合成薬A\n・合成薬B中止。", "合成薬A。合成薬B中止。", "unreadable"),
    ("残薬なし。合成薬A\n・転倒あり", "残薬なし。合成薬A。転倒あり。", "unreadable"),
]


@pytest.mark.parametrize("before,after,expected", [
    *((*pair, ("L0", "style")) for pair in STYLE), *((*pair, ("L1", "format")) for pair in FORMAT),
    *((before, after, ("L3", code)) for before, after, code in DISGUISED),
    *((before, after, ("undetermined", code)) for before, after, code in UNDECIDED)])
def test_only_the_listed_ways_of_writing_count_as_style_or_format(before, after, expected):
    assert feedback.classify(before, after, FIELD, terms) == expected
    assert feedback.classify(after, before, FIELD, terms) == expected


@pytest.mark.parametrize("mark", ["\n", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_a_heading_is_not_taken_as_a_list_line_after_any_line_break(mark):
    heading = f"・残薬なし{mark}昨日{mark}・転倒あり"
    assert feedback.classify(heading, f"・残薬なし{mark}・昨日{mark}・転倒あり", FIELD, terms) == ("undetermined", "unreadable")
    # 箇条書きだけの並びは、どの区切りでも書式の違いとして読む。
    assert feedback.classify("残薬なし。発熱あり。", f"・残薬なし{mark}・発熱あり", FIELD, terms) == ("L1", "format")


@pytest.mark.parametrize("reader", [
    None, lambda text: None, lambda text: "合成薬A", lambda text: [1], lambda text: 1 / 0,
], ids=["unregistered", "undecided", "string", "not_words", "raises"])
def test_a_style_change_is_not_accepted_without_a_reading_of_the_words(reader):
    level, reason = feedback.classify("痛みはない。", "痛みはありません。", FIELD, reader)
    assert level == "undetermined" and reason == ("unregistered" if reader is None else "unreadable")


@pytest.mark.parametrize("kind,before,after", [
    ("lines", ["痛みはない。"], ["痛みはありません。"]), ("integer", 1, 2), ("choice", "痛みはない。", "痛みはありません。"),
    ("multiline", "痛みはない。", None),
    ("multiline", "痛みはない。" * checks.MAX_SOURCE_CHARS, "痛みはありません。"),
])
def test_values_that_are_not_readable_text_are_undetermined(kind, before, after):
    field = Field("assessment", kind, choices=("痛みはない。",) if kind == "choice" else ())
    assert feedback.classify(before, after, field, terms) == ("undetermined", "unreadable")


# ---- 確定の記録 ----

def recorded(db, actor, document_id, registry, after, *, later=None):
    """候補を返す生成の後、after を保存して確定し、残った (結果, 分類) を返す。"""
    pipeline.generate(db, registry, document_id, actor=actor, suggest=True)
    save(db, actor, document_id, {"memo": "合成の所見", "assessment": after})
    draft = get(db, document_id)
    with homecare_store.transaction(db):
        lifecycle.confirm_tx(db, later or registry, document_id, expected_version=draft["version"],
                             expected_digest=draft["digest"], actor=actor)
    return [tuple(row) for row in db.execute("SELECT outcome,level FROM document_feedback")]


@pytest.mark.parametrize("before,after,level", [
    (*STYLE[0], "L0"), (*FORMAT[1], "L1"),
    *((before, after, "undetermined") for before, after, _code in DISGUISED + UNDECIDED)])
def test_the_confirmation_records_the_level_of_the_edit(world, before, after, level):
    db, actor, _visit, document_id = world
    registry = registry_reading({"nursing.note": terms}, before)
    assert recorded(db, actor, document_id, registry, after) == [("edited", level)]


@pytest.mark.parametrize("after,outcome", [("痛みはない。", "accepted"), (None, "rejected")])
def test_a_candidate_that_was_not_edited_has_no_level(world, after, outcome):
    db, actor, _visit, document_id = world
    registry = registry_reading({"nursing.note": terms})
    assert recorded(db, actor, document_id, registry, after) == [(outcome, "undetermined")]


@pytest.mark.parametrize("declared", [
    None, {}, {"nursing.letter": terms}, {"nursing.note": "合成薬A"}, [terms], {"nursing.note": lambda text: 1 / 0},
], ids=["none", "empty", "another_kind", "not_callable", "not_a_mapping", "raises"])
def test_a_kind_without_a_usable_registration_is_recorded_as_undetermined(world, declared):
    db, actor, _visit, document_id = world
    registry = registry_reading(declared)
    assert recorded(db, actor, document_id, registry, STYLE[0][1]) == [("edited", "undetermined")]


@pytest.mark.parametrize("sign", ["figures", "units", "negation", "certainty", "subject", "period", "terms"])
def test_the_kept_digests_differ_when_only_a_sign_differs(sign):
    signals, pieces = feedback._read("合成薬Aを5mg服用している。", FIELD, terms)
    kept = feedback._forms((signals, pieces))
    changed = feedback._forms((signals | {sign: "違う印"}, pieces))
    assert sign in signals and set(kept) == set(changed) == {"L0", "L1"}
    assert all(kept[level] != changed[level] for level in kept)


def test_an_edit_whose_words_are_read_differently_at_the_confirmation_is_undetermined(world):
    db, actor, _visit, document_id = world
    registry, later = (registry_reading({"nursing.note": lambda text, words=words: words}) for words in ([], ["重症"]))
    assert recorded(db, actor, document_id, registry, STYLE[0][1], later=later) == [("edited", "undetermined")]


def test_words_that_become_unreadable_before_the_confirmation_do_not_block_it(world):
    db, actor, _visit, document_id = world
    registry, later = registry_reading({"nursing.note": terms}), registry_reading({"nursing.note": lambda text: 1 / 0})
    assert recorded(db, actor, document_id, registry, STYLE[0][1], later=later) == [("edited", "undetermined")]


@pytest.mark.parametrize("change", [
    "json_remove(binding_json,'$.candidates.assessment.forms')",
    "json_set(binding_json,'$.candidates.assessment.forms',json('[1]'))",
    "json_set(binding_json,'$.candidates.assessment.forms',json('{\"L0\":null,\"L1\":{}}'))",
], ids=["older_binding", "list", "not_digests"])
def test_a_binding_without_readable_forms_still_records_the_outcome(world, change):
    db, actor, _visit, document_id = world
    registry = registry_reading({"nursing.note": terms})
    db.execute("CREATE TEMP TRIGGER older AFTER UPDATE ON document_sessions "
               "WHEN json_type(NEW.binding_json,'$.candidates.assessment.forms')='object' "
               "AND json_type(NEW.binding_json,'$.candidates.assessment.forms.L1')='text' "
               f"BEGIN UPDATE document_sessions SET binding_json={change} WHERE session_id=NEW.session_id; END")
    assert recorded(db, actor, document_id, registry, STYLE[0][1]) == [("edited", "undetermined")]


def test_no_text_reaches_the_ledger_or_the_log(world, caplog, capfd):
    db, actor, _visit, document_id = world
    before, after = "合成薬Aを5mg服用している。", "合成薬Aを5mg服用しています。"
    registry = registry_reading({"nursing.note": terms}, before)
    assert recorded(db, actor, document_id, registry, after) == [("edited", "L0")]
    held = json.loads(db.execute("SELECT binding_json FROM document_sessions").fetchone()[0])["candidates"]["assessment"]
    assert set(held) == {"digest", "check", "forms"} and set(held["forms"]) == {"L0", "L1"}
    assert all(len(digest) == 64 and set(digest) <= set("0123456789abcdef") for digest in held["forms"].values())
    kept = json.dumps([tuple(row) for table in ("document_feedback", "document_sessions", "audit_events")
                       for row in db.execute(f"SELECT * FROM {table}")], ensure_ascii=False)
    printed = capfd.readouterr()
    seen = kept + caplog.text + printed.out + printed.err
    assert not any(text in seen for text in ("合成薬A", "5mg", "服用"))
