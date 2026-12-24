"""Add visible room identities, validated records and reference material to the existing MCS search."""
from __future__ import annotations

from itertools import batched
import sqlite3
import time

import care_search_records
import followup_items
import local_chat_view
import mcs_requests
import notify_views
from patient_read_scope import patient_available_sql
import periodic_summary_view
import project_metadata_contract
import registered_data
import scope_temp
from snapshot_access import table_exists
import sql_deadline

EXTRA_SECONDS = 0.9


class SnapshotSearch:
    """Hold only the authorized room directory and bounded search results during one read."""

    def __init__(self, view, allowed, results, *, resident):
        self.view = view
        self.allowed = allowed
        self.results = results
        self.resident = resident
        self.rooms = {}

    def _check_time(self):
        if time.monotonic() >= self.deadline:
            raise sqlite3.OperationalError("interrupted")

    def _rooms(self):
        scope = "" if self.allowed is None else scope_temp.project_filter(self.view.db, self.allowed)
        self.rooms = dict(self.view.db.execute(
            "SELECT project_id, patient_name FROM patients WHERE " + patient_available_sql() + scope))
        if self.results.wants("rooms"):
            for pid, name in self.rooms.items():
                self.results.add("rooms", title=name, ids=(pid,), identity=True, project_id=pid)

    def visible_post(self, project_id, message_id):
        """A saved preview does not confer access to a deleted post or a revoked room."""
        return bool(self.visible_posts(((project_id, message_id),)))

    def visible_posts(self, references):
        """Check a bounded batch on this snapshot. Room and message always travel as a pair."""
        pairs = {(pid, mid) for pid, mid in references if self.allowed is None or pid in self.allowed}
        if not pairs:
            return set()
        values = ",".join("(?,?)" for _ in pairs)
        return {tuple(row) for row in self.view.db.execute(
            f"WITH wanted(pid,mid) AS (VALUES {values}) "
            "SELECT m.project_id,m.message_id FROM wanted w JOIN messages m "
            "ON m.message_id=w.mid AND m.project_id=w.pid JOIN patients p ON p.project_id=m.project_id "
            "WHERE m.body_state IS NOT 'deleted' AND " + patient_available_sql("p"),
            tuple(value for pair in pairs for value in pair))}

    def _attachments(self):
        scope = scope_temp.project_filter(self.view.db, self.rooms, "m.project_id")
        for row in self.view.db.execute(
                "SELECT m.project_id, m.message_id, m.sender_name, m.posted_at_ts, a.name, a.attachment_id "
                "FROM attachments a JOIN messages m USING(message_id) WHERE m.body_state IS NOT 'deleted' "
                "AND a.state IS NOT 'withdrawn' AND a.name IS NOT NULL AND a.name!=''"
                + scope + " ORDER BY a.attachment_id DESC"):
            self._check_time()
            name = self.rooms[row["project_id"]]
            match = self.results.query.match(row["name"], "", names=(name, row["sender_name"]))
            if match and match[1] != "name":
                self.results.keep("attachments", match, title=row["name"], at=row["posted_at_ts"],
                                  patient_name=name, sender_name=row["sender_name"], project_id=row["project_id"],
                                  message_id=row["message_id"], attachment_id=row["attachment_id"])

    def _visible_items(self, rows):
        """Recheck saved previews in their original order, including the room of each cited post."""
        for batch in batched(rows, 96):
            self._check_time()
            visible = self.visible_posts((row["project_id"], row["message_id"])
                                         for row in batch if row.get("message_id") is not None)
            for row in batch:
                self._check_time()
                if row.get("message_id") is None or (row["project_id"], row["message_id"]) in visible:
                    yield row

    @staticmethod
    def _summary_rows(summaries):
        for summary in summaries:
            for section in summary["sections"]:
                for item in section["entries"]:
                    yield {**item, "title": section["short"], "text": item["summary"], "at": item["posted_at"]}
            for item in (summary.get("morning_brief") or {}).get("rows", []):
                yield {**item, "title": "朝の確認事項", "text": item.get("reason"), "at": summary["slot"]}

    def _summaries(self):
        cursor = None
        name_for = periodic_summary_view.room_names(self.view)
        while True:
            self._check_time()
            page = periodic_summary_view.summaries(self.view, self.rooms, cursor=cursor, name_for=name_for)
            for row in self._visible_items(self._summary_rows(page["items"])):
                self.results.add("summaries", title=row["title"], text=row["text"], names=(row["name"],),
                                 at=row["at"], project_id=row["project_id"], message_id=row.get("message_id"),
                                 patient_name=row["name"])
            cursor = page.get("next_cursor")
            if not cursor:
                break

    def _followups(self):
        cursor = None
        while True:
            self._check_time()
            page = followup_items.page(self.view, self.rooms, cursor=cursor)
            if not page["computed"]:
                self.results.problem("followups", "unavailable")
                return
            for row in self._visible_items(page["items"]):
                self.results.add("followups", title=row["title"], text=row["reason"], at=row["last_seen_at"],
                                 names=(row["patient_name"],), patient_name=row["patient_name"],
                                 project_id=row["project_id"], item_id=row["item_id"], message_id=row["message_id"])
            cursor = page.get("next_cursor")
            if not cursor:
                break

    def _signals(self):
        """Use the latest state once for the whole snapshot, not a fresh scan for each room."""
        import mcs_signals
        from notify_signal_text import signal_evidence_id, signal_label
        from signal_store import iter_latest_signal_states, signal_message_ids

        if not self.rooms:
            return
        if mcs_signals.complete_eval_at(self.view.db) is None:
            self.results.problem("signals", "incomplete")
        for _, signal in iter_latest_signal_states(self.view.db, project_ids=self.rooms):
            self._check_time()
            if signal is None:
                self.results.problem("signals", "incomplete")
                continue
            if signal["state"] != "open":
                continue
            pid = signal["project_id"]
            # An older candidate can still refer to a since-withdrawn post. Check every citation,
            # including ones that the single link on a card does not open.
            if any(mid >= 2**63 or not self.visible_post(pid, mid) for mid in signal_message_ids(signal)):
                self.results.problem("signals", "incomplete")
                continue
            self.results.add("signals", title=signal_label(signal)[1:-1], text=signal.get("note") or "",
                             names=(self.rooms[pid],), patient_name=self.rooms[pid], project_id=pid,
                             message_id=signal_evidence_id(signal), at=signal.get("detected_at"))

    def _handoffs(self):
        """Read only the comment the current patient's background card can display."""
        scope = scope_temp.project_filter(self.view.db, self.rooms)
        for pid, in self.view.db.execute("SELECT project_id FROM patients WHERE project_type='medical' "
                                         "AND typeof(karte_id)='integer' AND karte_id>0" + scope):
            self._check_time()
            card = notify_views.karte_summary_status(self.view.db, pid)
            failed = card["failed_at"] is not None
            if failed or card["state"] not in ("present", "empty"):
                self.results.problem("handoffs", "incomplete")
            if card["comment"]:
                self.results.add("handoffs", title="連携サマリー", text=card["comment"],
                                 names=(self.rooms[pid],), patient_name=self.rooms[pid], project_id=pid,
                                 at=card["updated_at"], last_obtained=failed)

    def _requests(self):
        scope = scope_temp.project_filter(self.view.db, self.rooms, "r.project_id")
        for row in self.view.db.execute(
                "SELECT r.request_id,r.title,r.assignee,r.due_date,r.updated_at,r.status,r.project_id,"
                f"{mcs_requests.SOURCE_STATE_SQL} AS source_state "
                "FROM requests r LEFT JOIN messages m ON m.message_id=r.source_message_id AND m.project_id=r.project_id "
                "WHERE 1" + scope + " ORDER BY r.request_id DESC"):
            self._check_time()
            patient = self.rooms[row["project_id"]]
            self.results.add("requests", title=row["title"], text=row["assignee"], names=(patient,),
                             source_state=row["source_state"],
                             at=row["updated_at"], status=row["status"], project_id=row["project_id"],
                             patient_name=patient, request_id=row["request_id"], due_date=row["due_date"])

    def _registered(self):
        # Do not search artifact JSON: only the current registered-data reader can decide
        # which acquisition supersedes an earlier value or is an explicitly historical one.
        db = self.view.db
        if not table_exists(db, "artifacts"):
            self.results.problem("registered", "unavailable")
            return
        scope = scope_temp.project_filter(db, self.rooms)
        targets = db.execute(
            "SELECT p.project_id, EXISTS(SELECT 1 FROM artifacts a WHERE a.kind=? AND a.project_id=p.project_id) "
            "FROM patients p WHERE p.project_type='medical' AND typeof(p.karte_id)='integer' AND p.karte_id>0"
            + scope + " ORDER BY p.project_id", (project_metadata_contract.ARTIFACT_KIND,))
        for pid, acquired in targets:
            self._check_time()
            if not acquired:
                self.results.problem("registered", "incomplete")
                continue
            data = registered_data.registered_data(db, "detail", pid, None, unfetched_items=True)
            if data is None:
                self.results.problem("registered", "incomplete")
                continue
            for index, record in enumerate(data["records"]):
                if record["state"] not in ("complete", "empty") or record.get("historical"):
                    self.results.problem("registered", "incomplete")
                dataset = record["dataset"]
                lab = (record.get("definition") or {}).get("lab_test_item") or {}
                for row_index, source in enumerate(record["rows"]):
                    self._check_time()
                    row = local_chat_view._registered_row(dataset, source)
                    label = lab.get("name") or row.get("name") or notify_views.REGISTERED_NAMES[dataset]
                    parts = [row.get(k) for k in ("begin_date", "end_date", "issued_at", "scalar", "unit")]
                    for k, title in (("max", "最高"), ("min", "最低"), ("left", "左"), ("right", "右")):
                        if row.get(k) is not None:
                            parts.append(f"{title} {row[k]}")
                    if lab.get("unit"):
                        parts.append(lab["unit"])
                    parts.extend(row.get("medicines") or ())
                    text = "　".join(str(v) for v in parts if v is not None)
                    match = self.results.query.match_detail(label, text, self.rooms[pid])
                    if match:
                        self.results.keep(
                            "registered", match, title=label, text=text, patient_name=self.rooms[pid], project_id=pid,
                            at=row.get("issued_at") or row.get("begin_date") or record.get("last_complete_at"),
                            historical=bool(record.get("historical")), dataset=dataset,
                            dataset_index=index, row_index=row_index)

    def _drugs(self):
        # Search the same approved sources as the standalone drug lookup. Its formatted
        # notification has already been cut to ten lines and cannot be used for ranking.
        import drug_catalog
        import drug_map
        import notify_drug_views

        cfg, _ = local_chat_view._settings()
        if cfg is None:
            self.results.problem("drugs", "unavailable")
            return
        query = self.results.query
        highlight = drug_catalog.amount_highlight(query.text)
        dictionary, _ = drug_map.active_dictionary(self.view.db, cfg)
        try:
            if dictionary is not None:
                for entry, aliases in drug_catalog.reference_matches(dictionary, query.text, check=self._check_time):
                    shown = notify_drug_views.visible_aliases(entry.display, aliases)
                    kind = notify_drug_views.DRUG_KIND_JA[entry.kind]
                    text = kind + ("　別名 " + "、".join(shown[:3]) if shown else "")
                    ids = (entry.id, entry.id.rsplit(":", 1)[-1])
                    match = query.match(entry.display, "", ids=ids) or (55, "alias")
                    self.results.keep("drugs", match, title=entry.display, text=text, highlight=highlight)
                return
            products = drug_catalog.product_matches(cfg, query.text, check=self._check_time)
            if products is None:
                self.results.problem("drugs", "unavailable")
                return
            for row in products:
                name = row.product.name
                text = "　".join(part for part in (row.generic_name, row.product.unit) if part)
                match = query.match(name, text, ids=(row.product.medicine,)) or (55, "alias")
                self.results.keep("drugs", match, title=name, text=text, highlight=highlight)
        except ValueError as exc:
            if str(exc) != "drug_catalog_query":
                raise

    def run(self):
        """The MCS full-text scan owns its own deadline, independent of the other sections."""
        coverage = None
        if self.results.wants("chat") or self.results.wants("attachment_ocr"):
            data = local_chat_view.search_all(self.view, self.allowed, self.results.query.text, ranked=self.results)
            coverage = data["coverage"]
            if data.get("scan_interrupted"):
                for key in ("chat", "attachment_ocr"):
                    self.results.problem(key, "interrupted")
        sources = {"rooms": self._rooms, "attachments": self._attachments, "followups": self._followups}
        if self.resident:
            sources["requests"] = self._requests
        if self.results.wants("summaries") and periodic_summary_view.enabled():
            sources["summaries"] = self._summaries
        sources.update(handoffs=self._handoffs, signals=self._signals, registered=self._registered, drugs=self._drugs)
        self.deadline = time.monotonic() + EXTRA_SECONDS
        sql_deadline.stop_at(self.view.db, self.deadline)
        try:
            for source, collect in sources.items():
                needs_rooms = self.results.group != "drugs" and (
                    self.results.group in sources or self.results.group in care_search_records.SOURCES)
                if not self.results.wants(source) and not (source == "rooms" and needs_rooms):
                    continue
                self.results.include(source)
                try:
                    self._check_time()
                    if source == "attachments" and self.results.group == "attachments":
                        scope = scope_temp.project_filter(self.view.db, self.rooms, "p.project_id")
                        count = local_chat_view.incomplete_room_count(self.view, patient_available_sql("p"), scope)
                        coverage = {"rooms_incomplete": count, "range_complete": count == 0}
                    collect()
                except sqlite3.Error as exc:
                    self.results.problem(source, "interrupted" if "interrupted" in str(exc).lower() else "unavailable")
                    if source == "rooms" or not self.view.db.in_transaction:
                        self.deadline = 0
            try:
                care_search_records.search(self.view, self.rooms, self.results, self._check_time, self.visible_post)
            except sqlite3.Error as exc:
                for source in care_search_records.SOURCES:
                    self.results.problem(source, "interrupted" if "interrupted" in str(exc).lower() else "unavailable")
        finally:
            sql_deadline.release(self.view.db)
        return coverage
