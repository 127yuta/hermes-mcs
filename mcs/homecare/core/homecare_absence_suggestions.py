"""MCS の個人部屋の投稿から、入院・退院・退去の候補を作る（#568）。

出来事の読取りは呼び出し側が渡し、ここでは抽出も推論も呼ばない。候補は不在・入居の台帳を書き換えず、
期間にするかは人が #631 の採用で決める。予定の記載は表示だけで、期間を作る操作を持たない。
"""
from __future__ import annotations

import calendar
import re
import unicodedata
from datetime import date, timedelta

import homecare_absences
import homecare_links
import homecare_records as records
import homecare_suggestions as suggestions

POST_DAYS = 14      # 画面が期間を選ばないときに探す投稿の日数
MAX_POST_DAYS = 31
NEAR_DAYS = 14      # 投稿日からこれより前の出来事は、過去の経過の記載として候補にしない

_WORDS = {"admission": re.compile("入院"), "discharge": re.compile("退院|出院")}
_CONFERENCES = frozenset({"pre_discharge_conference", "discharge_joint_guidance", "care_team_conference"})
_CONFERENCE = re.compile("カンファ|共同指導|会議")
_PAST = re.compile("以前|過去|昔|当時|昨年|去年|一昨年|先々月|(?:年|か月|ヶ月|カ月|ケ月|箇月)(?:ほど|くらい|ぐらい)?前|既往|昭和|平成|令和")
_WRITTEN = re.compile(r"(?<!\d)(?:(\d{4})[年/.-])?(\d{1,2})(?:月(?:(\d{1,2})日)?|/(\d{1,2}))(?!\d)")

# Moving out is not an extracted event. Every sentence reporting one has to be a plain report from end to end, naming
# no one or the patient ("本人"), together they have to say that a facility was left, and no word of the post may
# make it a plan, a denial, a question or another's move.
_MOVED = re.compile(r"(?:退去|転居)(?:を)?(?:され|し|致し|いたし|と(?:なり|成り)|に(?:なり|成り))(?:まし)?た")
_WHEN = (r"(?:\d{4}[年/.-])?\d{1,2}(?:月\d{1,2}日|[/.-]\d{1,2}|月|日)(?:\([月火水木金土日]\))?|"
         r"本日|今日|昨日|一昨日|先日|先週|今朝|昨夜|先ほど|このたび|この度|午前中?|午後")
_PLACES = "施設|ホーム|ハウス|住宅|苑|荘|園|自宅|居室|部屋|病院"
_FACILITY = re.compile("(?:施設|(?<!マイ)ホーム|ケアハウス|高齢者向け住宅|苑|園)$")
_EITHER = re.compile("(?:ハウス|荘)$")     # an apartment house can have such a name too; any other 住宅 is a home
# A name never runs past "<place>から", so that a move between two places keeps the one it started from.
_PLACE = (rf"(?P<place>(?:(?!さん|くん|ちゃん|先生|(?:{_PLACES})(?:から|より))[^、,がはもとのをへに様氏君「」()]){{0,20}}"
          rf"(?:{_PLACES}))")
_PATIENT = re.compile(r"[・\-*■●]?(?:ご?本人(?:様|さん)?[はが]?、?)?")
_PART = re.compile(rf"(?:{_WHEN})(?:に|は|付けで|付で|をもって)?、?|{_PLACE}(?P<side>を|から|より|へ|に)、?|"
                   r"(?:入院|転院|退院|退去|転居)(?:し|され|のため|に伴い|により)、?")
_REPORT = re.compile(rf"{_MOVED.pattern}(?:ので、?(?:ご報告|ご連絡|お知らせ)(?:し|致し|いたし)ます)?")
_MOVED_ON = re.compile(r"(\d{4})[年/.-](\d{1,2})[月/.-](\d{1,2})日?に(?:退去|転居)")
_NOT_A_MOVE = re.compile(
    "ない|なく|なかった|ません|未定|未確認|確認中|不明|予定|検討|希望|相談|見込|つもり|可能性|かも|もし|場合|たら|れば|"
    "家族|父|母|夫|妻|奥様|奥さん|主人|旦那|配偶|息子|娘|お子|子ども|子供|長男|長女|次男|次女|兄|弟|姉|妹|嫁|婿|孫|"
    "親|叔|伯|甥|姪|友人|知人|同室|同居|職員|スタッフ|入居者|利用者|他の|ほかの|別の|隣|の方|方が|の件|"
    "(?:ケアマネ|主治医|医師|看護師|担当)[^。\n]{0,10}(?:が|は|について)|"
    "カンファ|会議|訂正|誤り|取り消|取消|[?？「」『』]|でしょうか|とのこと|そうです|と聞")


