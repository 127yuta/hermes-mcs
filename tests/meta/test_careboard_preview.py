"""Unit tests for PR preview verification, private/no-store staging, and cleanup simulation (#1470)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
try:
    from scripts.development.careboard_demo import site_layout
    from scripts.development.careboard_demo.cloudflare import deploy, preview
finally:
    sys.path.pop(0)

_FIXTURE_SPEC = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(_FIXTURE_SPEC)
_FIXTURE_SPEC.loader.exec_module(fixture)

REPO = "127yuta/machisoi"
HEAD = "a" * 40
MERGE = "b" * 40
OTHER_SHA = "c" * 40
PROD_SETTINGS = {"worker": "machisoi-demo", "url": "https://machisoi-demo.phcs.workers.dev/"}


def _pr_payload(*, state="open", head_repo=REPO, fork=False, head_sha=HEAD,
                merge_sha=MERGE, mergeable=True, mergeable_state="clean", merged_at=None):
    return {
        "number": 1470,
        "state": state,
        "merged_at": merged_at,
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "merge_commit_sha": merge_sha,
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "head": {"ref": "feature/preview", "sha": head_sha,
                 "repo": {"full_name": head_repo, "fork": fork}},
    }


def _preview_cfg(**overrides):
    base = {
        "worker_name": "machisoi-demo-preview-pr-1470",
        "preview_url": "https://pr-1470.preview.example.invalid/",
        "workers_dev_url": "https://machisoi-demo-preview-pr-1470.example.workers.dev/",
        "versioned_url": "https://abc123-machisoi-demo-preview-pr-1470.example.workers.dev/",
        "aliases": ["https://alias-1470.preview.example.invalid/"],
        "access_enabled": True,
        "access_app_id": "access-app-synthetic-1",
    }
    base.update(overrides)
    return base


def _access_fetch(unprotected_urls=()):
    def fetch(url, headers=None):
        if url in unprotected_urls:
            return 200, {"content-type": "text/html"}, b"<html>public leak</html>"
        return 302, {"location": "https://demo-team.cloudflareaccess.com/cdn-cgi/access/login"}, b""
    return fetch


class PreviewVerificationTest(unittest.TestCase):
    def test_rejects_fork_stale_sha_conflict_and_stale_approval(self):
        cases = [
            ("pr_number_mismatch", {**_pr_payload(), "number": 1471}, {}),
            ("pr_number_mismatch", {**_pr_payload(), "number": "1470"}, {}),
            ("repo_mismatch", {**_pr_payload(), "base": {"repo": {"full_name": "other/repo"}}}, {}),
            ("github_answer", {**_pr_payload(), "head": []}, {}),
            ("fork_refused", _pr_payload(head_repo="external/hermes-mcs", fork=True), {}),
            ("fork_refused", _pr_payload(fork=True), {}),
            ("fork_refused", _pr_payload(fork=None), {}),
            ("pr_not_open", _pr_payload(state="closed"), {}),
            ("pr_not_open", _pr_payload(merged_at="2026-12-28T12:00:00Z"), {}),
            ("stale_head_sha", _pr_payload(head_sha=OTHER_SHA), {}),
            ("stale_merge_sha", _pr_payload(merge_sha=OTHER_SHA), {}),
            ("stale_merge_sha", _pr_payload(merge_sha=None), {}),
            ("pr_conflict", _pr_payload(mergeable=False, mergeable_state="dirty"), {}),
            ("mergeability_unknown", _pr_payload(mergeable=None), {}),
            ("approval_stale", _pr_payload(), {"approved_sha": OTHER_SHA}),
        ]
        for reason, payload, kwargs in cases:
            with self.subTest(reason=reason):
                expected = {"expected_merge_sha": MERGE, "approved_sha": HEAD, **kwargs}
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_pr_target(lambda _: payload, REPO, 1470, HEAD, **expected)
                self.assertEqual(ctx.exception.reason, reason)

    def test_missing_or_invalid_approval_and_merge_candidate_stop_before_any_request(self):
        api, fetch = Mock(), Mock()
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.json"
            for field, reason in (("approved_sha", "invalid_approved_sha"),
                                  ("expected_merge_sha", "invalid_merge_sha")):
                for value in ("", None, HEAD[:7], 1):
                    with self.subTest(field=field, value=value):
                        inputs = {"expected_merge_sha": MERGE, "approved_sha": HEAD, field: value}
                        with self.assertRaises(preview.PreviewStop) as ctx:
                            preview.plan_preview(
                                api=api, fetch=fetch, ledger_path=ledger, repo=REPO, pr_number=1470,
                                expected_head_sha=HEAD, preview_cfg=_preview_cfg(), site_bytes=100,
                                production_settings=PROD_SETTINGS, **inputs,
                            )
                        self.assertEqual(ctx.exception.reason, reason)
            api.assert_not_called()
            fetch.assert_not_called()
            self.assertFalse(ledger.exists())

    def test_pr_is_rechecked_after_access_probes_before_returning_or_recording_a_plan(self):
        for apply in (False, True):
            for reason, updated in (
                ("stale_head_sha", _pr_payload(head_sha=OTHER_SHA)),
                ("stale_merge_sha", _pr_payload(merge_sha=OTHER_SHA)),
                ("pr_not_open", _pr_payload(state="closed")),
                ("github_unavailable", preview.GitHubError("temporary")),
            ):
                with self.subTest(apply=apply, reason=reason), TemporaryDirectory() as folder:
                    ledger = Path(folder) / "ledger.json"
                    original = {"schema": preview.LEDGER_SCHEMA, "entries": [{"pr_number": 1470, "state": "deleted"}]}
                    preview.save_ledger(ledger, original)
                    api = Mock(side_effect=[_pr_payload(), updated])

                    def fetch(url, api=api):
                        self.assertEqual(api.call_count, 1)
                        return _access_fetch()(url)

                    with self.assertRaises(preview.PreviewStop) as ctx:
                        preview.plan_preview(
                            api=api, fetch=fetch, ledger_path=ledger, repo=REPO, pr_number=1470,
                            expected_head_sha=HEAD, expected_merge_sha=MERGE, approved_sha=HEAD,
                            preview_cfg=_preview_cfg(), production_settings=PROD_SETTINGS, site_bytes=100,
                            actor="owner", apply=apply,
                        )
                    self.assertEqual(ctx.exception.reason, reason)
                    self.assertEqual(api.call_count, 2)
                    self.assertEqual(preview.load_ledger(ledger), original)

    def test_access_protection_must_cover_all_surfaces_and_isolate_production(self):
        verified = preview.verify_access_protection(
            _preview_cfg(), production_settings=PROD_SETTINGS, fetch=_access_fetch(),
        )
        self.assertTrue(verified["protected"])
        self.assertEqual(len(verified["surfaces"]), 6)

        # Unprotected workers.dev / versioned URL / direct file / alias all fail closed.
        for surface in (
            "https://pr-1470.preview.example.invalid/",
            "https://pr-1470.preview.example.invalid/version.json",
            "https://machisoi-demo-preview-pr-1470.example.workers.dev/",
            "https://abc123-machisoi-demo-preview-pr-1470.example.workers.dev/",
            "https://alias-1470.preview.example.invalid/",
        ):
            with self.subTest(surface=surface):
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_access_protection(
                        _preview_cfg(), production_settings=PROD_SETTINGS,
                        fetch=_access_fetch(unprotected_urls=(surface,)),
                    )
                self.assertEqual(ctx.exception.reason, "access_not_protected")

        # Production collision and paid/dynamic auth refusal.
        for reason, overrides in (
            ("production_isolation_violation", {"worker_name": PROD_SETTINGS["worker"]}),
            ("production_isolation_violation", {"preview_url": PROD_SETTINGS["url"]}),
            ("access_not_protected", {"access_enabled": False}),
            ("access_not_protected", {"access_app_id": ""}),
            ("access_cost_refused", {"additional_seat_billing": True}),
            ("access_cost_refused", {"dynamic_worker_auth": True}),
        ):
            with self.subTest(reason=reason, overrides=overrides):
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_access_protection(
                        _preview_cfg(**overrides), production_settings=PROD_SETTINGS, fetch=_access_fetch(),
                    )
                self.assertEqual(ctx.exception.reason, reason)

        with self.assertRaises(deploy.Stop) as ctx:
            deploy.preview_isolation_check(PROD_SETTINGS["worker"], "https://pr-1470.preview.example.invalid/")
        self.assertEqual(ctx.exception.reason, "production_isolation_violation")

    def test_authenticated_response_requires_private_no_store_and_rejects_expired_session(self):
        def fetch(url, headers=None):
            if headers and headers.get("Cookie") == "CF_Authorization=valid":
                return 200, {
                    "Cache-Control": "private, no-store",
                    "X-Robots-Tag": "noindex, nofollow",
                    "Content-Type": "application/json",
                }, b'{"ok":true}'
            return 401, {"Content-Type": "text/html"}, b"<html>login</html>"

        ok = preview.verify_authenticated_response(
            "https://pr-1470.preview.example.invalid/version.json",
            fetch=fetch,
            auth_headers={"Cookie": "CF_Authorization=valid"},
            expired_headers={"Cookie": "CF_Authorization=expired"},
        )
        self.assertEqual(ok["authenticated_status"], 200)
        self.assertEqual(ok["expired_status"], 401)

        def bad_cache(url, headers=None):
            return 200, {
                "Cache-Control": "public, max-age=31536000, immutable",
                "X-Robots-Tag": "noindex",
                "Content-Type": "application/json",
            }, b"{}"

        with self.assertRaises(preview.PreviewStop) as ctx:
            preview.verify_authenticated_response(
                "https://pr-1470.preview.example.invalid/version.json",
                fetch=bad_cache, auth_headers={"Cookie": "CF_Authorization=valid"},
            )
        self.assertEqual(ctx.exception.reason, "preview_cache_not_private_no_store")


class PreviewBuildAndCleanupTest(unittest.TestCase):
    def test_prepare_preview_site_applies_private_no_store_and_noindex_everywhere(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "public"
            staged = root / "preview"
            site_layout.assemble(fixture.site_parts(), source)
            info = preview.prepare_preview_site(source, staged, pr_number=1470, head_sha=HEAD)
            self.assertEqual(info["short_sha"], HEAD[:7])
            self.assertEqual(info["cache_control"], "private, no-store")
            headers_text = (staged / "_headers").read_text(encoding="utf-8")
            self.assertIn("Cache-Control: private, no-store", headers_text)
            self.assertIn("X-Robots-Tag: noindex, nofollow", headers_text)
            self.assertNotIn("immutable", headers_text)
            self.assertNotIn("Cache-Control: public", headers_text)
            page = (staged / "index.html").read_text(encoding="utf-8")
            self.assertIn('<meta name="robots" content="noindex, nofollow">', page)
            self.assertIn("PR #1470", page)
            self.assertIn(HEAD[:7], page)
            self.assertIn('data-preview="true"', page)

    def test_plan_limits_dry_run_and_cleanup_handle_expiry_double_close_and_api_errors(self):
        now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
        with TemporaryDirectory() as folder:
            ledger_path = Path(folder) / "ledger.json"

            # Dry-run verifies everything without mutating the ledger.
            dry = preview.plan_preview(
                api=lambda _: _pr_payload(), fetch=_access_fetch(), ledger_path=ledger_path,
                repo=REPO, pr_number=1470, expected_head_sha=HEAD, expected_merge_sha=MERGE,
                approved_sha=HEAD, preview_cfg=_preview_cfg(), production_settings=PROD_SETTINGS,
                site_bytes=1024 * 1024, actor="owner", ttl_hours=24, now=now, apply=False,
            )
            self.assertEqual(dry["state"], "dry_run")
            self.assertEqual(dry["entry"]["approved_sha"], HEAD)
            self.assertEqual(dry["entry"]["merge_commit_sha"], MERGE)
            self.assertFalse(ledger_path.exists())

            # Apply records active entry, and concurrency limit blocks a 4th active PR.
            for pr_num in (1470, 1471, 1472):
                p = _pr_payload()
                p["number"] = pr_num
                cfg = _preview_cfg(
                    worker_name=f"machisoi-demo-preview-pr-{pr_num}",
                    preview_url=f"https://pr-{pr_num}.preview.example.invalid/",
                )
                planned = preview.plan_preview(
                    api=lambda _, payload=p: payload, fetch=_access_fetch(), ledger_path=ledger_path,
                    repo=REPO, pr_number=pr_num, expected_head_sha=HEAD, preview_cfg=cfg,
                    expected_merge_sha=MERGE, approved_sha=HEAD,
                    production_settings=PROD_SETTINGS, site_bytes=1024 * 1024,
                    actor="owner", ttl_hours=12 if pr_num == 1470 else 48, now=now, apply=True,
                )
                self.assertEqual(planned["state"], "planned")

            with self.assertRaises(preview.PreviewStop) as ctx:
                preview.plan_preview(
                    api=lambda _: {**_pr_payload(), "number": 1473}, fetch=_access_fetch(), ledger_path=ledger_path,
                    repo=REPO, pr_number=1473, expected_head_sha=HEAD, expected_merge_sha=MERGE, approved_sha=HEAD,
                    preview_cfg=_preview_cfg(
                        worker_name="machisoi-demo-preview-pr-1473",
                        preview_url="https://pr-1473.preview.example.invalid/",
                    ),
                    production_settings=PROD_SETTINGS, site_bytes=1024 * 1024,
                    actor="owner", ttl_hours=24, now=now, apply=True,
                )
            self.assertEqual(ctx.exception.reason, "preview_concurrency_limit")

            # Periodic sweep at +13h: PR #1470 expired, PR #1471 API fails transiently, PR #1472 still open.
            deleted = []

            def sweep_api(path):
                if path.endswith("/1471"):
                    raise preview.GitHubError("temporary 503")
                return _pr_payload(state="open")

            swept = preview.cleanup_previews(
                ledger_path=ledger_path, repo=REPO, api=sweep_api,
                delete_worker=deleted.append, production_worker=PROD_SETTINGS["worker"],
                now=now + timedelta(hours=13), apply=True,
            )
            self.assertEqual(deleted, ["machisoi-demo-preview-pr-1470"])
            self.assertEqual(swept["actions"][0]["reason"], "expired")
            self.assertTrue(swept["actions"][0]["access_preserved"])
            self.assertEqual(len(swept["errors"]), 1)
            self.assertEqual(swept["errors"][0]["pr_number"], 1471)

            # Double-close of PR #1470 is idempotent and does not touch PR #1471 or #1472.
            second = preview.cleanup_previews(
                ledger_path=ledger_path, repo=REPO, api=sweep_api,
                delete_worker=deleted.append, production_worker=PROD_SETTINGS["worker"],
                pr_number=1470, now=now + timedelta(hours=14), apply=True,
            )
            self.assertEqual(second["state"], "cleaned")
            self.assertEqual(second["actions"][0]["action"], "already_deleted")
            self.assertEqual(deleted, ["machisoi-demo-preview-pr-1470"])

            # Production worker name in a tampered ledger is strictly refused.
            ledger = preview.load_ledger(ledger_path)
            ledger["entries"].append({
                "preview_id": "tampered", "pr_number": 9999,
                "worker_name": PROD_SETTINGS["worker"], "state": "active",
                "expires_at": "2020-01-01T00:00:00Z",
            })
            preview.save_ledger(ledger_path, ledger)
            protected = preview.cleanup_previews(
                ledger_path=ledger_path, repo=REPO, api=lambda _: _pr_payload(),
                delete_worker=deleted.append, production_worker=PROD_SETTINGS["worker"],
                pr_number=9999, now=now + timedelta(hours=14), apply=True,
            )
            self.assertEqual(protected["state"], "failed")
            self.assertEqual(protected["errors"][0]["reason"], "production_protected")
            self.assertNotIn(PROD_SETTINGS["worker"], deleted)


if __name__ == "__main__":
    unittest.main()
