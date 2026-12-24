"""用途別コンテキストと根拠参照の契約（documents B01, #1103）。完全合成。

患者・事業所（提供先）・目的・期間・訪問の検証、根拠ピンの固定と再検証（訂正済み・消失の区別）、
生成セッションの束縛（期限切れ・リンク変更・別患者・範囲外の拒否）を、一時台帳と合成の記述子で確かめる。
"""
import pytest

import homecare_catalog
import homecare_document_context as context
import homecare_links as links
import homecare_organizations as organizations
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import ContextError, ContextRequest, EvidenceSource, Recipient
from homecare_document_contract import Confirmation, Contract, ContractError, Field, Schema

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = "2026-06-15"
NOW = 1_780_000_000.0


def document_contract():
    return Contract([
        Schema("pharmacy.care_plan", 1, "rule",
               (Field("patient_name", "text"), Field("policy", "multiline", required=False)),
               confirmation=Confirmation(qualification="pharmacy.pharmacist"), subjects=("patient",)),
        Schema("pharmacy.visit_report", 1, "rule",
               (Field("patient_name", "text"),), subjects=("patient", "encounter")),
        Schema("pharmacy.monthly_report", 1, "rule",
               (Field("patient_name", "text"),), subjects=("patient", "period")),
        Schema("pharmacy.visit_summary", 1, "rule",
               (Field("patient_name", "text"),), subjects=("patient", "encounter", "period")),
    ])


# 合成の職種モジュールの表（処方）。core が職種の表を知らなくても、記述子を渡せば同じ規則で固定できる。
# 処方の表は確認状態を持たないので、版だけで変化を見る形（status なし）を使う。
RX = EvidenceSource("pharmacy.prescription", "pharmacy_prescriptions", "prescription_id", "patient_id",
                    date="issued_on")

CONTRACT = document_contract()


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                         actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def reject(fn, code):
    with pytest.raises(ContextError) as err:
        fn()
    assert err.value.code == code, f"{err.value.code} != {code}"


def make_visit(db, actor, pid, day="2026-06-10", **values):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": "10:00", **values}, actor=actor)


def make_recipient(db, actor, pid, *, relation="physician", started_on="2026-01-01", kind="medical"):
    org = organizations.create(db, {"name": "合成 医院", "kind": kind}, actor=actor)
    with homecare_store.transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": org["organization_id"], "name": "合成 医師"},
                                               actor=actor)
    with homecare_store.transaction(db):
        link = organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                          "contact_id": contact["contact_id"], "relation": relation,
                                          "started_on": started_on}, actor=actor)
    return org, contact, link


def request(pid, **values):
    base = {"patient_id": pid, "kind": "pharmacy.care_plan", "version": 1}
    return ContextRequest(**(base | values))


def open_plan(db, actor, pid, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("session_id", "s" * 32)
    return context.open_session(db, CONTRACT, request(pid), actor=actor, **kwargs)


# ---- 用途の検証 ----

def test_a_valid_request_opens_a_bound_session(world):
    db, actor, pid = world
    session = open_plan(db, actor, pid)
    assert session.patient_id == pid and session.actor_staff_id == actor
    assert session.kind == "pharmacy.care_plan" and session.version == 1
    assert session.expires_at == NOW + context.SESSION_TTL and session.closed_at == 0.0
    assert session.pins == () and len(session.input_digest) == 64
    # 結びつきのない患者では世代は0
    assert session.link_generation == 0


def test_the_link_generation_is_the_history_head(world):
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor, reason="合成")
    first = open_plan(db, actor, pid)
    assert first.link_generation > 0
    # 結びつきの履歴は追記だけなので、解除でも先頭は進む（患者は同時に1つの結びつきしか持てない）
    links.unlink(db, pid, 11, actor=actor, reason="合成の取り違え")
    second = open_plan(db, actor, pid)
    assert second.link_generation > first.link_generation
    links.link(db, pid, 12, actor=actor, reason="合成")
    third = open_plan(db, actor, pid)
    assert third.link_generation > second.link_generation


def test_unknown_document_kind_and_version_are_refused_by_the_contract(world):
    db, actor, pid = world
    with pytest.raises(ContractError) as err:
        context.open_session(db, CONTRACT, request(pid, kind="pharmacy.unknown"), actor=actor, now=NOW)
    assert err.value.code == "unknown_document_kind"
    with pytest.raises(ContractError) as err:
        context.open_session(db, CONTRACT, request(pid, version=2), actor=actor, now=NOW)
    assert err.value.code == "unknown_version"


