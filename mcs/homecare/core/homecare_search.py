"""Search the current, visible care-board ledger using the same scope and staff checks as its lists."""
from functools import cached_property
from itertools import batched
import json
import sqlite3
import time

import homecare_external_visits
import homecare_links as links
import homecare_notifications as notifications
import homecare_organizations
import homecare_professionals as professionals
import homecare_profile_fields
import homecare_records as records
from homecare_store import in_values
import homecare_tasks
import sql_deadline

LEDGER_SECONDS = 1.2


def _text(*parts):
    return "　".join(part for part in parts if isinstance(part, str) and part.strip())


class LedgerSearch:
    """One read-only ledger transaction. Both launch scope and the current patient filter apply."""

    def __init__(self, db, results, *, registry, allowed, patients, projects, actor, resident=False,
                 visible_posts=None, mcs_patients=None):
        self.db = db
        self.results = results
        self.registry = registry
        self.allowed = allowed
        self.projects = projects
        self.filtered = patients is not None
        if self.filtered and projects is None:
            raise ValueError("bad_scope")
        self.patients = links.compose_scope(links.in_scope_patient_ids(db, allowed), patients)
        self.patient_clause = links.patients_clause(self.patients, "p.patient_id")
        self.actor = actor
        self.resident = resident
        self.visible_posts = visible_posts
        self.mcs_patients = mcs_patients
        self.deadline = time.monotonic() + LEDGER_SECONDS

    def rows(self, sql, args=()):
        """Bound both SQL statements and Python-side matching. No cursors survive a read."""
        cursor = self.db.execute(sql, args)
        try:
            for row in cursor:
                if time.monotonic() >= self.deadline:
                    raise sqlite3.OperationalError("interrupted")
                yield row
        finally:
            cursor.close()

    def patient_rows(self, table, columns, *, join="", where="1", args=(), order="x.rowid DESC"):
        """Only code-owned table and column lists. Exclude hidden patients before reading text."""
        scope, values = self.patient_clause
        return self.rows(
            f"SELECT p.patient_id, p.name AS patient_name, p.kana AS patient_kana, {columns} "
            f"FROM {table} x JOIN patients p ON p.patient_id=x.patient_id {join} "
            f"WHERE ({where}) {scope} ORDER BY {order}", (*args, *values))

    def patient_item(self, source, row, title, *parts, at=None, **fields):
        """Only explicit display fields leave the ledger, never the row or stored documents."""
        self.results.add(source, title=title, text=_text(*parts), at=at,
                         names=(row["patient_name"], row["patient_kana"]),
                         patient_name=row["patient_name"], patient_id=row["patient_id"], **fields)

    def directory(self):
        scope, args = self.patient_clause
        for row in self.rows("SELECT p.patient_id, p.name, p.kana, p.status, p.updated_at FROM patients p "
                             f"WHERE 1 {scope} ORDER BY p.patient_id", args):
            self.results.add("patients", title=row["name"], names=(row["kana"],), ids=(row["patient_id"],),
                             identity=True, at=row["updated_at"], patient_id=row["patient_id"],
                             kana=row["kana"], status=row["status"])

    def profiles(self):
        for row in self.patient_rows("patients", "x.birth_date, x.postal_code, x.address, x.phone, x.contact_phone, "
                                     "x.contact_note, x.access_note, x.caution_note, x.updated_at"):
            self._profile(row, "生年月日", row["birth_date"])
            self._profile(row, "住所", row["postal_code"], row["address"])
            self._profile(row, "電話番号", row["phone"])
            self._profile(row, "連絡先", row["contact_phone"], row["contact_note"])
            self._profile(row, "訪問時の案内", row["access_note"])
            self._profile(row, "注意事項", row["caution_note"])
        for row in self.patient_rows("patient_keypersons", "x.name, x.relation, x.phone, x.note, x.updated_at",
                                     where="x.active=1"):
            self._profile(row, "キーパーソン", row["name"], row["relation"], row["phone"], row["note"], section="keypersons")
        for row in self.patient_rows("patient_allergies", "x.cause,x.symptom,x.timing,x.note,x.updated_at",
                                     where="x.active=1"):
            self._profile(row, "アレルギー・副作用", row["cause"], row["symptom"], row["timing"], row["note"], section="allergies")
        for row in self.patient_rows("patient_conditions", "x.name,x.note,x.ended_on,x.updated_at"):
            self._profile(row, "病名の記録" if not row["ended_on"] else "病名の記録（終了）", row["name"], row["note"], section="conditions")
        profile_fields = homecare_profile_fields.projection(self.registry)["fields"] if self.registry is not None \
            else homecare_profile_fields.FIELDS
        for row, answers in self._protected("profiles", self._answers()):
            for key, value in answers.items():
                field = profile_fields.get(key)
                if field is None:
                    continue
                choices = field.get("options")
                values = value if isinstance(value, list) else [value]
                self._profile(row, field["label"], *(choices.get(v) if choices else v for v in values
                                                     if isinstance(v, str)), section="profile")

    def _protected(self, source, rows):
        # Disabling a module must not lift restrictions on shared records.
        for module in self.registry.bundled:
            restrict = getattr(module.api, "restrict_search", None)
            if restrict:
                rows = restrict(self.db, source, rows)
        return rows

    @cached_property
    def _unavailable_visits(self):
        # The current kind can change without removing the original memo or
        # profile adoption. Follow the same visit through its prior kinds.
        known = {module.name for module in self.registry.bundled}
        missing = {row[0] for row in self.rows("SELECT DISTINCT module FROM schema_migrations")} - known
        if not missing:
            return set()
        return {(row["patient_id"], row["visit_id"]) for row in self.patient_rows(
            "visits", "x.visit_id",
            where="substr(x.kind,1,instr(x.kind,'.')-1) IN (SELECT value FROM json_each(?)) OR EXISTS ("
                  "SELECT 1 FROM audit_events a JOIN json_each(?) m "
                  "ON json_extract(a.before_json,'$.kind') GLOB m.value || '.*' "
                  "WHERE a.kind='visit.update' AND a.entity_id=x.visit_id)",
            args=(json.dumps(sorted(missing)),) * 2)}

    def _answers(self):
        unavailable = {patient for patient, _ in self._unavailable_visits}
        for row in self.patient_rows("patient_profiles", "x.values_json, p.updated_at"):
            if row["patient_id"] in unavailable:
                continue
            try:
                answers = json.loads(row["values_json"])
                if not isinstance(answers, dict):
                    raise ValueError
            except (ValueError, TypeError, RecursionError):
                self.results.problem("profiles", "incomplete")
                continue
            yield row, answers

    def _profile(self, row, title, *parts, section="basic"):
        # A name lookup alone must not spill every contact, address and questionnaire response.
        text = _text(*parts)
        if not text:
            return
        query = self.results.query
        match = query.match_detail(title, text, row["patient_name"], row["patient_kana"])
        if match:
            self.results.keep("profiles", match, title=title, text=text, at=row["updated_at"], section=section,
                              patient_id=row["patient_id"], patient_name=row["patient_name"])

    def contacts(self):
        for row in self.patient_rows(
                "patient_organizations", "x.relation,x.started_on,x.ended_on,x.note,x.updated_at,"
                "o.name,o.phone,c.name AS contact",
                join="JOIN organizations o ON o.organization_id=x.organization_id "
                     "LEFT JOIN organization_contacts c ON c.contact_id=x.contact_id "
                     "AND c.organization_id=x.organization_id"):
            relation = homecare_organizations.RELATIONS.get(row["relation"], "関係機関")
            self.patient_item("contacts", row, _text(relation, row["name"]), row["contact"], row["phone"],
                              row["started_on"], row["ended_on"], row["note"], at=row["updated_at"],
                              section="organizations", ended_on=row["ended_on"])
        self._professionals()
        for row in self.patient_rows(
                "patient_residencies", "x.room_label,x.started_on,x.ended_on,x.note,f.name,u.name AS unit_name",
                join="JOIN facilities f ON f.facility_id=x.facility_id "
                     "LEFT JOIN facility_units u ON u.unit_id=x.unit_id AND u.facility_id=x.facility_id"):
            self.patient_item("contacts", row, _text(row["name"], row["unit_name"], row["room_label"]),
                              row["started_on"], row["ended_on"], row["note"], at=row["started_on"],
                              section="basic", ended_on=row["ended_on"])

    def _professionals(self):
        """Only read names after checking the decision and the published owner of each source."""
        if not any(r[1] == "patient_link_id" for r in self.db.execute("PRAGMA table_info(patient_professionals)")):
            self.results.problem("contacts", "incomplete")
            return
        allowed = links.compose_scope(self.allowed, self.projects)
        scope, args = self.patient_clause
        candidates = [(pid, project, key) for pid, project, key in self.rows(
            "SELECT p.patient_id,x.project_id,x.professional_id FROM patient_professionals x "
            "JOIN patients p ON p.patient_id=x.patient_id WHERE x.ended_at IS NULL "
            f"AND {professionals.current_link_sql('x')} {scope}", args)
            if allowed is None or project in allowed]
        if not candidates:
            return
        try:
            rooms = self.mcs_patients() if self.mcs_patients else None
        except (OSError, ValueError, sqlite3.Error):
            rooms = None
        if not rooms:
            self.results.problem("contacts", "incomplete")
            return
        owners = professionals.verified_owners(
            self.db, self.patients, {project for _, project, _ in candidates}, allowed=allowed, mcs_patients=lambda: rooms)
        visible = [key for pid, project, key in candidates if owners.get(project) == pid]
        if not visible:
            return
        marks, params = in_values(visible)
        for row in self.patient_rows("patient_professionals", "x.project_id,x.name,x.profession,x.organization,"
                                     "x.linked_at", where=f"x.professional_id IN ({marks})", args=params):
            self.patient_item("contacts", row, row["name"], row["profession"], row["organization"],
                              at=row["linked_at"], project_id=row["project_id"], section="organizations")

    def files(self):
        for row in self.patient_rows("patient_files", "x.file_id, x.title, x.format, x.taken_on, x.added_at",
                                     where="x.withdrawn_at IS NULL"):
            self.patient_item("files", row, row["title"] or "患者の書類", row["format"], row["taken_on"],
                              at=row["taken_on"] or row["added_at"], file_id=row["file_id"])

    def visits(self):
        rows = self.patient_rows("visits", "x.visit_id, x.kind, x.visit_date, x.start_time, x.note, x.status, "
                                 "s.name AS staff_name, m.body",
                                 join="LEFT JOIN staff s ON s.staff_id=x.staff_id "
                                 "LEFT JOIN visit_memos m ON m.memo_id=(SELECT MAX(v.memo_id) FROM visit_memos v "
                                 "WHERE v.visit_id=x.visit_id AND v.patient_id=x.patient_id)")
        for row in self._protected("visits", rows):
            label = self.registry.visit_kind_label(row["kind"])
            known = (row["kind"] in self.registry.visit_kind_labels and
                     (row["patient_id"], row["visit_id"]) not in self._unavailable_visits)
            memo = row["body"] if known else None
            self.patient_item("visits", row, _text(row["visit_date"], row["start_time"], label),
                              row["staff_name"], row["note"], memo, at=row["visit_date"],
                              visit_id=row["visit_id"], date=row["visit_date"], status=row["status"])
        for row in self.patient_rows("patient_absences", "x.started_on, x.ended_on, x.note"):
            self.patient_item("visits", row, "不在の記録", row["started_on"], row["ended_on"], row["note"],
                              at=row["started_on"], kind="absence")
        for row in self.patient_rows("patient_preferences", "x.preferred_start, x.preferred_end, x.avoid_note"):
            self.patient_item("visits", row, "訪問の希望", row["preferred_start"], row["preferred_end"],
                              row["avoid_note"], kind="preference")
        external_labels = homecare_external_visits.labels(self.registry)
        for row in self.patient_rows(
                "external_visits", "x.kind,x.rule,x.start_date,x.end_date,x.start_time,x.note,o.name",
                join="LEFT JOIN organizations o ON o.organization_id=x.organization_id", where="x.active=1"):
            label = external_labels.get(row["kind"], "外部の予定")
            self.patient_item("visits", row, _text(label, row["name"]), row["start_date"], row["end_date"],
                              homecare_external_visits.RULES.get(row["rule"]), row["start_time"], row["note"],
                              at=row["start_date"], kind="external")

    def meetings(self):
        for row in self.patient_rows("patient_meetings", "x.meeting_id, x.kind, x.meeting_date, x.start_time, "
                                     "x.place, x.participants_note, x.discharge_rx_note, x.medication_handover, x.next_steps, "
                                     "x.note, x.conveyed_note, x.decided_note, x.meeting_reason,"
                                     "(SELECT group_concat(s.name, '　') FROM patient_meeting_staff a "
                                     "JOIN staff s USING(staff_id) WHERE a.meeting_id=x.meeting_id) AS attendees"):
            self.patient_item("meetings", row, _text(row["meeting_date"], row["start_time"],
                              self.registry.meeting_kinds.get(row["kind"], "会議")),
                              row["place"], row["participants_note"], row["discharge_rx_note"], row["medication_handover"],
                              row["next_steps"], row["note"], row["conveyed_note"], row["decided_note"],
                              row["meeting_reason"], row["attendees"], at=row["meeting_date"],
                              meeting_id=row["meeting_id"], date=row["meeting_date"])

    def _selected(self, alias):
        if not self.filtered:
            return "", ()
        # A shared room can span two units. Its ID may stand in only for a missing patient.
        p, p_args = links.patients_clause(self.patients, f"{alias}.patient_id")
        r, r_args = links.patients_clause(self.projects, f"{alias}.project_id")
        return (f" AND ({alias}.patient_id IS NOT NULL OR {alias}.project_id IS NOT NULL)"
                f" AND ({alias}.patient_id IS NULL OR (1 {p})) AND ({alias}.project_id IS NULL OR (1 {r}))",
                (*p_args, *r_args))

    def messages(self):
        visible, args = notifications.visible_threads_sql(self.db, self.actor, self.allowed, alias="root")
        selected, values = self._selected("root")
        inherited = notifications.same_thread_scope_sql("m", "root")
        rows = self.rows(
            "SELECT root.patient_id, root.project_id, root.message_id AS root_id, m.message_id, "
            "m.title, m.body, m.created_at, p.name AS patient_name, p.kana, s.name AS author "
            "FROM tenant_messages m JOIN tenant_messages root ON root.message_id=COALESCE(m.parent_id,m.message_id) "
            "LEFT JOIN patients p ON p.patient_id=root.patient_id LEFT JOIN staff s ON s.staff_id=m.author_staff_id "
            f"WHERE m.archived_at IS NULL AND {inherited} AND {visible} {selected} ORDER BY m.message_id DESC",
            (*args, *values))
        for row in rows:
            self.results.add("messages", title=row["title"], text=row["body"], at=row["created_at"],
                             names=(row["patient_name"], row["kana"], row["author"]),
                             patient_name=row["patient_name"], patient_id=row["patient_id"],
                             project_id=row["project_id"], author=row["author"],
                             root_id=row["root_id"], message_id=row["message_id"])

    def tasks(self):
        visible, args = notifications.project_scope_sql(self.db, "t.project_id", self.allowed)
        selected, values = self._selected("t")
        rows = self.rows(
            "SELECT t.task_id, t.title, t.detail, t.status, t.due_date, t.completion_note, t.updated_at, "
            "t.checklist_json, t.patient_id, t.project_id, p.name AS patient_name, p.kana, s.name AS assignee "
            "FROM tenant_tasks t LEFT JOIN patients p ON p.patient_id=t.patient_id "
            "LEFT JOIN staff s ON s.staff_id=t.assignee_staff_id "
            f"WHERE {visible} {selected} ORDER BY t.task_id DESC", (*args, *values))
        for row in rows:
            steps = homecare_tasks._parse_checklist(row["checklist_json"])
            if steps is None:
                self.results.problem("tasks", "incomplete")
            text = _text(row["detail"], row["completion_note"], row["due_date"], *(s["text"] for s in steps or ()))
            self.results.add("tasks", title=row["title"], text=text, at=row["updated_at"],
                             names=(row["patient_name"], row["kana"], row["assignee"]), assignee=row["assignee"],
                             task_id=row["task_id"], patient_name=row["patient_name"], patient_id=row["patient_id"],
                             project_id=row["project_id"], status=row["status"])
        for row in self.rows(
                "SELECT t.task_id, t.title, t.patient_id, t.project_id, c.comment_id, c.body, c.created_at, "
                "p.name AS patient_name, p.kana, s.name AS author "
                "FROM tenant_task_comments c JOIN tenant_tasks t ON t.task_id=c.task_id "
                "LEFT JOIN patients p ON p.patient_id=t.patient_id LEFT JOIN staff s ON s.staff_id=c.author_staff_id "
                f"WHERE {visible} {selected} ORDER BY c.comment_id DESC", (*args, *values)):
            match = self.results.query.match("", row["body"], names=(row["patient_name"], row["kana"], row["author"]))
            if match and match[1] != "name":
                self.results.keep("tasks", match, title=row["title"], text=row["body"], at=row["created_at"],
                                  task_id=row["task_id"], patient_name=row["patient_name"], patient_id=row["patient_id"],
                                  project_id=row["project_id"], kind="comment", comment_id=row["comment_id"],
                                  author=row["author"])

    def _visible_notifications(self, rows):
        """Check previews before matching their text. Keep the ledger's ordering and time limit."""
        for batch in batched(rows, 96):
            references = [(r["project_id"], r["mcs_message_id"]) for r in batch if r["entity_type"] == "mcs_message"]
            if references and self.visible_posts is None:
                self.results.problem("notifications", "incomplete")
            visible = self.visible_posts(references) if references and self.visible_posts else set()
            for row in batch:
                if time.monotonic() >= self.deadline:
                    raise sqlite3.OperationalError("interrupted")
                if row["entity_type"] != "mcs_message" or (row["project_id"], row["mcs_message_id"]) in visible:
                    yield row

    def inbox(self):
        visible, args = notifications.notification_scope_sql(
            self.db, self.actor, self.allowed, alias="n", require_thread=True)
        selected, values = self._selected("n")
        rows = self.rows(
            "SELECT n.notification_id, n.title, n.summary, n.created_at, n.patient_id, n.project_id, "
            "n.entity_type, n.entity_id, n.mcs_message_id, p.name AS patient_name, p.kana "
            "FROM staff_notifications n LEFT JOIN patients p ON p.patient_id=n.patient_id "
            f"WHERE n.recipient_staff_id=? AND n.dismissed_at IS NULL AND {visible} {selected} "
            "ORDER BY n.notification_id DESC", (self.actor, *args, *values))
        for row in self._visible_notifications(rows):
            target = row["entity_type"]
            link = {}
            if target == "mcs_message":
                link["message_id"] = row["mcs_message_id"]
            elif target in ("tenant_message", "tenant_task"):
                link["root_id" if target == "tenant_message" else "task_id"] = row["entity_id"]
            self.results.add("notifications", title=row["title"], text=row["summary"], at=row["created_at"],
                             names=(row["patient_name"], row["kana"]), patient_name=row["patient_name"],
                             patient_id=row["patient_id"], project_id=row["project_id"],
                             notification_id=row["notification_id"], **link)

    def facilities(self):
        for row in self.rows("SELECT facility_id,name,address,note,updated_at FROM facilities WHERE active=1"):
            self.results.add("facilities", title=row["name"], text=_text(row["address"], row["note"]),
                             identity=True, at=row["updated_at"], facility_id=row["facility_id"])
        for row in self.rows("SELECT f.facility_id,f.name AS facility_name,u.name FROM facilities f "
                             "JOIN facility_units u USING(facility_id) WHERE u.active=1 AND f.active=1"):
            self.results.add("facilities", title=_text(row["facility_name"], row["name"]), identity=True,
                             facility_id=row["facility_id"])
        for row in self.rows("SELECT f.facility_id,f.name AS facility_name,c.name,c.role,c.phone,c.note,c.updated_at "
                             "FROM facilities f JOIN facility_contacts c USING(facility_id) "
                             "WHERE c.active=1 AND f.active=1"):
            self.results.add("facilities", title=_text(row["facility_name"], row["name"]),
                             text=_text(row["role"], row["phone"], row["note"]), at=row["updated_at"],
                             identity=True, facility_id=row["facility_id"])

    def organizations(self):
        for row in self.rows("SELECT organization_id,name,kana,kind,phone,fax,address,note,updated_at "
                             "FROM organizations WHERE active=1"):
            self.results.add("organizations", title=row["name"], names=(row["kana"],), identity=True,
                             text=_text(homecare_organizations.KINDS.get(row["kind"]), row["phone"], row["fax"],
                                        row["address"], row["note"]), at=row["updated_at"],
                             organization_id=row["organization_id"])
        for row in self.rows("SELECT o.organization_id,o.name AS office,c.name,c.role,c.phone,c.note,c.updated_at "
                             "FROM organizations o JOIN organization_contacts c USING(organization_id) WHERE o.active=1"):
            self.results.add("organizations", title=_text(row["office"], row["name"]), identity=True,
                             text=_text(row["role"], row["phone"], row["note"]), at=row["updated_at"],
                             organization_id=row["organization_id"])

    def staff(self):
        # Never inspect login names, device registrations, roles or identity mappings.
        for row in self.rows("SELECT staff_id,name,kana,updated_at FROM staff WHERE active=1"):
            self.results.add("staff", title=row["name"], names=(row["kana"],), ids=(row["staff_id"],),
                             identity=True, at=row["updated_at"], staff_id=row["staff_id"], kana=row["kana"])

    def events(self):
        for row in self.rows("SELECT e.event_id,e.created_at,e.event_date,e.start_time,e.kind,e.title,e.note,s.name "
                             "FROM staff_events e LEFT JOIN staff s USING(staff_id) ORDER BY e.event_id DESC"):
            self.results.add("events", title=row["title"] or self.registry.event_kinds.get(row["kind"], "職員の予定"),
                             text=_text(row["event_date"], row["start_time"], row["name"], row["note"]),
                             names=(row["name"],), at=row["event_date"], date=row["event_date"],
                             event_id=row["event_id"], event_created_at=row["created_at"])

    def providers(self):
        """Offer only the enabled modules and sources appropriate to this screen."""
        providers = {"patients": self.directory, "profiles": self.profiles, "contacts": self.contacts,
                     "visits": self.visits, "meetings": self.meetings}
        if self.actor is not None:
            records.require_actor(self.db, self.actor)
            providers.update(messages=self.messages, tasks=self.tasks, notifications=self.inbox)
            if self.resident:
                providers["files"] = self.files
        if not self.filtered:
            providers.update(facilities=self.facilities, organizations=self.organizations, staff=self.staff)
            if self.allowed is None:
                providers["events"] = self.events
        for module in self.registry.modules:
            publish = getattr(module.api, "search_providers", None)
            if publish:
                providers.update(publish(self))
        return providers

    def run(self):
        """A missing or interrupted section must not erase independent, completed sections."""
        providers = self.providers()
        sql_deadline.stop_at(self.db, self.deadline)
        try:
            for source, collect in providers.items():
                if not self.results.wants(source):
                    continue
                self.results.include(source)
                if time.monotonic() >= self.deadline:
                    self.results.problem(source, "interrupted")
                    continue
                try:
                    collect()
                except sqlite3.Error as exc:
                    self.results.problem(source, "interrupted" if "interrupted" in str(exc).lower() else "unavailable")
                    if not self.db.in_transaction:
                        # Never continue on a different snapshot after an automatic rollback.
                        self.deadline = 0
        finally:
            sql_deadline.release(self.db)
