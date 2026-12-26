"""文書基盤の受入（documents E02, #1116・#1098）: 旧い台帳からの移行、移行の中断、復元、停止の組合せ。

文書の表が無い段階の合成の台帳を現行へ移し、同じ台帳で新しい様式の文書を作って渡すまでを、画面と同じ経路で通す。
個々の規則は各機能の試験が持ち、ここでは機能をまたいだときに確定した文書が変わらないことと、どの停止でも
標準の生成と手入力が続くか、理由つきで拒むことを確かめる。
"""
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

import homecare_adaptation_rules as rules
import homecare_api
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_modules
import homecare_organizations as organizations
import homecare_store
import homecare_visits as visits
import local_backup
import pharmacy_copy as copying
import pharmacy_module
import pharmacy_records_reports as records_reports
import pharmacy_report_review as report_review
from homecare_document_context import ContextRequest, Recipient
from homecare_testkit import REGISTRY, old_row
from test_homecare_document_adaptation_rules import ENTRY, KEY, TASKS, Desk, desk as desk, registry_of
from test_homecare_document_adaptation_rules import REGISTRY as NURSING
from test_mcs_backup import world as world
from test_mcs_backup_homecare import _resumed_grouped_restore

CORE, PHARMACY = homecare_modules.CORE, pharmacy_module.MODULE
WITHOUT_PHARMACY = homecare_modules.Registry([], bundled=REGISTRY.modules[1:])
VISIT_DAY, HANDED_ON, TODAY = "2026-12-10", "2026-12-11", "2026-12-20"
HANDED = {"method": "fax", "provided_on": HANDED_ON, "note": ""}
FORM = "pharmacy.report.document_form"
PREPARE = "pharmacy/visit-report.prepare"
# 文書基盤が足した core の移行。番号は合流で動くので、ファイル名の幹で指す。
DOCUMENT_MIGRATIONS = ("documents", "document_versions", "document_feedback", "document_adaptation_proposals",
                       "document_adaptation_rules", "received_documents")


# ---- 旧い段階の台帳 ----

def files(module):
    return sorted(module.migrations.glob("*.sql"))


def migration(module, stem):
    """幹が stem の移行の位置。"""
    return [path.stem.split("_", 1)[1] for path in files(module)].index(stem)


def first(module, count, folder):
    """移行を先頭の count 件までしか持たない版のモジュール。"""
    held = folder / f"{module.name}-first-{count}"
    held.mkdir(parents=True)
    for path in files(module)[:count]:
        shutil.copy(path, held / path.name)
    return replace(module, migrations=held)


def modules_before(stem, folder):
    """core が stem の移行を持つ前の版。薬局は、文書の表が入る直前の版にそろえる。"""
    return [first(CORE, migration(CORE, stem), folder),
            first(PHARMACY, migration(PHARMACY, "usage_presets_more") + 1, folder)]


def applied(db):
    return [tuple(row) for row in db.execute("SELECT module,number FROM schema_migrations ORDER BY module,number")]


EVERY_MIGRATION = [(module.name, number) for module in (CORE, PHARMACY) for number in range(1, len(files(module)) + 1)]


