"""#2084 処方入力・監査の状態対応の検証。合成の読取行だけを使う。"""
import prescription_input_status as ps


def test_statuses_map_from_existing_reads():
    assert ps.status_of({}) == "input_pending"
    assert ps.status_of({"entered": True}) == "entered_unordered"
    assert ps.status_of({"entered": True, "ordered": True}) == "audit_pending"
    assert ps.status_of({"entered": True, "ordered": True, "returned": True}) == "returned"
    assert ps.status_of({"instruction_confirmed": True}) == "prepared"
    assert ps.status_of({"instruction_confirmed": True, "dispensing": False}) == "dispensing_unneeded"


def test_only_current_version_rows_are_mapped():
    rows = [
        {"receipt_id": "r1", "version": "v1", "current": False},
        {"receipt_id": "r1", "version": "v2", "current": True, "entered": True},
    ]
    out = ps.map_statuses(rows)
    assert list(out) == [("r1", "v2")] and out[("r1", "v2")] == "entered_unordered"


def test_shortest_return_targets():
    assert ps.return_target("input_pending") == "receipt"       # 未入力は受取へ
    assert ps.return_target("entered_unordered") == "prescription"  # 未指図は処方へ
    assert ps.return_target("returned") == "instruction"        # 再監査は指図へ


def test_confirmed_instruction_never_returns_to_incomplete():
    assert ps.demote_confirmed("prepared") is False
    assert ps.demote_confirmed("dispensing_unneeded") is False
    assert ps.demote_confirmed("entered_unordered") is True  # 未完のものは戻れる


def test_one_instruction_does_not_complete_the_whole_visit():
    statuses = {("r1", "v1"): "prepared", ("r2", "v1"): "input_pending"}
    assert ps.visit_complete(statuses) is False
    assert ps.visit_complete({("r1", "v1"): "prepared"}) is True
    assert ps.visit_complete({}) is False  # 受取なしは完了にしない


def test_context_view_drops_reference_without_authorization():
    assert ps.context_view("prepared", authorized=True)["reference"] == "status:prepared"
    assert ps.context_view("prepared", authorized=False)["reference"] is None  # 権限外0
