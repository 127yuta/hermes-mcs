"""同姓患者と、同じ代表電話を持つ2窓口の合成台帳。"""
import homecare_api
import homecare_keypersons as keypersons
import homecare_links as links
import homecare_organizations as offices
from homecare_store import transaction
import homecare_testkit as kit


class Calls:
    def __init__(self, db, registry=kit.REGISTRY):
        self.db = db
        self.registry = registry
        self.actor = kit.first_staff(db)["staff_id"]
        self.patient, self.other = [kit.patient(db, self.actor, name=name)["patient_id"]
                                    for name in ("合成 甲", "合成 乙")]
        for patient, project in ((self.patient, 11), (self.other, 12)):
            links.link(db, patient, project, actor=self.actor)
        self.family = keypersons.create(db, self.patient, {"name": "合成 家族", "relation": "長女", "phone": "001"},
                                        actor=self.actor)["keyperson_id"]
        self.office, self.another = self.organization("physician"), self.organization("other")
        self.session = {"staff_id": self.actor, "auth_method": "session", "resident": True}

    def organization(self, relation):
        office = offices.create(self.db, {"name": "合成医院", "kind": "medical", "phone": "002"},
                                actor=self.actor)["organization_id"]
        with transaction(self.db):
            contact = offices.add_contact_tx(self.db, {"organization_id": office, "name": "合成 医師", "role": "外来"},
                                             actor=self.actor)
            for patient in (self.patient, self.other):
                offices.link_tx(self.db, {"patient_id": patient, "organization_id": office, "started_on": "2026-01-01",
                                          "relation": relation}, actor=self.actor)
        return contact["contact_id"]

    def write(self, op, *, allowed=None, session=None, **body):
        return homecare_api.write(self.db, op, {"actor": self.actor, **body}, registry=self.registry, allowed=allowed,
                                  actor_context=self.session if session is None else session)["record"]

    def start(self, *, patient=None, recipient=None, **changes):
        values = {"purpose": "core.other", "recipient_kind": "organization", "recipient_id": recipient or self.office,
                  "direction": "out", "channel": "phone", "result": "waiting", "contacted_at": "2026-12-20T09:00",
                  "memo": "合成の確認", **changes}
        return self.write("contact.record", patient=patient or self.patient, values=values)

    def inquiry(self):
        draft = self.write("pharmacy/inquiry.save", values={
            "patient_id": self.patient, "kind": "proposal", "category": "residual", "target_drug": "合成薬A",
            "content": "合成の提案", "rationale": "合成の検討", "to_whom": "合成 医師", "channel": "phone"})
        return self.write("pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at="2026-12-20T09:10",
                          contact={"recipient_kind": "organization", "recipient_id": self.office})

    def read(self, *, allowed=None, **params):
        return homecare_api.read(self.db, "contact-topics",
                                 {"patient": self.patient, "recipient_kind": "organization", "recipient_id": self.office,
                                  **params}, allowed=allowed, registry=self.registry, actor_context=self.session)

    def call(self, *results):
        import time
        import uuid
        listing = self.read()
        return {"patient": self.patient, "request_key": f"{int(time.time()*1000)}-{uuid.uuid4()}",
                "common": {"recipient_kind": "organization", "recipient_id": self.office, "channel": "phone",
                           "direction": "out", "contacted_at": "2026-12-20T09:30",
                           "recipient_version": listing["recipient_version"]},
                "topics": [{**{k: row[k] for k in ("thread_id", "after", "source_stamp")}, **result}
                           for row, result in zip(listing["items"], results, strict=False)]}
