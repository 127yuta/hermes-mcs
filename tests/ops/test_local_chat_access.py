"""Synthetic checks for what a care-board read leaves in the access record: patients, or a range and count."""
import pytest

import access_log
import local_chat_access as access
import local_chat_homecare as hc
import mcs_compliance


@pytest.mark.parametrize("kind,query,channel", [
    ("board", None, "scope=all"),
    ("followups", "scope=facility:3&kinds=urgent,task&cursor=abc", "scope=facility:3;kinds=urgent,task;next_page"),
    ("patients", "filter=waiting,mine&station=%E5%90%88%E6%88%90", "scope=all;filter=waiting,mine;station"),
    ("homecare.messages", "actor=1&channel=%E5%90%88%E6%88%90&before=9", "scope=all;next_page"),
    ("homecare.tasks", "view=%E5%90%88%E6%88%90&scope=mine", "scope=mine;view=other"),
])
def test_a_cross_patient_screen_leaves_its_range_and_count(kind, query, channel):
    assert access.fields(kind, query, None, [4, 9, 4]) == {"project_id": None, "shown": 2, "channel": channel}


@pytest.mark.parametrize("kind,query", [
    ("timeline", "project=4"), ("search-all", "q=x"), ("chats", "project=4"), ("board", "scope=person:7"),
    ("homecare.tasks", "patient=7"), ("homecare.patient", "patient=7"), ("homecare.link.bulk", None),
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


def test_a_notification_poll_without_new_items_leaves_no_record():
    assert hc.mcs_subject("GET", "notifications.poll", "after_id=5", None, {"new_items": []}) is None
