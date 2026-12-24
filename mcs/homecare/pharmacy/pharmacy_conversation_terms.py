"""訪問会話の引用、抜け、文字の表示で同じ位置と処方との一致を使う。"""

import re
import unicodedata

import clinical_medication_text as medication
import drug_map
from mcs_util import fold_map
import pharmacy_directions
import pharmacy_drug_search
import pharmacy_prescriptions as prescriptions

_DIGITS = "〇一二三四五六七八九"
_KANJI = re.compile(r"[〇零一二三四五六七八九十百千]+")
_VALUE = r"(?:[0-9]+(?:[.][0-9]+)?|[〇零一二三四五六七八九十百千]+)"
_UNIT = r"(?:年|月|日|時|分|錠|包|個|枚|回|カプセル|mg|ml|g|%)"
_DATE = rf"(?:{_VALUE} *年 *)?{_VALUE} *月 *{_VALUE} *日|[0-9]{{4}}[-/][0-9]{{1,2}}[-/][0-9]{{1,2}}"
_NUMBER = re.compile(rf"(?P<date>{_DATE})|{_VALUE}(?: *{_UNIT})?", re.I)
# 飲食物は ml や g で量るので、量の単位は mg だけを薬名の手がかりにする。
_LIKE = re.compile(rf"[ァ-ヺー]{{2,}}?(?=(?:{medication.MED_FORMS}| *[0-9]+(?:[.][0-9]+)? *mg))", re.I)
_NON_DRUG_LIKE = frozenset({
    "ガーゼ", "サージカル", "マスキング", "セロハン", "ビニール", "アルミ", "プラスチック", "シート",
    "ガム", "メープル", "フルーツ", "オレンジ", "リンゴ", "バナナ", "イチゴ", "メロン", "ブドウ",
    "コーヒー", "ジュース", "スポーツドリンク", "ヨーグルト", "ゼリー", "アイス", "ミルク", "シロップ",
})
_TIME_AFTER_JUBUN = re.compile(r"^(?:間|後|前|ほど|ぐらい|くらい|たっ|経)")
_NON_QTY_BEFORE = frozenset("万統均唯単専画随不無同平正")
_NON_QTY_AFTER_BARE = frozenset("緒般度部時番定切方旦瞬生種連斉層貫概通休言週")
_QTY_AFTER_KANJI = frozenset("つ本袋箱滴貼杯缶瓶粒巻束組対割倍階段軒台件名歳才")
_COMBINING = frozenset(("\u3099", "\u309a", "\uff9e", "\uff9f"))


def _surface_map(raw, *, casefold=False):
    """NFKC 変換後の文字列と元の文字位置を返す。空白を詰めないため離れた数が結合しない。"""
    out, starts, ends = [], [], []
    i, n = 0, len(raw)
    while i < n:
        j = i + 1
        while j < n and (bool(unicodedata.combining(raw[j])) or raw[j] in _COMBINING):
            j += 1
        norm = unicodedata.normalize("NFKC", raw[i:j])
        for c in norm.casefold() if casefold else norm:
            out.append(" " if c.isspace() else c)
            starts.append(i)
            ends.append(j)
        i = j
    return "".join(out), starts, ends


def _decimal(match):
    value = match[0].replace("零", "〇")
    if all(c in _DIGITS for c in value):
        return "".join(str(_DIGITS.index(c)) for c in value)
    if not re.fullmatch(r"(?:[一二三四五六七八九]?千)?(?:[一二三四五六七八九]?百)?(?:[一二三四五六七八九]?十)?[一二三四五六七八九]?", value):
        return value
    total = digit = 0
    for c in value:
        if c in _DIGITS:
            digit = _DIGITS.index(c)
        else:
            total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[c]
            digit = 0
    return str(total + digit)


def normalized(text):
    return _KANJI.sub(_decimal, unicodedata.normalize("NFKC", text)).casefold()


def compact(text):
    """薬名・数値の照合用に空白を除いた正規化形を返す。"""
    return "".join(normalized(text).split())


def _skip_kanji_number(text, match):
    word = match[0]
    if not _KANJI.match(word):
        return False
    before = text[match.start() - 1] if match.start() > 0 else ""
    after = text[match.end():]
    if before in _NON_QTY_BEFORE:
        return True
    stripped = "".join(word.split())
    if stripped == "一包" and after.startswith("化"):
        return True
    if stripped == "十分" and not _TIME_AFTER_JUBUN.match(after):
        return True
    if stripped == "一時" and after[:1] in "的休停保預退帰":
        return True
    if stripped == "一分" and before == "部":
        return True
    if _KANJI.fullmatch(word):
        nxt = after[:1]
        if nxt and nxt in _NON_QTY_AFTER_BARE:
            return True
        if nxt and re.match(r"[一-龯々]", nxt) and nxt not in _QTY_AFTER_KANJI:
            return True
    return False


