"""状態の報告を、引用と構造化データから決められる範囲で観察1回ごとに分ける読取り専用の変換。

Input is ``patient_state_items.assess``. A report's state, person and day are taken as they are;
this only adds the clock time, the conditions and the written value that one clause ties together.
What the words do not settle is named in ``missing`` and is never filled in."""
from datetime import datetime
import re

from clinical_medication_text import fold_surface
from clinical_values import written_day
from mcs_values import payload_hash
import patient_context_projection
from patient_medication_reports import _occasion
from patient_state_items import _NAME_KEYS, _SCORE, FOLD, ITEMS, _masked, names

_BREAK = re.compile(r"[、。；;\n！!？?]|(?<!\d),|,(?!\d)")
_CLOCK = re.compile(r"(?P<part>午前|午後|早朝|朝|昼|夕方?|夜|深夜|晩)?(?<!\d)(?P<hour>\d{1,2})"
                    r"(?:時(?![間点期刻分])(?:半|\d{1,2}分)?|:\d{2}(?!\d))")
# A rounded or open-ended time, a name (「8時の薬」) and an errand's time are not the moment of the observation.
_NOT_A_MOMENT = re.compile(r"\s*(?:頃|ごろ|ころ|前|過ぎ|すぎ|以降|以後|まで|から|より|の|[~\-−ー–])")
_ERRAND = re.compile(r"\s*に?(?:訪問|往診|受診|来局|電話|連絡|報告|相談)")
# The dose a report says was taken or not: 「朝の薬」「夕食後」. A bare 「朝」 or 「昼」 names one only where
# the quote has no word of a visit, a call or a check, which may be what was done then.
_DOSE_TIMES = {"朝": ("朝",), "昼": ("昼",), "夕": ("夕",), "夜": ("夕", "眠前"), "晩": ("夕", "眠前"), "眠": ("眠前",),
               "就": ("眠前",), "寝": ("眠前",)}   # 「夜の薬」 may be the one of the evening meal or of bedtime
_NAMED_DOSE = re.compile(r"[朝昼夕夜晩](?:食(?:直?[前後]|間)|(?:の|分の?)(?:頓服|薬|分|服用|内服|定時))|眠前|就寝前|寝る前")
# 「朝8時」 and 「朝、8時」 are times of day; 「朝1錠」 is a dose.
_BARE_DOSE = re.compile(r"[朝昼夕夜晩]方?(?=[はもに]|、(?![ 　]*\d{1,2}(?:時|:))"
                        r"|\d[\d./]*[ 　]?(?:錠|包|カプセル|枚|個|本|袋|滴|単位|m[gl]))", re.I)
_NOT_A_DOSE = re.compile(r"訪問|往診|受診|来局|来所|電話|連絡|報告|相談|確認|聴取|時点|現在|まだ")
# Taking a drug at a clock time says nothing of when a pain, a meal or a sleep after it was observed.
_INTAKE = re.compile(r"内服|服用|服薬|頓服|投与|飲(?![水食料])|貼付|塗布|吸入|点眼|注射|[坐座]薬|(?<!杖)(?<!杖を)(?<!車椅子)(?<!車椅子を)(?<!歩行器)(?<!歩行器を)使用")
_TODAY = re.compile(r"本日|今日|今朝|昨日|明日")

