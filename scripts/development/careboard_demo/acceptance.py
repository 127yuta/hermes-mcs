"""Run the shipped office through its own request handlers, once for each hard moment of the calendar."""
import argparse
from contextlib import closing
from copy import deepcopy
import datetime
import gzip
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import unquote, urlsplit
import zipfile

JST = datetime.timezone(datetime.timedelta(hours=9))
CHILD_TIMEOUT = 300
_DateTime, _Date, _time = datetime.datetime, datetime.date, time.time


# ---------- the enclosure ----------

_FORBIDDEN = frozenset("""
    subprocess.Popen os.system os.posix_spawn os.exec os.fork os.forkpty os.spawn pty.spawn
    _thread.start_new_thread _thread.start_joinable_thread
""".split())
_CHANGES = {"os.rename": (0, 1), "os.link": (0, 1), "os.symlink": (1,),
            **dict.fromkeys(("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate", "os.utime",
                             "os.chflags", "os.lchflags", "os.setxattr", "os.removexattr"), (0,))}
# A folder outside could be the base of a relative write, so it may not be opened either.
_WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_DIRECTORY


class Enclosure:
    """No connection, process, thread or outside file. The board may swallow a refusal, so keep a record."""

    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.broken = []
        sys.addaudithook(self._audit)

    def _outside(self, path):
        return not isinstance(path, int) and not Path(os.path.realpath(os.fsdecode(path))).is_relative_to(self.folder)

    def _refuses(self, event, args):
        if event.startswith("socket.") or event in _FORBIDDEN:
            return True
        if event == "open":
            return bool(args[2] & _WRITING) and self._outside(args[0])
        if event in _CHANGES:
            return any(self._outside(args[i]) for i in _CHANGES[event])
        if event == "sqlite3.connect":  # Not even a read: the default path of a ledger is the installed one.
            name = os.fsdecode(args[0])
            if name.startswith("file:"):
                name = unquote(urlsplit(name).path)
            return name not in ("", ":memory:") and self._outside(name)
        return False

    def _audit(self, event, args):
        if self._refuses(event, args):
            self.broken.append(event)
            raise RuntimeError("outside_the_enclosure: " + event)


class _Like(type):
    def __instancecheck__(cls, value):
        return isinstance(value, cls.__bases__[0])


class Clock:
    """Hold one moment for the application, so that a slow computer cannot cross midnight by itself."""

    def __init__(self, now):
        self.now = now
        clock = self

        class DateTime(_DateTime, metaclass=_Like):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(clock.now.timestamp(), tz)

            @classmethod
            def utcnow(cls):
                return cls.now(datetime.timezone.utc).replace(tzinfo=None)

            @classmethod
            def today(cls):
                return cls.now()

        class Date(_Date, metaclass=_Like):
            @classmethod
            def today(cls):
                return DateTime.now().date()

        datetime.datetime, datetime.date = DateTime, Date
        time.time = lambda: clock.now.timestamp()


# ---------- the office ----------

class Failure(Exception):
    """The office answered, but not as this case requires."""


def equal(found, expected, what):
    if found != expected:
        raise Failure(f"{what}: {str(found)[:120]} (expected {str(expected)[:120]})")


_COPIED = ("drug_name", "rp_no", "line_kind", "usage", "code_system", "drug_code", "days", "started_on", "ended_on",
           "direction", "dosage")


