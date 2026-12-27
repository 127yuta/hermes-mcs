"""合成のMCS投稿から、提案済みの照会の回答欄へ日時と出所だけを渡す。"""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

import drug_timeline
import homecare_api
import homecare_links
import homecare_organizations as organizations
from homecare_store import transaction
import homecare_testkit as kit
import ledger
from mcs_contract import Message
import patient_post_matching
import signal_detectors


def message(mid, body, *, parent=10, own=False, stamp="10:01", sender=2, project=11):
    return Message(mid, project, parent, 1 if own else sender, "合成薬局" if own else "合成医師", "user",
                   "薬剤師" if own else "医師", "合成薬局" if own else "合成病院",
                   f"2026-02-03T{stamp}:00+09:00", body, "full", False, 0)


@pytest.fixture
def room(tmp_path, monkeypatch):
    store = ledger.Ledger(str(tmp_path / "posts.db"))
    store.ensure_patient(11)
    store.ensure_patient(12)
    store.save_messages([
        message(10, "合成薬Aの照会です。", parent=None, own=True, stamp="10:00"),
        message(11, "承知しました。"), message(12, "合成薬Aを減量します。"),
        message(13, "別件です。", parent=99), message(14, "同じ事業所で確認しました。", own=True),
        message(15, "承知しました。", stamp="10:00"), message(16, "同報です。", parent=None),
        message(17, "別の部屋です。", project=12), message(18, "確認します。"),
        message(19, "未解析の投稿です。"), message(20, "合成薬Aを変更しました。", parent=None),
    ])
    store.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1")
    store.db.commit()
    kinds = {11: "ack", 18: "intent"}

    def extract(reader, mid, **kwargs):
        if mid == 19:
            return None
        text = reader.db.execute("SELECT body_text FROM messages WHERE message_id=?", (mid,)).fetchone()[0]
        return ((mid + 100, "extract_llm", json.dumps({"reply": {"kind": kinds.get(mid, "answer"), "evidence": text}})), [])

    monkeypatch.setattr(drug_timeline, "mentions", extract)
    view = SimpleNamespace(meta={}, db=store.db, reader=store, _identity=lambda: (1, {1}))
    yield store, view
    store.close()


@pytest.fixture
def case(tmp_path, room):
    db = kit.connect(tmp_path / "ledger.db")
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    store, view = room

    def read(selected, reader, **options):
        assert selected == patient
        return reader(view, (11,), cfg={"signals": {"self_organizations": ["合成薬局"]}}, **options)

    options = {"registry": kit.REGISTRY, "allowed": {11}, "care_events": SimpleNamespace(patient_read=read),
               "actor_context": {"resident": True, "auth_method": "session", "staff_id": actor}}

    def write(op, **body):
        return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **body}, **options)["record"]

    draft = write("inquiry.save", values={"patient_id": patient, "kind": "inquiry", "category": "other",
                  "content": "合成薬の照会", "target_drug": "合成薬A", "rationale": "合成の根拠",
                  "channel": "ict", "to_whom": "合成医師"})
    office = organizations.create(db, {"name": "合成の機関", "kind": "medical"}, actor=actor)["organization_id"]
    with transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": office, "name": "合成医師", "role": "外来"}, actor=actor)
        organizations.link_tx(db, {"patient_id": patient, "organization_id": office, "started_on": "2026-01-01",
                                   "relation": "physician"}, actor=actor)
    row = write("inquiry.send", id=draft["inquiry_id"], expected_version=draft["version"], sent_at="2026-02-03T10:00",
                contact={"recipient_kind": "organization", "recipient_id": contact["contact_id"]})
    base = {"id": row["inquiry_id"], "expected_version": row["version"]}

    def fetch(**params):
        return homecare_api.read(db, "pharmacy/matching",
                                 {"patient": patient, "inquiry": base["id"], "version": base["expected_version"], **params},
                                 **options)

    def link():
        first = fetch()
        assert first["items"] == [] and len(first["choices"]) == 1
        write("matching.link", **base, patient_id=patient, selection=first["choices"][0]["selection"])
        return fetch()

    yield db, store, patient, options, write, base, fetch, link
    db.close()