# The place of a pain, one word for each. The more exact word stands first (「手首」 is neither 「手」 nor 「首」), and a
# place that is not listed stays unread: two unread places are never compared. Only words for the very same place
# share an entry: a rib is not the chest, and the calf is not the shin.
_SITES = {
    "こめかみ": r"こめかみ", "後頭部": r"後頭部?", "側頭部": r"側頭部?", "前頭部": r"前頭部?", "頭頂部": r"頭頂部?",
    "頭": r"(?<![念口冒])頭部?(?!文字)", "頸椎": r"[頸頚]椎", "首": r"[頸頚]部?|(?<!乳)首", "肩甲部": r"肩甲骨?部?", "肩": r"肩(?!書)",
    "肋骨": r"肋骨", "胸椎": r"胸椎", "胸骨": r"胸骨", "前胸部": r"前胸部?", "胸": r"胸部?", "背中": r"背[中部]|背(?![景負])", "腰背部": r"腰背部?|背腰部?", "腰椎": r"腰椎", "腰": r"腰部?(?!掛)",
    "心窩部": r"心窩部?|みぞおち", "胃": r"胃部?(?![薬腸ろ瘻酸])", "上腹部": r"上腹部?", "下腹部": r"下腹部?", "側腹部": r"側腹部?|脇腹",
    "腹": r"(?<![空満])腹部?(?!薬)", "仙骨部": r"仙骨部?", "尾骨部": r"尾骨部?", "臀部": r"[臀殿]部|尻", "股関節": r"股", "鼠径部": r"[鼠鼡][径蹊]部?",
    "大腿": r"大腿部?|太もも", "下腿": r"下腿部?", "ふくらはぎ": r"ふくらはぎ", "すね": r"すね", "膝": r"膝(?!掛)", "足首": r"足首|足関節", "踵": r"踵部?|かかと",
    "手首": r"手首|手関節", "趾": r"足の?指|[母小]?趾", "指": r"手の?指|指(?![示導摘定標数名])", "足": r"(?<![不満補充])足部?(?![りす台踏])",
    "下肢": r"下肢", "上肢": r"上肢", "上腕": r"上腕部?", "肘": r"肘", "腕": r"腕",
    "手": r"(?<![上下相歌])手部?(?![術伝す摺段当配続帳順技動渡元引前数間洗入])", "歯": r"歯(?![科磨み])", "口": r"(?<![経入窓])口(?![頭座])(?!腔ケア)",
    "喉": r"喉|のど|咽頭", "目": r"(?<!点)眼(?![科鏡前])|(?<![\d回日番度人])目(?![標的安立覚薬途処])", "耳": r"耳(?!鼻)",
    "創部": r"創部?(?![作設])|傷(?!病)", "陰部": r"陰部", "肛門": r"肛門",
}
_PAIRED = frozenset({"こめかみ", "側頭部", "肋骨", "ふくらはぎ", "すね", "肩甲部", "肩", "側腹部", "臀部", "股関節", "鼠径部", "大腿", "下腿", "膝", "足首", "踵", "手首", "足", "下肢", "上肢",
                     "上腕", "肘", "腕", "手", "目", "耳"})   # which of the two is meant has to be written
_SEVERAL = frozenset({"趾", "指", "歯", "創部"})   # one word for several places, so it never shows the same one twice
_SITE = re.compile("|".join(f"(?P<s{n}>{words})" for n, words in enumerate(_SITES.values())))
_SITE_NAMES = tuple(_SITES)
_ABSENT = re.compile(r"なし|ない|ません|(?<!変わり)なく")
# A place, or a side, is that of a pain only where nothing but these words stands between the two: 「右膝の強い痛み」,
# 「腰は安静時NRS 6」, 「痛みは腰、」. In 「右手で食事摂取」 and 「頭はしっかり」 it is that of something else.
_PLACE = "左右|両側|左|右|" + "|".join(_SITES.values())
# What makes it the pain of something at the place, and not of the place: 「腰の圧迫骨折の痛み」.
_PART = r"周囲|周辺|付近|あたり|関節|筋肉|神経|術後|骨折|圧迫骨折"
_OF_A_PART = re.compile(rf"(?:{_PLACE})[の部側]*(?:{_PART})")
_ACHE = r"(?:(?<!鎮)痛(?!風|薬|み?止)|NRS|VAS|FPS|ペインスケール)"
_TO_ACHE = re.compile(rf"(?:{_PLACE}|第?\d+(?=[趾指])|[のにがはも側と・や、: 　()]|{_PART}|全体"
                      r"|[疼鈍激圧]|(?:安静|体動|労作|動作|歩行)時|夜間|軽度|中等度|重度|軽い|強い|鋭い|鈍い|少し|やや|かなり|時々|ズキズキ)*+"
                      + _ACHE, re.I)
_PLAIN_ACHE = re.compile(rf"(?:{_PLACE}|[の部側])*+(?:疼痛|痛み?)")   # a name that says no more than where it hurts
_ACHE_AT = re.compile(rf"(?<!鎮)痛み?(?:の?(?:部位|場所))?[はが:( 　]*(?P<place>(?:{_PLACE}|[のと・や側])++)"
                      r"(?=で?(?:[ 　]*(?:NRS|VAS|FPS)|[、。)]|$)|です|に?あり)", re.I)

