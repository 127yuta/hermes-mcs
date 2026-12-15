"""Applied receipts say what changed (fully synthetic receipts)."""
from adapters.common import text


def test_applied_text_names_the_change():
    assert text.ja({"outcome": "applied", "request_id": 7, "before": None}) == "タスク #7 を作成しました。"
    assert text.ja({"outcome": "applied", "request_id": 7, "before": {"request_id": 7}}) == "タスク #7 を更新しました。"
    assert text.ja({"outcome": "applied", "signal_key": "k"}) == "候補を却下しました。"
    assert text.ja({"outcome": "applied", "field": "summary"}) == "誤りの報告を記録しました。"
    assert text.ja({"outcome": "applied", "action": "ack"}) == "確認済みにしました。"
    assert text.ja({"outcome": "applied", "action": "ack", "withdrawn": True}) == "確認を取り消しました。"
    assert text.ja({"outcome": "applied", "action": "assign", "released": True}) == "担当を外しました。"
    # a notification receipt's uuid request_id is not a task number
    assert text.ja({"outcome": "applied", "request_id": "0b7c-uuid"}) == "反映しました。"
    assert text.ja({"applied": True}) == "反映しました。"


def test_external_handling_is_not_a_dismissal_or_a_task_edit():
    receipt = {"outcome": "applied", "signal_key": "k", "external_handling_artifact_id": 17}
    for code, label in (("phone", "電話"), ("fax", "FAX"), ("in_person", "対面"), ("other", "MCSの外")):
        assert text.ja({**receipt, "channel": code}) == f"{label}での対応を記録しました。"
    assert text.ja({**receipt, "channel": "unrecognized"}) == "MCSの外での対応を記録しました。"
    assert text.ja({**receipt, "outcome": "rejected", "error": "signal_changed"}) == text.ERR_JA["signal_changed"]
