"""推論の候補を人がどう扱ったかの記録と、その修正の分類（documents D01・D02, #1111・#1112）。

生成の終了が、返した候補の digest をその生成の束縛に残し、確定が、確定した値と比べて項目ごとに1行を足す。
記録するだけで、生成にも設定にも効かせない。候補と値の文面は、台帳・監査・例外のどれにも入れない。
規則の正本は docs/specs/homecare-document-feedback.md。
"""
import json
import re
import sqlite3
import unicodedata

import clinical_scope
import homecare_document_checks as checks
import homecare_document_context as context
import homecare_document_contract as contract
import homecare_store

ACCEPTED, EDITED, REJECTED = "accepted", "edited", "rejected"
# 修正の分類。文体だけ・書式だけ・臨床の意味に触れる・判定できない。L2 は基準が決まるまで返さない。
STYLE, FORMAT, CLINICAL, UNDETERMINED = "L0", "L1", "L3", "undetermined"
# 分類の規則の版。下の規則を変えたら上げる。版の違う規則で作った比較用の digest とは一致しなくなる。
RULES = 2

_BULLET = re.compile(r"[・•]|- (?![0-9０-９])")
_NEGATION = re.compile(r"ない|なかっ|なく|なし|無し|無い|ません|[せまらかわた]ず|[非未不否無]")
_CERTAINTY = re.compile(r"そう|よう|かも|らしい|だろう|でしょう|思[いうわ]|考え|疑|可能性|おそらく|恐らく|たぶん|多分|はず")
_UNIT = re.compile(r" *([a-zμ%°/]+|[一-龥ァ-ヶ])", re.I)
# 敬体の語尾と、同じ意味の常体。(手前に要る形, 敬体, 常体)。ここに完全に一致する語尾だけを文体の違いと認める。
_SURU = r"(?<=[一-龥々ァ-ヶーをもはが])"
_COPULA = r"(?<![んい])"  # 「飲んである」と「飲んだ」は意味が違う
_ENDINGS = tuple((re.compile(before + polite + r"\Z"), plain) for before, polite, plain in (
    ("(?<=[はがも])", "ありませんでした", "なかった"), ("(?<=[はがも])", "ありません", "ない"),
    ("(?<=[はがも])", "ありました", "あった"), ("(?<=[はがも])", "あります", "ある"),
    ("(?<=[てで])", "いませんでした", "いなかった"), ("(?<=[てで])", "いません", "いない"),
    ("(?<=[てで])", "いました", "いた"), ("(?<=[てで])", "います", "いる"),
    (_SURU, "しませんでした", "しなかった"), (_SURU, "しません", "しない"),
    (_SURU, "しました", "した"), (_SURU, "します", "する"),
    ("", "できませんでした", "できなかった"), ("", "できません", "できない"),
    ("", "できました", "できた"), ("", "できます", "できる"),
    ("", "なりませんでした", "ならなかった"), ("", "なりません", "ならない"),
    ("", "なりました", "なった"), ("", "なります", "なる"),
    ("(?<!ません)" + _COPULA, "でした", "だった"), (_COPULA, "です", "だ"), (_COPULA, "である", "だ")))


def _digest(value):
    # 項目の値は真偽値や数のこともあるので、並びに包んで正準な JSON にする。
    return context.digest_output([value])


# ---- 修正の分類 ----

def _pieces(text, spans):
    """行頭の記号・空行・文末の句点を外した文の並び。文の切れ目がはっきりしなければ None。

    記号で終わらない行は、箇条書きの行で、次の行も箇条書きのときだけそこで終わるとみなす。
    それ以外は、下の行へ続く文や、下の箇条書きに掛かる見出しかもしれないため。"""
    raw = [text[start:end].rstrip() for start, end in spans]
    if len(raw) > 1 and re.search("[:：]", text):  # 見出しが掛かる範囲は、改行や記号で変わる
        return None
    pieces, listed = [], False
    for index, piece in enumerate(raw):
        start = spans[index][0]
        # 行の区切りは文の切り出し（sentence_spans）と同じ splitlines の読みにそろえる。
        starts_line = start == 0 or text[start - 1].splitlines() == [""]
        if starts_line:
            listed = bool(_BULLET.match(piece))
        following = raw[index + 1] if index + 1 < len(raw) else None
        if (piece.endswith(("、", ",", "，", ":", "："))
                or following is not None and piece[-1] not in "。！？!?" and not (listed and _BULLET.match(following))):
            return None
        if starts_line and listed:
            piece = _BULLET.sub("", piece, count=1)
        pieces.append(piece.removesuffix("。"))
    return pieces if all(pieces) else None