_MARKS = {
    "site": _SITE,
    "meal": re.compile(r"朝食|昼食|夕食|間食"),
    "component": re.compile(r"主食|副食|汁物|水分"),
    "condition": re.compile(r"安静時|体動時|労作時|動作時|歩行時|夜間"),
    "side": re.compile(r"左右|両側|左(?!記)|右(?!記)"),
    "scale": re.compile(r"NRS|VAS|FPS", re.I),
    "elimination": re.compile(r"排便|便通|排尿"),
    "sleep": re.compile(r"昼寝|午睡|夜間|昨夜"),
    "action": re.compile(r"歩行(?!器)|移乗|入浴|食事|排泄|更衣|階段|立位"),
    "aid": re.compile(r"歩行器|車椅子|杖"),
    "basis": re.compile(r"(?<![\d月])1[日回](?=\d|量|に|合計|総量)"),
}
_SAME_WORD = {"便通": "排便", "午睡": "昼寝", "昨夜": "夜間", "1日": "1日量", "1回": "1回量"}
_ITEM_MARKS = {
    "nutrition": ("meal", "component"), "excretion": ("elimination",), "sleep": ("sleep",),
    "pain": ("site", "condition", "side", "scale"), "mobility": ("action", "aid", "side"), "assistance": ("action", "aid"),
}
_NUM = r"(?<![\d.,])\d+(?:,\d{3})*(?:\.\d+)?(?![\d.]|,\d)"
_AMOUNT = rf"(?:約)?{_NUM}(?:~{_NUM})?"
_ROUND = r"(?:以上|以下|未満|程度|くらい|ぐらい|ほど|弱|強)?"
_LEVEL = re.compile(r"(?P<v>全介助|一部介助|部分介助|最小介助|最大介助|中等度介助|軽介助|介助|見守り|自立)")
# item -> (attribute, the written value). A ``presence`` is read only where no measured value is.
_VALUES = {
    "pain": (("score", re.compile(rf"(?:NRS|VAS|FPS|ペインスケール)[はが: 　で]*(?P<v>{_AMOUNT}(?:/{_NUM})?(?:点|mm|cm)?{_ROUND})"
                                  r"(?!\s*(?:→|⇒|から|[/点以未程mc]))", re.I)),),
    "nutrition": (("intake", re.compile(rf"(?P<v>完食|全量|半量|欠食|絶食|(?<![\d~])\d(?:~\d)?割{_ROUND}"
                                   rf"|(?<![\d/])\d/\d(?:量|程度|ほど|くらい)|{_NUM}%{_ROUND})")),
                  ("fluid", re.compile(rf"(?P<v>{_AMOUNT}[ 　]?(?:ml|cc|L){_ROUND})", re.I))),
    "excretion": (("absence", re.compile(r"(?P<v>(?<!\d)\d+日間[^\d]{0,6}(?:なし|ない|ありません))"
                                          r"|(?:排便|便通)[がはも]?(?P<w>\d+日(?:なし|ない|ありません))")),
                  ("count", re.compile(rf"(?P<v>{_AMOUNT}回{_ROUND})")),
                  ("volume", re.compile(rf"(?P<v>{_AMOUNT}[ 　]?(?:ml|cc){_ROUND})", re.I)),
                  ("presence", re.compile(r"(?:排便|便通|排尿)[はがも]?(?P<v>あり(?!ません)|なし|ありません)"))),
    "sleep": (("duration", re.compile(rf"(?P<v>{_AMOUNT}時間(?:半)?{_ROUND})(?!おき|ごと|前|後|半)")),
              ("awakenings", re.compile(rf"覚醒\D{{0,3}}(?P<v>{_AMOUNT}回{_ROUND})|(?P<w>{_AMOUNT}回{_ROUND})\D{{0,4}}覚醒"))),
    "mobility": (("level", _LEVEL),), "assistance": (("level", _LEVEL),),
}
# A limit, an order, a usual or compared amount, or a negated one is not what was observed.
_NOT_MEASURED = re.compile(r"目標|制限|指示|予定|(?<!介助)(?<!介助が)(?<!見守り)(?<!見守りが)必要|不要|なし|拒否|ように|前回|普段|通常|以前|(?<![時分半\d朝昼夕晩夜日])まで|できず|せず|ではな|じゃな|ない|ません")
_DENIED = re.compile(r"ない|ませ|未|ず|拒否|忘れ|なし|なかった")
_USE = re.compile(r"服用|内服|使用|投与|飲|貼|塗|吸入|点眼|注射")
# What a difference needs to be stated before two values of this attribute are comparable.
_NEEDS = {"score": ("condition", "scale"), "intake": ("meal",), "level": ("action",), "duration": ("sleep",),
          "awakenings": ("sleep",), "volume": ("elimination",), "count": ("elimination", "window"), "fluid": ("window",),
          "actual_dose": ("basis",)}
