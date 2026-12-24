"""Regression tests for v1.5.2 merge_gate label deletion error handling."""
from ci.auto_merge import GitHubAPIError
from ci.merge_gate import _apply_attempts


class _FakeAPI:
    def __init__(self, delete_error=None):
        self.delete_error = delete_error
        self.comments = []

    def get(self, _path):
        return {"labels": [{"name": "試行:1"}, {"name": "担当:claude"}]}

    def request(self, _method, _path):
        if self.delete_error is not None:
            raise self.delete_error

    def post(self, path, body):
        if path.endswith("/comments"):
            self.comments.append(body["body"])


def test_apply_attempts_ignores_404_label_delete_and_records_other_errors():
    ok_errors = []
    _apply_attempts(_FakeAPI(GitHubAPIError("HTTP 404: Not Found")), "o/r", 1, [{"issue": 10}], ok_errors)
    assert ok_errors == []

    fail_errors = []
    _apply_attempts(_FakeAPI(GitHubAPIError("HTTP 500: Server Error")), "o/r", 1, [{"issue": 10}], fail_errors)
    assert fail_errors and fail_errors[0]["source"] == "label delete"