class Office:
    """The shipped application in a private folder, as one visitor sees it."""

    def __init__(self, folder, region, clock):
        app = folder / "app"
        sys.path[:0] = [str(app), str(app / "mcs")]
        import board_gateway
        import mcs_util

        if not Path(mcs_util.HOME).resolve().is_relative_to(folder.resolve()):
            raise RuntimeError("unexpected_application_root")
        self.clock, self.region, self.folder = clock, region, folder
        self.gateway = board_gateway.Gateway(folder / "demo", folder / "fictional.db",
                                             json.loads((app / "operations.json").read_bytes()))
        self.csrf = self.get("api/session")["csrf"]
        self._conversation = self.gateway._conversation
        self._standard = sqlite3.connect(":memory:")
        with closing(sqlite3.connect(self.gateway.homecare)) as db:
            db.backup(self._standard)

    def restore(self, now):
        """Every case starts from the standard office at the same moment."""
        self.clock.now = now
        self.gateway._conversation = deepcopy(self._conversation)
        with closing(sqlite3.connect(self.gateway.homecare)) as db:
            self._standard.backup(db)

    def _answer(self, status, method, target, headers, body=""):
        reply = self.gateway.request(method, target, headers, body)
        if reply["status"] != status:
            raise Failure(f"{method} {target.partition('?')[0]}: {reply['status']} {reply['body'][:160]}")
        return json.loads(reply["body"])

    def get(self, target):
        return self._answer(200, "GET", target, {})

    def post(self, operation, status=200, **body):
        return self._answer(status, "POST", "api/hc/" + operation,
                            {"content-type": "application/json", "x-mcs-csrf": self.csrf},
                            json.dumps({"actor": self.gateway.actor, **body}))

    def review(self, action="open", status=200, **values):
        example = self.gateway.example
        data = dict(example["conversation"], actor=self.gateway.actor, patient=example["patient"],
                    visit=example["visit"], action=action)
        headers = {"content-type": "application/json", "x-mcs-csrf": self.csrf}
        reply = self.gateway.conversation(headers, json.dumps({**data, **values}))
        equal(reply["status"], status, f"conversation {action}")
        body = json.loads(reply["body"])
        if status != 200:
            equal(list(body), ["error"], "no source or candidate on refusal")
        return body

    def rows(self, query):
        with closing(sqlite3.connect(self.gateway.homecare)) as db:
            return db.execute(query).fetchall()

    def day(self, offset=0):
        return (self.clock.now.astimezone(JST).date() + datetime.timedelta(days=offset)).isoformat()

    def visits(self, patient):
        return self.get(f"api/hc/visits?patient={patient}")["items"]

    def visit(self, patient):
        coming = [visit for visit in self.visits(patient) if visit["visit_date"] >= self.day()]
        if not coming:
            raise Failure(f"patient {patient} has no coming visit")
        return coming[0]

    def memo(self, patient):
        return (self.visit(patient)["memo"] or {}).get("latest", {})

    def prescriptions(self, patient):
        return self.get(f"api/hc/pharmacy/prescriptions?patient={patient}")["items"]

    def team(self, patient):
        return self.get(f"api/hc/patient?patient={patient}")["team"]

    def doubled(self, patient):
        """Today's prescription with twice the first drug and without the second one."""
        latest = self.prescriptions(patient)[0]
        line = {key: latest["lines"][0][key] for key in _COPIED}
        line.update(started_on=self.day(), ended_on=self.day(13),
                    dosage={**line["dosage"], "amount": "2", "single": "2", "potency": "2"})
        return {"patient_id": patient, "issued_on": self.day(), "lines": [line], "prep_groups": [], "mixes": [],
                **{key: latest[key] for key in ("institution", "department", "prescriber", "prescription_kind")}}

    def receipt(self, patient, institution):
        return self.post("pharmacy/receipt.record", values={
            "patient_id": patient, "channel": "fax", "received_at": self.day() + "T08:30",
            "institution": institution, "residual_instruction": "inform"})["record"]


def intact(office):
    """integrity_check alone does not notice a reference to a missing row."""
    for name in (office.gateway.homecare, office.folder / "fictional.db"):
        with closing(sqlite3.connect(name)) as db:
            equal(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)], "integrity_check")
            equal(len(db.execute("PRAGMA foreign_key_check").fetchall()), 0, "foreign_key_check")


# ---------- the cases ----------

CASES = []
REQUEST = 7  # The fictional post which asks for the leftover drugs of patient 1.


def case(name, screen, expected, since="1.5.1"):
    """`since` is the release that introduced the operation. Only an older release may leave the case out."""
    def register(run):
        CASES.append({"name": name, "screen": screen, "expected": expected, "since": since, "run": run})
        return run
    return register


@case("standard", "予定・処方・患者", "患者100人、処方300件、当日から10日間の訪問が毎日10件")
def standard(office):
    equal(len(office.get("api/hc/patients")["items"]), 100, "patients")
    for offset in range(10):
        equal(len(office.get("api/hc/schedule?date=" + office.day(offset))["visits"]), 10, f"visits on day {offset}")
    equal(len(office.get("api/hc/schedule?date=" + office.day(10))["visits"]), 0, "visits after ten days")
    for patient in (1, 50, 100):
        equal(len(office.prescriptions(patient)), 3, f"prescriptions of patient {patient}")
    equal(office.rows("SELECT count(*),count(DISTINCT patient_id) FROM pharmacy_prescriptions"), [(300, 100)],
          "prescriptions")
    if not office.get("api/hc/tasks?actor=1")["items"]:
        raise Failure("tasks are empty")