# The span an amount was counted over, as it is written. A value over a span is no single moment's.
_EXTENT = re.compile(r"(?:午前|午後)?\d{1,2}(?:時(?:半|\d{1,2}分)?|:\d{2})\s*(?:まで|から|以降|以後|時点|[~\-−ー–])"
                     r"|午前中|日中|1日(?!\d*回)|24時間|終日|累計|合計|総量")
_SOME_DAYS = re.compile(r"\d日")
_WINDOW = re.compile(r"1日|24時間|終日")
_UNIT = re.compile(r"(?:ml|cc|l|mm|cm|%)", re.I)
# Two clock times of a drug taken as needed are two doses only when they are at least this far apart (minutes).
_DOSE_GAP = 4 * 60
_DETAIL_VALUES = ("actual_dose", "actual_frequency", "residual_quantity", "missed_doses", "medication_manager",
                  "self_management", "supporter", "storage_place", "swallowing", "food_texture")
# The amounts a report gives for a drug. Only the first two are of one dose of the day: how often it is taken is a
# day's, and what is left is counted for all of them.
_OF_ONE_DOSE = ("actual_dose", "missed_doses")
DRUG_AMOUNTS = (*_OF_ONE_DOSE, "actual_frequency", "residual_quantity")
_CONDITION_DETAILS = ("condition", "body_site", "unit")
_PRESENCE = {"present": "あり", "absent": "なし", "resolved": "消失", "not_resolved": "持続"}
_USE_STATE = {"using": "使用中", "stopped": "中止", "held": "保留"}


def series_key(project_id, subject, item, axis, drugs_or_symptoms, conditions) -> str:
    """What makes two observations the same thing seen twice. A digest, so no name or value is in it."""
    return payload_hash(["patient-now-series/1", project_id, subject, item, axis, sorted(drugs_or_symptoms),
                         sorted((key, value) for key, value in conditions.items() if value)])


def extent(text):
    """The spans named in a folded text, one spelling for each."""
    return frozenset(re.sub(r"\s|(?<=\d):00", lambda m: "時" if m[0] == ":00" else "", hit.group())
                     for hit in _EXTENT.finditer(text))


def _clock(hit, text, planned):
    """(hour, minute) of a clock time that names one moment, else None."""
    if _NOT_A_MOMENT.match(text, hit.end()) or not planned and _ERRAND.match(text, hit.end()):
        return None
    return _hour(hit)


def _hour(hit):
    """(hour, minute) as written, or None where the half of the day is open."""
    part, hour = hit["part"], int(hit["hour"])
    when = _occasion(hit.group()[len(part or ""):] if part not in ("午前", "午後") else hit.group())
    if not isinstance(when, tuple) or when[0] > 23 or when[1] > 59:
        return None
    if part not in ("午前", "午後", "早朝", "朝") and hour < 12 and (part or hour < 7):
        return None   # 「3時」 and 「夜8時」 do not say which half of the day
    return when


def _site_word(hit):
    return _SITE_NAMES[int(hit.lastgroup[1:])]


def sites(text):
    """The places of the body a text names, one word for each."""
    return {_site_word(hit) for hit in _SITE.finditer(text.translate(FOLD))}


def doses(text, drugs, *, taken):
    """(the doses of the day a folded text names, the minutes of the day at which it was ``taken`` as needed).

    The time beside a denial may be when it was noticed, so it tells no dose. Nor does one beside another
    word of the day: 「13時、家族より。今朝頓服を…」 was told at that time."""
    as_needed = "頓服" in text
    for drug in sorted(drugs, key=len, reverse=True):
        text = text.replace(drug.translate(FOLD), "薬")
    found, times = {word for hit in _NAMED_DOSE.finditer(text) for word in _DOSE_TIMES[hit.group()[0]]}, ()
    if not _NOT_A_DOSE.search(text):
        found.update(word for hit in _BARE_DOSE.finditer(text) for word in _DOSE_TIMES[hit.group()[0]])
        if as_needed and taken and not re.search(r"[朝昼夕夜晩]", _CLOCK.sub("", text)):
            times = {when[0] * 60 + when[1] for hit in _CLOCK.finditer(text) if (when := _hour(hit))}
    return frozenset(found), frozenset(times)


