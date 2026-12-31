"""開いた患者や職員の条件を、画面から実際の読取経路へ渡せることを確かめる。"""
from urllib.parse import urlencode

import pytest

import homecare_api
import local_chat_homecare
from problem_candidate_testkit import Candidates
from round_testkit import Rounds


@pytest.mark.parametrize(("route", "fields"), [
    ("patient", "patient profile register visits register_focus register_entry actor"),
    ("contact-topics", "patient recipient_kind recipient_id offset separate_offset actor after thread carryover selected"),
    ("pharmacy/change-impact", "patient prescription version actor revision offset detail id"),
    ("pharmacy/change-reasons", "patient prescription version position inquiry choices actor scope"),
    ("pharmacy/change-worklist", "date scope actor owner offset visits"),
    ("pharmacy/my-interventions", "actor scope from to as_of aggregate revision filter closure offset patient detail source"),
    ("pharmacy/outcomes", "actor patient filter planned carryovers offset source id record all_records"),
    ("pharmacy/hearing-organization", "patient visit version scope actor"),
    ("pharmacy/hearing-reuse", "patient visit id operation_id impact document version confirmed_version actor scope"),
    ("pharmacy/hearings", "patient visit id purpose sources actor scope"),
    ("pharmacy/onsite-checks", "patient visit version scope actor handoff"),
    ("pharmacy/problem-candidates", "patient problem version kind key scope actor offset"),
    ("pharmacy/state-review", "patient detail history archive scope actor"),
    ("pharmacy/wishes", "patient select revision id offset scope actor"),
    ("pharmacy/wish-goals", "patient problem revision use version select scope actor"),
])
def test_review_read_arguments_allow_only_named_fields(route, fields):
    params = {field: str(index) for index, field in enumerate(fields.split(), 1)}
    assert local_chat_homecare._read_params(route, urlencode(params)) == params
    with pytest.raises(ValueError):
        local_chat_homecare._read_params(route, "not_a_field=1")
    with pytest.raises(ValueError):
        local_chat_homecare._read_params(route, "actor=1&actor=2")


def _read(db, route, fields, context):
    params = local_chat_homecare._read_params(route, urlencode(fields))
    return homecare_api.read(db, route, params, **context)


def test_first_page_and_original_pass_through_the_same_candidate_route(db):
    w = Candidates(db)
    route = "pharmacy/problem-candidates"
    fields = dict(patient=w.patient, problem=w.problem["problem_id"], version=w.problem["version"], kind="post", offset=0)
    row, = _read(db, route, fields, w._args())["items"]
    original = _read(db, route, dict(fields, key=row["key"]), w._args())
    assert original["key"] == row["key"]
    assert original["patient_id"] == w.patient


def test_filtered_rows_open_the_same_patient_and_round_through_the_page_query(db):
    w = Rounds(db)
    inquiry = w.proposal()
    w.record(inquiry, [w.outcome(inquiry)])
    route = "pharmacy/my-interventions"
    period = {"from": "2026-12-01", "to": "2026-12-10", "as_of": "2026-12-23", "actor": w.actor, "scope": "all"}
    context = w._context(None)
    first = _read(db, route, period, context)
    fields = dict(period, filter=first["items"][0]["category"], closure="", offset=0, revision=first["revision"])
    row, = _read(db, route, fields, context)["items"]
    detail = _read(db, route, dict(fields, patient=w.patient, detail=row["round_id"]), context)["detail"]
    assert detail["round_id"] == row["round_id"] and detail["patient_id"] == w.patient
