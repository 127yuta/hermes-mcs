"""Synthetic same-name patients, dated records and a published MCS snapshot for evidence searches."""
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import quote, urlencode

import homecare_links
import homecare_store
import homecare_testkit as kit
import ledger
import local_chat_search
import pharmacy_prescriptions
from rx_testkit import line

DAY = "2026-12-12"
AT = 1797033600
TERM = "合成薬Ａ ０．５ｍｇ"
TEXT = "合成薬A 0.5mgは中止していません。"


def seed(root, *, records=3, posts=8):
    path = root / "care.db"
    with closing(kit.connect(path)) as db, homecare_store.transaction(db):
        actor, patient = kit.staff_and_patient(db)
        other = kit.patient(db, actor, name="合成 患者")["patient_id"]
        for pid, project in ((patient, 11), (other, 22)):
            homecare_links.link_tx(db, pid, project, actor=actor)
            pharmacy_prescriptions.create_tx(db, {"patient_id": pid, "issued_on": DAY, "lines": [
                line("合成薬A 0.5mg", days=14, comment="対象外" if pid == other else "用法の確認"),
                line("合成薬A 0.5mg", days=14, rp_no=2)]}, actor=actor)
        for i in range(records + 2):
            pid = other if i == records else patient
            visit = kit.old_row(db, "visits", patient_id=pid, staff_id=actor, kind="pharmacy.home_visit",
                                visit_date=DAY, status="done")
            kit.old_row(db, "pharmacy_visit_records", visit_id=visit, patient_id=pid,
                        status="draft" if i > records else "confirmed",
                        patient_specific=TEXT + ("対象外" if i >= records else str(i)))
        db.execute("INSERT INTO pharmacy_problems(patient_id,title,assessment,started_on,precision,assignee,status,"
                   "reason,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,'','unknown',?,'tracking','',?,?,?,?)",
                   (patient, "合成の課題", TEXT, actor, actor, actor, AT, AT))
    src = root / "ledger.db"
    with closing(ledger.Ledger(str(src))) as store, store.db as db:
        for room in (11, 22, 33):
            db.execute("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state,history_floor,"
                       "is_archived) VALUES(?,'合成 患者',?,?,'complete',-1,0)",
                       (room, "group" if room == 33 else "medical", room))
        for i in range(1, posts + 5):
            project = {posts + 1: 22, posts + 2: 33}.get(i, 11)
            body = TEXT + ("対象外" if i > posts else str(i))
            state = "deleted" if i == posts + 3 else "partial" if i > posts + 3 else "full"
            db.execute("INSERT INTO messages(message_id,project_id,parent_id,posted_at_ts,updated_seen,body_text,"
                       "body_state,content_hash) VALUES(?,?,?,?,?,?,?,?)",
                       (i, project, posts + 1 if i == 1 else None, AT, AT, body, state, f"{i:064x}"))
    snapshot = ledger.publish_snapshot(str(src), str(root / "snapshots"))
    assert snapshot
    return SimpleNamespace(homecare=path, homecare_registry=kit.REGISTRY, allowed=None, snapshot=snapshot,
                           tailnet_host=None, patient=patient, other=other, actor=actor)


def read(server, source, *, q=TERM, patients=None, user=None, **options):
    params = {"group": "patient_evidence", "patient": server.patient, "source": source, "actor": server.actor,
              "from": "2026-12-01", "to": "2026-12-31", "limit": 2, **options}
    return local_chat_search.grouped(server, urlencode(params), [quote(q)], user=user, projects=server.allowed,
                                     patients=patients)
