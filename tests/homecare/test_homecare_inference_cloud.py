"""合成台帳でクラウドの送信境界を検査する。提供者や原本には接続しない。"""
from contextlib import closing, contextmanager
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_inference_cloud as cloud
import homecare_inference_contract as contract
import homecare_links
import homecare_memos
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_cloud_sources as sources
import pharmacy_conversation
import pharmacy_memo_draft as memo
from mcs_util import payload_hash


def _cloud_source(db):
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "visit_date": "2026-12-10", "kind": "pharmacy.home_visit", "start_time": "10:00"}, actor=actor)
    row = homecare_memos.add(db, visit["visit_id"], "合成のメモ。", actor=actor)
    data, versions = memo.collect(db, {"id": row["memo_id"]})
    args = db, patient, row["memo_id"], payload_hash([versions, data])
    assert cloud.reference(*args, None) is None
    homecare_links.link(db, patient, 11, actor=actor)
    assert cloud.reference(*args, {12}) is None
    source = cloud.reference(*args, {11})
    assert source["room"] == 11
    return source, data, actor, visit


@pytest.fixture
def world(tmp_path):
    with closing(kit.connect(tmp_path / "homecare.db")) as db:
        source, data, actor, visit = _cloud_source(db)
        yield db, source, data, actor, visit


def test_local_by_default_and_no_cloud_conversation(world):
    db, source, data, actor, visit = world
    assert not contract.uses_cloud(db, kit.REGISTRY, memo.CODE)
    assert not cloud.cloud_policy.eligible({"cloud_llm": {"mode": "on", "project_ids": [11]}}, "homecare", 11)
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [11], "routes": ["homecare"]}}
    assert cloud.cloud_policy.eligible(cfg, "homecare", 11)
    assert not cloud.cloud_policy.eligible(cfg, "homecare", 12)
    with pytest.raises(ValueError):
        cloud.verified(db, pharmacy_conversation.PURPOSE, source)
    assert cloud.verified(db, memo.PURPOSE, source) == data
    for change in (dict(patient=999), dict(room=12), dict(revision="別の版"), dict(origin="manual")):
        with pytest.raises(ValueError):
            cloud.verified(db, memo.PURPOSE, {**source, **change})
    for extra in ({"phone": "合成"}, {"memo": "別の文"}):
        altered = replace(memo.PURPOSE, collect=lambda db, ids: ({**data, **extra}, [1]))
        with pytest.raises(ValueError):
            cloud.verified(db, altered, source)
    homecare_memos.add(db, visit["visit_id"], "訂正。", actor=actor, expected_memo_id=source["target"])
    with pytest.raises(ValueError):
        cloud.verified(db, memo.PURPOSE, source)


@pytest.mark.parametrize("table,column", [
    ("patients", "phone"), ("patients", "address"), ("patients", "contact_phone"),
    ("patients", "contact_note"), ("patients", "access_note"), ("patient_keypersons", "phone"),
    ("patient_keypersons", "note"), ("pharmacy_cooperation_patient_profiles", "shared_address"),
    ("pharmacy_cooperation_patient_profiles", "shared_contact"),
    ("pharmacy_cooperation_patient_profiles", "emergency_contact"), ("audio", "transcript"), ("audio", "summary"),
])
def test_renaming_a_forbidden_column_does_not_allow_it(world, table, column):
    db, source, *_ = world
    with pytest.raises(ValueError, match="invalid_fields"):
        sources.read(db, source["patient"], source["target"], {"safe": ("visit_memos", "body"), "memo": (table, column)})