@pytest.fixture
def old(tmp_path):
    """文書の表が無い台帳。確定した訪問記録と、旧い様式で確定した報告が1件ずつある。

    今の書込みは後から足した列も使うので、行は直接入れる。"""
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, modules_before("documents", tmp_path / "old"))) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'document%'").fetchone()
        staff = old_row(db, "staff", name="合成 薬剤師", admin=1)
        db.execute("INSERT INTO staff_qualifications(staff_id,code) VALUES(?,'pharmacy.pharmacist')", (staff,))
        patient = old_row(db, "patients", name="合成 花子", phone="0")
        visit = old_row(db, "visits", patient_id=patient, staff_id=staff, kind="pharmacy.home_visit",
                        visit_date=VISIT_DAY, start_time="10:00", status="done")
        told = {"adherence": "合成の服用", "patient_specific": "合成の確認結果"}
        confirmed = {"patient_id": patient, "status": "confirmed", "confirmed_by": staff, "confirmed_at": 1}
        record = old_row(db, "pharmacy_visit_records", visit_id=visit, **confirmed, **told)
        snapshot = dict.fromkeys(records_reports.REPORT_FIELDS, "") | {"leftover_none": 0} | told
        report = old_row(db, "pharmacy_reports", record_id=record, recipient_kind="physician", recipient="合成 医院",
                         snapshot_json=json.dumps(snapshot, ensure_ascii=False), created_by=staff, **confirmed)
        paper = records_reports.render_report_html(db, report)
    return SimpleNamespace(path=path, staff=staff, patient=patient, record=record, report=report, paper=paper)


class Board:
    """現行の版で開いた台帳を、画面と同じ経路で読み書きする。患者は部屋11と結んである。"""

    def __init__(self, old, path=None):
        self.old, self.path = old, path or old.path
        self.db = homecare_store.connect(self.path, REGISTRY.modules)

    def reopen(self):
        self.db.close()
        self.db = homecare_store.connect(self.path, REGISTRY.modules)

    def read(self, route, *, registry=REGISTRY, **params):
        return homecare_api.read(self.db, route, {key: str(value) for key, value in params.items()}, registry=registry,
                                 allowed={11})

    def write(self, op, *, registry=REGISTRY, allowed: frozenset[int] | None = frozenset({11}), context=None, **body):
        return homecare_api.write(self.db, op, {"actor": self.old.staff, **body}, registry=registry, allowed=allowed,
                                  actor_context=context)

    def setting(self, key, value):
        version = homecare_api.homecare_settings.read(self.db, REGISTRY)["settings"][key]["version"]
        self.write("settings.update", changes=[{"key": key, "value": value, "expected_version": version}],
                   reason="合成の理由", allowed=None,
                   context={"resident": True, "staff_id": self.old.staff, "auth_method": "session"})

    def link(self, kind, relation):
        org = organizations.create(self.db, {"name": f"合成 {relation}", "kind": kind},
                                   actor=self.old.staff)["organization_id"]
        with homecare_store.transaction(self.db):
            organizations.link_tx(self.db, {"patient_id": self.old.patient, "organization_id": org,
                                            "relation": relation, "started_on": "2026-01-01"}, actor=self.old.staff)

    def prepare(self):
        """医師あてとケアマネジャーあての文書の番号。"""
        shown = self.read("pharmacy/visit-report-materials", record_id=self.old.record)
        made = self.write(PREPARE, record_id=self.old.record, expected_record_version=shown["record"]["version"],
                          expected_visit_version=shown["visit"]["version"], seen_old_reports=[self.old.report],
                          recipients=[{key: entry[key] for key in ("organization_id", "contact_id", "relation")}
                                      for entry in shown["recipients"]])["record"]["results"]
        found = {entry["relation"]: entry["document_id"] for entry in made}
        return found["physician"], found["caremanager"]

    def document(self, document_id, **kwargs):
        return self.read("document", id=document_id, **kwargs)["record"]

    def version(self, document_id, number=1, **kwargs):
        return self.read("document-version", id=document_id, confirmed_version=number, **kwargs)["record"]

    def run(self, op, document_id, **kwargs):
        """画面が今の文書から組み立てる要求を送る。"""
        shown = self.document(document_id)
        seen = {"expected_version": shown["version"]}
        output = {**seen, "expected_digest": shown["digest"], "confirmed_version": shown["confirmed_version"]}
        body = {"generate": lambda: {},
                "save": lambda: {**seen, "values": {"key_message": "合成の伝えたいこと"}},
                "confirm": lambda: {**seen, "expected_digest": shown["digest"]},
                "correct": lambda: {**seen, "reason": "合成の理由"},
                "output": lambda: {**output, **self.checked(document_id, shown["confirmed_version"])},
                "provided": lambda: {**seen, "confirmed_version": shown["confirmed_version"], "values": HANDED}}[op]()
        return self.write(f"document.{op}", id=document_id, **body, **kwargs)

    def checked(self, document_id, number):
        """出力前の点検に、出た指摘のとおりに答える。"""
        review = self.read("document-review", id=document_id, confirmed_version=number)
        rows = {issue["row"]: issue["choices"][0][0] for issue in review["issues"] if issue["kind"] == "required"}
        kinds = sorted({issue["kind"] for issue in review["issues"]} - {"required"})
        return {"expected_check": review["digest"], "checked": {"kinds": kinds, "rows": rows}}

    def stored(self):
        """文書・確定版・提供・出力の行。"""
        return [[tuple(row) for row in self.db.execute(f"SELECT * FROM {table}")]
                for table in ("documents", "document_versions", "document_provisions", "output_events")]

    def sessions(self):
        return [row[0] for row in self.db.execute("SELECT state FROM document_sessions ORDER BY rowid")]