def test_visit_and_period_need_the_kinds_subjects(world):
    db, actor, pid = world
    visit = make_visit(db, actor, pid)
    # care_plan は subjects=("patient",) なので訪問も期間も受けない
    reject(lambda: context.open_session(db, CONTRACT, request(pid, visit_id=visit["visit_id"]), actor=actor, now=NOW),
           "unsupported_context")
    reject(lambda: context.open_session(db, CONTRACT, request(pid, period=("2026-06-01", "2026-06-30")),
                                        actor=actor, now=NOW), "unsupported_context")
    # 訪問の文書・期間の文書はそれぞれ開ける
    encounter = request(pid, kind="pharmacy.visit_report", visit_id=visit["visit_id"])
    assert context.open_session(db, CONTRACT, encounter, actor=actor, now=NOW).visit_id == visit["visit_id"]
    monthly = request(pid, kind="pharmacy.monthly_report", period=("2026-06-01", "2026-06-30"))
    assert context.open_session(db, CONTRACT, monthly, actor=actor, now=NOW).period == ("2026-06-01", "2026-06-30")


def test_unknown_patient_inactive_actor_and_scope_are_refused(world):
    db, actor, pid = world
    reject(lambda: context.open_session(db, CONTRACT, request(9999), actor=actor, now=NOW), "unknown_patient")
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=9999, now=NOW), "unknown_actor")
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=actor, now=NOW), "unknown_actor")


def test_a_restricted_launch_reaches_only_linked_patients(world):
    db, actor, pid = world
    # 結びつきのない患者は、制限した起動のどの範囲にも入らない
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=actor, allowed={11}, now=NOW),
           "project_not_allowed")
    # 部屋 11 に結びつくと allowed={11} で開け、別の部屋だけの範囲では開けない
    links.link(db, pid, 11, actor=actor, reason="合成")
    assert context.open_session(db, CONTRACT, request(pid), actor=actor, allowed={11}, now=NOW).patient_id == pid
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=actor, allowed={12}, now=NOW),
           "project_not_allowed")


def test_visits_are_checked_against_the_patient_and_the_period(world):
    db, actor, pid = world
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    foreign = make_visit(db, actor, other)
    own = make_visit(db, actor, pid, day="2026-07-20")
    encounter = {"kind": "pharmacy.visit_report"}
    reject(lambda: context.open_session(db, CONTRACT, request(pid, visit_id=9999, **encounter), actor=actor, now=NOW),
           "unknown_visit")
    reject(lambda: context.open_session(db, CONTRACT, request(pid, visit_id=foreign["visit_id"], **encounter),
                                        actor=actor, now=NOW), "visit_other_patient")
    # 訪問が期間の外なら拒む（期間と訪問を両立させる文書）
    both = dict(kind="pharmacy.visit_summary", visit_id=own["visit_id"], period=("2026-06-01", "2026-06-30"))
    reject(lambda: context.open_session(db, CONTRACT, request(pid, **both), actor=actor, now=NOW),
           "visit_outside_period")
    inside = dict(kind="pharmacy.visit_summary", visit_id=own["visit_id"], period=("2026-07-01", "2026-07-31"))
    assert context.open_session(db, CONTRACT, request(pid, **inside), actor=actor, now=NOW).visit_id == own["visit_id"]


def test_periods_must_be_real_ordered_dates(world):
    db, actor, pid = world
    monthly = {"kind": "pharmacy.monthly_report"}
    for period in (("2026-06-31", "2026-06-30"), ("2026-07-01", "2026-06-30"), ("0601", "2026-06-30"), ("2026-06-01",)):
        reject(lambda: context.open_session(db, CONTRACT, request(pid, period=period, **monthly), actor=actor, now=NOW),
               "invalid_period")
    reject(lambda: context.open_session(db, CONTRACT, request(pid, period=["2026-06-01", "2026-06-30"], **monthly),
                                        actor=actor, now=NOW), "invalid_period")


