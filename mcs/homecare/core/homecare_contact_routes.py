"""連絡の記録と文面（api/hc/patient-contacts・contact-followups・contact.*）の handler と登録（#655）。"""
import homecare_contacts as contacts
import homecare_links as links
import homecare_registry
from homecare_records import record_id as _id
from homecare_store import transaction


def read_patient_contacts(db, params, ctx):
    """1人の患者の連絡の記録と、連絡できる相手。"""
    return contacts.for_patient(db, ctx.registry, _id(params.get("patient")))


def read_followups(db, params, ctx):
    """返事の記録がない用件。閲覧の範囲の患者だけ。"""
    return contacts.open_followups(db, ctx.registry, patients=links.in_scope_patient_ids(db, ctx.allowed))


def write_record(db, body, op, ctx):
    """連絡を1件記録する。"""
    with transaction(db):
        return {"record": contacts.record_tx(db, ctx.registry, _id(body.get("patient")), body.get("values"),
                                             after=body.get("after"), actor=body.get("actor"))}


def write_reverse(db, body, op, ctx):
    """連絡の記録を1件打ち消す。"""
    with transaction(db):
        return {"record": contacts.reverse_tx(db, _id(body.get("id")), body.get("reason"), actor=body.get("actor"))}


def write_text(db, body, op, ctx):
    """相手に伝える文面を作る。送信はしない。"""
    with transaction(db):
        return contacts.text_tx(db, ctx.registry, _id(body.get("patient")), body.get("values"), actor=body.get("actor"))


READS = {"patient-contacts": homecare_registry.read(read_patient_contacts, subject="patient"),
         "contact-followups": homecare_registry.read(read_followups, subject="office")}
WRITES = {
    "contact.record": homecare_registry.write(write_record, level="nonclinical_write"),
    "contact.reverse": homecare_registry.write(write_reverse, level="nonclinical_write"),
    "contact.text": homecare_registry.write(write_text, level="nonclinical_write", effect="output"),
}
ROW_REFS = {"contact.reverse": (("id", "contact_logs", "contact_id", False),)}
DIRECT = frozenset({"contact.record", "contact.text"})
ERRORS = frozenset()