def different_doses(one, other):
    """Whether both reports name their dose and none is the same.

    Two clock times show it only where neither names a dose, for a drug taken as needed, in two parts of the day
    and hours apart: 10:50 and 11:00 may be one dose, and 「13時、今朝の頓服は…」 may tell of the one of eight."""
    (named, times), (others, other_times) = one, other
    if named or others:
        return bool(named and others) and not named & others
    return bool(times and other_times) and all(
        abs(a - b) >= _DOSE_GAP and _part_of_day(a) != _part_of_day(b) for a in times for b in other_times)


def _part_of_day(minutes):
    return "朝" if minutes < 11 * 60 else "昼" if minutes < 16 * 60 else "夕"


def _known_as(item, named, conditions, missing, written):
    """The names to compare, where only the way of writing is different: never another strength, form or kind.

    A pain that is named by its place alone is the pain of that place, 「腰痛」 as 「腰部痛」 or 「疼痛」 of the back.
    Where the name gives no place, what is ``written`` must not tell of a part of it."""
    if (item == "pain" and conditions.get("site") and not {"site", "side"} & set(missing)
            and all(_PLAIN_ACHE.fullmatch(name.translate(FOLD)) for name in named)
            and (any(map(sites, named)) or not _OF_A_PART.search(written))):
        return [(conditions.get("side") or "") + conditions["site"]]
    return sorted({fold_surface(name) for name in named})


def alike(report, rows=()):
    """The report under the names that ``rows``, its observations, are compared by."""
    fact = report["fact"]
    known = {name for row in rows for name in row["known_as"]} or {fold_surface(name) for name in names(fact)}
    return {**report, "fact": {**fact, "details": [
        *(d for d in fact.get("details") or () if d.get("key") not in _NAME_KEYS), *({"key": "symptom", "value": name} for name in sorted(known))]}}


def _clauses(text):
    found, start = [], 0
    for hit in _BREAK.finditer(text):
        found.append((start, hit.start()))
        start = hit.end()
    return [*found, (start, len(text))]


