"""Pure in-memory unit tests for GitHub API rate-limit deferral across CI controllers (#1358)."""
from __future__ import annotations

from copy import deepcopy
from email.message import Message
from io import BytesIO
import io
import json
import os
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ci import auto_merge, merge_gate, pr_branch_sync, rate_limit
from ci.agent_control import REQUIRED_JOBS

REPO = "owner/repo"
ROOT = f"/repos/{REPO}/"
SHA1 = "1" * 40
SHA2 = "2" * 40


def _pr(number: int, sha: str = SHA1) -> dict:
    return {
        "number": number,
        "node_id": f"PR_{number}",
        "state": "open",
        "draft": False,
        "body": f"Fixes #{number}",
        "labels": [{"name": pr_branch_sync.SYNC_PRIORITY_LABEL}],
        "head": {"sha": sha, "ref": f"agent/test-{number}", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "user": {"login": "author"},
    }


class RateLimitHelperTest(unittest.TestCase):
    def test_detects_primary_secondary_429_and_headers(self):
        headers_zero = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000000"}
        headers_retry = {"Retry-After": "60"}
        self.assertTrue(rate_limit.is_rate_limit_error("HTTP 403: API rate limit exceeded for installation"))
        self.assertTrue(rate_limit.is_rate_limit_error("You have exceeded a secondary rate limit"))
        self.assertTrue(rate_limit.is_rate_limit_error("GitHub REST GET x: HTTP 429: too many requests"))
        self.assertTrue(rate_limit.is_rate_limit_error("forbidden", status=403, headers=headers_zero))
        self.assertTrue(rate_limit.is_rate_limit_error("forbidden", status=403, headers=headers_retry))
        self.assertFalse(rate_limit.is_rate_limit_error("HTTP 403: Resource not accessible by integration"))
        self.assertFalse(rate_limit.is_rate_limit_error("HTTP 404: Not Found"))

    def test_remaining_threshold_triggers_deferral_at_or_below_floor(self):
        deferred = rate_limit.check_remaining_quota(10, threshold=50, reset_at=1800000123)
        self.assertIsInstance(deferred, rate_limit.RateLimitDeferred)
        self.assertEqual(deferred.remaining, 10)
        self.assertEqual(deferred.reset_at, 1800000123)
        self.assertIsNone(rate_limit.check_remaining_quota(51, threshold=50))
        self.assertEqual(rate_limit.parse_rate_limit_payload(
            {"resources": {"core": {"remaining": 12, "reset": 1800000999}}}
        ), (12, 1800000999))


class GitHubAPIRateLimitTest(unittest.TestCase):
    def test_http_403_rate_limit_raises_github_rate_limit_error(self):
        api = auto_merge.GitHubAPI("token", REPO, min_remaining=25)
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = "1800000500"
        error = HTTPError(
            "https://api.github.com/repos/owner/repo/pulls",
            403,
            "Forbidden",
            headers,
            BytesIO(b'{"message":"API rate limit exceeded for installation"}'),
        )
        with patch.object(api.opener, "open", side_effect=error):
            with self.assertRaises(auto_merge.GitHubRateLimitError) as ctx:
                api.get(_repo_path := f"/repos/{REPO}/pulls")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.remaining, 0)
        self.assertEqual(api.rate_limit_remaining, 0)
        self.assertTrue(rate_limit.is_rate_limit_error(ctx.exception))
        # Subsequent requests immediately defer without invoking opener again.
        with patch.object(api.opener, "open", side_effect=AssertionError("must not call network")):
            with self.assertRaises(auto_merge.GitHubRateLimitError):
                api.get(_repo_path)

    def test_low_remaining_header_from_200_defers_next_request(self):
        api = auto_merge.GitHubAPI("token", REPO, min_remaining=50)
        headers = Message()
        headers["X-RateLimit-Remaining"] = "12"
        headers["X-RateLimit-Reset"] = "1800000600"

        class FakeResponse:
            def __init__(self):
                self.headers = headers

            def read(self):
                return b"[]"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch.object(api.opener, "open", return_value=FakeResponse()):
            self.assertEqual(api.get(f"/repos/{REPO}/pulls"), [])
        self.assertEqual(api.rate_limit_remaining, 12)
        with patch.object(api.opener, "open", side_effect=AssertionError("must not call network")):
            with self.assertRaises(auto_merge.GitHubRateLimitError):
                api.get(f"/repos/{REPO}/pulls/1")