def _own_rooms(db, allowed):
    return homecare_links.sole_channels(homecare_links.personal_channels(homecare_links.current_rows(db), allowed=allowed))


def observe(db, care_events, *, upto_day, post_days=None, patient_ids=None, allowed=None):
    """Read the posts of the period before the ledger is locked for writing; None when no reader was given."""
    days = POST_DAYS if post_days is None else post_days
    if type(days) is not int or not 1 <= days <= MAX_POST_DAYS:
        raise records.InvalidFields(["post_days"])
    if care_events is None:
        return None
    rooms = {pid: projects for pid, projects in _own_rooms(db, allowed).items()
             if patient_ids is None or pid in patient_ids}
    since = (date.fromisoformat(upto_day) - timedelta(days=days - 1)).isoformat()
    return care_events.read(rooms, since, upto_day)


def _is_near(day, post_day):
    return 0 <= (date.fromisoformat(post_day) - date.fromisoformat(day)).days <= NEAR_DAYS


def _written_near(quote, post_day):
    """Whether every date the quote names can be a recent one; a date without its year never becomes the event's day."""
    text = unicodedata.normalize("NFKC", quote)
    if _PAST.search(text):
        return False
    posted = date.fromisoformat(post_day)
    for year, month, day, slash_day in _WRITTEN.findall(text):
        try:
            month, day = int(month), int(day or slash_day or 0)
            named = int(year) if year else posted.year - ((month, day) > (posted.month, posted.day))
            last = date(named, month, day or calendar.monthrange(named, month)[1])
        except ValueError:
            return False
        if not day and (last.year, last.month) == (posted.year, posted.month):
            continue
        if not _is_near(last.isoformat(), post_day):
            return False
    return True


def _mentions(post):
    """``(event, planned) -> day`` for the patient's own verified admissions and discharges in one post."""
    found = {}
    for event in post["events"]:
        words, quote, status = _WORDS.get(event["kind"]), event.get("quote") or "", event["status"]
        if (words is None or event["subject"] != "patient" or event["negated"] is not False
                or event["unverified"] is not False or status not in ("current", "past", "planned")
                or event.get("event_type") in _CONFERENCES or _CONFERENCE.search(quote) or not words.search(quote)):
            continue
        day = event.get("event_day")
        if status == "planned":
            if day is not None and day < post["date"]:
                continue
        elif day is not None:
            if not _is_near(day, post["date"]):
                continue
        elif status == "past" or not _written_near(quote, post["date"]):
            continue
        key = event["kind"], status == "planned"
        found[key] = found.get(key) or day
    return found


def _places(sentence):
    """``(left, reached)`` when only the patient, days and places come before the move; None for any other sentence.

    Each part is taken once, without backtracking."""
    at, left, reached = _PATIENT.match(sentence).end(), [], []
    while not _REPORT.fullmatch(sentence, at):
        part = _PART.match(sentence, at)
        if part is None:
            return None
        if part["place"]:
            (reached if part["side"] in ("へ", "に") else left).append(part["place"])
        at = part.end()
    return left, reached


def _left_a_facility(reports):
    """``(ended, names)``: whether the sentences together say that a stay in a facility ended, and of which one.

    ``names`` is None when the report names no facility the patient moved to. Otherwise only a stay under one of
    ``names`` ended: the register may already hold the stay at the new facility and nothing else.

    An arrival, a change of rooms and a hospital or a home that was left are not the end of one. A move into a facility
    is one only when what was left can be nothing but a facility."""
    places = [_places(sentence) for sentence in reports]
    if None in places:
        return False, None
    left, reached = (sum(names, []) for names in zip(*places, strict=True))
    arrived = any(_FACILITY.search(name) or _EITHER.search(name) for name in reached)
    if (not all(_FACILITY.search(name) or not arrived and _EITHER.search(name) for name in left)
            or any(name.endswith(("居室", "部屋")) for name in reached)):
        return False, None
    if left or arrived:
        return bool(left), set(left) - set(reached) if arrived else None
    return any("退去" in sentence for sentence in reports) or bool(reached) and all(
        name.endswith("自宅") for name in reached), None