def dictionary_names(rows):
    """承認済み辞書のうち発言に現れた語だけを照合に使う。"""
    try:
        dictionary, _ = drug_map.approved_configured(pharmacy_drug_search.config())
    except (ValueError, OSError, RuntimeError):
        dictionary = None
    if not dictionary:
        return [], None
    names = set()
    for row in rows:
        text = fold_map(row["text"])[0]
        candidates = [*medication.written_medication_mentions(text), *re.finditer(r"[ァ-ヺーa-zA-Z]{2,}", text),
                      *_LIKE.finditer(text)]
        for match in candidates:
            if dictionary.resolve(match[0])["status"] in ("resolved", "ambiguous"):
                names.add(match[0])
    return sorted(names), dictionary.sha256


def prescription(db, patient, day):
    """開始日と終了日が分かる行だけを使う。発行日で服用開始日を補わない。"""
    names, values, versions = set(), set(), []
    offset = 0
    while True:
        page = prescriptions.effective_for_patient(db, patient, limit=50, offset=offset)
        for rx in page:
            if not rx["issued_on"] or rx["issued_on"] > day:
                continue
            for line in rx["lines"]:
                start, end = line["started_on"], line["ended_on"]
                if not start or start > day:
                    continue
                if not end and not line.get("unreadable_direction") and not any(pharmacy_directions.spacing(line)):
                    end = prescriptions.period_end(start, line["days"])
                if not end or end < day:
                    continue
                name = line["drug_name"]
                names.update((name, drug_map.split_surface(name)["base"]))
                for date in (start, end, rx["issued_on"]):
                    year, month, d = map(int, date.split("-"))
                    values.update((date, f"{month}月{d}日", f"{year}年{month}月{d}日"))
                for word in (name, line["dose"], line["usage"], f'{line["days"]}日' if line["days"] else "",
                             f'{line["per_day"]}回' if line["per_day"] else ""):
                    surf = _surface_map(word or "", casefold=True)[0]
                    values.update(compact(m[0]) for m in _NUMBER.finditer(surf) if not _skip_kanji_number(surf, m))
                if not versions or versions[-1][0] != rx["prescription_id"]:
                    versions.append([rx["prescription_id"], rx["version"]])
        if len(page) < 50:
            break
        offset += len(page)
    return sorted(names - {""}), sorted(values), versions


def tokens(raw, drugs=(), dictionary=()):
    surf, s_starts, s_ends = _surface_map(raw, casefold=True)
    flat, f_starts, f_ends = fold_map(raw, casefold=True)
    names = {fold_map(d, casefold=True)[0] for d in (*drugs, *dictionary)}
    spans = []
    for match in _LIKE.finditer(surf):
        word = raw[s_starts[match.start()]:s_ends[match.end() - 1]]
        if unicodedata.normalize("NFKC", word) not in _NON_DRUG_LIKE:
            spans.append((s_starts[match.start()], s_ends[match.end() - 1]))
    if names:
        pattern = "|".join(map(re.escape, sorted(names - {""}, key=len, reverse=True)))
        if pattern:
            spans.extend((f_starts[m.start()], f_ends[m.end() - 1]) for m in re.finditer(pattern, flat))
    last = 0
    for left, right in sorted(spans, key=lambda pair: (pair[0], -pair[1])):
        if left >= last:
            yield "drug", left, raw[left:right]
            last = right
    for match in _NUMBER.finditer(surf):
        if _skip_kanji_number(surf, match):
            continue
        yield match.lastgroup or "number", s_starts[match.start()], raw[s_starts[match.start()]:s_ends[match.end() - 1]]


def marks(text, drugs, dictionary, values):
    known = {fold_map(d, casefold=True)[0] for d in drugs}
    return [dict(start=start, end=start + len(word), kind=kind,
                 match=fold_map(word, casefold=True)[0] in known if kind == "drug" else compact(word) in values)
            for kind, start, word in sorted(tokens(text, drugs, dictionary), key=lambda t: t[1])]


def display_marks(db, visit, rows):
    """表示の薬名は処方か辞書にあれば一致。下書きの処方照合とは区別する。"""
    drugs, values, _ = prescription(db, visit["patient_id"], visit["visit_date"])
    dictionary, _ = dictionary_names(rows)
    known = [*drugs, *dictionary]
    return {str(row["n"]): marks(row["text"], known, (), values) for row in rows}