@case("homes", "患者・施設", "北九州市の7区に自宅の患者が10人ずつ、3施設に10人ずつ")
def homes(office):
    equal(len(office.get("api/hc/facilities")["items"]), 3, "facilities")
    residents = office.rows("SELECT count(*) FROM patient_residencies GROUP BY facility_id")
    equal(residents, [(10,)] * 3, "residents")
    wards = {}
    for address, in office.rows("SELECT address FROM patients WHERE patient_id NOT IN "
                                "(SELECT patient_id FROM patient_residencies)"):
        ward = re.search("北九州市(.+?区)", address)
        wards[ward and ward[1]] = wards.get(ward and ward[1], 0) + 1
    equal(sorted(wards.values()), [10] * 7, "homes in each ward")


@case("conversation", "会話", "架空の会話が読め、最新の投稿は開いた時刻の8分前")
def conversation(office):
    if not office.get("api/chats")["items"]:
        raise Failure("chats are empty")
    with closing(sqlite3.connect(office.folder / "fictional.db")) as db:
        latest = db.execute("SELECT max(posted_at_ts) FROM messages").fetchone()[0]
    equal(latest, int(office.clock.now.timestamp()) - 8 * 60, "latest post")


@case("map", "訪問マップ・ルート", "患者の訪問先73地点と当日の訪問先10地点。道路の地図がなくても開ける")
def visit_map(office):
    for population, places in (("patients", 73), ("visits", 10)):
        found = office.post("route.map", date=office.day(), population=population)
        equal(len(found["items"]), places, population)


@case("route-week", "訪問マップ・ルート", "土日を含む7日間、両方の薬剤師が毎日5件の訪問を試算できる", since="1.5.2")
def route_week(office):
    # The first seven days use separate homes. Manual travel times also work before the roads arrive.
    for offset in range(7):
        for staff in (1, 2):
            day = office.day(offset)
            preview = office.post("route.plan", date=day, staff=staff, options={"mode": "manual"})
            equal(len(preview["choices"]), 5, f"stops for staff {staff} on {day}")
            plan = office.post("route.plan", date=day, staff=staff, options={
                "mode": "manual", "version": preview["version"], "travel_minutes": [10] * 6,
            })
            equal((plan["ready"], plan["placed"]), (True, 5), f"route for staff {staff} on {day}")


@case("moved-office", "設定・訪問マップ", "薬局の位置を変えた後に道路の地図が届くと、位置が動いた扱いになる。戻すと使える")
def moved_office(office):
    def move(latitude, version):
        office.post("settings.update", reason="合成の確認", changes=[
            {"key": "core.office.lat", "value": latitude, "expected_version": version}])

    def moved():
        current = office.get("api/hc/map-status?actor=1")["current"]
        return current["available"], current["moved"]

    roads = office.folder / "roads.sqlite"
    with closing(sqlite3.connect(roads)) as db:
        db.executescript("CREATE TABLE fictional(road); PRAGMA user_version=1;")
    roads.chmod(0o600)
    data = roads.read_bytes()
    latitude = office.region["center"][1]
    move(latitude + 0.02, 1)
    office.gateway.install_map({**office.region, "digest": hashlib.sha256(data).hexdigest(), "bytes": len(data)}, roads)
    equal(moved(), (True, True), "map after the move")
    equal(len(office.post("route.map", date=office.day(), population="patients")["items"]), 73, "places after the move")
    move(latitude, 2)
    equal(moved(), (True, False), "map after moving back")


@case("switch", "患者ページ", "患者を切り替えると、その人の処方と訪問だけが出る")
def switch(office):
    for patient, name in ((1, "デモ 花子"), (4, "見本 あおい"), (14, "見本 みのる")):
        equal(office.get(f"api/hc/patient?patient={patient}")["patient"]["name"], name, "patient")
        records = office.prescriptions(patient) + office.visits(patient)
        equal((len(records), {record["patient_id"] for record in records}), (4, {patient}), "records")


@case("same-family", "患者検索", "同じ姓の10人が別の患者として並ぶ")
def same_family(office):
    found = [patient for patient in office.get("api/hc/patients")["items"] if patient["name"].startswith("見本 ")]
    equal((len({patient["patient_id"] for patient in found}), len({patient["name"] for patient in found})), (10, 10),
          "same family name")


@case("empty-patient", "患者登録・処方・予定", "登録した101人目は、処方も訪問もまだない")
def empty_patient(office):
    patient = office.post("patient.create", values={"name": "見本 つばさ", "kana": "ミホン ツバサ",
                                                    "phone": "000-0000-0000"})["record"]["patient_id"]
    equal((patient, office.prescriptions(patient), office.visits(patient)), (101, [], []), "new patient")