def test_prescription_ancestry():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE pharmacy_prescriptions(prescription_id,patient_id,entry_method,copied_from,issued_on)")
    for key, method, parent in [(1, "manual", None), (2, "read", None), (3, "import", None),
                                (4, "copy", 3), (5, "copy", 4), (6, "copy", 2), (7, "", None),
                                (8, "copy", 8), (9, "manual", 3), (10, "copy", 11), (11, "manual", None)]:
        db.execute("INSERT INTO pharmacy_prescriptions VALUES (?,?,?,?,?)",
                   (key, 2 if key == 11 else 1, method, parent, "2026-12-10"))
    for key in (1, 2, 6):
        assert sources.read(db, 1, key, {"date": ("pharmacy_prescriptions", "issued_on")}) == {"date": "2026-12-10"}
    for key in (3, 4, 5, 7, 8, 9, 10, 11, 12):
        with pytest.raises(ValueError):
            sources.read(db, 1, key, {"date": ("pharmacy_prescriptions", "issued_on")})
    db.close()


def test_only_common_unit_with_bound_profile(world, monkeypatch):
    db, source, data, *_ = world
    selection = dict(provider="synthetic", model="合成", effort=None, profile=None, max_tokens=8192)
    sent = []

    class Stub:
        def __init__(self, ledger, cfg, **kwargs):
            assert kwargs["route"] == "homecare" and kwargs["project_id"] == 11
            assert kwargs.get("input_binding") is None and kwargs["max_attempts"] == 1
            self.selection = selection

        def __call__(self, prompt, **kwargs):
            sent.append(prompt)
            return {"text": '{"items":[]}', "finish_reason": "stop"}

    monkeypatch.setattr(cloud.cloud_inference, "CloudInferenceUnit", Stub)
    args = SimpleNamespace(), None, {}, memo.CODE, memo.PURPOSE, source
    prompt = memo.PURPOSE.prompt_text(cloud.verified(db, memo.PURPOSE, source))
    for profile, current in (({**selection, "model": "別"}, True), (selection, False)):
        assert cloud._send(*args, ("cloud", profile), prompt, 100, lambda: current)["state"] == "unavailable"
    assert not sent
    assert cloud._send(*args, ("cloud", selection), prompt, 100, lambda: True)["state"] == "answered"
    assert sent == [memo.PURPOSE.prompt_text(data)]


def test_cloud_ask_passes_only_a_bound_reference_to_the_child(world, tmp_path, monkeypatch):
    import json
    import homecare_inference as inference

    db, source, data, *_ = world
    calls = []
    monkeypatch.setattr(contract, "uses_cloud", lambda *args: True)
    monkeypatch.setattr(contract, "readiness", lambda *args, **kwargs: "ready")
    monkeypatch.setattr(cloud, "profile", lambda *args: {"model": "合成"})

    def run(*args, input_text, **kwargs):
        request = json.loads(input_text)
        assert request["source"] == source and "data" not in request and data["memo"] not in input_text
        calls.append(request)
        return SimpleNamespace(returncode=0, stdout='{"state":"answered","answer":{"items":[]}}')

    monkeypatch.setattr(inference, "run_owned", run)

    def ask(material, ref):
        return inference.ask(db, kit.REGISTRY, memo.CODE, material, {}, root=tmp_path, source=ref)

    assert ask(data, None)[0] == "unavailable"
    assert ask({**data, "name": "合成"}, source)[0] == "invalid"
    assert ask({"memo": "別の文"}, source)[0] == "invalid"
    assert not calls
    assert ask(data, source)[0] == "done"
    assert len(calls) == 1