def test_no_implicit_link_or_save_and_nonanswer_does_not_prefill(case):
    db, store, patient, _, write, base, fetch, link = case
    found = link()
    assert found["state"] == "partial" and found["answer_count"] == 2
    by_id = {item["post_id"]: item for item in found["items"]}
    assert {mid: row["kind"] for mid, row in by_id.items()} == {
        11: "receipt", 12: "answer", 15: "receipt", 18: "receipt", 19: "unknown", 20: "answer"}
    assert all("answered_at" not in by_id[mid] and "answer_source" not in by_id[mid] for mid in (11, 15, 18, 19))
    assert signal_detectors._inquiry_replied(store.db, 11, 10, 0, ["合成薬局"])
    before = db.total_changes
    item = fetch(key=by_id[12]["key"])["item"]
    assert db.total_changes == before and "answer" not in item
    values = {"answered_at": item["answered_at"], "answer_source": item["answer_source"]}
    with pytest.raises(ValueError, match="version_conflict"):
        write("inquiry.answer", **base, **values, answer="合成の要点",
              reply_evidence={"patient_id": patient, "key": by_id[11]["key"]})
    values["reply_evidence"] = {"patient_id": patient, "key": item["key"]}
    with pytest.raises(ValueError, match="invalid_fields"):
        write("inquiry.answer", **base, **values)
    assert db.execute("SELECT count(*) FROM suggestions WHERE kind='pharmacy.inquiry_reply'").fetchone()[0] == 0
    assert [r[0] for r in db.execute("SELECT result FROM contact_logs")] == ["waiting"]
    saved = write("inquiry.answer", **base, **values, answer="合成の要点")
    assert [r[0] for r in db.execute("SELECT result FROM contact_logs ORDER BY contact_id")] == ["waiting", "replied"]
    assert saved["status"] == "sent" and saved["reflected_prescription_id"] is None
    assert saved["answered_at"] == "2026-02-03T10:01" and saved["answer"] == "合成の要点"
    with pytest.raises(ValueError, match="version_conflict"):
        write("inquiry.answer", **base, **values, answer="合成の要点")
    assert db.execute("SELECT count(*) FROM suggestions WHERE kind='pharmacy.inquiry_reply'").fetchone()[0] == 1
    assert fetch(saved="1", version=saved["version"])["item"]["post_id"] == 12
    store.save_messages([message(12, "合成の訂正。")])
    assert fetch(saved="1", version=saved["version"])["state"] == "changed"


@pytest.mark.parametrize("change", ["delete", "edit", "origin", "manual", "operator"])
def test_revoked_or_corrected_evidence_and_manual_race(case, change):
    db, store, patient, options, write, base, fetch, link = case
    item = next(r for r in link()["items"] if r["post_id"] == 12)
    if change == "delete":
        store.save_messages([replace(message(12, ""), body_state="deleted")])
    elif change == "edit":
        store.save_messages([message(12, "訂正した合成の回答。")])
    elif change == "origin":
        store.save_messages([message(10, "訂正した提案。", own=True, parent=None, stamp="10:00")])
        assert fetch()["state"] == "changed"
    elif change == "operator":
        options["actor_context"]["staff_id"] = kit.staff(db, options["actor_context"]["staff_id"])["staff_id"]
        with pytest.raises(ValueError, match="project_not_allowed"):
            fetch()
    else:
        write("inquiry.answer", **base, answer="合成の電話回答", answered_at="2026-02-03T10:15", answer_source="電話")
    with pytest.raises(ValueError, match="version_conflict|auth_required"):
        write("inquiry.answer", **base, answered_at=item["answered_at"], answer_source=item["answer_source"],
              answer="合成の要点", reply_evidence={"patient_id": patient, "key": item["key"]})
    assert db.execute("SELECT count(*) FROM suggestions WHERE kind='pharmacy.inquiry_reply'").fetchone()[0] == 0


def test_bounded_posts_keep_room_and_revision_paired(room):
    store, view = room
    old = patient_post_matching.posts(view, (11,), pairs=[(11, 12), (11, 17), (12, 17)])
    assert old["state"] == "partial" and [post["message_id"] for post in old["posts"]] == [12]
    store.save_messages([message(12, "合成の訂正。")])
    new = patient_post_matching.posts(view, (11,), pairs=[(11, 12)], full=True)
    assert new["posts"][0]["binding"] != old["posts"][0]["binding"]
    assert new["posts"][0]["text"] == "合成の訂正。"
    with pytest.raises(ValueError, match="bad_request"):
        patient_post_matching.posts(view, (11,), full=True)


def test_late_mcs_reply_cannot_replace_a_phone_answer(case):
    db, store, patient, _, write, base, fetch, link = case
    old = next(r for r in link()["items"] if r["post_id"] == 12)
    saved = write("inquiry.answer", **base, answer="合成の電話回答", answered_at="2026-02-03T10:15", answer_source="電話")
    before = db.total_changes
    store.save_messages([message(21, "合成薬Aの遅れて届いた回答です。", stamp="11:00")])
    assert fetch(saved="1", version=saved["version"])["state"] == "manual"
    for version in (base["expected_version"], saved["version"]):
        with pytest.raises(ValueError, match="version_conflict"):
            fetch(version=version)
        with pytest.raises(ValueError, match="version_conflict"):
            write("inquiry.answer", id=base["id"], expected_version=version, answer="合成の上書き", reason="訂正",
                  answered_at=old["answered_at"], answer_source=old["answer_source"],
                  reply_evidence={"patient_id": patient, "key": old["key"]})
    assert db.total_changes == before
    assert tuple(db.execute("SELECT answer,answered_at,answer_source,version FROM pharmacy_inquiries").fetchone()) == (
        "合成の電話回答", "2026-02-03T10:15", "電話", saved["version"])
    assert [r[0] for r in db.execute("SELECT result FROM contact_logs ORDER BY contact_id")] == ["waiting", "replied"]