@case("handover", "患者ページの担当", "担当者が交代し、決まっていた訪問の担当は変わらない")
def handover(office):
    before = office.team(4)
    equal([member["staff_id"] for member in before], [2], "team")
    office.post("team.assign", patient=4, staff=1, role="pharmacy.primary_pharmacist",
                assignments=[member["assignment_id"] for member in before])
    equal([member["staff_id"] for member in office.team(4)], [1], "new team")
    equal(office.visit(4)["staff_id"], 2, "staff of the arranged visit")


@case("cancel-void", "訪問・処方履歴", "取り消した訪問にはメモを足せず、取り消した処方は履歴に残る")
def cancel_void(office):
    visit = office.visit(2)
    office.post("visit.update", id=visit["visit_id"], expected_version=visit["version"], values={"status": "cancelled"})
    refused = office.post("visit_memo.add", 400, visit=visit["visit_id"], body="合成のメモ", expected_memo_id=0)
    equal(refused["error"], "visit_cancelled", "memo of a cancelled visit")
    latest = office.prescriptions(3)[0]
    office.post("pharmacy/prescription.void", id=latest["prescription_id"], expected_version=latest["version"],
                kind="entry_error", note="", expected_patient_id=3)
    equal([bool(item["voided_at"]) for item in office.prescriptions(3)], [True, False, False], "voided")


@case("rx-change", "処方入力の確認", "増量と、なくなった薬の2つの差分が出て、処方が4件になる")
def prescription_change(office):
    values = office.doubled(1)
    differences = office.post("pharmacy/prescription.preview", values=values)["differences"]
    equal((len(differences), "1錠 → 2錠" in differences[0], "見本錠Ｂ" in differences[1]), (2, True, True), "differences")
    office.post("pharmacy/prescription.create", values=values)
    equal(len(office.prescriptions(1)), 4, "prescriptions")


@case("memo-fix", "訪問メモ", "訂正したメモが最新になり、ほかの患者には出ない")
def memo_fix(office):
    visit = office.visit(6)["visit_id"]
    first = office.post("visit_memo.add", visit=visit, body="見本の訪問メモ", expected_memo_id=0)["record"]
    office.post("visit_memo.add", visit=visit, body="見本の訪問メモ（訂正）", expected_memo_id=first["memo_id"])
    equal(office.memo(6)["body"], "見本の訪問メモ（訂正）", "corrected memo")
    equal(office.memo(5), {}, "memo of another patient")
    equal(office.rows("SELECT count(*) FROM visit_memos"), [(2,)], "kept versions")


@case("task-source", "タスク", "依頼の投稿からその患者のタスクを作れて、別の患者には結べない")
def task_source(office):
    visit = office.visit(1)["visit_id"]
    source = {"title": "残薬を確認する", "project_id": 101, "mcs_message_id": REQUEST}
    task = office.post("task.create", values={**source, "detail": "", "patient_id": 1, "visit_id": visit,
                                              "assignee_staff_id": 1, "due_date": office.day()})["record"]
    equal([task[key] for key in ("project_id", "mcs_message_id", "visit_id")], [101, REQUEST, visit], "source")
    office.post("task.create", 400, values={**source, "patient_id": 2})


@case("midnight", "予定・訪問メモ", "開いたまま日付が変わると翌日の10人になり、書いたメモは残る")
def midnight(office):
    today = office.day()
    visit = office.visit(1)["visit_id"]
    office.post("visit_memo.add", visit=visit, body="日付が変わる前のメモ", expected_memo_id=0)
    office.clock.now = datetime.datetime.fromisoformat(office.day(1) + "T00:00:01+09:00")
    shown = office.get("api/hc/schedule")["visits"]
    equal(sorted(item["patient_id"] for item in shown), list(range(11, 21)), "patients of the next day")
    kept = next(item for item in office.visits(1) if item["visit_id"] == visit)
    equal((kept["visit_date"], kept["memo"]["latest"]["body"]), (today, "日付が変わる前のメモ"), "memo after midnight")


@case("pending-receipt", "処方の受付待ち", "届いた処方がその患者の未処理として並ぶ", since="1.5.2")
def pending_receipt(office):
    equal(office.get("api/hc/pharmacy/receipts.pending")["items"], [], "pending before")
    office.receipt(5, "架空診療所")
    equal([item["patient_id"] for item in office.get("api/hc/pharmacy/receipts.pending")["items"]], [5], "pending")