@pytest.fixture
def board(old, monkeypatch):
    """旧い台帳を現行へ移し、新しい様式を有効にして、医師とケアマネジャーを結んだ画面。"""
    monkeypatch.setattr(visits, "site_today", lambda: TODAY)
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    made = Board(old)
    links.link(made.db, old.patient, 11, actor=old.staff, reason="合成")
    made.link("medical", "physician")
    made.link("caremanager", "caremanager")
    made.setting("core.office.name", "合成 薬局")
    made.setting(FORM, True)
    yield made
    made.db.close()


# ---- 移行から提供まで ----

def test_an_old_ledger_reaches_a_handed_document_that_stays_after_the_form_is_switched_off(board):
    assert applied(board.db) == EVERY_MIGRATION
    paper = board.read("pharmacy/report-document", id=board.old.report)["document"]
    assert paper == board.old.paper and not paper["source_changed"]
    physician, manager = board.prepare()
    board.run("save", physician)
    assert board.run("confirm", physician)["record"]["status"] == "confirmed"
    assert board.run("output", physician)["record"]["output_id"]
    board.run("provided", physician)
    kept, handed = board.version(physician), board.read("document-provisions", id=physician)
    assert kept["values"]["adherence"] == "合成の服用" and [row["reversed"] for row in handed["provisions"]] == [False]

    board.setting(FORM, False)
    board.reopen()
    with pytest.raises(homecare_store.Conflict, match="report_form_disabled"):
        board.prepare()
    assert board.version(physician) == kept and board.read("document-provisions", id=physician) == handed
    # 新しく作る報告だけが旧い様式へ戻り、始めた文書は確定も訂正もできる。
    assert board.write("pharmacy/report.draft", record_id=board.old.record, recipient_kind="caremanager")
    assert board.run("confirm", manager)["record"]["status"] == "confirmed"
    board.run("correct", physician)
    assert board.run("confirm", physician)["record"]["confirmed_version"] == 2
    earlier = board.version(physician)
    assert not earlier["current"]
    assert all(earlier[key] == kept[key] for key in ("values", "header", "digest", "evidence", "problems"))
    assert board.read("pharmacy/report-document", id=board.old.report)["document"] == paper


# ---- 移行の中断 ----

def dump(path):
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


def rewind(source, path, modules):
    """今の台帳の行を、旧い段階の表へ写す。その段階に無い表と列は写らない。"""
    with closing(homecare_store.connect(path, modules)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("ATTACH ? AS later", (str(source),))
        for table, in db.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                 "AND name<>'schema_migrations'").fetchall():
            columns = ",".join(row["name"] for row in db.execute(f"PRAGMA main.table_info({table})"))
            db.execute(f"INSERT OR IGNORE INTO main.{table}({columns}) SELECT {columns} FROM later.{table}")


