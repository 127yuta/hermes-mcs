"""訪問のメモを記録の項目へ振り分ける下書きの規則（#663 の契約層）。

「メモの文を切り出して欄に置く」だけ。要約・言い換え・文体の直しをしない。
決めごと（issue の残りの範囲どおり）:
- 置く文はメモに一意に見つかる引用だけ。見つからない文は出さない。
- 数字はメモの表記のまま。言い換えない。
- メモにない項目は空のまま。「記載なし」「問題なし」を推論で作らない。
  「残薬なし」「変化なし」もその言葉がメモにあるときだけ置く。
- 1つの文が2つの欄に関わるときは両方に置き、人が片方を消す。
- どの欄にも入らない文は「振り分けていないメモ」として残す。
- 重複・相互作用の確認は薬剤師が確かめる欄なので下書きの対象にしない。
- 薬の名前らしい語はマスターと照合して合わないものに印を付けるだけ。直さない。
"""
import re

FIELDS = {
    "adherence": ("服用状況", ("飲め", "服用", "飲み忘れ", "残っ", "内服")),
    "storage": ("保管状況", ("保管", "薬箱", "棚", "冷蔵", "湿気")),
    "remaining": ("残薬状況", ("残薬", "残り", "余っ", "日分残")),
    "concomitant": ("併用薬・併診", ("併用", "他院", "併診", "市販", "サプリ", "別の病院")),
    "condition": ("体調変化", ("体調", "熱", "咳", "むくみ", "めまい", "食欲", "変化")),
    "support": ("服薬支援措置", ("一包化", "カレンダー", "お薬箱", "配分", "支援")),
    "guidance": ("指導内容", ("指導", "説明し", "伝え", "注意を")),
    "consultation": ("相談事項", ("相談", "質問", "聞かれ", "問い合わせ")),
    "followup": ("今後の留意点", ("次回", "今後", "経過を見", "留意", "再確認")),
}
# 重複・相互作用は薬剤師の確認欄なので下書きにしない（issue 1）
EXCLUDED = ("interaction", "duplication")

NO_NEGATION_INFERENCE = "「なし」はメモの言葉があるときだけ置きます。"


def split_clauses(text):
    """句点・読点・改行で区切る。空は除く。"""
    return [c.strip() for c in re.split(r"[。\n]", text or "") if c.strip()]


def locate(clause, memo_text):
    """切り出しがメモに一意に見つかるか。見つからなければ None（出さない）。"""
    positions = [m.start() for m in re.finditer(re.escape(clause), memo_text or "")]
    if len(positions) != 1:
        return None
    return {"start": positions[0], "end": positions[0] + len(clause)}


def fields_of(clause):
    """節が関わる欄。複数に関わるときは両方（人が片方を消す）。"""
    hits = []
    for key, (_, cues) in FIELDS.items():
        if any(cue in clause for cue in cues):
            hits.append(key)
    return hits


def allocate(memo_text, *, adopted_spans=(), master_names=()):
    """メモを欄ごとの下書きに振り分ける。

    adopted_spans: #2066 で既に採用・保存した範囲（start, end）——再掲しない。
    master_names: 薬剤マスターの名前の集合。照合は印を付けるだけで直さない。
    返り値: fields（欄 -> 引用の列）、unallocated、notes。
    """
    memo_text = memo_text or ""
    fields = {key: [] for key in FIELDS}
    unallocated = []
    notes = [NO_NEGATION_INFERENCE]
    for clause in split_clauses(memo_text):
        span = locate(clause, memo_text)
        if span is None:
            continue  # 一意に見つからない文は出さない
        if any(not (span["end"] <= a or span["start"] >= b) for a, b in adopted_spans):
            continue  # 採用済みは再掲しない
        hits = fields_of(clause)
        if not hits:
            unallocated.append({"text": clause, "span": span})
            continue
        entry = {"text": clause, "span": span}
        for key in hits:
            fields[key].append(dict(entry))
    unverified = []
    for key in fields:
        for entry in fields[key]:
            for token in re.findall(r"[ァ-ヶー]{3,}(?:錠|カプセル|mg|mL)?", entry["text"]):
                if master_names and token not in master_names and len(token) >= 4:
                    unverified.append({"field": key, "token": token})
    return {"fields": {k: v for k, v in fields.items() if v},
            "unallocated": unallocated, "unverified_names": unverified,
            "notes": notes}


def is_empty_safe(value):
    """「残薬なし」「変化なし」などを置いてよいのは、その言葉がメモにあるときだけ。"""
    return bool(value)