@case("linked-story", "調剤ボード・残薬・訪問", "依頼の投稿、増量の処方、残薬、訪問メモが同じ訪問と患者につながる", since="1.5.2")
def linked_story(office):
    post = next(item for item in office.get("api/chats")["items"] if item["message_id"] == REQUEST)
    equal((post["project_id"], "残薬の確認をお願いします" in post["body_text"]), (101, True), "request in the conversation")
    visit = office.visit(1)
    example = office.gateway.example
    task = office.get(f'api/hc/task?actor={office.gateway.actor}&id={example["task"]}')["record"]
    equal((task["status"], task["patient_id"], task["visit_id"], task["project_id"], task["mcs_message_id"]),
          ("open", 1, visit["visit_id"], 101, REQUEST), "practice task and source")
    handover = office.get(f'api/hc/message?actor={office.gateway.actor}&id={example["handover"]}')["record"]
    equal((handover["patient_id"], handover["project_id"], handover["mcs_message_id"], handover["message_id"]),
          (1, 101, REQUEST, task["source_message_id"]), "internal handover")
    destinations = {"patient": 1, "visit": visit["visit_id"], "date": visit["visit_date"], "project": 101,
                    "message": REQUEST, "task": task["task_id"], "handover": handover["message_id"]}
    if "admission" in example:
        destinations["admission"] = 3
    destinations["conversation"] = {"sample": "visit-conversation", "version": 1}
    if "qr_practice" in example:
        destinations["qr_practice"] = {"sample": "rx-qr-review", "version": 1}
    equal(example, destinations, "practice destinations")
    office.post("visit.update", id=visit["visit_id"], expected_version=visit["version"],
                values={"cause": "core.cause.mcs_post", "cause_ref": f"mcs:101:{REQUEST}"})
    receipt = office.receipt(1, "みほん在宅クリニック")
    created = office.post("pharmacy/prescription.create", values=office.doubled(1))["record"]
    office.post("pharmacy/receipt.link", id=receipt["receipt_id"], expected_version=receipt["version"],
                prescription=created["prescription_id"])
    previous = office.prescriptions(1)[1]["lines"][0]
    office.post("pharmacy/residual.save", values={
        "patient_id": 1, "visit_id": visit["visit_id"], "quantity": 5, "unit": "錠", "action": "adjust",
        "reason": "forgot", **{key: previous[key] for key in ("drug_name", "drug_code", "code_system")}})
    office.post("visit_memo.add", visit=visit["visit_id"], body="見本錠Ａが5錠残っている。", expected_memo_id=0)
    found = office.visit(1)
    equal((found["visit_id"], found["cause_ref"], found["memo"]["latest"]["body"]),
          (visit["visit_id"], f"mcs:101:{REQUEST}", "見本錠Ａが5錠残っている。"), "visit")
    residuals = office.get("api/hc/pharmacy/residuals?patient=1")["items"]
    equal([(item["quantity"], item["visit_id"]) for item in residuals], [(5, visit["visit_id"])], "residuals")
    equal(office.get("api/hc/pharmacy/receipts.pending")["items"], [], "pending")
    equal({item["patient_id"] for item in office.get("api/hc/pharmacy/dispensing.board")["items"]}, {1}, "dispensing")


@case("practice-reply", "事業所内連絡・タスク", "申し送りへの返信と着手後も元のMCS投稿は変わらない")
def practice_reply(office):
    sample = office.gateway.example
    actor = office.gateway.actor
    before = office.get("api/chats")["items"]
    reply = office.post("message.create", values={"parent_id": sample["handover"], "body": "訪問後に共有します。"})["record"]
    equal((reply["patient_id"], reply["project_id"], reply["mcs_message_id"]), (1, 101, REQUEST), "reply source")
    thread = office.get(f'api/hc/message?actor={actor}&id={sample["handover"]}')["record"]
    equal([row["body"] for row in thread["replies"]], ["訪問後に共有します。"], "saved reply")
    target = f'api/hc/task?actor={actor}&id={sample["task"]}'
    task = office.get(target)["record"]
    office.post("task.update", task_id=sample["task"], values={"status": "in_progress", "version": task["version"]})
    changed = office.get(target)["record"]
    equal((changed["status"], changed["source_message_id"]), ("in_progress", sample["handover"]), "task progress")
    equal(office.get("api/chats")["items"], before, "source chat unchanged")


@case("practice-draft", "残薬・提案", "残薬から作った提案は下書きのまま残り、他の患者には表示されない", since="1.5.2")
def practice_draft(office):
    previous = office.prescriptions(1)[0]["lines"][0]
    item = office.post("pharmacy/residual.save", values={
        "patient_id": 1, "drug_name": previous["drug_name"], "quantity": 5, "unit": "錠"})["record"]
    values = {"patient_id": 1, "kind": "proposal", "category": "residual", "target_drug": previous["drug_name"],
              "residual_item_key": item["item_key"], "content": "次回の日数を相談", "rationale": "5錠の残薬を確認",
              "to_whom": "見本 医師", "channel": "phone"}
    draft = office.post("pharmacy/inquiry.save", values=values)["record"]
    [saved] = office.get("api/hc/pharmacy/inquiries?patient=1")["items"]
    equal((saved["inquiry_id"], saved["residual_item_key"], saved["status"], saved["sent_at"]),
          (draft["inquiry_id"], item["item_key"], "draft", None), "draft only")
    equal(office.get("api/hc/pharmacy/inquiries?patient=2")["items"], [], "other patient")
    equal(office.prescriptions(1)[0]["lines"][0], previous, "unchanged prescription")