@pytest.mark.parametrize("source", ["legacy", "enrolled", "foreign", "homecare", "outdated"])
def test_cloud_accounting_checks_the_main_ledger_before_opening_the_writer(tmp_path, monkeypatch, source):
    import ledger
    import mcs_tenant
    import tenant_enrollment
    import mcs_util
    import tenant_database

    root = tmp_path / "office"
    root.mkdir(mode=0o700)
    path = root / "data" / "ledger.db"
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(cloud, "HOME", str(root))
    monkeypatch.setattr(cloud, "DB", str(path))
    monkeypatch.setattr(cloud.writer_lock, "HOME", str(root))
    monkeypatch.setattr(cloud.writer_lock, "code_stamp", lambda: 1)
    account = {"mcs_login_id": "synthetic", "mcs_account_user_id": 123}
    if source != "legacy":
        tenant_enrollment.enroll(root, account)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if source == "homecare":
        homecare_store.connect(path, kit.REGISTRY.modules).close()
    elif source == "foreign":
        other = tmp_path / "other"
        other.mkdir(mode=0o700)
        with monkeypatch.context() as patch:
            patch.setattr(mcs_util, "HOME", str(other))
            tenant_enrollment.enroll(other, {**account, "mcs_login_id": "synthetic-other"})
            ledger.Ledger(str(other / "copy.db")).close()
        (other / "copy.db").rename(path)
    else:
        with closing(ledger.Ledger(str(path))) as original:
            if source == "outdated":
                original.db.execute(f"PRAGMA user_version={ledger.SCHEMA_VERSION - 1}")

    calls = []

    def work(writer, *, transport):
        calls.append(tenant_database.read(writer.db, "ledger"))
        return {"state": "checked"}

    cfg = {"cloud_llm": {"mode": "on", "project_ids": [11], "routes": ["homecare"]}}
    assert cloud.with_accounting(cfg, root, 12, 123, work) == {"state": "unavailable"}
    if source in ("legacy", "enrolled"):
        assert cloud.with_accounting(cfg, root, 11, 123, work) == {"state": "checked"}
        assert calls == [mcs_tenant.tenant_id(root)]
    else:
        before = path.read_bytes()
        monkeypatch.setattr(ledger, "Ledger", lambda path: pytest.fail("opened writer before checking ledger"))
        error = ValueError if source == "outdated" else mcs_tenant.TenantError
        with pytest.raises(error):
            cloud.with_accounting(cfg, root, 11, 123, work)
        assert not calls and path.read_bytes() == before


