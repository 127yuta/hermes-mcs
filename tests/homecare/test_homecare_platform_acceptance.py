"""#1975 横断受入: 任意名のテスト職種が共通コードの変更なしに platform で動くことの証明。

既存の合成看護の通し検査（test_homecare_second_module_walkthrough）と多職種 platform 検査
（test_homecare_multi_profession_platform）は職種名を固定している。ここでは診療・薬局・看護の
いずれでもない任意名の職種を試験ごとに生成し、登録順を逆にしても同じ結果、統計の職種選択
（#2019）と訪問の充足分割（#2006）が職種名ではなく有効集合と所有の宣言だけで決まることを示す。
合成・一時DBのみ。"""
from contextlib import closing
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_modules
import homecare_records as records
import homecare_registry
import homecare_route_candidates as candidates
import homecare_schema_contract as schema_contract
import homecare_store
import mcs_stats
import pharmacy_module

DAY = "2026-06-15"
# 実在の職種名を避けた任意名。試験のたびに接頭辞を変え、名前への依存を残さない。
ARBITRARY = "xqcare"


def build_arbitrary_module(tmp_path, name=ARBITRARY):
    """A whole occupation invented inside this test: one qualification, one kind, one table, minimal api."""
    folder = tmp_path / f"{name}_migrations"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "0001_notes.sql").write_text(f"""
CREATE TABLE {name}_notes (
  note_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 200),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX {name}_notes_patient ON {name}_notes(patient_id);
""", encoding="utf-8")

    def api_read(db, route, params, **context):
        if route == "notes":
            return {"items": [dict(r) for r in db.execute(f"SELECT * FROM {name}_notes ORDER BY note_id")]}
        raise ValueError("bad_request")

    def write_note(db, body, op, ctx):
        actor = body.get("actor")
        records.require_actor(db, actor)
        now = time.time()
        with homecare_store.transaction(db):
            note_id = db.execute(
                f"INSERT INTO {name}_notes(patient_id,note,created_at,updated_at) VALUES(?,?,?,?)",
                (body["patient_id"], body["note"], now, now)).lastrowid
            homecare_store.audit(db, actor, f"{name}.note.create", note_id, {"note": ""}, {"note": body["note"]})
        return {"note_id": note_id}

    def api_write(db, op, body, *, actor, registry, staff_id, allowed, care_events):
        if op == "note.create":
            return write_note(db, {**body, "actor": actor}, op, None)
        raise ValueError("bad_request")

    api = SimpleNamespace(
        read=api_read, write=api_write,
        READS={"notes": homecare_registry.read(api_read, subject="office")},
        WRITES={"note.create": homecare_registry.write(write_note, level="clinical_draft")},
    )
    return homecare_modules.Module(
        name, "合成の任意職種",
        migrations=folder,
        qualifications={f"{name}.worker": "合成の任意職"},
        roles={f"{name}.lead": homecare_modules.Role("合成の担当", (f"{name}.worker",))},
        visit_kinds={f"{name}.visit": "合成の任意訪問"},
        regular_kinds=(f"{name}.visit",),
        done_requires={f"{name}.visit": (f"{name}.worker",)},
        tables={f"{name}_notes": schema_contract.Table(schema_contract.MUTABLE_ROOT, audit=f"audited as {name}.note.*")},
        settings={f"{name}.note.max": {"label": "合成の上限", "type": "int", "default": 3, "min": 1, "max": 9,
                                       "admin_only": True, "implemented": True}},
        errors=frozenset({f"{name}_synthetic_error"}),
        audit_kinds={f"{name}.note.create": "合成の記録の登録"},
        api=api)


def make_registry(tmp_path, names):
    modules = {"pharmacy": pharmacy_module.MODULE, ARBITRARY: build_arbitrary_module(tmp_path)}
    return homecare_modules.Registry([modules[name] for name in names])


def ctx(staff_id):
    return {"staff_id": staff_id, "resident": True, "auth_method": "session"}


def exercise(tmp_path, names):
    """init → migration → registration → visit → module record, in one pass."""
    registry = make_registry(tmp_path, names)
    with closing(homecare_store.connect(tmp_path / "office.db", registry.modules)) as db:
        assert schema_contract.lint_tables(db, registry.modules) == []
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert f"{ARBITRARY}_notes" in tables
        assert ("pharmacy_prescriptions" in tables) is ("pharmacy" in names)
        admin = records.create(db, "staff", {"name": "合成 管理者", "qualifications": []},
                               actor=None, registry=registry)["staff_id"]
        worker = records.create(db, "staff", {"name": "合成 任意職", "qualifications": [f"{ARBITRARY}.worker"]},
                                actor=admin, registry=registry)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"},
                                 actor=admin, registry=registry)["patient_id"]
        # the arbitrary profession's visit completes only by its own qualification
        homecare_api.write(db, "visit.create", {
            "actor": worker,
            "values": {"patient_id": patient, "staff_id": worker, "kind": f"{ARBITRARY}.visit",
                       "visit_date": DAY, "status": "done"},
        }, registry=registry, allowed=None, actor_context=ctx(worker))
        with pytest.raises(ValueError, match="^visit_not_qualified$"):
            homecare_api.write(db, "visit.create", {
                "actor": admin,
                "values": {"patient_id": patient, "staff_id": admin, "kind": f"{ARBITRARY}.visit",
                           "visit_date": DAY, "status": "done"},
            }, registry=registry, allowed=None, actor_context=ctx(admin))
        # 薬局の資格・処方箋はどの入力でも必須にしない
        assert "pharmacy" not in str(records.get(db, "staff", worker))
        described = registry.describe()
        assert f"{ARBITRARY}.visit" in described["visit_kinds"]
        assert described["visit_kinds"][f"{ARBITRARY}.visit"] == "合成の任意訪問"
        return db, registry, worker, patient