class MergeGateDeferralTest(unittest.TestCase):
    class StubGateAPI:
        def __init__(self, prs, *, fail_on=None, remaining=None):
            self.prs = prs
            self.fail_on = fail_on or {}
            self.rate_limit_remaining = remaining
            self.rate_limit_reset = 1800000700 if remaining is not None else None
            self.calls = []

        def get(self, path):
            self.calls.append(("GET", path))
            if ("GET", path) in self.fail_on:
                raise self.fail_on[("GET", path)]
            number = int(path.rsplit("/", 1)[1])
            return deepcopy(next(p for p in self.prs if p["number"] == number))

        def list(self, path, key=None):
            self.calls.append(("LIST", path))
            if ("LIST", path) in self.fail_on:
                raise self.fail_on[("LIST", path)]
            if "pulls?state=open" in path:
                return deepcopy(self.prs)
            if path.endswith("/check-runs"):
                sha = path.split("/commits/", 1)[1].split("/", 1)[0]
                return [{"name": n, "head_sha": sha, "status": "completed", "conclusion": "success",
                         "app": {"slug": "github-actions"}} for n in REQUIRED_JOBS]
            if path.endswith("/files"):
                return [{"filename": "docs/test.md"}]
            return []

        def post(self, path, body):
            self.calls.append(("POST", path))
            if ("POST", path) in self.fail_on:
                raise self.fail_on[("POST", path)]
            return {}

    def test_403_rate_limit_defers_cleanly_without_crashing_or_recording_fatal_error(self):
        err = auto_merge.GitHubAPIError("GitHub REST GET pulls/1: HTTP 403: API rate limit exceeded for installation")
        api = self.StubGateAPI([_pr(1, SHA1), _pr(2, SHA2)], fail_on={("GET", ROOT + "pulls/1"): err})
        result = merge_gate.publish_gates(api, REPO, "main", automation_enabled=True)
        self.assertEqual(result["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertTrue(result["deferred"])
        self.assertEqual(result["errors"], [])
        self.assertFalse(any("pulls/2" in path for _, path in api.calls))

    def test_low_remaining_quota_defers_before_any_call_and_exits_zero(self):
        api = self.StubGateAPI([_pr(1, SHA1)], remaining=5)
        env = {
            "GH_TOKEN": "fixture", "GH_REPO": REPO, "DEFAULT_BRANCH": "main",
            "AUTOMATION": "true", "EVENT": "schedule",
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.dict(os.environ, env, clear=False),
              patch.object(merge_gate, "GitHubAPI", return_value=api),
              patch("sys.stdout", stdout), patch("sys.stderr", stderr)):
            code = merge_gate.main()
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertIn("rate_limit_deferred", stderr.getvalue())


class AutoMergeDeferralTest(unittest.TestCase):
    def test_run_controller_defers_on_secondary_rate_limit(self):
        class StubAPI:
            def __init__(self):
                self.calls = 0

            def list(self, path, key=None):
                self.calls += 1
                raise auto_merge.GitHubAPIError("HTTP 403: You have exceeded a secondary rate limit")

        api = StubAPI()
        result = auto_merge.run_controller(
            api, REPO, "main", automation_enabled=True, auto_merge_enabled=True,
        )
        self.assertEqual(result["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertTrue(result["deferred"])
        self.assertEqual(api.calls, 1)

    def test_main_exits_zero_and_logs_deferral_when_quota_exhausted(self):
        class QuotaLowAPI:
            rate_limit_remaining = 3
            rate_limit_reset = 1800000900

            def list(self, *args, **kwargs):
                raise AssertionError("must not call API when below threshold")

        env = {
            "GITHUB_TOKEN": "fixture", "GITHUB_REPOSITORY": REPO, "DEFAULT_BRANCH": "main",
            "AUTOMATION_ENABLED": "true", "AUTO_MERGE_ENABLED": "true",
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.dict(os.environ, env, clear=False),
              patch.object(auto_merge, "GitHubAPI", return_value=QuotaLowAPI()),
              patch("sys.stdout", stdout), patch("sys.stderr", stderr)):
            code = auto_merge.main(["--withdraw-inherited"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertIn("rate_limit_deferred", stderr.getvalue())


class PrBranchSyncDeferralTest(unittest.TestCase):
    def test_gh_api_maps_403_rate_limit_to_rate_limit_error(self):
        proc = subprocess.CompletedProcess(
            ["gh", "api"], 1,
            stdout='{"message":"API rate limit exceeded for installation"}',
            stderr="gh: API rate limit exceeded (HTTP 403)",
        )
        with patch.object(pr_branch_sync.subprocess, "run", return_value=proc):
            with self.assertRaises(pr_branch_sync.GitHubRateLimitError):
                pr_branch_sync.gh_api(f"repos/{REPO}/pulls")

    def test_sync_cancel_only_defers_cleanly_on_rate_limit(self):
        calls = []

        def fake_api(*args):
            calls.append(args)
            raise pr_branch_sync.GitHubRateLimitError("API rate limit exceeded for installation", status=403)

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = pr_branch_sync.Sync(REPO, "main", api=fake_api, sleep=lambda _: None).run(cancel_only=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertIn("rate_limit_deferred", stderr.getvalue())

    def test_sync_defers_when_rate_limit_remaining_is_below_threshold(self):
        class LowQuotaAPI:
            rate_limit_remaining = 10
            rate_limit_reset = 1800001000

            def __call__(self, *args):
                raise AssertionError("must not call API when below threshold")

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = pr_branch_sync.Sync(REPO, "main", api=LowQuotaAPI(), sleep=lambda _: None).run()
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["state"], rate_limit.RATE_LIMIT_DEFERRED)
        self.assertIn("rate_limit_deferred", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