@case("practice-professional", "関係機関", "同姓同名の候補から選んだ1人だけが患者に紐づく")
def practice_professional(office):
    path = "api/hc/professional-candidates?patient=1"
    candidates = office.get(path)["items"]
    nurses = {item["sender_id"]: item for item in candidates if item["name"] == "訪問看護 デモ"}
    equal(sorted(nurses), ["101", "102"], "different senders")
    selected = office.post("patient-professional.link", patient=1, revision=nurses["101"]["revision"])["record"]
    saved = office.get("api/hc/patient-organizations?patient=1&professionals=1")["professionals"]
    equal([item["professional_id"] for item in saved], [selected["professional_id"]], "registered person")
    equal([item["sender_id"] for item in office.get(path)["items"] if item["name"] == "訪問看護 デモ"],
          ["102"], "other sender remains")
    equal(office.get("api/hc/patient-organizations?patient=2&professionals=1")["professionals"], [], "other patient")


def _admission(office):
    equal(office.gateway.example["admission"], 3, "patient for the admission review")
    equal(office.get("api/hc/suggestions?patient=1")["items"], [], "other patient")
    equal(office.rows("SELECT patient_id FROM patient_absences"), [], "before adoption")
    item, = office.get("api/hc/suggestions?patient=3")["items"]
    source = item["evidence"]
    equal((item["patient_id"], item["kind"], item["source_current"], item.get("post_state"),
           source["project_id"], source["post_id"], source["event_day"]),
          (3, "core.absence_start_from_post", True, None, 103, 9, None), "undated post")
    equal(item["payload"]["body"]["values"], {"patient_id": 3, "kind": "hospital"}, "no inferred date")
    return {"id": item["suggestion_id"], "expected_version": item["version"], "patient_version": item["patient_version"]}


@case("admission-accept", "入院の候補", "入院日は確認するまで空欄。採用した日付だけが1度反映される", since="1.5.3")
def admission_accept(office):
    pending = _admission(office)
    visits = office.visits(3)
    office.post("suggestion.accept", 400, **pending)
    values = {"patient_id": 3, "kind": "hospital", "started_on": office.day(-2)}
    office.post("suggestion.accept", 400, **pending, overrides={"values": {**values, "patient_id": 1}})
    equal(_admission(office), pending, "refused decisions leave the candidate pending")
    office.post("suggestion.accept", **pending, overrides={"values": values})
    office.post("suggestion.accept", 409, **pending, overrides={"values": values})
    equal(office.rows("SELECT patient_id,kind,started_on,ended_on FROM patient_absences"),
          [(3, "hospital", office.day(-2), None)], "one corrected period")
    equal(office.get("api/hc/suggestions?patient=3")["items"], [], "adopted")
    equal(office.visits(3), visits, "unchanged visits")


@case("admission-reject", "入院の候補", "不採用にした候補は入院期間にも訪問の変更にも反映されない", since="1.5.3")
def admission_reject(office):
    pending = _admission(office)
    visits = office.visits(3)
    office.post("suggestion.reject", 400, **pending)
    office.post("suggestion.reject", **pending, reason="incorrect")
    equal(office.get("api/hc/suggestions?patient=3")["items"], [], "rejected")
    equal(office.rows("SELECT patient_id FROM patient_absences"), [], "no period")
    equal(office.visits(3), visits, "unchanged visits")


@case("admission-unlinked", "入院の候補", "投稿の部屋と患者の対応を解除した後は採用できない", since="1.5.3")
def admission_unlinked(office):
    pending = _admission(office)
    data = office.get("api/hc/patient?patient=3")
    office.post("unlink", patient=3, project=103, expected_projects=[103],
                expected_patient_version=data["patient"]["version"],
                expected_history=data["history"][0]["link_id"] if data["history"] else 0)
    values = {"patient_id": 3, "kind": "hospital", "started_on": office.day(-2)}
    office.post("suggestion.accept", 409, **pending, overrides={"values": values})
    equal(office.rows("SELECT patient_id FROM patient_absences"), [], "no period for the old link")