@pytest.mark.parametrize("names", [(ARBITRARY,), ("pharmacy", ARBITRARY), (ARBITRARY, "pharmacy")],
                         ids=["arbitrary-only", "pharmacy-first", "arbitrary-first"])
def test_an_arbitrarily_named_profession_runs_by_declaration_alone(tmp_path, names):
    db, registry, worker, patient = exercise(tmp_path, list(names))
    db.close()


def test_disabling_the_arbitrary_module_keeps_history_and_blocks_writes_and_resuming_restores(tmp_path):
    """無効化すると新規書込みを断り履歴は残り、再有効化で続きから使える（walkthrough の看護と同じ契約）。"""
    _, _, worker, patient = exercise(tmp_path, [ARBITRARY])  # closed db; ids are plain ints
    module = build_arbitrary_module(tmp_path)
    disabled = homecare_modules.Registry([], bundled=(module,))
    db2 = homecare_store.connect(tmp_path / "office.db", disabled.modules)
    # 無効職種への新規書込み 0: 種別はもう選べない
    with pytest.raises(ValueError):
        homecare_api.write(db2, "visit.create", {
            "actor": worker,
            "values": {"patient_id": patient, "staff_id": worker, "kind": f"{ARBITRARY}.visit",
                       "visit_date": DAY, "status": "done"},
        }, registry=disabled, allowed=None, actor_context=ctx(worker))
    # 履歴は保持される: 表示名は bundled の宣言から引ける
    assert disabled.visit_kind_labels[f"{ARBITRARY}.visit"] == "合成の任意訪問"
    row = db2.execute("SELECT kind, status FROM visits").fetchone()
    assert (row["kind"], row["status"]) == (f"{ARBITRARY}.visit", "done")
    db2.close()
    # 再開: 同じ台帳で続けられる
    resumed = make_registry(tmp_path, [ARBITRARY])
    db3 = homecare_store.connect(tmp_path / "office.db", resumed.modules)
    homecare_api.write(db3, "visit.create", {
        "actor": worker,
        "values": {"patient_id": patient, "staff_id": worker, "kind": f"{ARBITRARY}.visit",
                   "visit_date": DAY, "start_time": "15:00", "status": "done"},
    }, registry=resumed, allowed=None, actor_context=ctx(worker))
    db3.close()


def test_foreign_kinds_pick_up_an_arbitrary_module_generically(tmp_path):
    """#2006 の充足分割は職種名を見ない: 任意名の職種の種別も所有から機械的に外れる。"""
    registry = make_registry(tmp_path, ["pharmacy", ARBITRARY])
    foreign = candidates.foreign_kinds(registry, "pharmacy")
    assert foreign == [f"{ARBITRARY}.visit"]
    assert candidates.foreign_kinds(registry, ARBITRARY) != []
    assert f"{ARBITRARY}.visit" not in candidates.foreign_kinds(registry, ARBITRARY)


def test_stats_selection_excludes_pharmacy_for_an_office_without_it(tmp_path):
    """#2019 の統計選択は有効集合だけを見る: 任意名の職種だけの事業所では薬局の統計を計算しない。"""
    registry = make_registry(tmp_path, [ARBITRARY])
    enabled = {module.name for module in registry.modules}
    assert enabled == {"core", ARBITRARY}
    available = mcs_stats.stats_available(mcs_stats.PRESETS["operational"], frozenset(enabled))
    assert "rx_expiry" not in available and "med_change_burden" not in available
    assert "data_quality" in available  # 共通指標は残る
    legacy = mcs_stats.stats_available(mcs_stats.PRESETS["operational"], None)
    assert set(legacy) - set(available)  # 薬局項目だけが落ちる


def test_out_of_namespace_declarations_are_refused_at_registration(tmp_path):
    """意図的な名前空間の侵害は宣言の登録時に機械的に落ちる（職種別分岐で通すことはできない）。"""
    import dataclasses

    module = build_arbitrary_module(tmp_path)
    with pytest.raises(ValueError, match="outside its namespace"):
        dataclasses.replace(module, visit_kinds={**module.visit_kinds, "pharmacy.home_visit": "合成の横取り"})