# 始める段階と、止める移行。最後の組は、同じ実行で先に当てた移行も巻き戻ることを確かめる。
@pytest.mark.parametrize("start,stem", [*((stem, stem) for stem in DOCUMENT_MIGRATIONS),
                                        (DOCUMENT_MIGRATIONS[0], DOCUMENT_MIGRATIONS[-1])])
def test_a_migration_that_stops_between_statements_leaves_the_old_ledger_and_completes_next_time(
        board, tmp_path, monkeypatch, start, stem):
    physician, _manager = board.prepare()
    board.run("confirm", physician)
    board.run("provided", physician)
    path = tmp_path / "stopped" / "homecare.db"
    rewind(board.path, path, modules_before(start, tmp_path / "stopped"))
    before = dump(path)
    target = files(CORE)[migration(CORE, stem)].read_text(encoding="utf-8")
    split = homecare_store._statements
    count = len(list(split(target)))
    assert count > 1
    for stop in range(1, count):
        def stopping(sql):
            for number, statement in enumerate(split(sql)):
                if sql == target and number == stop:
                    raise OSError("synthetic stop")
                yield statement

        with monkeypatch.context() as patch:
            patch.setattr(homecare_store, "_statements", stopping)
            with pytest.raises(OSError, match="synthetic stop"):
                homecare_store.connect(path, REGISTRY.modules)
        assert dump(path) == before  # 途中まで作った表も、先に当てた移行の記録も残らない
    upgraded = Board(board.old, path)
    with closing(upgraded.db):
        assert applied(upgraded.db) == EVERY_MIGRATION
        assert upgraded.db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert upgraded.read("pharmacy/report-document", id=board.old.report)["document"] == board.old.paper
        if DOCUMENT_MIGRATIONS.index(start) > DOCUMENT_MIGRATIONS.index("document_versions"):
            assert upgraded.version(physician) == board.version(physician)
            assert upgraded.read("document-provisions", id=physician) == board.read("document-provisions", id=physician)


# ---- 復元 ----

def nurse_confirms(desk, document_id, memo):
    desk.save(document_id, {"memo": memo})
    return desk.confirm(document_id)


def letter(desk, patient):
    """ケアマネジャーあての文書を確定し、誤った提供の記録を打ち消してから、正しい記録を残す。"""
    org = organizations.create(desk.db, {"name": "合成 居宅", "kind": "caremanager"}, actor=desk.admin)["organization_id"]
    with homecare_store.transaction(desk.db):
        organizations.link_tx(desk.db, {"patient_id": patient, "organization_id": org, "relation": "caremanager",
                                        "started_on": "2026-01-01"}, actor=desk.admin)
        opened = documents.open_draft_tx(desk.db, NURSING, ContextRequest(
            patient, "nursing.letter", 1, recipient=Recipient(org, relation="caremanager")), actor=desk.nurse)
    made = nurse_confirms(desk, opened["document_id"], "合成の連絡")
    target = {"actor": desk.nurse, "id": made["document_id"], "confirmed_version": 1, "expected_version": made["version"]}
    wrong = desk.write("document.provided", values={**HANDED, "provided_on": "2026-06-12"}, **target)["record"]
    desk.write("document.provision-reverse", actor=desk.nurse, id=wrong["provision_id"])
    desk.write("document.provided", values={**HANDED, "provided_on": "2026-06-13"}, **target)
    return made["document_id"]


def held(desk, document_ids):
    """確定版の並びと中身、提供の記録、規則の版。"""
    shown = [[documents.version(desk.db, NURSING, document_id, row["confirmed_version"])
              for row in documents.versions(desk.db, document_id)] for document_id in document_ids]
    provided = [tuple(row) for row in desk.db.execute("SELECT * FROM document_provisions ORDER BY provision_id")]
    return shown, provided, desk.rows(), desk.page()