@case("conversation-review", "訪問会話・記録", "発言を原文と照合し、11欄から採用・訂正したものだけを再表示", since="1.5.2")
def conversation_review(office):
    view = office.review()
    request = view["request"]
    equal((view["consent"], view["saved"], view["result"]["request"]), (True, None, request), "fresh review")
    clip, = view["transcript"]["recordings"]
    rows = view["segments"]["items"]
    equal((clip["playable"], clip["retryable"], clip["segment_count"], len(rows)), (False, False, 12, 12), "text only")
    items = view["result"]["value"]["fields"]
    equal([item["field"] for item in items],
          ["adherence", "storage", "leftover", "concurrent", "condition_change", "support", "guidance",
           "consultation", "points", "contact_physician", "contact_team"], "record fields")
    equal(set(view["limits"]), {item["field"] for item in items}, "limits of the same fields")
    equal((rows[2]["text"], items[2]["text"]), ("朝の薬は4錠残っています。", "いえ、朝の薬は5錠残っている。"), "correction")
    equal(any(m["kind"] == "drug" and m["match"] for m in view["marks"]["1"]), True, "prescription match")
    for item in items:
        ref, = item["refs"]
        row = rows[ref["segment"]]
        equal((ref["audio_id"], ref["version"], ref["start_sample"], ref["quote"]),
              (clip["audio_id"], clip["version"], row["start_sample"], row["text"][ref["start"]:ref["end"]]), "source")
    fields = {"adherence": "accepted", "storage": "rejected", "leftover": "edited"}
    values = {"adherence": items[0]["text"], "leftover": "朝の薬の残りは5錠。"}
    for invalid in ({**values, "storage": items[1]["text"]}, {**values, "adherence": "別の文"},
                    {**values, "leftover": ""}, {**values, "leftover": items[2]["text"]},
                    {**values, "leftover": "例" * (view["limits"]["leftover"] + 1)}, {"adherence": items[0]["text"]}):
        office.review("save", 400, request=request, fields=fields, values=invalid)
    decision = dict(request=request, fields=fields, values=values)
    saved = office.review("save", **decision)
    equal((saved["result"], saved["saved"]), (None, {"fields": fields, "values": values}), "only approved text")
    office.review("save", 409, **decision)
    again = office.review()
    equal((again["saved"], again["result"], again["segments"]), (saved["saved"], None, view["segments"]), "reopen")
    for table in ("visit_audio", "visit_transcripts", "visit_transcript_segments", "audio_consents", "pharmacy_visit_records"):
        equal(office.rows(f"SELECT count(*) FROM {table}"), [(0,)], table)


@case("conversation-stop", "訪問会話・同意", "別患者や旧版に候補を返さず、破棄・同意撤回後は保存できない", since="1.5.2")
def conversation_stop(office):
    choice = dict(fields={"leftover": "rejected"}, values={})
    for status, changed in ((409, {"patient": 2}), (409, {"visit": 2}), (403, {"actor": 2}),
                            (409, {"version": 2}), (409, {"sample": "other"}), (400, {"text": "別の入力"})):
        request = office.review()["request"]
        office.review("open", status, **changed)
        office.review("save", 409, request=request, **choice)
    old = office.review()["request"]
    request = office.review()["request"]
    office.review("save", 409, request=old, **choice)
    office.review("discard", request=request)
    office.review("save", 409, request=request, **choice)
    view = office.review()
    revoked = office.review("revoke", request=view["request"])
    equal((revoked["consent"], revoked["result"], revoked["saved"]), (False, None, None), "withdrawal")
    office.review("save", 409, request=view["request"], **choice)
    again = office.review()
    equal((again["consent"], again["result"], again["segments"]), (False, None, view["segments"]), "existing text only")
    office.review("save", 403, request=again["request"], **choice)
    equal(office.rows("SELECT count(*) FROM audio_consents"), [(0,)], "practice does not grant consent")


@case("conversation-reject", "訪問会話・記録", "全部見送りのときは判断だけが残り、記録の文は残らない", since="1.5.2")
def conversation_reject(office):
    view = office.review()
    rejected = {item["field"]: "rejected" for item in view["result"]["value"]["fields"]}
    saved = office.review("save", request=view["request"], fields=rejected, values={})
    equal(saved["saved"], {"fields": rejected, "values": {}}, "rejected fields only")
    equal(office.review()["saved"], saved["saved"], "no rejected text")


@case("conversation-change", "訪問会話・処方", "処方が変わると前の処方で照合した候補は使えない", since="1.5.2")
def conversation_change(office):
    view = office.review()
    office.post("pharmacy/prescription.create", values=office.doubled(1))
    office.review("save", 409, request=view["request"], fields={"storage": "rejected"}, values={})
    office.review("open", 409)