class _Reading:
    """The marks of one quote, each bound to the clause it stands in."""

    def __init__(self, text, before, kinds, *, planned):
        self.text, self.clauses = text, _clauses(text)
        self.marks = {kind: [(hit.start(), _site_word(hit) if kind == "site" else _SAME_WORD.get(hit.group(), hit.group().upper()))
                             for hit in _MARKS[kind].finditer(text)] for kind in kinds}
        self.places = {site for _, site in self.marks.get("site", ())}   # every one named, of a pain or not
        if "site" in kinds:
            after = [hit.span("place") for hit in _ACHE_AT.finditer(text)]
            for kind in ("site", "side"):
                self.marks[kind] = [(hit.start(), word) for hit, (_, word) in zip(_MARKS[kind].finditer(text), self.marks[kind], strict=True)
                                    if _TO_ACHE.match(text, hit.end()) or any(left <= hit.start() < right for left, right in after)]
        hits = list(_CLOCK.finditer(text))
        clocks = [(hit.start(), _clock(hit, text, planned)) for hit in hits]
        self.clock_ends = {hit.start(): hit.end() for hit in hits}
        self.values_at = {}   # clause -> where its first value starts
        if not clocks:   # 「本日8時、」 right before a quote that starts after it
            hit = next((m for m in _CLOCK.finditer(before) if re.fullmatch(r"(?:に(?:は)?|は)?[、,\s]*", before[m.end():])), None)
            clocks = [(-1, _clock(hit, before, planned))] if hit else []
        self.marks["clock"] = clocks

    def read(self, kind, clause=None):
        """(value, whether the words leave it undecided) for one clause, or for the whole quote."""
        marks = self.marks.get(kind, ())
        values = {value for _, value in marks}
        if clause is not None:
            left, right = self.clauses[clause]
            own = {value for at, value in marks if left <= at < right}
            if own:
                return (next(iter(own)), None in own) if len(own) == 1 else (None, True)
            # The only mark of the quote also covers the clauses after it, never the ones before.
            if len(values) == 1 and min(at for at, _ in marks) >= right:
                return None, True
        return (next(iter(values)), None in values) if len(values) == 1 else (None, bool(values))

    def moment(self, clause, item):
        """``read`` for the clock time, left undecided where the time is that of another event before the value.

        It reaches a later clause only when its own says nothing else, or speaks of the item itself."""
        when, undecided = self.read("clock", clause)
        if when is None or item == "medication":   # a drug's time is when it was taken
            return when, undecided
        right = len(self.text) if clause is None else self.clauses[clause][1]
        at = max(at for at, _ in self.marks["clock"] if at <= right)
        start, n = self.clock_ends.get(at, 0), self.clause_at(max(at, 0))
        rest = self.text[start:self.clauses[n][1]].strip("には :　")
        words = [pattern for pattern in ITEMS.get(item, {}).values() if pattern]
        if words:
            related = any(pattern.search(rest) for pattern in words)
        else:   # every record of the category is the item's: its own marks tell, unless they have a value of their own
            related = clause is None or n not in self.values_at and any(
                n == self.clause_at(max(at, 0)) for kind, marks in self.marks.items() if kind != "clock" for at, _ in marks)
        other = rest and n != clause and not related
        return (None, True) if other or _INTAKE.search(self.text, start, self.values_at.get(clause, right)) else (when, False)

    def site(self, clause, fact):
        """``read`` for the place of a pain, which the symptom's name or the extraction may give as well."""
        known = {site for name in names(fact) for site in sites(name)}
        for detail in fact.get("details") or ():
            if detail.get("key") == "body_site" and detail.get("value"):
                known |= sites(detail["value"]) or {detail["value"].translate(FOLD)}
        if len(known) == 1 and self.places <= known:
            return next(iter(known)), False
        word, undecided = self.read("site", clause)
        if word and clause is not None:
            at = max(self.clause_at(at) for at, _ in self.marks["site"] if at < self.clauses[clause][1])
            if at != clause and _ABSENT.search(self.text, *self.clauses[at]):
                return None, True   # 「頭痛なし、痛みはNRS 3」 is not about the head
        return (word, bool(known) and word not in known) if word else (None, undecided or bool(known))

    def clause_at(self, position):
        return next(n for n, (left, right) in enumerate(self.clauses) if left <= position <= right)


def _measured(reading, item):
    """(attribute, clause, written value or None) for every value the item's own words give."""
    found, covered = [], set()
    for axis, pattern in _VALUES.get(item, ()):
        if axis == "presence" and found:
            continue
        for n, (left, right) in enumerate(reading.clauses):
            hits = list(pattern.finditer(reading.text, left, right))
            if not hits:
                continue
            group = "v" if hits[0]["v"] is not None else "w"
            unclear = (None if axis == "absence" else _SOME_DAYS if axis == "presence" else _NOT_MEASURED)
            stated = len(hits) == 1 and not (unclear and unclear.search(reading.text, left, right))
            found.append((axis, n, hits[0].span(group) if stated else None))
            reading.values_at[n] = min(hits[0].start(), reading.values_at.get(n, right))
            covered.add(n)
    if found:   # a clause with a condition of its own but no value read is still an observation
        for kind, marks in reading.marks.items():
            for at, _ in marks:
                n = reading.clause_at(max(at, 0))
                if kind in ("meal", "condition", "sleep") and n not in covered and len({v for _, v in marks}) > 1:
                    found.append(("unread", n, None))
                    covered.add(n)
    return found


def _details(fact, reading, quote):
    """The structured attributes, and for a drug whether it was used, one for each stated time."""
    rows, temporal = [], fact.get("temporal") or {}
    values = [(d["key"], d["value"]) for d in fact.get("details") or () if d.get("key") in _DETAIL_VALUES and d.get("value")]
    word = _USE_STATE.get(temporal.get("use_state")) or {False: "使用あり", True: "使用なし"}.get(temporal.get("negated"))
    drug = fact.get("category") == "medications"
    timed = sorted({reading.clause_at(at) for at, when in reading.marks["clock"] if at >= 0 and when})
    if len(timed) < 2 or len({when for _, when in reading.marks["clock"]}) < 2:
        rows = [(key, None, value) for key, value in values]
        return [*rows, ("use", None, word)] if drug and (temporal.get("use_state") or _USE.search(quote)) else rows
    for clause, following in zip(timed, [*timed[1:], None]):   # from one clock time to the next
        part = quote[reading.clauses[clause][0]:None if following is None else reading.clauses[following][0]]
        amounts = [(key, clause, value) for key, value in values if value in part]
        rows += amounts
        if drug and (amounts or _USE.search(part)):   # one denial in the quote is not every time's
            rows.append(("use", clause, word if temporal.get("negated") is False and not _DENIED.search(part) else None))
    return rows