def test_locked_work_releases_only_for_transport(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import ledger
    import notify_spool

    events = []
    path = tmp_path / "ledger.db"
    path.touch()
    monkeypatch.setattr(cloud.locked_command, "ledger_path", lambda: path)
    monkeypatch.setattr(cloud.locked_command, "wait_writer", lambda *a: open_fd())
    monkeypatch.setattr(cloud.writer_lock, "code_stamp", lambda: 1)
    monkeypatch.setattr(notify_spool, "restore_writer_hold", lambda path: None)
    monkeypatch.setattr(ledger, "Ledger", lambda path: SimpleNamespace(db="合成", close=lambda: events.append("closed")))

    def open_fd():
        import os
        return os.open(path, os.O_RDONLY)

    @contextmanager
    def unlocked(db, lock, *, deadline):
        assert db == "合成" and deadline == 123
        events.append("release")
        yield
        events.append("reacquire")

    monkeypatch.setattr(cloud.writer_lock, "unlocked_transport", unlocked)

    def work(ledger, *, transport):
        events.append("reserve")
        transport(events.append, "stub")
        events.append("settle")

    cloud.locked_command.run_locked(work, transport_deadline=123)
    assert events == ["reserve", "release", "stub", "reacquire", "settle", "closed"]


def test_original_room_must_exist_and_be_active(world):
    db, source, data, *_ = world
    with sqlite3.connect(":memory:") as original:
        original.row_factory = sqlite3.Row
        original.execute("CREATE TABLE patients(project_id, patient_name, project_type, is_archived)")
        with pytest.raises(ValueError):
            cloud.verified(db, memo.PURPOSE, source, mcs_db=original)
        original.execute("INSERT INTO patients VALUES (11,'合成','group',0)")
        with pytest.raises(ValueError):
            cloud.verified(db, memo.PURPOSE, source, mcs_db=original)
        original.execute("UPDATE patients SET project_type='medical',is_archived=1")
        with pytest.raises(ValueError):
            cloud.verified(db, memo.PURPOSE, source, mcs_db=original)
        original.execute("UPDATE patients SET is_archived=0")
        assert cloud.verified(db, memo.PURPOSE, source, mcs_db=original) == data
    original.close()


def test_cloud_requires_its_own_approval():
    purpose = memo.PURPOSE
    level = dict(corpus=contract.CORPORA[memo.CODE][1], cases=1, maximum=dict.fromkeys(contract.METRICS, 0))
    model = {"model": "合成", "provider": "合成提供者"}
    report = dict(purpose=memo.CODE, destination="local", approval="owner_manual", cases=1, seconds=1,
                  metrics=level["maximum"], model=payload_hash(model), contract=purpose.digest(),
                  corpus=level["corpus"], criteria=payload_hash(level))

    def check(target):
        return contract._check(report, memo.CODE, purpose, target, level, destination="cloud")

    assert check(model) == "report_invalid"
    report["destination"] = "cloud"
    assert check({**model, "provider": "別"}) == "model_changed"
    assert check(model) == "ready"
    level["corpus"] = report["corpus"] = payload_hash("以前の資料")
    report["criteria"] = payload_hash(level)
    assert check(model) == "corpus_changed"


# Only the two immutable patient profiles are shared. Each sample owns its TEMP table and connection.
@pytest.fixture(scope="module")
def private_profile(tmp_path_factory):
    path = tmp_path_factory.mktemp("cloud-private") / "homecare.db"
    with closing(kit.connect(path)) as db:
        source, _, _, visit = _cloud_source(db)
        patient = source["patient"]
        db.execute("UPDATE patients SET address='合成都合成区桜丘町1-2-3',contact_note='合成の目印',access_note='合成の経路',"
                   "contact_phone='内線123' WHERE patient_id=?", (patient,))
        db.execute("INSERT INTO pharmacy_cooperation_patient_profiles(patient_id,shared_address,shared_contact,"
                   "emergency_contact,visit_caution,created_at,updated_at) VALUES(?,?,?,?,?,0,0)",
                   (patient, "合成通り", "連携の連絡手順", "連携の緊急手順", "連携の入室注意"))
    return path, patient, visit["visit_id"]


@pytest.fixture(scope="module")
def generic_profile(tmp_path_factory):
    path = tmp_path_factory.mktemp("cloud-generic") / "homecare.db"
    with closing(kit.connect(path)) as db:
        source, _, _, visit = _cloud_source(db)
        patient = source["patient"]
        db.execute("UPDATE patients SET phone='0',address='なし',contact_note='特になし',access_note='不明' "
                   "WHERE patient_id=?", (patient,))
        db.execute("INSERT INTO patient_keypersons(patient_id,name,phone,contact_order,note,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,0,0)", (patient, "合成 家族", "－", 1, "未確認"))
    return path, patient, visit["visit_id"]


_TEXT_COLUMNS = ("body", "guidance", "consultation", "points")


@contextmanager
def _text_source(profile, column, value):
    path, patient, visit_id = profile
    with closing(homecare_store.connect_readonly(path)) as db:
        # Shadow just the requested source. Reading the other table must not reject the same text.
        if column == "body":
            db.execute("CREATE TEMP TABLE visit_memos(memo_id,patient_id,body)")
            db.execute("INSERT INTO visit_memos VALUES(1,?,?)", (patient, value))
        else:
            assert column in _TEXT_COLUMNS
            db.execute("CREATE TEMP TABLE pharmacy_visit_records("
                       "record_id,patient_id,visit_id,status,guidance,consultation,points)")
            db.execute(f"INSERT INTO pharmacy_visit_records(record_id,patient_id,visit_id,status,{column}) "
                       "VALUES(1,?,?,'confirmed',?)", (patient, visit_id, value))
        yield db, patient, 1


@pytest.mark.parametrize("column", _TEXT_COLUMNS)
def test_benign_text_passes_with_registered_private_details(private_profile, column):
    text = "合成の文。服用良好。"
    with _text_source(private_profile, column, text) as args:
        if column == "body":
            assert sources.memo(*args) == {"memo": text}
        else:
            expected = {"guidance": "", "consultation": "", "points": ""}
            expected[column] = text
            assert sources.report(*args) == expected


@pytest.mark.parametrize("column", _TEXT_COLUMNS)
@pytest.mark.parametrize("private", [
    "０９０ ー ００００－００００", "０３（００００）００００", "090、1234、5678", "090：1234：5678",
    "〇九〇一二三四五六七八", "合成町 三 丁目", "〇丁目", "２ ― ３−４", "桜台一ノ二ノ三", "桜台一の二の三",
    "合成区桜丘町123", "桜丘町1-2", "1-2 合成町", "3番地", "3番5号", "101号室",
    "栄町3 日曜は不在", "栄町3本人宅", "本町1 2日に訪問", "1-2-3-405", "03/12/5678", "12/24-1234-5678",
    "鍵は箱に", "合鍵を預かる", "暗 証 番 号", "オートロック", "オ ー ト ロ ッ ク", "ロック解除",
    "ポストの中の箱から取る", "PIN1234で開く", "P I N 1234", "チャイムを2回押す", "ピンポンを押す",
    "番号で開く", "連絡先", "合成通り", "内線１２３", "合成の目印", "合成の経路",
    "090-〇〇〇〇-0000", "090。0000。0000", "桜台一ー二ー三", "桜台1-2-03", "入館コード1234", "インターフォンは2回",
    "緊急時は長男へ", "合成町2026-1-2", "裏の門から入る", "呼出ボタンを押して入る", "長女へ連絡", "家族へはSMSのみ",
    "部屋は12/24", "合成町一日一回", "一二3四", "12345678錠", "2026122420261224", "090-1234-5678mg", "桜台1-2-3",
    "指示通り2-3", "合成通り1日3回", "合成町三食", "一部1-2-3", "都合町1-2",
    "スペアキーは植木鉢の下", "カードキーを借りる", "キーBOXは廊下の奥", "パスコード12/24で開錠", "テンキーに19501224",
    "ドアホンを押さず引き戸を開ける", "管理人に声をかける", "長男のスマホへかける", "長女へLINEする", "ファックスで送る",
    "03/12/05/18", "1234-5678分", "一二三四-五六七八分", "桜台1番館", "桜台12/24", "東棟1/2", "A棟10:05",
    "合成マンション。\n12/24", "合成区 分別 12/24",
    "連携の連絡手順", "連携の緊急手順", "連携の入室注意",
])
def test_refuse_the_entire_cloud_request_for_private_text(private_profile, column, private):
    with _text_source(private_profile, column, "合成の文。" + private) as args:
        with pytest.raises(ValueError, match="invalid_fields"):
            (sources.memo if column == "body" else sources.report)(*args)


@pytest.mark.parametrize("text", [
    "毎食後1-1-1で継続", "血圧120/80、72", "血圧120/80、125/85", "血糖120-140、130-150",
    "残薬は朝昼夕2-1-3", "20261224に受診", "一日三回、一回二錠", "合成薬A錠5mgを服用",
    "2026-12-24に次回訪問予定。",
    "2026/12/24に処方変更あり。",
    "2026.12.24の採血結果を確認。",
    "合成薬A錠 1-2錠を頓服。",
    "朝1-0-1で内服継続。",
    "0-0-1で就寝前のみ内服。",
    "血圧120-80、脈拍72。",
    "血圧は130-82mmHgで安定。",
    "一番つらいのは夜の痛み。",
    "1番多いのは夕方の飲み忘れ。",
    "ブロックを踏んで転倒しそうになった。",
    "カルシウムブロッカーを継続中。",
    "残薬なし。変化なし。問題なし。",
    "特になし。服用良好。",
    "1日3回、毎食後1錠を14日分。",
    "3-4日ほど飲み忘れがあった。",
    "体温36.5-37.2度で推移。",
    "SpO2 96-98%で安定。",
    "telmisartan 40mg 朝1錠。",
    "amlodipine 5mg 朝食後。",
    "1回1-2包を水で服用。",
    "週2-3回の支援あり。",
    "市民病院の受診予定を確認した。",
    "居室のカレンダーで管理している。",
    "合成 花子さんの内服は良好。",
    "便通1日1回。", "便通1〜2日に1回。", "普通1日3回飲んでいる。", "市販薬を1-2回使った。", "1-1-1錠で服用。",
    "12/24 14:00に訪問。", "1/5 9:30と12/24 14:00に訪問。",
    "指示通り1日3回飲んでいる。", "これまで通り朝1錠を継続。", "HbA1c 7.2%で推移。", "都合で2日飲めなかった。",
    "逆流性食道炎の薬を1日1回。", "尿道炎で3日分。", "三食後に飲む薬が一部残っていた。",
    "市民病院を受診した。\n薬は1日3回。", "スマホのアラームで1日2回飲んでいる。", "水分は1日1500ml。", "二十八日分のうち十二錠残り。",
])
def test_ordinary_clinical_notes_and_generic_registered_values_pass_cloud_check(generic_profile, text):
    with _text_source(generic_profile, "body", text) as args:
        assert sources.memo(*args) == {"memo": text}


def test_cloud_check_works_without_cooperation_profiles_table(world):
    db, source, *_ = world
    patient = source["patient"]
    db.execute("DROP TABLE pharmacy_cooperation_patient_profiles")
    db.execute("CREATE TEMP TABLE visit_memos(memo_id,patient_id,body)")
    db.execute("INSERT INTO visit_memos VALUES(1,?,?)", (patient, "残薬なし。服用良好。"))
    assert sources.memo(db, patient, 1) == {"memo": "残薬なし。服用良好。"}


def test_send_maps_cloud_busy_to_busy(world, monkeypatch):
    db, source, *_ = world
    selection = dict(provider="synthetic", model="合成", effort=None, profile=None, max_tokens=8192)

    class BusyUnit:
        def __init__(self, *args, **kwargs):
            self.selection = selection

        def __call__(self, *args, **kwargs):
            raise cloud.cloud_inference.CloudBusy("cloud_capacity")

    monkeypatch.setattr(cloud.cloud_inference, "CloudInferenceUnit", BusyUnit)
    prompt = memo.PURPOSE.prompt_text(cloud.verified(db, memo.PURPOSE, source))
    assert cloud._send(SimpleNamespace(), None, {}, memo.CODE, memo.PURPOSE, source,
                       ("cloud", selection), prompt, 100, lambda: True) == {"state": "busy"}


def test_invoke_current_returns_false_instead_of_raising_after_source_change(world, tmp_path, monkeypatch):
    db, source, _data, actor, visit = world
    target = ("cloud", {"provider": "synthetic", "model": "合成"})
    monkeypatch.setattr(cloud, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(contract, "uses_cloud", lambda *a: True)
    monkeypatch.setattr(contract, "readiness", lambda *a, **kw: "ready")
    observed = []

    def capture_send(ledger, transport, cfg, code, purpose, src, tgt, prompt, deadline, current):
        assert current() is True
        homecare_memos.add(db, visit["visit_id"], "訂正後のメモ。", actor=actor, expected_memo_id=source["target"])
        observed.append(current())
        return {"state": "answered", "answer": {"items": []}}

    monkeypatch.setattr(cloud, "_send", capture_send)
    with sqlite3.connect(":memory:") as original:
        original.row_factory = sqlite3.Row
        original.execute("CREATE TABLE patients(project_id, patient_name, project_type, is_archived)")
        original.execute("INSERT INTO patients VALUES (11,'合成','medical',0)")
        monkeypatch.setattr(cloud, "with_accounting",
                            lambda cfg, root, room, deadline, work: work(SimpleNamespace(db=original), transport=None))
        cloud.invoke(db, kit.REGISTRY, {}, tmp_path, memo.CODE, source, target, 1e12)
    assert observed == [False]