def test_recipients_must_be_active_organizations_linked_to_the_patient(world):
    db, actor, pid = world
    org, contact, link = make_recipient(db, actor, pid)
    good = request(pid, recipient=Recipient(org["organization_id"], contact["contact_id"], "physician"))
    assert context.open_session(db, CONTRACT, good, actor=actor, now=NOW, today=TODAY).recipient is not None
    # 知らない事業所・他の事業所の担当者・結びつきのない事業所・関係の違いはいずれも拒む
    reject(lambda: context.open_session(db, CONTRACT, request(pid, recipient=Recipient(9999)), actor=actor, now=NOW,
                                        today=TODAY), "unknown_recipient")
    other, foreign, _unused = make_recipient(db, actor, pid, relation="caremanager")
    db.execute("DELETE FROM patient_organizations WHERE organization_id=?", (other["organization_id"],))
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"], foreign["contact_id"])),
        actor=actor, now=NOW, today=TODAY), "unknown_recipient")
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(other["organization_id"])), actor=actor, now=NOW, today=TODAY),
        "unlinked_recipient")
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"], relation="caremanager")),
        actor=actor, now=NOW, today=TODAY), "unlinked_recipient")


def test_inactive_organizations_and_ended_links_are_refused(world):
    db, actor, pid = world
    org, contact, link = make_recipient(db, actor, pid)
    with homecare_store.transaction(db):
        organizations.end_link_tx(db, link["link_id"], "2026-06-01", expected_version=link["version"], actor=actor)
    # 終了した結びつきは、終了日の翌日以降では結びついていない
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"])), actor=actor, now=NOW, today="2026-06-15"),
        "unlinked_recipient")
    # 終了日当日までは結びついている
    assert context.open_session(db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"])),
                                actor=actor, now=NOW, today="2026-06-01").patient_id == pid
    organizations.update(db, org["organization_id"], {"active": False}, expected_version=1, actor=actor)
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"])), actor=actor, now=NOW, today="2026-06-01"),
        "inactive_recipient")


def test_future_links_do_not_count_as_current(world):
    db, actor, pid = world
    org, contact, link = make_recipient(db, actor, pid, started_on="2026-07-01")
    recipient = Recipient(org["organization_id"], contact["contact_id"], "physician")
    # 開始日に達していない結びつきは、まだ結びついていない
    reject(lambda: context.open_session(db, CONTRACT, request(pid, recipient=recipient), actor=actor, now=NOW,
                                        today="2026-06-15"), "unlinked_recipient")
    # 開始日を迎えると結びつく
    assert context.open_session(db, CONTRACT, request(pid, recipient=recipient), actor=actor, now=NOW,
                                today="2026-07-01").patient_id == pid


# ---- 根拠ピンの固定 ----

def test_pinning_captures_id_version_status_and_observation(world):
    db, actor, pid = world
    visit = make_visit(db, actor, pid)
    session = open_plan(db, actor, pid)
    before = session.input_digest
    session = context.pin_evidence(db, session, context.CORE_VISIT, visit["visit_id"], now=NOW + 10)
    assert len(session.pins) == 1
    pin = session.pins[0]
    assert pin.source == "core.visit" and pin.row_id == visit["visit_id"]
    assert pin.version == 1 and pin.status == "planned" and pin.observed_at == NOW + 10
    assert pin.ledger_version >= 0
    assert session.input_digest != before and len(session.input_digest) == 64


def test_other_patients_rows_never_enter_a_session(world):
    db, actor, pid = world
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    foreign = make_visit(db, actor, other)
    session = open_plan(db, actor, pid)
    reject(lambda: context.pin_evidence(db, session, context.CORE_VISIT, foreign["visit_id"], now=NOW),
           "evidence_other_patient")
    assert session.pins == ()


def test_missing_rows_and_bad_descriptors_are_refused(world):
    db, actor, pid = world
    session = open_plan(db, actor, pid)
    reject(lambda: context.pin_evidence(db, session, context.CORE_VISIT, 9999, now=NOW), "evidence_missing")
    bad = EvidenceSource("core.visit", "visits; DROP TABLE patients", "visit_id", "patient_id")
    reject(lambda: context.pin_evidence(db, session, bad, 1, now=NOW), "invalid_evidence_source")
    unnamed = EvidenceSource("visit", "visits", "visit_id", "patient_id")
    reject(lambda: context.pin_evidence(db, session, unnamed, 1, now=NOW), "invalid_evidence_source")


