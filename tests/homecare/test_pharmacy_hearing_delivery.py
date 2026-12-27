"""合成の共有許可を確定後に撤回し、宛先別の再出力と履歴の境界を確認する。"""
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

import homecare_api
import homecare_document_review as review
import homecare_memos
from homecare_store import Conflict, transaction
import local_chat_homecare
from pharmacy_records_reports import confirm_tx
from test_pharmacy_report_copy import state, submit
from test_pharmacy_reuse import BODY, choice, kit, post, save, select, session, sources
from test_pharmacy_visit_report import TODAY, world as world


def write(w, op, **body):
    return homecare_api.write(w.db, op, dict(actor=w.pharmacist, **body), registry=kit.REGISTRY, allowed=None,
                              actor_context=session(w.pharmacist))["record"]


def pair(w):
    w.setting("core.office.name", "合成 薬局")
    w.setting("pharmacy.report.document_form", True)
    visit = w.visit()
    w.coverage()
    actor, patient, key = w.pharmacist, w.pid, visit["visit_id"]
    homecare_memos.add(w.db, key, BODY, actor=actor)
    memo, = sources(w.db, patient, key)["sources"]
    fact, = post(w.db, actor, patient, key, facts=[select(memo, 0, len(BODY), purposes=["record", "profile", "doctor"])])
    wish = write(w, "pharmacy/wish.record", patient=patient, expected_version=0,
                 values=dict(response="stated", fact_id=fact, fact_version=1, sharing="selected", purposes=["record", "doctor"]))
    args = actor, patient, key, fact
    record = w.record(visit, confirm=False)
    save(w.db, choice(w.db, args, "record", "consultation", addition="合成の内部加筆"))
    with transaction(w.db):
        confirm_tx(w.db, kit.REGISTRY, record["record_id"], expected_version=2, actor=actor)
    manager = w.confirm(w.generate(w.open(visit, "caremanager")))
    doctor = w.generate(w.open(visit))
    save(w.db, choice(w.db, args, "doctor", start=BODY.index("来月")))
    return w.confirm(w.get(doctor)), manager, wish["wish_id"]


def output_entry(doc):
    return dict(id=doc["document_id"], confirmed_version=1, expected_version=doc["version"], expected_digest=doc["digest"])


def print_checks(w, bundle, *, allowed=None, **params):
    return homecare_api.read(w.db, "document-review", {"bundle": bundle, **params}, registry=kit.REGISTRY,
                             allowed=allowed, actor_context=session(w.pharmacist))


def signed_print(w, bundle, *, allowed=None):
    path = w.db.execute("PRAGMA database_list").fetchone()["file"]
    server = SimpleNamespace(homecare=path, homecare_registry=kit.REGISTRY, allowed=allowed,
                             tailnet_host="synthetic", snapshot=None)
    return local_chat_homecare.answer(server, "GET", "document-review", urlencode({"bundle": bundle}),
                                       session_member=w.pharmacist)


def test_print_preview_checks_exactly_the_selected_editions_in_order(world, monkeypatch):
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doctor, manager, _ = pair(world)
    first, second = doctor["document_id"], manager["document_id"]
    a, b = (review.read(world.db, kit.REGISTRY, i, 1)["digest"] for i in (first, second))
    assert a != b
    total = world.db.total_changes
    assert print_checks(world, f"{first}.1") == {"digests": [a]}
    assert print_checks(world, f"{second}.1,{first}.1") == {"digests": [b, a]}
    assert signed_print(world, f"{first}.1") == {"digests": [a]}
    assert signed_print(world, f"{second}.1,{first}.1") == {"digests": [b, a]}
    with pytest.raises(ValueError, match="project_not_allowed"):
        signed_print(world, f"{first}.1", allowed=set())
    with pytest.raises(ValueError, match="bad_request"):
        print_checks(world, f"{first}.1", actor=str(world.clerk))
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.read(world.db, "document-review", {"bundle": f"{first}.1", "actor": str(world.pharmacist)},
                          registry=kit.REGISTRY)
    with pytest.raises(ValueError, match="bad_request"):
        print_checks(world, f"{first}.1", id=first)
    for bad in ("", None, 1, "1", ".1", "0.1", "1.1.1", "1.1,1.2", "1.1,", "01.1", "1.-1",
                ",".join(f"{i}.1" for i in range(1, 32))):
        with pytest.raises(ValueError, match="bad_request"):
            print_checks(world, bad)
    with pytest.raises(ValueError, match="not_found"):
        print_checks(world, f"{first}.1,{second}.2")
    with pytest.raises(ValueError, match="project_not_allowed"):
        print_checks(world, f"{first}.1,999999.1", allowed=set())
    assert world.db.total_changes == total


def test_withdrawal_blocks_output_provision_and_copy_even_after_checking(world, monkeypatch):
    import homecare_visits

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doctor, manager, wish = pair(world)
    db, key = world.db, doctor["document_id"]
    before = review.read(db, kit.REGISTRY, key, 1)
    seen = state(world, doctor)
    assert seen["token"] and BODY[BODY.index("来月"):] in doctor["values"]["key_message"]
    args = dict(id=key, confirmed_version=1, expected_version=doctor["version"])
    handed = write(world, "document.provided", **args, values=dict(method="hand", provided_on=TODAY))
    write(world, "pharmacy/wish.record", patient=world.pid, supersedes=wish, expected_version=wish,
          values=dict(response="withdrawn", reason="合成の撤回"))
    with pytest.raises(Conflict, match="evidence_missing"):
        review.read(db, kit.REGISTRY, key, 1)
    with pytest.raises(Conflict, match="evidence_missing"):
        print_checks(world, f"{key}.1")
    with pytest.raises(Conflict, match="evidence_missing"):
        print_checks(world, f"{manager['document_id']}.1,{key}.1")
    with pytest.raises(Conflict, match="evidence_missing"):
        signed_print(world, f"{key}.1")
    with pytest.raises(Conflict, match="evidence_missing"):
        signed_print(world, f"{manager['document_id']}.1,{key}.1")
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output", **output_entry(doctor), expected_check=before["digest"],
              checked={"kinds": ["source_changed"]})
    with pytest.raises(Conflict, match="evidence_missing") as exc:
        write(world, "document.output-bundle", documents=[output_entry(manager), output_entry(doctor)])
    assert exc.value.batch_index == 2 and not db.execute("SELECT 1 FROM output_events").fetchone()
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.provided", **args, values=dict(method="fax", provided_on=TODAY))
    assert not state(world, doctor)["token"]
    with pytest.raises(Conflict):
        submit(world, seen)
    assert not db.execute("SELECT 1 FROM pharmacy_report_copies").fetchone()
    assert db.execute("SELECT count(*) FROM document_provisions").fetchone()[0] == 1
    write(world, "document.provision-reverse", id=handed["provision_id"])
    assert world.get(doctor)["digest"] == doctor["digest"]
    assert write(world, "document.output", **output_entry(manager))["values"] == manager["values"]