def test_a_restored_ledger_has_the_same_versions_provisions_and_rules(world, monkeypatch, tmp_path):
    live = world[0].parent.parent / "homecare.db"
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(live))
    with closing(homecare_store.connect(live, NURSING.modules)) as db:
        desk = Desk(db)
        desk.enable()
        rule = desk.rule()
        note = desk.draft()
        desk.generate(note)
        first_version = nurse_confirms(desk, note, "合成の所見")
        desk.write("document.correct", actor=desk.nurse, id=note, expected_version=first_version["version"],
                   reason="合成の理由")
        nurse_confirms(desk, note, "合成の追記")
        saved = (note, letter(desk, documents.row(db, note)["patient_id"]))
        desk.change(rules.stop_tx, rule["rule_id"], 1)
        desk.rule(version=2)
        before = held(desk, saved)
    assert [[row["confirmed_version"] for row in shown] for shown in before[0]] == [[2, 1], [1]]
    assert (len(before[1]), len(before[2])) == (3, 3)
    assert local_backup.daily_homecare_backup() is None

    target, _receipt, _approval = _resumed_grouped_restore(world, tmp_path, "restored")
    with closing(homecare_store.connect(target / "homecare.db", NURSING.modules)) as db:
        desk.db = db
        assert held(desk, saved) == before
        desk.write("document.correct", actor=desk.nurse, id=note, expected_version=documents.row(db, note)["version"],
                   reason="合成の理由")
        assert nurse_confirms(desk, note, "復元後の追記")["confirmed_version"] == 3


# ---- 停止の組合せ ----

@pytest.mark.parametrize("inference_stops", [False, True])
@pytest.mark.parametrize("adaptation_stops", [None, "setting", "rule"])
def test_the_standard_route_goes_on_while_adaptation_or_inference_is_stopped(desk, adaptation_stops, inference_stops):
    """適応や推論を止めても、生成・手入力・確定は標準の経路で通る（#1098）。"""
    running = [True]

    def suggest(materials, items):
        if not running:
            raise pipeline.CandidateUnavailable
        return {"assessment": "合成の候補"}

    registry = registry_of({KEY: ENTRY}, candidates=suggest)

    def generate():
        return pipeline.generate(desk.db, registry, note, actor=desk.nurse, suggest=True)

    rule = desk.rule()
    note = desk.draft()
    made = generate()
    assert (made["document"]["values"]["tasks"], made["candidate_state"]) == ([TASKS["polite"]], "ok")
    if adaptation_stops == "setting":
        desk.enable(False)
    elif adaptation_stops == "rule":
        desk.change(rules.stop_tx, rule["rule_id"], 1)
    if inference_stops:
        running.clear()
    desk.save(note, {"memo": "合成の所見"})
    if adaptation_stops:  # 止める前の下書きは、理由を示して作り直すまで確定させない
        assert documents.get(desk.db, registry, note)["problems"] == ["adaptation_changed"]
        with pytest.raises(ValueError, match="adaptation_changed"):
            desk.confirm(note)
    made = generate()
    assert made["document"]["values"] == {"visit_day": "2026-06-10", "memo": "合成の所見",
                                          "tasks": [TASKS["plain" if adaptation_stops else "polite"]]}
    assert (made["candidates"], made["candidate_state"]) == (
        ({}, "unavailable") if inference_stops else ({"assessment": "合成の候補"}, "ok"))
    assert desk.confirm(note)["status"] == "confirmed"


@pytest.fixture
def pair(board):
    """確定した医師あてと、下書きのケアマネジャーあて。操作と、その対象の文書の組も返す。"""
    confirmed, draft = board.prepare()
    board.run("confirm", confirmed)
    return SimpleNamespace(confirmed=confirmed, draft=draft, steps=(
        ("generate", draft), ("save", draft), ("confirm", draft),
        ("output", confirmed), ("provided", confirmed), ("correct", confirmed)))