def test_two_inquiries_one_room_receipt_then_phone_and_late_threaded_reply(case):
    db, store, patient, _, write, base, fetch, link = case
    # A separate post naming the same physician and drug ceases to identify a single inquiry.
    unthreaded = next(item for item in link()["items"] if item["post_id"] == 20)
    store.save_messages([
        replace(message(12, ""), body_state="deleted"),
        message(30, "合成薬Aの別の照会です。", own=True, parent=None, stamp="10:00"),
        message(31, "承知しました。", parent=30),
    ])
    draft = write("inquiry.save", values={"patient_id": patient, "kind": "inquiry", "category": "other",
                  "content": "合成薬の別の照会", "target_drug": "合成薬A", "rationale": "別の合成の根拠",
                  "channel": "ict", "to_whom": "合成医師"})
    second = write("inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at="2026-02-03T10:00")
    other = {"inquiry": second["inquiry_id"], "version": second["version"]}
    origin = next(choice for choice in fetch(**other)["choices"] if choice["post_id"] == 30)
    write("matching.link", patient_id=patient, id=other["inquiry"], expected_version=other["version"],
          selection=origin["selection"])
    for result in (fetch(), fetch(**other)):
        assert result["ambiguous"] and result["answer_count"] == 0
        assert all(item["kind"] in {"receipt", "unknown"} for item in result["items"])
        assert all(item["post_id"] != 20 for item in result["items"])
    with pytest.raises(ValueError, match="version_conflict"):
        fetch(key=unthreaded["key"])
    phone = write("inquiry.answer", **base, answered_at="2026-02-03T10:15", answer_source="電話", answer="合成の電話回答")
    before = db.total_changes
    store.save_messages([message(32, "合成薬Aの先の照会への回答です。", stamp="11:00")])
    assert fetch(**other)["answer_count"] == 0
    assert fetch(saved="1", version=phone["version"])["state"] == "manual"
    store.save_messages([message(100 + i, "合成の別件です。", parent=None, stamp="10:55") for i in range(29)])
    store.save_messages([message(33, "合成薬Aの別の照会への回答です。", parent=30, stamp="11:01")])
    result = fetch(**other)
    assert result["state"] == "partial" and result["answer_count"] == 1
    assert [(item["post_id"], item["kind"]) for item in result["items"]] == [(31, "receipt"), (33, "answer")]
    assert db.total_changes == before
    assert [tuple(r) for r in db.execute(
        "SELECT status,answer,reflected_prescription_id FROM pharmacy_inquiries ORDER BY inquiry_id")] == [
        ("sent", "合成の電話回答", None), ("sent", "", None)]
    correction = {"id": phone["inquiry_id"], "expected_version": phone["version"], "answered_at": phone["answered_at"],
                  "answer_source": "電話", "answer": "合成の訂正回答"}
    with pytest.raises(ValueError, match="invalid_fields"):
        write("inquiry.answer", **correction, reason="")
    corrected = write("inquiry.answer", **correction, reason="合成の訂正理由")
    assert corrected["status"] == "sent" and corrected["reason"] == "合成の訂正理由"
    assert db.execute("SELECT count(*) FROM contact_logs WHERE result='replied'").fetchone()[0] == 1


def test_same_second_order_requires_the_selected_parent_and_does_not_change_signals(case):
    db, store, _, _, _, _, fetch, link = case
    store.save_messages([
        message(9, "合成薬Aを変更します。", stamp="10:00"),
        message(21, "合成薬Aの別件です。", stamp="10:00", parent=None),
        message(22, "合成薬Aの別件です。", stamp="10:00", parent=99),
        message(23, "合成薬Aの変更です。", stamp="09:59"),
        message(24, "合成薬Aの変更です。", stamp="10:00", own=True),
        message(25, "合成薬Aの変更です。", stamp="10:00", project=12),
    ])
    result = link()
    before = db.total_changes
    rows = {r["post_id"]: r for r in result["items"] if r["at"] <= "2026-02-03T10:00"}
    assert {mid: row["kind"] for mid, row in rows.items()} == {9: "answer", 15: "receipt"}
    assert fetch(key=rows[9]["key"])["item"]["answered_at"] == "2026-02-03T10:00"
    assert db.total_changes == before
    stamp = store.db.execute("SELECT posted_at_ts FROM messages WHERE message_id=10").fetchone()[0]
    where, params = signal_detectors.inquiry_reply_filter(11, 10, stamp, ["合成薬局"])
    assert not store.db.execute("SELECT 1 FROM messages reply, messages m WHERE " + where +
                                " AND reply.posted_at_ts=?", (*params, stamp)).fetchone()
