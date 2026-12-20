"""Only the failing summary part can contribute a cloud validation failure."""
import pytest

import semantic_llm
import semantic_transport
from test_summary_parts import _answer, _bundle, _facts, _no_failure, _numbers


@pytest.mark.parametrize("reply", [None, "invalid JSON"], ids=["transport", "malformed"])
def test_second_part_validation_after_success(tmp_path, monkeypatch, reply):
    _no_failure(monkeypatch)
    recorded = []
    monkeypatch.setattr(semantic_transport, "record_cloud_validation_failure", recorded.append)
    monkeypatch.setattr(semantic_transport, "summary_output_cap", lambda **kw: 2048)
    sent = []
    error = {}

    def respond(prompt, max_tokens=None):
        sent.append(_numbers(prompt))
        if len(sent) == 1:
            return _answer(sent[0])
        if reply is None:
            semantic_transport._failed("timeout", {"backend": "cloud"})
        return reply

    db, bundle = _bundle(tmp_path)
    try:
        result = semantic_llm.summarize(
            respond, bundle, 1, _facts(2), {}, parts=[[0], [1]], return_reason=True, error_out=error)
    finally:
        db.close()
    assert sent == [[0], [1]]
    assert result == (None, "model")
    if reply is None:
        assert error["llm_failure"] == "timeout"
        assert recorded == []
    else:
        assert "llm_failure" not in error
        assert error["code"] == "json_object_invalid"
        assert recorded == ["json_object_invalid"]
