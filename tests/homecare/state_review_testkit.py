"""患者の確認・比較で用いる合成の観察と閲覧範囲のスタブ。"""
from copy import deepcopy
from types import SimpleNamespace

import homecare_api
import homecare_links
import homecare_testkit
import patient_state_sources

REGISTRY = homecare_testkit.REGISTRY


def observation(mid, day="2026-01-03", text="合成の朝食は3割", *, item="nutrition", revision=1, source_kind="direct"):
    source = dict(kind="post", source_id=mid, message_id=mid, project_id=11, row_key=11,
                  source_version=f"bound-{revision}:content-{revision}", revision=revision, fact_id=f"fact-{mid}")
    return dict(item=item, label="食事・水分" if item == "nutrition" else "服薬", subject="patient", subject_label="本人",
                state="latest" if day else "time_unknown", state_label="最終報告" if day else "時点不明",
                observed_day=day, observed_from=None, observed_text=None if day else "先月", source_kind=source_kind,
                source_label="直接の記録", profession="看護師", text=text, values=[], source=source,
                recorded_at=1767412800, acquired_at=1767416400)


def conditions(day, value, **scope):
    return dict(dict(observed_at=day, target="朝食", scene="breakfast", role="assist", place="自宅", informant="本人",
                     value=value, scale="摂取割合", unit="割", denominator="通常盛り", condition="介助あり"), **scope)


class World:
    """Use an isolated ledger, with the same callback boundary as the real pinned publication."""

    def __init__(self, db):
        self.db = db
        self.actor, self.patient = homecare_testkit.staff_and_patient(db)
        homecare_links.link(db, self.patient, 11, actor=self.actor)
        self.posts = [observation(1)]
        self.available = True
        self.state = "ok"
        self.snapshot = {"generation_id": "g"}
        self.fresh = {"analysis": "complete", "generated": 1767420000, "published": 1767423000}
        self.reader = SimpleNamespace(patient_read=self._read)
        self.allowed = {11}

    def _read(self, patient, reader, **params):
        if not self.available or patient != self.patient or 11 not in self.allowed:
            return None
        if reader is patient_state_sources.original:
            post = next(row for row in self.posts if row["source"]["message_id"] == params["source"]["message_id"])
            return {"body_text": post["text"]}
        assert reader is patient_state_sources.reports
        return dict(items=deepcopy(self.posts), rooms={11: self.fresh.copy()}, status=self.state if self.posts else "empty",
                    snapshot=self.snapshot)

    def read(self, **params):
        return homecare_api.read(self.db, "pharmacy/state-review", dict(patient=self.patient, **params),
                                 registry=REGISTRY, allowed=self.allowed, care_events=self.reader)

    def write(self, row, kind, decision, values, reason="", **extra):
        body = dict(actor=self.actor, patient=self.patient, key=row["key"], expected_version=row["version"],
                    decision=decision, values=values, reason=reason)
        body.update(extra)
        return homecare_api.write(self.db, "pharmacy/state." + kind, body, registry=REGISTRY, allowed=self.allowed,
                                  actor_context={"auth_method": "session", "staff_id": self.actor}, care_events=self.reader)

    def confirm(self, mid, day, value, method="direct", **scope):
        row = next(row for row in self.read()["items"] if row["source"].get("message_id") == mid)
        return self.write(row, "confirm", method, conditions(day, value, **scope))


def life_change(world, kind, *, existing=None, status="confirmed", day="2026-01-04", starts_at="", ends_at=""):
    """One real L3 exception on the same patient's medication-carrying assignment."""
    import time
    import uuid

    def save(op, values):
        now = homecare_api.read(world.db, "pharmacy/life-support", dict(patient=world.patient, day=day),
                                registry=REGISTRY, allowed=world.allowed)
        body = dict(actor=world.actor, values=dict(patient_id=world.patient, **values), revision=now["revision"],
                    request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                    supersedes=existing["exception_id"] if existing else None,
                    expected_version=existing["version"] if existing else 0)
        return homecare_api.write(world.db, "pharmacy/" + op, body, registry=REGISTRY, allowed=world.allowed,
                                  actor_context={"auth_method": "session", "staff_id": world.actor})["record"]

    if not hasattr(world, "rule"):
        world.rule = save("life-rule.save", dict(starts_on="2026-01-01", ends_on="", weekdays=list(range(7)),
                                                  scene="daycare", role="carry", place="自宅", time_band="irregular",
                                                  source="合成の確認", supporter_kind="unknown"))
    return save("life-exception.save", dict(rule_id=world.rule["rule_id"], rule_version=world.rule["version"],
                                            day=day, kind=kind, status=status, reason="合成の変更", starts_at=starts_at, ends_at=ends_at))


def home_case(world):
    import homecare_visits
    import pharmacy_prescriptions
    from rx_testkit import line

    db, actor, patient = world.db, world.actor, world.patient
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor,
                                  "kind": "pharmacy.home_visit", "visit_date": "2026-12-23"}, actor=actor)
    pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-12-21",
        "institution": "合成医院", "lines": [line("合成錠", days=7, amount="1")]}, actor=actor)
    data = homecare_api.read(db, "pharmacy/home-observations", dict(patient=patient), registry=REGISTRY, allowed=world.allowed)
    fields = ("prescription_id", "prescription_version", "position", "item_key", "item_version", "digest")
    return dict(patient_id=patient, visit_id=visit["visit_id"], visit_version=visit["version"], place_kind="calendar",
                place="居間", timing="morning", starts_on="2026-12-21", ends_on="2026-12-23", result="set",
                source="direct", precision="minute", observed_at="2026-12-23T10:00",
                targets=[{k: t[k] for k in fields} for t in data["targets"]])


def home_save(world, base, *, previous=None, cancel=False, **fields):
    import time
    import uuid

    values = {**base, **fields}
    if cancel:
        values = {k: values[k] for k in ("patient_id", "visit_id", "visit_version")}
    body = dict(actor=world.actor, values=values, request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                expected_version=previous["version"] if previous else 0)
    if previous:
        body.update(supersedes=previous["observation_id"], reason="合成の訂正", cancelled=cancel)
    return homecare_api.write(world.db, "pharmacy/home-observation.save", body, registry=REGISTRY, allowed=world.allowed,
                              actor_context={"auth_method": "session", "staff_id": world.actor})["record"]