def refuses_all(board, pair, code, error: type[Exception] = ValueError, **kwargs):
    before = board.stored()
    for op, document_id in pair.steps:
        with pytest.raises(error, match=f"^{code}$"):
            board.run(op, document_id, **kwargs)
    assert board.stored() == before


def passes_all(board, pair):
    for op, document_id in pair.steps:
        board.run(op, document_id)
    draft = board.document(pair.draft)
    assert (draft["status"], draft["values"]["key_message"]) == ("confirmed", "合成の伝えたいこと")


def test_a_disabled_module_refuses_every_step_and_returns_with_nothing_changed(board, pair):
    kept, draft = board.version(pair.confirmed), board.document(pair.draft)
    refuses_all(board, pair, "(module_disabled|drafter_unavailable)", registry=WITHOUT_PHARMACY)
    shown = board.version(pair.confirmed, registry=WITHOUT_PHARMACY)
    assert (shown["values"], shown["digest"], shown["problems"]) == (
        kept["values"], kept["digest"], ["drafter_unavailable"])
    assert board.document(pair.draft, registry=WITHOUT_PHARMACY)["values"] == draft["values"]
    assert (board.version(pair.confirmed), board.document(pair.draft)) == (kept, draft)
    passes_all(board, pair)


@pytest.mark.parametrize("table", ["audit_events", "output_events"])
def test_a_step_that_cannot_be_audited_changes_nothing(board, pair, table):
    steps = [step for step in pair.steps if (step[0] == "output") == (table == "output_events")]
    board.db.execute(f"CREATE TEMP TRIGGER refuse BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    refuses_all(board, SimpleNamespace(steps=steps), "synthetic", sqlite3.IntegrityError)
    assert "running" not in board.sessions()  # 失敗した生成が次の生成を待たせない
    board.db.execute("DROP TRIGGER refuse")
    passes_all(board, pair)


def test_a_room_out_of_scope_refuses_every_step(board, pair):
    refuses_all(board, pair, "project_not_allowed", allowed=frozenset({12}))
    passes_all(board, pair)


def test_a_lost_qualification_refuses_the_draft_until_it_is_back(board, pair):
    """訪問した薬剤師が資格を失うと、作り直しも、薬剤師の欄の保存も、確定も、理由つきで拒む。"""
    board.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (board.old.staff,))
    before = board.stored()
    for op, error, code in (("generate", homecare_store.Conflict, "pharmacist_required"),
                            ("save", ValueError, "not_qualified"), ("confirm", ValueError, "not_qualified")):
        with pytest.raises(error, match=f"^{code}$"):
            board.run(op, pair.draft)
    assert board.stored() == before
    assert "running" not in board.sessions()  # 断られた生成が次の生成を待たせない
    board.db.execute("INSERT INTO staff_qualifications(staff_id,code) VALUES(?,'pharmacy.pharmacist')",
                     (board.old.staff,))
    passes_all(board, pair)


def test_a_generation_left_by_a_stopped_server_does_not_keep_the_document_waiting(board, pair):
    job = pipeline.begin(board.db, REGISTRY, pair.draft, actor=board.old.staff, allowed={11})
    board.reopen()
    board.run("save", pair.draft)  # 残った生成があっても、手で書ける
    with pytest.raises(homecare_store.Conflict, match="^generation_running$"):
        board.run("generate", pair.draft)
    expires, = board.db.execute("SELECT expires_at FROM document_sessions WHERE session_id=?",
                                (job.session_id,)).fetchone()
    pipeline.generate(board.db, REGISTRY, pair.draft, actor=board.old.staff, allowed={11}, now=expires + 1)
    assert board.sessions()[-2:] == ["failed", "closed"]
    with pytest.raises(ValueError, match="^session_closed$"):
        pipeline.finish(board.db, REGISTRY, job.session_id, {}, actor=board.old.staff, allowed={11})
    passes_all(board, pair)