def _version(tag):
    found = re.fullmatch(r"v?([0-9]+)[.]([0-9]+)[.]([0-9]+)", tag)
    if not found:
        raise ValueError("unexpected_tag")
    return tuple(map(int, found.groups()))


def run_cases(office, enclosure, tag):
    """An answer such as 400 never excuses a case. Only the version of the release does."""
    start, results = office.clock.now, []
    for item in CASES:
        result = {key: item[key] for key in ("name", "screen", "expected", "since")}
        results.append(result)
        if tag != "HEAD" and _version(tag) < _version(item["since"]):
            result.update(status="not_applicable", reason=f"{item['since']}で追加")
            continue
        try:
            office.restore(start)
            item["run"](office)
            intact(office)
            equal(enclosure.broken, [], "enclosure")
            result.update(status="passed", reason="")
        except Exception as error:
            result.update(status="failed", reason=f"{type(error).__name__}: {error}"[:400])
        enclosure.broken.clear()
    return results


# ---------- one process for each moment ----------

def _child(folder):
    job = json.loads((folder / "job.json").read_bytes())
    enclosure = Enclosure(folder)
    clock = Clock(datetime.datetime.fromisoformat(job["now"]))
    office = Office(folder, job["map"], clock)
    equal(enclosure.broken, [], "enclosure")
    print(json.dumps(run_cases(office, enclosure, job["tag"])))


def _asset(site, manifest, role):
    (name, asset), = ((name, asset) for name, asset in manifest["assets"].items() if asset["role"] == role)
    return _checked(site / name, asset["sha256"])


def _checked(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unexpected_asset")
    return data


def open_site(site):
    """What a browser would run: the application, the fictional ledger and the facts about the map."""
    version = json.loads((site / "version.json").read_bytes())
    manifest = json.loads(_checked(site / version["manifest"], Path(version["manifest"]).stem))
    return version, manifest["map"], _asset(site, manifest, "office"), gzip.decompress(_asset(site, manifest, "seed"))


def run_moment(tag, region, code, seed, now):
    """The application chooses its ledger on import, so every moment needs its own process and folder."""
    with TemporaryDirectory(prefix="careboard-acceptance-") as private:
        folder = Path(private).resolve()
        with zipfile.ZipFile(BytesIO(code)) as archive:
            archive.extractall(folder / "app")
        (folder / "demo").mkdir(mode=0o700)
        (folder / "fictional.db").write_bytes(seed)
        (folder / "fictional.db").chmod(0o600)
        (folder / "job.json").write_text(json.dumps({"tag": tag, "map": region, "now": now.isoformat()}))
        env = {"PATH": os.defpath, "HOME": private, "MCS_ROOT": str(folder / "demo"), "TMPDIR": private}
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--child", str(folder)],
                                cwd=folder, env=env, stdout=subprocess.PIPE, timeout=CHILD_TIMEOUT, check=False)
    if result.returncode:  # Its traceback, made of fictional data only, is already on stderr.
        return [{"name": "start", "screen": "起動", "expected": "体験版の事業所が開く", "since": "1.5.1",
                 "status": "failed", "reason": "the office did not start"}]
    return json.loads(result.stdout)


def default_moments():
    now = _DateTime.now(JST).replace(microsecond=0)
    year = now.year
    return [now] + [_DateTime.fromisoformat(text + "+09:00") for text in (
        f"{year + 1}-01-31T23:58:00", f"{year}-12-31T23:59:30", f"{year + 1}-01-01T00:00:01")]


def _moment(text):
    now = _DateTime.fromisoformat(text)
    if now.tzinfo is None:
        raise ValueError("a time zone is required")
    return now


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--now", type=_moment, action="append")
    options = parser.parse_args(argv)
    version, *office = open_site(options.site)
    times = [{"now": now.isoformat(), "cases": run_moment(version["tag"], *office, now)}
             for now in options.now or default_moments()]
    report = {"schema": 1, "tag": version["tag"], "commit": version["commit"], "times": times}
    options.output.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    failed = 0
    for moment in times:
        count = {}
        for item in moment["cases"]:
            count[item["status"]] = count.get(item["status"], 0) + 1
            if item["status"] == "failed":
                failed += 1
                print(f"{version['tag']} {moment['now']} {item['name']}: {item['reason']}", file=sys.stderr)
        print(f"{version['tag']} {moment['now']} {count}")
    return 1 if failed else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        _child(Path(sys.argv[2]))
    else:
        sys.exit(main())