def _attributes(fact, item, reading, quote):
    """(attribute, clause, value) triples; one ``record`` without a value when nothing could be read."""
    rows = [(axis, n, quote[span[0]:span[1]] if span else None) for axis, n, span in _measured(reading, item)]
    if item in ("medication", "nutrition", "assistance"):
        rows += _details(fact, reading, quote)
    if item == "pain" and not rows:
        value = next((d["value"] for d in fact.get("details") or () if d.get("key") == "value"), None)
        word = _PRESENCE.get((fact.get("temporal") or {}).get("symptom_state"))
        rows = [("value", None, value)] if value else [("presence", None, word)] if word else []
    return rows or [("record", None, None)]


def _basis(quote, temporal):
    if not temporal.get("event_day"):
        return "posted_as_current"
    day = written_day(_masked(quote, _SCORE))
    return "written" if day and day[0] == "ymd" else "relative" if _TODAY.search(quote) else "attribute"


def _moment(report, clock, undecided):
    """When it was observed, only as exactly as it is written. An unknown day stays empty."""
    temporal, day = report["fact"].get("temporal") or {}, report["day"]
    if report["state"] == "plan":
        day = temporal.get("event_day")
    if day is None:
        return {"at": None, "precision": "unknown", "basis": None}
    basis = _basis(report["fact"].get("evidence") or "", temporal)
    if clock is None or undecided or temporal.get("ongoing"):   # a continuing state's clock is when it began
        return {"at": day, "precision": "day", "basis": basis}
    return {"at": f"{day}T{clock[0]:02d}:{clock[1]:02d}:00+09:00", "precision": "minute", "basis": basis}


def _in_quote(body, start):
    """Whether the position is inside 「」 or on a line of a quoted post."""
    line = body[body.rfind("\n", 0, start) + 1:start].lstrip(" \t　")
    return line.startswith((">", "＞")) or (max(body.rfind(mark, 0, start) for mark in "「『")
                                          > max(body.rfind(mark, 0, start) for mark in "」』"))


def _repeats(reports, bodies):
    """{id of a report whose words another post quotes from an earlier one: the earlier report's id}.

    Only the whole sentence counts. What the patient says again in the same short words is a new report."""
    written, repeated = {}, {}
    for report in sorted(reports, key=lambda r: (r["fact"].get("posted_at_ts") or 0, r["fact"].get("message_id") or 0)):
        fact = report["fact"]
        words, mid, span = (fact.get("evidence") or "").strip("。 　\n"), fact.get("message_id"), fact.get("evidence_span")
        key, body = (fact.get("category"), words), bodies.get(mid)
        if len(words) < 10 or not span or not body:
            continue
        if not _in_quote(body, span[0]):
            written[key] = fact
        elif key in written and written[key].get("message_id") != mid:
            repeated[fact["id"]] = written[key]["id"]
    return repeated


def _assertion(report, value):
    if report["state"] == "plan":
        return "plan"
    if report["state"] in ("unconfirmed", "time_unknown", "conflicting"):
        return "unconfirmed"
    return "unstated" if value is None else "denied" if (report["fact"].get("temporal") or {}).get("negated") is True else "observed"


def normalize_occurrences(reports, *, bodies=None) -> list:
    """Every observation the reports state, one for each time, condition and attribute.

    ``event_id`` is equal only for the same thing at the same written time, so a post that quotes
    another adds evidence and no event. Two records of one day without a clock time share it too:
    nothing in them shows that they were two (``missing`` then has ``clock``)."""
    bodies, found = bodies or {}, []
    repeated = _repeats(reports, bodies)
    for report in reports:
        fact = report["fact"]
        quote, span = fact.get("evidence") or "", fact.get("evidence_span")
        body = bodies.get(fact.get("message_id"))
        before = ""
        if body and span and body[span[0]:span[1]] == quote:
            before = re.split(r"[。！？!?\n]", body[:span[0]])[-1]
        items = report["keys"][:1]   # one record of two items is still one observation
        if not items and report["state"] == "plan":
            items = [None]
        for item in items:
            kinds = (*_ITEM_MARKS.get(item, ()), *(("basis",) if item == "medication" else ()))
            reading = _Reading(quote.translate(FOLD), before.translate(FOLD), kinds,
                               planned=report["state"] == "plan")
            for axis, clause, value in _attributes(fact, item, reading, quote):
                found.append(_occurrence(report, item, axis, clause, value, reading, kinds,
                                         repeats=repeated.get(fact["id"])))
    return found