def _plain(piece):
    """敬体の語尾を常体にそろえた文。表に無い語尾はそのまま。"""
    for polite, plain in _ENDINGS:
        if polite.search(piece):
            return polite.sub(plain, piece)
    return piece


def _signals(text, spans, words):
    """違えば文体とも書式とも認めない印。理由の符号 → 比べる値。"""
    folded = unicodedata.normalize("NFKC", text)
    figures = list(checks.figure_spans(folded))
    units = [_UNIT.match(folded, end) for _start, end, _number in figures]
    axes = [clinical_scope.source_axes(text, at, at + 1, default="patient", axis_version=checks.AXIS_VERSION)
            for start, end in spans for at in (start, end - 1)]
    return {"figures": [str(number) for _start, _end, number in figures],
            "units": [unit and unit[1] for unit in units],
            "negation": len(_NEGATION.findall(text)), "certainty": len(_CERTAINTY.findall(text)),
            "subject": [subject for subject, _period in axes], "period": [period for _subject, period in axes],
            "terms": words}


def _read(value, field, terms):
    """値を分類のために読んだ (印, 文の並び)。文の並びは、判定できなければ None。読めない値は全体が None。

    職種の関数も呼ぶので、例外は外へ出さない。分類できないことで確定や生成を止めないためである。"""
    try:
        if (terms is None or field.type not in ("text", "multiline") or not isinstance(value, str)
                or not value.strip() or len(value) > checks.MAX_SOURCE_CHARS):
            return None
        spans = list(checks.sentence_spans(value))
        if len(spans) * len(value) > checks.MAX_COMPARISONS:
            return None
        words = terms(value)
        if not isinstance(words, (list, tuple, set, frozenset)) or any(not isinstance(word, str) for word in words):
            return None
        signals = _signals(value, spans, sorted(words))
        readable = "unknown" not in signals["subject"] + signals["period"]
        return signals, _pieces(value, spans) if readable else None
    except Exception:
        return None


def _forms(reading):
    """書式をそろえた形と、さらに文体をそろえた形の digest（分類 → digest）。文面は持たない。

    印も一緒に digest にするので、形が同じなら印も同じになる。"""
    if reading is None or reading[1] is None:
        return {}
    signals, pieces = reading
    return {level: _digest([RULES, level, form, signals])
            for level, form in ((FORMAT, pieces), (STYLE, [_plain(piece) for piece in pieces]))}


def _same_form(before, after):
    """2つの _forms が一致する分類。書式だけの違いを先に見る。"""
    return next((level for level in (FORMAT, STYLE) if level in after and before.get(level) == after[level]),
                UNDETERMINED)


def classify(before, after, field, terms=None):
    """before から after への修正の (分類, 理由の符号)。文面は返さない。

    field は様式の項目、terms は薬名・診断・重要度の語を読む職種の関数（terms_of）。無ければ判定できない。"""
    if terms is None:
        return UNDETERMINED, "unregistered"
    old, new = _read(before, field, terms), _read(after, field, terms)
    if old is None or new is None:
        return UNDETERMINED, "unreadable"
    if before == after:
        return UNDETERMINED, "unchanged"
    for code, value in old[0].items():
        # 主体と時期は文ごとの読みなので、文の数によらず現れた種類で比べる。読めないものは違いと断定しない。
        kinds = [set(found) - {"unknown"} if code in ("subject", "period") else found
                 for found in (value, new[0][code])]
        if kinds[0] != kinds[1]:
            return CLINICAL, code
    if old[1] is None or new[1] is None:
        return UNDETERMINED, "unreadable"
    level = _same_form(_forms(old), _forms(new))
    return level, {FORMAT: "format", STYLE: "style"}.get(level, "unlisted")


def terms_of(registry, kind):
    """その種別を持つ有効なモジュールが api.DOCUMENT_TERMS（種別 → 関数）に登録した、語を読む関数。無ければ None。

    関数は文面を受け取り、含まれる薬名・診断・重要度の語の並びを返す。判定できなければ None を返す。
    確定の書込み transaction の中でも呼ぶので、文面だけから短時間で決まり、台帳・ファイル・通信に触れないこと。
    登録の形が違えば無いものとして扱う。確定の途中で読むので、例外にしない。"""
    owner = next((module for module in registry.modules if any(schema.kind == kind for schema in module.documents)), None)
    declared = getattr(owner.api, "DOCUMENT_TERMS", None) if owner is not None else None
    found = declared.get(kind) if isinstance(declared, dict) else None
    return found if callable(found) else None