def test_period_sessions_take_only_rows_inside_the_period(world):
    db, actor, pid = world
    inside = make_visit(db, actor, pid, day="2026-06-10")
    outside = make_visit(db, actor, pid, day="2026-07-10")
    monthly = request(pid, kind="pharmacy.monthly_report", period=("2026-06-01", "2026-06-30"))
    session = context.open_session(db, CONTRACT, monthly, actor=actor, now=NOW)
    session = context.pin_evidence(db, session, context.CORE_VISIT, inside["visit_id"], now=NOW)
    assert len(session.pins) == 1
    reject(lambda: context.pin_evidence(db, session, context.CORE_VISIT, outside["visit_id"], now=NOW),
           "evidence_outside_period")


def test_repinning_the_same_row_refreshes_the_pin(world):
    db, actor, pid = world
    visit = make_visit(db, actor, pid)
    session = open_plan(db, actor, pid)
    session = context.pin_evidence(db, session, context.CORE_VISIT, visit["visit_id"], now=NOW)
    session = context.pin_evidence(db, session, context.CORE_VISIT, visit["visit_id"], now=NOW + 20)
    assert len(session.pins) == 1 and session.pins[0].observed_at == NOW + 20


def test_the_input_digest_treats_pins_as_a_set(world):
    db, actor, pid = world
    one = make_visit(db, actor, pid, day="2026-06-10")
    two = make_visit(db, actor, pid, day="2026-06-11")
    forward = open_plan(db, actor, pid)
    forward = context.pin_evidence(db, forward, context.CORE_VISIT, one["visit_id"], now=NOW)
    forward = context.pin_evidence(db, forward, context.CORE_VISIT, two["visit_id"], now=NOW)
    backward = open_plan(db, actor, pid)
    backward = context.pin_evidence(db, backward, context.CORE_VISIT, two["visit_id"], now=NOW)
    backward = context.pin_evidence(db, backward, context.CORE_VISIT, one["visit_id"], now=NOW)
    assert forward.input_digest == backward.input_digest


def test_a_module_passes_its_own_table_descriptor(world):
    db, actor, pid = world
    db.execute("INSERT INTO pharmacy_prescriptions(patient_id,issued_on,created_at,updated_at) VALUES(?,?,?,?)",
               (pid, "2026-06-05", NOW, NOW))
    rx_id = db.execute("SELECT max(prescription_id) FROM pharmacy_prescriptions").fetchone()[0]
    session = open_plan(db, actor, pid)
    session = context.pin_evidence(db, session, RX, rx_id, now=NOW)
    assert session.pins[0].source == "pharmacy.prescription" and session.pins[0].version == 1
    assert session.pins[0].status == ""
    # 版の上がった処方は訂正済みと区別できる
    db.execute("UPDATE pharmacy_prescriptions SET version=version+1 WHERE prescription_id=?", (rx_id,))
    assert context.revalidate_pin(db, RX, session.pins[0]) == context.PIN_CORRECTED


# ---- 根拠ピンの再検証 ----

def pinned_visit(db, actor, pid):
    visit = make_visit(db, actor, pid)
    session = open_plan(db, actor, pid)
    session = context.pin_evidence(db, session, context.CORE_VISIT, visit["visit_id"], now=NOW)
    return visit, session, session.pins[0]


