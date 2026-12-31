"""Synthetic checks for what a care-board read leaves in the access record: patients, or a range and count."""
from types import SimpleNamespace

import pytest

import access_log
import local_chat_access as access
import local_chat_homecare as hc
import mcs_compliance
import mcs_local_chat


@pytest.mark.parametrize("kind,query,channel", [
    ("board", None, "scope=all"),
    ("followups", "scope=facility:3&kinds=urgent,task&cursor=abc", "scope=facility:3;kinds=urgent,task;next_page"),
    ("patients", "filter=waiting,mine&station=%E5%90%88%E6%88%90", "scope=all;filter=waiting,mine;station"),
    ("homecare.messages", "actor=1&channel=direct&before=9", "scope=all;channel=direct;next_page"),
    ("homecare.tasks", "view=%E5%90%88%E6%88%90&scope=mine", "scope=mine;view=other"),
    ("homecare.tasks", "actor=1&assignee=3&due_bucket=overdue", "scope=all;view=mine;assignee=3;due_bucket=overdue"),
    ("homecare.notifications", "actor=1&unread=1&severity=urgent", "scope=all;severity=urgent;unread"),
    ("homecare.tasks", "view=all&assignee=unassigned", "scope=all;view=all;assignee=unassigned"),
    ("homecare.patients", "status=yamada_hanako&unread=yamada", "scope=all"),
    ("requests_all", "status=active&assignee=sato", "scope=all;status=active;assignee"),
    # Arguments the read ignores, or values it does not check, never reach the record.
    ("homecare.link_candidates", "scope=facility:3&unread=1&station=x&cursor=1", "scope=all"),
    ("requests_all", "scope=mine&unread=1&before=2&mine=1", "scope=all;mine"),
    ("board", "scope=yamada_hanako&cursor=1", "scope=other"),
    ("homecare.suggestions", "scope=home&kind=yamada_hanako&before=5", "scope=home;kind;next_page"),
    ("homecare.patients", "link=unlinked&scope=unit:2", "scope=unit:2;link=unlinked"),
    ("homecare.patients", "link=yamada_hanako", "scope=all"),
    ("homecare.handover", "hours=168", "scope=all;hours=168"),
    ("homecare.handover", "hours=9999", "scope=all;hours=other"),
    ("homecare.notifications", "dismissed=1&unread=1&snoozed=1", "scope=all;dismissed"),
    ("homecare.notifications", "snoozed=1&unread=1", "scope=all;snoozed"),
])
def test_a_cross_patient_screen_leaves_its_range_and_count(kind, query, channel):
    assert access.fields(kind, query, None, [4, 9, 4]) == {"project_id": None, "shown": 2, "channel": channel}


def test_a_module_can_name_only_the_range_fields_applied_by_its_read():
    params = {"range_fields": ("offset",)}
    assert access.fields("homecare.synthetic.list", "offset=50&scope=mine", None, [4, 9, 4], **params) == {
        "project_id": None, "shown": 2, "channel": "scope=all;next_page"}
    assert access.fields("homecare.synthetic.list", "patient=7", 4, [4], **params) == {
        "project_id": 4, "patients": [4]}


@pytest.mark.parametrize("kind,query", [
    ("timeline", "project=4"), ("search-all", "q=x"), ("chats", "project=4"), ("board", "scope=person:7"),
    ("homecare.tasks", "patient=7"), ("homecare.patient", "patient=7"), ("homecare.link.bulk", None),
    ("homecare.mcs_context", "projects=4,9"),
])
def test_one_patient_or_a_search_still_names_the_patients(kind, query):
    assert access.fields(kind, query, 4, [4, 9]) == {"project_id": 4, "patients": [4, 9]}


def test_a_counted_record_keeps_the_chain_and_the_review_flag(tmp_path):
    access_log.record(tmp_path, via="local_chat", actor="staff:1", op="view", kind="timeline", project_id=4, patients=[4])
    entry = access_log.record(tmp_path, via="local_chat", actor="staff:1", op="view", kind="board",
                              **access.fields("board", "", None, range(300)))
    assert entry["patients"] == [] and entry["patients_more"] == 300 and set(entry) == set(access_log.FIELDS)
    assert access_log.verify(tmp_path)["ok"]
    row, = mcs_compliance.review(access_log.read(tmp_path), max_patients=20)
    assert row["patients"] == 300 and row["patients_at_least"] and row["flags"][0] == "many_patients"


@pytest.mark.parametrize("route,query,kind,patients,more,channel", [
    ("facility-board", "facility=3", "facility_board", [], 2, "scope=all;facility=3"),
    ("facility-board", "", "facility_board", [], 2, "scope=all"),
    ("search-all", "q=x", "search_all", [4, 9], 0, None),
    ("board", "", "board", [], 2, "scope=all"),
])
def test_a_recorded_screen_is_named_by_its_route(tmp_path, monkeypatch, route, query, kind, patients, more, channel):
    monkeypatch.setattr(mcs_local_chat, "read_subject", lambda *_: (None, [4, 9], None))
    handler = SimpleNamespace(server=SimpleNamespace(tailnet_host="synthetic.invalid", access_log_dir=tmp_path),
                              device_policy=None, login="reader@example.invalid", user=None)
    handler._audit = lambda *args, **fields: mcs_local_chat.ChatHandler._audit(handler, *args, **fields)
    assert mcs_local_chat.ChatHandler._recorded(handler, route, query)
    entry, = access_log.read(tmp_path)
    assert (entry["kind"], entry["patients"], entry["patients_more"], entry["channel"]) == (kind, patients, more, channel)


def test_a_notification_poll_without_new_items_leaves_no_record():
    assert hc.mcs_subject("GET", "notifications.poll", "after_id=5", None, {"new_items": []}) is None


def test_round_marks_across_patients_are_counted_and_one_patient_is_named():
    import local_chat_rounds
    seen = []
    handler = SimpleNamespace(_audit=lambda op, kind, **fields: seen.append(fields) or True)
    assert local_chat_rounds._audit_marks(handler, [4, 4], 2) and local_chat_rounds._audit_marks(handler, [4, 9], 5)
    assert seen == [{"outcome": "ok", "patients": [4]}, {"outcome": "ok", "shown": 2, "channel": "posts=5"}]