# ---- 候補の束縛 ----

def bind_candidates(db, registry, schema, session_id, candidates, held):
    """返す候補と保留の候補の digest と検査の結果を、終わった生成の束縛に残す。候補が無ければ何も書かない。

    分類できる候補には、比べるための digest（_forms）も残す。確定のときには候補の文面が無いためである。
    下書きを commit した後に呼ぶ。書けなくても生成は成功のままにし、その候補の扱いは記録しないだけにする。"""
    returned = {item: (value, None) for item, value in candidates.items()}
    returned |= {item: (found["value"], found["reason"]) for item, found in held.items()}
    if not returned:
        return
    fields, terms = {f.item: f for f in schema.fields}, terms_of(registry, schema.kind)
    bound = {item: {"digest": _digest(value), "check": reason, "forms": _forms(_read(value, fields[item], terms))}
             for item, (value, reason) in returned.items()}
    try:
        with homecare_store.transaction(db):
            db.execute("UPDATE document_sessions SET binding_json=json_set(binding_json,'$.candidates',json(?)) "
                       "WHERE session_id=? AND state='closed'", (json.dumps(bound), session_id))
    except sqlite3.Error:
        pass


def _bound_candidates(text):
    """束縛に残した候補（{項目: (digest, 比較用の digest)}）。候補の無い生成では None、形の壊れたものは空。

    項目名も様式の規則で確かめる。合わない名前は記録の表に入らず、確定ごと取り消されるため。
    比較用の digest が無い・壊れているものは、分類できないだけで記録は残す。"""
    try:
        stored = json.loads(text)
        if not isinstance(stored, dict):
            return {}
        if "candidates" not in stored:
            return None
        found = {item: (kept["digest"], kept.get("forms")) for item, kept in stored["candidates"].items()}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    readable = all(contract.SYMBOL.fullmatch(item) and isinstance(digest, str) for item, (digest, _kept) in found.items())
    return {item: (digest, forms if isinstance(forms, dict) else {})
            for item, (digest, forms) in found.items()} if readable else {}


def _last_suggestion(db, document_id, since):
    """since 以後に始めて終わった生成のうち、候補を返した最後のもの。(生成の行, _bound_candidates) か None。"""
    for session in db.execute("SELECT session_id,actor_staff_id,binding_json FROM document_sessions WHERE document_id=? "
                              "AND state='closed' AND opened_at>=? ORDER BY opened_at DESC,rowid DESC",
                              (document_id, since)):
        bound = _bound_candidates(session["binding_json"])
        if bound is not None:
            return session, bound
    return None


# ---- 確定の記録 ----

def record_tx(db, registry, schema, row, confirmed_version, values, *, actor, now, retention):
    """確定した値を最後の候補と比べ、項目ごとに結果を1行足す。確定版を足した後に、同じ transaction の中で呼ぶ。

    row は確定する前の文書の行、schema はその様式。違う文にした項目だけを分類する。候補が無い・保持期間を過ぎた・別の職員が作った・束縛が読めないときは何も足さない。
    訂正の版では、その訂正を始めた後の候補だけを見る。"""
    since = now - retention
    if row["status"] == "correcting":
        started = db.execute("SELECT max(at) FROM audit_events WHERE kind='document.correct' AND entity_id=?",
                             (row["document_id"],)).fetchone()[0]
        since = max(since, started or now)
    found = _last_suggestion(db, row["document_id"], since)
    if found is None or found[0]["actor_staff_id"] != actor:
        return
    session, bound = found
    fields, terms = {f.item: f for f in schema.fields}, terms_of(registry, schema.kind)
    for item, (digest, forms) in bound.items():
        outcome = REJECTED if item not in values else ACCEPTED if _digest(values[item]) == digest else EDITED
        level = UNDETERMINED
        if outcome == EDITED and forms and item in fields:
            level = _same_form(forms, _forms(_read(values[item], fields[item], terms)))
        db.execute("INSERT INTO document_feedback(document_id,confirmed_version,item,session_id,outcome,level,actor,"
                   "created_at) VALUES(?,?,?,?,?,?,?,?)",
                   (row["document_id"], confirmed_version, item, session["session_id"], outcome, level, actor, now))