def _plain(text):
    """The text without its spaces and width differences, as the reports are compared."""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def _moved_out(post):
    """``(reported, day, names)``: whether the post plainly reports the patient's move, the full date written for it,
    and the names ``_left_a_facility`` found."""
    text = unicodedata.normalize("NFKC", post.get("text") or "")
    reports = [re.sub(r"\s", "", sentence) for sentence in re.split(r"[。!\n]", text) if _MOVED.search(sentence)]
    ended, names = _left_a_facility(reports) if reports else (False, None)
    if not ended or _NOT_A_MOVE.search(text) or not _written_near(text, post["date"]):
        return False, None, None
    try:
        days = {date(*map(int, parts)).isoformat() for parts in _MOVED_ON.findall(text)}
    except ValueError:
        return False, None, None
    if not all(_is_near(day, post["date"]) for day in days):
        return False, None, None
    return True, days.pop() if len(days) == 1 else None, names


def _candidates(db, pid, post, upto_day):
    """``(kind, payload, evidence)`` for what the post says and the ledger does not have yet."""
    posted, mentions = post["date"], _mentions(post)
    if mentions:
        stays = [row for row in homecare_absences.for_patient(db, pid) if row["kind"] == "hospital"
                 and (row["ended_on"] is None or row["ended_on"] >= (mentions.get(("admission", False)) or posted))]
        left = mentions.get(("discharge", False)) or posted
        current = next((row for row in stays if row["ended_on"] is None and row["started_on"] <= left), None)
        if ("discharge", False) in mentions:
            if current:
                day = mentions["discharge", False]
                yield suggestions.ABSENCE_END, {"op": "absence.end", "body": {
                    "id": current["absence_id"], "expected_version": current["version"],
                    **({"ended_on": day} if day else {})}}, {
                        "event": "discharge", "event_day": day, "absence_id": current["absence_id"]}
        elif ("admission", False) in mentions and not any(row["started_on"] <= upto_day for row in stays):
            day = mentions["admission", False]
            yield suggestions.ABSENCE_START, {"op": "absence.start", "body": {"values": {
                "patient_id": pid, "kind": "hospital", **({"started_on": day} if day else {})}}}, {
                    "event": "admission", "event_day": day}
        for event, wanted in (("admission", not stays), ("discharge", current is not None)):
            if (event, True) in mentions and wanted:
                yield suggestions.ABSENCE_PLANNED, {}, {"event": event, "event_day": mentions[event, True]}
                break
    moved, day, names = _moved_out(post)
    if moved:
        stay = db.execute("SELECT r.residency_id,r.version,f.name AS facility_name FROM patient_residencies r "
                          "JOIN facilities f USING(facility_id) WHERE r.patient_id=? AND r.ended_on IS NULL "
                          "AND r.started_on<?", (pid, day or posted)).fetchone()
        if stay and (names is None or _plain(stay["facility_name"]) in names):
            yield suggestions.RESIDENCY_END, {"op": "residency.end", "body": {
                "id": stay["residency_id"], "expected_version": stay["version"], **({"ended_on": day} if day else {})}}, {
                    "event": "residency_end", "event_day": day, "residency_id": stay["residency_id"]}


def generate(db, observed, *, upto_day, actor=None, patient_ids=None, allowed=None):
    """Offer candidates from ``observe``'s answer inside the caller's transaction; the ledger is never changed.

    Returns the counts, or None when the posts were not read at all."""
    if observed is None:
        return None
    rooms = _own_rooms(db, allowed)
    counts = {"made": 0, "examined": 0, "missing": 0}
    for pid, room in observed.items():
        # The link and the scope can have changed since the posts were read.
        if pid not in rooms or patient_ids is not None and pid not in patient_ids:
            continue
        counts["examined"] += 1
        counts["missing"] += room["state"] != "ok"
        for post in room["posts"]:
            if post["project_id"] not in rooms[pid] or post["own_office"] is True:
                continue
            for kind, payload, evidence in _candidates(db, pid, post, upto_day):
                outcome = suggestions.propose_tx(
                    db, kind, pid, payload,
                    {"post_id": post["id"], "post_date": post["date"], "project_id": post["project_id"],
                     "content_hash": post["content_hash"], **evidence},
                    f"{kind}:{pid}:{post['id']}", mechanism="rules", actor=actor)
                counts["made"] += not outcome["reused"]
    return counts
