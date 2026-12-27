"""開いた患者や職員の条件を、画面から実際の読取経路へ渡せることを確かめる。"""
from urllib.parse import urlencode

import pytest

import local_chat_homecare


@pytest.mark.parametrize(("route", "fields"), [
    ("contact-topics", "patient recipient_kind recipient_id offset actor after thread carryover selected"),
    ("pharmacy/change-impact", "patient prescription version actor revision offset detail id"),
    ("pharmacy/change-reasons", "patient prescription version position inquiry choices actor scope"),
    ("pharmacy/change-worklist", "date scope actor owner offset visits"),
    ("pharmacy/my-interventions", "actor scope from to as_of aggregate revision"),
    ("pharmacy/hearing-organization", "patient visit version scope actor"),
    ("pharmacy/hearing-reuse", "patient visit id operation_id impact document version confirmed_version actor scope"),
    ("pharmacy/hearings", "patient visit id purpose sources actor scope"),
    ("pharmacy/onsite-checks", "patient visit version scope actor handoff"),
    ("pharmacy/problem-candidates", "patient problem version kind key scope actor"),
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