def _occurrence(report, item, axis, clause, value, reading, kinds, *, repeats):
    fact = report["fact"]
    marks = {kind: reading.site(clause, fact) if kind == "site" else reading.read(kind, clause) for kind in kinds}
    clock, undecided = reading.moment(clause, item)
    if axis != "actual_dose":
        marks.pop("basis", None)
    elif fact.get("dose_scope") == "daily":
        marks["basis"] = ("1日量", False)
    conditions = {kind: word for kind, (word, _) in marks.items()}
    conditions.update({d["key"]: d["value"] for d in fact.get("details") or ()
                       if d.get("key") in _CONDITION_DETAILS and d.get("value")})
    needs, written = _NEEDS.get(axis, ()), reading.text
    if item == "pain":   # its place is read as ``site``, however it was given
        place = conditions.pop("body_site", None)
        written += f"。{(place or '').translate(FOLD)}"
        if place and not conditions.get("side") and (side := _MARKS["side"].search(place)):
            conditions["side"] = side.group()
        needs = ("site", *(("side",) if conditions.get("site") in _PAIRED else ()), *needs)
    if value and axis in ("score", "fluid", "volume") and conditions.get("scale") != "NRS":
        unit = _UNIT.search(value.translate(FOLD))
        conditions.setdefault("unit", unit.group().lower() if unit else None)
    if axis == "use" or axis in DRUG_AMOUNTS:   # with or without a unit beside it, it is one thing
        unit = conditions.pop("unit", None)
        if unit and value and axis in ("actual_dose", "residual_quantity") and re.fullmatch(_NUM, value.translate(FOLD)):
            value += unit
    missing = [kind for kind, (_, open_) in marks.items() if open_]
    window = _WINDOW.search(reading.text)
    missing += [kind for kind in needs if kind not in missing
                and not (window if kind == "window" else conditions.get(kind))]
    if conditions.get("site") in _SEVERAL and "site" not in missing:
        missing.append("site")
    moment = _moment(report, clock, undecided)
    if moment["precision"] != "minute":
        missing.append("clock" if moment["at"] else "day")
    if value is None:
        missing.append("value")
    state = report["state"]
    posted = fact.get("posted_at_ts")
    early = (moment["precision"] == "minute" and posted is not None
             and datetime.fromisoformat(moment["at"]).timestamp() > posted)
    if early and state not in ("plan", "conflicting"):
        state = "unconfirmed"   # nothing can have been observed after it was posted
    named = names(fact)
    known = _known_as(item, named, conditions, missing, written)
    series = series_key(fact.get("project_id"), report["subject"], item, axis, known, conditions)
    evidence = payload_hash([patient_context_projection.dependency_assertion(fact) or fact["id"], axis, clause])
    part = reading.text if clause is None else reading.text[slice(*reading.clauses[clause])]
    dosed = axis == "use" or axis in _OF_ONE_DOSE and conditions.get("basis") != "1日量"
    taken = (fact.get("temporal") or {}).get("negated") is False and not _DENIED.search(part)
    return {"extent": extent(reading.text),
            "doses": (doses(part, named, taken=taken) if dosed
                      else (frozenset(), frozenset()) if axis in DRUG_AMOUNTS else None),
            "unclear": [kind for kind, (_, open_) in marks.items() if open_],
            "series": series, "item": item, "axis": axis, "subject": report["subject"], "names": sorted(named), "known_as": known,
            "conditions": {key: word for key, word in conditions.items() if word}, **moment,
            "value": value, "assertion": _assertion({**report, "state": state}, value), "state": state, "missing": missing,
            "event_id": payload_hash([series, moment["at"] or evidence]), "evidence_id": evidence,
            "fact_id": fact["id"], "repeats": repeats, "report": report, "early": early}