def test_revalidation_distinguishes_unchanged_corrected_and_missing(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    assert context.revalidate_pin(db, context.CORE_VISIT, pin) == context.PIN_UNCHANGED
    # 版の進んだ行は訂正済み
    db.execute("UPDATE visits SET version=version+1, note='訂正（合成）' WHERE visit_id=?", (visit["visit_id"],))
    assert context.revalidate_pin(db, context.CORE_VISIT, pin) == context.PIN_CORRECTED
    # 状態だけの変化も訂正済み
    db.execute("UPDATE visits SET version=?, status='done' WHERE visit_id=?", (pin.version, visit["visit_id"]))
    assert context.revalidate_pin(db, context.CORE_VISIT, pin) == context.PIN_CORRECTED
    # 消えた行は missing
    db.execute("DELETE FROM visits WHERE visit_id=?", (visit["visit_id"],))
    assert context.revalidate_pin(db, context.CORE_VISIT, pin) == context.PIN_MISSING


# ---- 生成セッションの束縛 ----

def test_a_clean_session_inspects_empty_and_closes_with_the_output_digest(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    assert context.inspect_session(db, session, [context.CORE_VISIT], now=NOW + 100) == ()
    closed = context.close_session(db, session, [context.CORE_VISIT], {"patient_name": "合成 花子"}, now=NOW + 200)
    assert closed.closed_at == NOW + 200
    assert closed.output_digest == context.digest_output({"patient_name": "合成 花子"})
    # 文字列とバイト列は同じ計算になる
    assert context.digest_output("合成") == context.digest_output("合成".encode("utf-8"))


def test_expired_and_closed_sessions_are_explicit(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    over = NOW + context.SESSION_TTL + 1
    assert "session_expired" in context.inspect_session(db, session, [context.CORE_VISIT], now=over)
    reject(lambda: context.close_session(db, session, [context.CORE_VISIT], "x", now=over), "session_expired")
    closed = context.close_session(db, session, [context.CORE_VISIT], "x", now=NOW + 10)
    assert "session_closed" in context.inspect_session(db, closed, [context.CORE_VISIT], now=NOW + 20)
    reject(lambda: context.close_session(db, closed, [context.CORE_VISIT], "x", now=NOW + 30), "session_closed")
    reject(lambda: context.pin_evidence(db, closed, context.CORE_VISIT, visit["visit_id"], now=NOW + 30),
           "session_closed")


def test_link_changes_are_detected(world):
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor, reason="合成")
    visit, session, pin = pinned_visit(db, actor, pid)
    assert context.inspect_session(db, session, [context.CORE_VISIT], now=NOW) == ()
    # 結びつきの追加・解除はどちらも世代を進める。解除で確かめる
    links.unlink(db, pid, 11, actor=actor, reason="合成の取り違え")
    assert "link_changed" in context.inspect_session(db, session, [context.CORE_VISIT], now=NOW)
    # 張り直してもやはり世代は進む
    links.link(db, pid, 12, actor=actor, reason="合成")
    newer = context.inspect_session(db, session, [context.CORE_VISIT], now=NOW)
    assert "link_changed" in newer


def test_corrected_or_missing_evidence_fails_verification(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    db.execute("UPDATE visits SET version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    problems = context.inspect_session(db, session, [context.CORE_VISIT], now=NOW)
    assert "evidence_corrected" in problems
    reject(lambda: context.verify_session(db, session, [context.CORE_VISIT], now=NOW), "evidence_corrected")
    db.execute("DELETE FROM visits WHERE visit_id=?", (visit["visit_id"],))
    assert "evidence_missing" in context.inspect_session(db, session, [context.CORE_VISIT], now=NOW)


def test_unknown_evidence_sources_are_explicit(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    # 記述子を渡さなければ、ピンの符号は未知として明示される（黙って通さない）
    assert "unknown_evidence_source" in context.inspect_session(db, session, [], now=NOW)


def test_scope_loss_and_actor_loss_are_detected_at_confirmation_time(world):
    db, actor, pid = world
    links.link(db, pid, 11, actor=actor, reason="合成")
    visit, session, pin = pinned_visit(db, actor, pid)
    assert context.inspect_session(db, session, [context.CORE_VISIT], now=NOW, allowed={11}) == ()
    assert "project_not_allowed" in context.inspect_session(db, session, [context.CORE_VISIT], now=NOW, allowed={12})
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    assert "unknown_actor" in context.inspect_session(db, session, [context.CORE_VISIT], now=NOW, allowed={11})


def test_a_recipient_link_ended_mid_session_is_detected(world):
    db, actor, pid = world
    org, contact, link = make_recipient(db, actor, pid)
    req = request(pid, recipient=Recipient(org["organization_id"], contact["contact_id"], "physician"))
    session = context.open_session(db, CONTRACT, req, actor=actor, now=NOW, today=TODAY)
    assert context.inspect_session(db, session, [], now=NOW, today=TODAY) == ()
    with homecare_store.transaction(db):
        organizations.end_link_tx(db, link["link_id"], "2026-06-20", expected_version=link["version"], actor=actor)
    assert "unlinked_recipient" in context.inspect_session(db, session, [], now=NOW, today="2026-06-21")


def test_session_lifetime_is_capped(world):
    db, actor, pid = world
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=actor, now=NOW,
                                        ttl=context.SESSION_TTL + 1), "invalid_context")
    reject(lambda: context.open_session(db, CONTRACT, request(pid), actor=actor, now=NOW, ttl=0), "invalid_context")
    short = context.open_session(db, CONTRACT, request(pid), actor=actor, now=NOW, ttl=60)
    assert short.expires_at == NOW + 60


def test_output_values_must_be_digestible(world):
    db, actor, pid = world
    visit, session, pin = pinned_visit(db, actor, pid)
    reject(lambda: context.close_session(db, session, [context.CORE_VISIT], object(), now=NOW + 1), "invalid_output")


@pytest.mark.parametrize("change", ["status='cancelled'", "visit_date='2026-06-12'"])
def test_a_changed_subject_visit_is_detected_without_a_pin(world, change):
    """対象の訪問が中止・日付変更されたら、根拠として固定していなくても確定できない。"""
    db, actor, pid = world
    visit = make_visit(db, actor, pid)
    session = context.open_session(db, CONTRACT, request(pid, kind="pharmacy.visit_report",
                                                         visit_id=visit["visit_id"]), actor=actor, now=NOW)
    assert context.inspect_session(db, session, [], now=NOW) == ()
    db.execute(f"UPDATE visits SET {change},version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    assert context.inspect_session(db, session, [], now=NOW) == ("visit_changed",)
    reject(lambda: context.close_session(db, session, [], "合成", now=NOW), "visit_changed")


def test_recipient_contact_must_be_a_positive_int_and_match_the_current_link(world):
    db, actor, pid = world
    org, contact, link = make_recipient(db, actor, pid)
    for bad in (Recipient(org["organization_id"], True, "physician"),
                Recipient(org["organization_id"], "1", "physician"),
                Recipient(org["organization_id"], 0, "physician"),
                Recipient(org["organization_id"], contact["contact_id"], 1)):
        reject(lambda bad=bad: context.open_session(db, CONTRACT, request(pid, recipient=bad),
                                                    actor=actor, now=NOW, today=TODAY), "invalid_context")
    with homecare_store.transaction(db):
        other = organizations.add_contact_tx(db, {"organization_id": org["organization_id"], "name": "合成 後任"},
                                             actor=actor)
    # 今の結びつきに別の担当者が付いているときは、交代前の担当者あてを拒む
    reject(lambda: context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"], other["contact_id"], "physician")),
        actor=actor, now=NOW, today=TODAY), "unlinked_recipient")
    # 結びつきに担当者が未登録（NULL）なら、同じ事業所のどの担当者でも通る
    db.execute("UPDATE patient_organizations SET contact_id=NULL WHERE link_id=?", (link["link_id"],))
    assert context.open_session(
        db, CONTRACT, request(pid, recipient=Recipient(org["organization_id"], other["contact_id"], "physician")),
        actor=actor, now=NOW, today=TODAY).recipient.contact_id == other["contact_id"]


def test_a_reader_that_covers_the_visit_suppresses_visit_changed(world):
    db, actor, pid = world
    visit = make_visit(db, actor, pid)

    class VisitDay(context.EvidenceReader):
        code = "pharmacy.visit_day"
        covers_visit = True

        def observe(self, db, row_id, *, allowed=None):
            row = db.execute("SELECT patient_id,visit_date FROM visits WHERE visit_id=?", (row_id,)).fetchone()
            return None if row is None else context.Observation(row["patient_id"], 1, row["visit_date"], row["visit_date"])

    reader = VisitDay()
    session = context.open_session(db, CONTRACT, request(pid, kind="pharmacy.visit_report", visit_id=visit["visit_id"]),
                                   actor=actor, now=NOW)
    session = context.pin_evidence(db, session, reader, visit["visit_id"], now=NOW)
    db.execute("UPDATE visits SET note='合成の集金',version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    assert context.inspect_session(db, session, [reader], now=NOW) == ()
    db.execute("UPDATE visits SET visit_date='2026-06-12',version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    assert context.inspect_session(db, session, [reader], now=NOW) == ("evidence_corrected",)


def test_an_evidence_row_moved_to_another_patient_is_listed_in_changed(world):
    db, actor, pid = world
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    visit, session, _pin = pinned_visit(db, actor, pid)
    db.execute("UPDATE visits SET patient_id=? WHERE visit_id=?", (other, visit["visit_id"]))
    changed = []
    assert context.inspect_session(db, session, [context.CORE_VISIT], now=NOW, changed=changed) == ("evidence_other_patient",)
    assert changed == [["core.visit", visit["visit_id"]]]
