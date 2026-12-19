"""A widened channel search reports the fetch state of every room it reads —
the primary room's completion record never stands in for the other room's.
Synthetic data only."""
import notify_task_views
from notify_testkit import led as led  # noqa: F401


def _channel(led, *, floor1=None, floor2=None, state1=None, state2=None, reason2=None):
    for pid, kind, floor, state, reason in (
            (1, "medical", floor1, state1, None), (2, "patient", floor2, state2, reason2)):
        led.db.execute(
            "INSERT INTO patients(project_id,patient_name,project_type,karte_id,is_archived,"
            "fetch_state,fetch_reason,history_floor) VALUES(?,?,?,?,0,?,?,?)",
            (pid, "合成 花子", kind, 777, state, reason, floor))


def _notes(led, query="残薬", **kw):
    return notify_task_views.patient_search_view(led.db, 1, query, **kw)["notes"]


def test_channel_search_labels_each_rooms_fetch_state(led):
    # The medical room completed its history; the patient room did not. One unlabeled
    # line would read the channel as fetched — each room carries its own label instead.
    _channel(led, floor1=-1, state1="complete", state2="incomplete", reason2="network_error")
    notes = _notes(led, channel_projects=(1, 2))
    coverage = [line for line in notes if "履歴取得" in line]
    assert coverage == [
        "医療者側　履歴取得: 完了記録あり",
        "患者側　履歴取得: 未完了（通信エラー）",
    ]


def test_channel_search_shares_one_line_when_both_rooms_agree(led):
    _channel(led, floor1=-1, floor2=-1, state1="complete", state2="complete")
    notes = _notes(led, channel_projects=(1, 2))
    coverage = [line for line in notes if "履歴取得" in line]
    assert coverage == ["両室とも　履歴取得: 完了記録あり"]


def test_channel_search_never_reads_the_primary_rooms_state_as_the_channels(led):
    # Regression: before the fix the note covered only the requested room, so a channel
    # search over both rooms showed 完了 while the patient room was never fetched.
    _channel(led, floor1=-1, state1="complete", state2="incomplete", reason2="network_error")
    notes = _notes(led, channel_projects=(1, 2))
    assert not any(line.startswith("履歴取得") for line in notes)
    assert any("患者側" in line and "未完了" in line for line in notes)


def test_a_single_room_search_keeps_the_unlabeled_line(led):
    _channel(led, floor1=-1, state1="complete", state2="incomplete", reason2="network_error")
    notes = _notes(led)
    coverage = [line for line in notes if "履歴取得" in line]
    assert coverage == ["履歴取得: 完了記録あり"]
