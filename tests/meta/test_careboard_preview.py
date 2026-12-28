"""Unit tests for PR preview verification, private/no-store staging, and cleanup simulation (#1470)."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from functools import cache
import importlib.util
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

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
EMPTY = {"schema": preview.LEDGER_SCHEMA, "entries": []}
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


def _pr_payload(*, number=1470, state="open", head_repo=REPO, fork=False, head_sha=HEAD,
                merge_sha=MERGE, mergeable=True, mergeable_state="clean", merged_at=None):
    return {
        "number": number,
        "state": state,
        "merged_at": merged_at,
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "merge_commit_sha": merge_sha,
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "head": {"ref": "feature/preview", "sha": head_sha,
                 "repo": {"full_name": head_repo, "fork": fork}},
    }


def _preview_cfg(number=1470, **overrides):
    worker = preview.preview_worker_name(number)
    base = {
        "worker_name": worker,
        "preview_url": f"https://pr-{number}.preview.example.invalid/",
        "workers_dev_url": f"https://{worker}.example.workers.dev/",
        "versioned_url": f"https://abc123-{worker}.example.workers.dev/",
        "aliases": [f"https://alias-{number}.preview.example.invalid/"],
        "access_enabled": True,
        "access_app_id": "access-app-synthetic-1",
        "no_additional_cost": True,
        "additional_seat_billing": False,
        "paid_tier_required": False,
        "dynamic_worker_auth": False,
    }
    base.update(overrides)
    return base


def _access_fetch(unprotected_urls=()):
    def fetch(url, headers=None):
        if url in unprotected_urls:
            return 200, {"content-type": "text/html"}, b"<html>public leak</html>"
        return 302, {"location": "https://demo-team.cloudflareaccess.com/cdn-cgi/access/login"}, b""
    return fetch


def _source(path, commit=HEAD):
    parts = fixture.site_parts()
    parts.release.update(tag="HEAD", commit=commit)
    parts.release["generator"]["commit"] = commit
    site_layout.assemble(parts, path)


@cache
def _artifact(number=1470):
    with TemporaryDirectory() as folder:
        root = Path(folder)
        _source(root / "source")
        return preview.prepare_preview_site(
            root / "source", root / "prepared", pr_number=number, head_sha=HEAD, merge_sha=MERGE, repo=REPO,
        )


def _plan(path, number=1470, **overrides):
    settings = dict(
        api=lambda _: _pr_payload(number=number), fetch=_access_fetch(), ledger_path=path, repo=REPO,
        pr_number=number, expected_head_sha=HEAD, expected_merge_sha=MERGE, approved_sha=HEAD,
        preview_cfg=_preview_cfg(number), production_settings=PROD_SETTINGS, artifact=_artifact(number),
        actor="operator", now=NOW,
    )
    return preview.plan_preview(**{**settings, **overrides})


def _cleanup(path, api, **overrides):
    settings = dict(ledger_path=path, repo=REPO, api=api, production_worker=PROD_SETTINGS["worker"], now=NOW)
    return preview.cleanup_previews(**{**settings, **overrides})


class PreviewVerificationTest(unittest.TestCase):
    def test_rejects_fork_stale_sha_conflict_and_stale_approval(self):
        cases = [
            ("pr_number_mismatch", {**_pr_payload(), "number": 1471}, {}),
            ("pr_number_mismatch", {**_pr_payload(), "number": "1470"}, {}),
            ("repo_mismatch", {**_pr_payload(), "base": {"repo": {"full_name": "other/repo"}}}, {}),
            ("invalid_base_branch", {**_pr_payload(), "base": {"ref": "other", "repo": {"full_name": REPO}}}, {}),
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
                                expected_head_sha=HEAD, preview_cfg=_preview_cfg(), artifact={},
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
                    original = EMPTY
                    preview.save_ledger(ledger, original)
                    api = Mock(side_effect=[_pr_payload(), updated])

                    def fetch(url, api=api):
                        self.assertEqual(api.call_count, 1)
                        return _access_fetch()(url)

                    with self.assertRaises(preview.PreviewStop) as ctx:
                        preview.plan_preview(
                            api=api, fetch=fetch, ledger_path=ledger, repo=REPO, pr_number=1470,
                            expected_head_sha=HEAD, expected_merge_sha=MERGE, approved_sha=HEAD,
                            preview_cfg=_preview_cfg(), production_settings=PROD_SETTINGS, artifact=_artifact(),
                            actor="owner", apply=apply,
                        )
                    self.assertEqual(ctx.exception.reason, reason)
                    self.assertEqual(api.call_count, 2)
                    self.assertEqual(preview.load_ledger(ledger), original)

    def test_access_protection_must_cover_all_surfaces_and_isolate_production(self):
        paths = tuple(p for p in _artifact()["files"] if p != "_headers")
        fetch = Mock(side_effect=_access_fetch())
        verified = preview.verify_access_protection(
            _preview_cfg(), production_settings=PROD_SETTINGS, fetch=fetch, pr_number=1470, paths=paths,
        )
        self.assertTrue(verified["protected"])
        self.assertFalse(verified["authenticated_verified"])
        self.assertEqual(verified["surfaces"], 4 * (1 + len(paths)))
        self.assertEqual({call.args[0] for call in fetch.call_args_list},
                         {origin + name for origin in verified["origins"] for name in ("", *paths)})

        # Unprotected workers.dev / versioned URL / direct file / alias all fail closed.
        for surface in (
            "https://pr-1470.preview.example.invalid/",
            "https://pr-1470.preview.example.invalid/version.json",
            "https://machisoi-demo-preview-pr-1470.example.workers.dev/",
            "https://abc123-machisoi-demo-preview-pr-1470.example.workers.dev/",
            "https://alias-1470.preview.example.invalid/",
            _preview_cfg()["aliases"][0] + next(p for p in paths if p.startswith("assets/office/")),
            _preview_cfg()["workers_dev_url"] + next(p for p in paths if p.startswith("assets/map/")),
            _preview_cfg()["versioned_url"] + next(p for p in paths if p.endswith(".wasm")),
        ):
            with self.subTest(surface=surface):
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_access_protection(
                        _preview_cfg(), production_settings=PROD_SETTINGS, pr_number=1470, paths=paths,
                        fetch=_access_fetch(unprotected_urls=(surface,)),
                    )
                self.assertEqual(ctx.exception.reason, "access_not_protected")

        # Production collision and paid/dynamic auth refusal.
        for reason, overrides in (
            ("production_isolation_violation", {"worker_name": PROD_SETTINGS["worker"]}),
            ("production_isolation_violation", {"preview_url": PROD_SETTINGS["url"]}),
            ("production_isolation_violation", {"aliases": [PROD_SETTINGS["url"]]}),
            ("invalid_preview_target", {"worker_name": preview.preview_worker_name(1471)}),
            ("invalid_preview_target", {"aliases": ["https://alias-1470.preview.example.invalid/?untrusted"]}),
            ("invalid_preview_alias", {"aliases": ["https://another-1471.preview.example.invalid/"]}),
            ("preview_inventory_incomplete", {"aliases": None}),
            ("preview_inventory_incomplete", {"workers_dev_url": ""}),
            ("preview_inventory_incomplete", {"versioned_url": ""}),
            ("invalid_workers_dev_url", {"workers_dev_url": _preview_cfg(1471)["workers_dev_url"]}),
            ("invalid_versioned_url", {"versioned_url": _preview_cfg(1471)["versioned_url"]}),
            ("access_not_protected", {"access_enabled": False}),
            ("access_not_protected", {"access_app_id": ""}),
            ("access_cost_refused", {"additional_seat_billing": True}),
            ("access_cost_refused", {"paid_tier_required": True}),
            ("access_cost_refused", {"dynamic_worker_auth": True}),
            ("access_cost_unconfirmed", {"no_additional_cost": False}),
            ("access_cost_unconfirmed", {"paid_tier_required": "false"}),
            ("access_cost_unconfirmed", {"additional_seat_billing": None}),
        ):
            with self.subTest(reason=reason, overrides=overrides):
                fetch = Mock()
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_access_protection(
                        _preview_cfg(**overrides), production_settings=PROD_SETTINGS, fetch=fetch,
                        pr_number=1470, paths=paths,
                    )
                self.assertEqual(ctx.exception.reason, reason)
                fetch.assert_not_called()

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
            reauthenticated_headers={"Cookie": "CF_Authorization=valid"},
        )
        self.assertEqual(ok["authenticated_status"], 200)
        self.assertEqual(ok["expired_status"], 401)
        self.assertEqual(ok["reauthenticated_status"], 200)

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

    def test_denied_downloads_and_relogin_must_return_the_expected_fixed_file(self):
        files = _artifact()["files"]
        names = ["index.html", "version.json"]
        names.extend(next(name for name in files if name.endswith(ext)) for ext in ("/worker.js", ".zip", ".wasm"))
        names.append(next(name for name in files if name.startswith("assets/map/")))
        for name in names:
            with self.subTest(name=name):
                body = b"synthetic fixed asset"
                mime = site_layout.media_type(name)
                headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex", "Content-Type": mime}
                accepted = (200, headers, body)
                fetch = Mock(side_effect=[accepted, (403, {}, b""), accepted])
                url = _preview_cfg()["preview_url"] + name
                options = dict(auth_headers={"session": "first"}, expired_headers={"session": "revoked"},
                               reauthenticated_headers={"session": "second"}, expected_type=mime,
                               expected_digest=site_layout.digest(body))
                result = preview.verify_authenticated_response(url, fetch=fetch, **options)
                self.assertEqual(result["expired_status"], 403)
                self.assertEqual(result["reauthenticated_status"], 200)
                self.assertEqual([call.kwargs["headers"]["session"] for call in fetch.call_args_list],
                                 ["first", "revoked", "second"])
                fetch = Mock(side_effect=[accepted, (401, {}, b""), (200, headers, b"unexpected login page")])
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_authenticated_response(url, fetch=fetch, **options)
                self.assertEqual(ctx.exception.reason, "authenticated_asset_mismatch")

        for status, location in ((200, ""), (302, "https://demo-team.cloudflareaccess.com/other"),
                                 (302, "https://demo-team.cloudflareaccess.com.example.invalid/cdn-cgi/access/login")):
            with self.subTest(status=status, location=location):
                fetch = Mock(return_value=(status, {"Location": location}, b""))
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_access_protection(_preview_cfg(), production_settings=PROD_SETTINGS, fetch=fetch,
                                                     pr_number=1470, paths=("index.html",))
                self.assertEqual(ctx.exception.reason, "access_not_protected")
                self.assertEqual(fetch.call_count, 1)

    def test_login_html_and_unexpectedly_successful_expired_download_are_rejected(self):
        url = _preview_cfg()["preview_url"] + "version.json"
        headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex", "Content-Type": "application/json"}
        for changed, reason in (
            ({"Content-Type": "text/html; charset=utf-8"}, "login_html_returned_as_asset"),
            ({"Cache-Control": "private, no-store, immutable"}, "preview_cache_immutable_forbidden"),
            ({"Cache-Control": "not-private, no-store"}, "preview_cache_not_private_no_store"),
            ({"X-Robots-Tag": "not-noindex"}, "preview_noindex_missing"),
            ({}, "expired_session_not_rejected"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.verify_authenticated_response(
                        url, fetch=Mock(return_value=(200, {**headers, **changed}, b"{}")),
                        auth_headers={"session": "first"}, expired_headers={"session": "revoked"},
                    )
                self.assertEqual(ctx.exception.reason, reason)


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

    def test_prepare_refuses_unknown_files_stale_code_and_unrelated_releases(self):
        for case, reason in (("extra", "artifact_invalid"), ("edited", "artifact_invalid"),
                             ("stale", "artifact_revision_mismatch"), ("stable", "artifact_revision_mismatch")):
            with self.subTest(case=case), TemporaryDirectory() as folder:
                source, staged = Path(folder) / "source", Path(folder) / "preview"
                if case == "stable":
                    site_layout.assemble(fixture.site_parts(), source)
                else:
                    _source(source, OTHER_SHA if case == "stale" else HEAD)
                if case == "extra":
                    (source / "extra.txt").write_text("synthetic")
                if case == "edited":
                    (source / "index.html").write_text("changed")
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.prepare_preview_site(source, staged, pr_number=1470, head_sha=HEAD, merge_sha=MERGE, repo=REPO)
                self.assertEqual(ctx.exception.reason, reason)
                self.assertFalse(staged.exists())

    def test_recorded_bytes_are_measured_and_changes_to_the_handoff_are_refused_before_probes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, staged, ledger = root / "source", root / "preview", root / "ledger.json"
            _source(source, MERGE)
            artifact = preview.prepare_preview_site(
                source, staged, pr_number=1470, head_sha=HEAD, merge_sha=MERGE, repo=REPO,
            )
            self.assertEqual(artifact["commit"], MERGE)
            self.assertEqual(artifact["generator_commit"], MERGE)
            self.assertEqual(artifact["bytes"], sum(p.stat().st_size for p in staged.rglob("*") if p.is_file()))
            self.assertNotEqual(artifact["bytes"], sum(p.stat().st_size for p in source.rglob("*") if p.is_file()))
            preview.save_ledger(ledger, EMPTY)
            for changed, reason in (
                ({"head_sha": OTHER_SHA}, "artifact_revision_mismatch"),
                ({"merge_commit_sha": OTHER_SHA}, "artifact_revision_mismatch"),
                ({"pr_number": 1471}, "artifact_revision_mismatch"),
                ({"repo": "other/example"}, "artifact_revision_mismatch"),
                ({"generator_commit": OTHER_SHA}, "artifact_revision_mismatch"),
                ({"bytes": 1}, "artifact_digest_mismatch"),
                ({"files": {"../outside": 1}}, "artifact_digest_mismatch"),
            ):
                with self.subTest(changed=changed):
                    fetch = Mock()
                    with self.assertRaises(preview.PreviewStop) as ctx:
                        _plan(ledger, artifact={**artifact, **changed}, fetch=fetch, apply=True)
                    self.assertEqual(ctx.exception.reason, reason)
                    fetch.assert_not_called()
                    self.assertEqual(preview.load_ledger(ledger), EMPTY)

    def test_plan_limits_dry_run_and_cleanup_handle_expiry_double_close_and_api_errors(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.json"
            preview.save_ledger(ledger, EMPTY)
            dry = _plan(ledger)
            self.assertEqual(dry["state"], "dry_run")
            self.assertEqual(dry["entry"]["approved_sha"], HEAD)
            self.assertEqual(dry["entry"]["merge_commit_sha"], MERGE)
            self.assertEqual(dry["entry"]["bytes"], _artifact()["bytes"])
            self.assertEqual(preview.load_ledger(ledger), EMPTY)

            for number in (1470, 1471, 1472):
                planned = _plan(ledger, number, ttl_hours=12 if number == 1470 else 48, apply=True)
                self.assertEqual(planned["state"], "planned")
                self.assertTrue(planned["local_only"])
            before = preview.load_ledger(ledger)
            with self.assertRaises(preview.PreviewStop) as ctx:
                _plan(ledger, 1473, apply=True)
            self.assertEqual(ctx.exception.reason, "preview_concurrency_limit")
            self.assertEqual(preview.load_ledger(ledger), before)

            def sweep_api(path):
                if path.endswith("/1471"):
                    raise preview.GitHubError("temporary 503")
                self.assertEqual(path, f"repos/{REPO}/pulls/1472")
                return _pr_payload(number=1472)

            swept = _cleanup(ledger, sweep_api, now=NOW + timedelta(hours=12), apply=True)
            self.assertEqual(swept["state"], "failed")
            self.assertEqual(len(swept["actions"]), 1)
            self.assertEqual(swept["actions"][0]["reason"], "expired")
            self.assertTrue(swept["actions"][0]["access_preserved"])
            self.assertEqual(len(swept["errors"]), 1)
            self.assertEqual(swept["errors"][0]["pr_number"], 1471)
            after = preview.load_ledger(ledger)
            self.assertEqual(after["entries"][0]["state"], "retired")
            self.assertEqual(after["entries"][1:], before["entries"][1:])
            api = Mock()
            second = _cleanup(ledger, api, pr_number=1470, now=NOW + timedelta(hours=14), apply=True)
            self.assertEqual(second["actions"][0]["action"], "already_retired")
            api.assert_not_called()
            self.assertEqual(preview.load_ledger(ledger), after)

    def test_limits_on_ttl_and_total_bytes_fail_closed(self):
        for reason, size, hours in (
            ("ttl_out_of_range", 1024, 0), ("ttl_out_of_range", 1024, 73),
            ("preview_size_limit", 0, 24), ("preview_size_limit", preview.MAX_PREVIEW_BYTES + 1, 24),
            ("preview_storage_limit", 10 * 1024 * 1024 + 1, 24),
        ):
            with self.subTest(reason=reason, size=size, hours=hours):
                entries = [{"state": "planned", "pr_number": n, "bytes": preview.MAX_PREVIEW_BYTES} for n in (1471, 1472)]
                with self.assertRaises(preview.PreviewStop) as ctx:
                    preview.check_limits({"entries": entries}, pr_number=1470, site_bytes=size, ttl_hours=hours)
                self.assertEqual(ctx.exception.reason, reason)

    def test_only_a_confirmed_closed_or_changed_pr_is_retired_and_the_relay_is_only_a_filter(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.json"
            preview.save_ledger(ledger, EMPTY)
            _plan(ledger, apply=True)
            _plan(ledger, 1471, apply=True)
            original = ledger.read_bytes()
            for payload, reason in (
                (_pr_payload(), None),
                (_pr_payload(state="closed"), "pr_closed"),
                (_pr_payload(state="closed", merged_at="2026-12-28T12:00:00Z"), "pr_merged"),
                (_pr_payload(head_sha=OTHER_SHA), "stale_head_sha"),
                (_pr_payload(merge_sha=OTHER_SHA), "stale_merge_sha"),
            ):
                with self.subTest(reason=reason):
                    api = Mock(return_value=payload)
                    result = _cleanup(ledger, api, pr_number=1470)
                    api.assert_called_once_with(f"repos/{REPO}/pulls/1470")
                    if reason:
                        self.assertEqual(result["actions"][0]["reason"], reason)
                        self.assertEqual(result["actions"][0]["action"], "dry_run_retire")
                    else:
                        self.assertEqual(result["actions"], [])
                    self.assertEqual(ledger.read_bytes(), original)
            for answer in (_pr_payload(number=1471, state="closed"), {}, _pr_payload(fork=True),
                           _pr_payload(merge_sha=None), _pr_payload(state="unknown")):
                with self.subTest(answer=answer):
                    bad = _cleanup(ledger, Mock(return_value=answer), pr_number=1470, apply=True)
                    self.assertEqual(bad["state"], "failed")
                    self.assertFalse(bad["actions"])
                    self.assertEqual(ledger.read_bytes(), original)

    def test_tampered_or_ambiguous_ledger_is_never_an_authority(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.json"
            preview.save_ledger(ledger, EMPTY)
            entry = _plan(ledger, apply=True)["entry"]
            bad_rows = [
                [entry, entry], [None], [{**entry, "worker_name": PROD_SETTINGS["worker"]}],
                [{**entry, "worker_name": preview.preview_worker_name(1471)}], [{**entry, "repo": "other/example"}],
                [{**entry, "preview_id": "tampered"}], [{**entry, "approved_sha": OTHER_SHA}],
                [{**entry, "merge_commit_sha": OTHER_SHA}], [{**entry, "generator_commit": OTHER_SHA}],
                [{**entry, "bytes": 1}], [{**entry, "expires_at": "2026-12-30T12:00:00Z"}],
                [{**entry, "unexpected": "must not be forwarded"}], [{**entry, "state": "retired"}],
                [{**entry, "expires_at": "2030-01-01T00:00:00Z"}], [{**entry, "bytes": -1}],
                [{**entry, "expires_at": "2026-12-28T13:00:00"}], [{**entry, "state": "other"}],
            ]
            for rows in bad_rows:
                with self.subTest(rows=rows):
                    api = Mock()
                    preview.save_ledger(ledger, {"schema": preview.LEDGER_SCHEMA, "entries": rows})
                    original = ledger.read_bytes()
                    with self.assertRaises(preview.PreviewStop):
                        _cleanup(ledger, api, pr_number=1470, apply=True)
                    api.assert_not_called()
                    self.assertEqual(ledger.read_bytes(), original)

    def test_legacy_plans_can_expire_without_forwarding_operator_metadata(self):
        with TemporaryDirectory() as folder:
            source, output = Path(folder) / "legacy.json", Path(folder) / "next.json"
            legacy = {
                "repo": REPO, "pr_number": 1470, "preview_id": "pr-1470-aaaaaaa",
                "head_sha": HEAD, "short_sha": HEAD[:7], "merge_commit_sha": MERGE, "approved_sha": HEAD,
                "created_at": "2026-12-27T12:00:00Z", "expires_at": "2026-12-28T12:00:00Z", "bytes": 1024,
                "worker_name": preview.preview_worker_name(1470), "state": "active",
                "approved_by": "operator", "preview_url": _preview_cfg()["preview_url"], "access_app_id": "synthetic",
            }
            preview.save_ledger(source, {"schema": 1, "entries": [legacy]})
            api = Mock()
            result = _cleanup(source, api, apply=True, ledger_out=output)
            self.assertEqual(result["actions"][0]["reason"], "expired")
            self.assertEqual(preview.load_ledger(source)["entries"][0], legacy)
            self.assertNotRegex(output.read_text(), r"approved_by|preview_url|access_app_id")
            self.assertEqual(_cleanup(output, api, pr_number=1470)["actions"][0]["action"], "already_retired")
            api.assert_not_called()

    def test_unreachable_access_and_expired_probe_never_advance_the_ledger(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.json"
            preview.save_ledger(ledger, EMPTY)
            with self.assertRaises(preview.PreviewStop) as ctx:
                _plan(ledger, apply=True, fetch=Mock(side_effect=OSError("synthetic failure")))
            self.assertEqual(ctx.exception.reason, "access_probe_unreachable")
            self.assertEqual(preview.load_ledger(ledger), EMPTY)
            with patch.object(preview, "_utc_now", side_effect=[NOW, NOW, NOW + timedelta(hours=24)]):
                with self.assertRaises(preview.PreviewStop) as ctx:
                    _plan(ledger, apply=True)
            self.assertEqual(ctx.exception.reason, "preview_expired")
            self.assertEqual(preview.load_ledger(ledger), EMPTY)


class PreviewHandoffTest(unittest.TestCase):
    """The real CLI with only file handoffs and in-memory GitHub and Access responses."""

    def setUp(self):
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.ledger = self.root / "input-ledger.json"
        self.output = self.root / "preview-ledger.json"
        self.policy = self.root / "input-policy.json"
        self.artifact = self.root / "input-artifact.json"
        self.api = self.enterContext(patch.object(preview, "gh_api", return_value=_pr_payload()))
        self.fetch = self.enterContext(patch.object(deploy, "_fetch", side_effect=_access_fetch()))
        self.worker = self.enterContext(patch.object(preview.cf_cli, "run", side_effect=AssertionError("live operation")))
        cfg = _preview_cfg()
        self.policy.write_text(json.dumps({k: v for k, v in cfg.items() if k in preview._POLICY_KEYS}))
        self.plan = [
            "plan", "--repo", REPO, "--pr", "1470", "--head-sha", HEAD, "--merge-sha", MERGE,
            "--approved-sha", HEAD, "--actor", "operator", "--access-enabled", "--preview-url", cfg["preview_url"],
            "--access-app-id", cfg["access_app_id"], "--artifact", self.artifact, "--policy", self.policy,
            "--ledger", self.ledger, "--ledger-out", self.output, "--apply",
        ]

    def cli(self, *args, expected=0):
        with redirect_stdout(StringIO()) as output:
            code = preview.main(list(map(str, args)))
        self.assertEqual(code, expected, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertTrue(result["local_only"])
        self.worker.assert_not_called()
        return result

    def test_prepared_measurement_plan_and_cleanup_pass_only_the_reviewed_files(self):
        _source(self.root / "source")
        record = self.cli("prepare", "--source", self.root / "source", "--output", self.root / "preview",
                          "--repo", REPO, "--pr", "1470", "--head-sha", HEAD, "--merge-sha", MERGE)
        self.api.assert_not_called()
        self.fetch.assert_not_called()
        self.artifact.write_text(json.dumps(record))
        preview.save_ledger(self.ledger, EMPTY)
        planned = self.cli(*self.plan)
        self.assertEqual(planned["entry"]["bytes"], record["bytes"])
        self.assertEqual(planned["entry"]["site_digest"], record["site_digest"])
        self.assertEqual(self.api.call_count, 2)
        self.assertEqual(self.fetch.call_count, 4 * len(record["files"]))
        self.assertEqual(preview.load_ledger(self.ledger), EMPTY)
        self.assertEqual(preview.load_ledger(self.output)["entries"], [planned["entry"]])
        self.assertNotIn("access_app_id", self.output.read_text())
        self.assertNotIn("operator", self.output.read_text())
        self.api.return_value = _pr_payload(state="closed")
        next_ledger = self.root / "retired.json"
        cleanup = ["cleanup", "--repo", REPO, "--pr", "1470", "--ledger", self.output, "--ledger-out", next_ledger]
        dry = self.cli(*cleanup)
        self.assertEqual(dry["actions"][0]["reason"], "pr_closed")
        self.assertFalse(next_ledger.exists())
        result = self.cli(*cleanup, "--apply")
        self.assertEqual(result["actions"][0]["action"], "recorded_retirement")
        self.assertEqual(preview.load_ledger(self.output)["entries"][0]["state"], "planned")
        self.assertEqual(preview.load_ledger(next_ledger)["entries"][0]["state"], "retired")
        self.api.reset_mock()
        second = self.cli("cleanup", "--repo", REPO, "--pr", "1470", "--ledger", next_ledger, "--apply")
        self.assertEqual(second["actions"][0]["action"], "already_retired")
        self.api.assert_not_called()

    def test_missing_handoffs_and_unconfirmed_cost_never_reach_the_preview_origin(self):
        self.assertEqual(self.cli(*self.plan)["reason"], "ledger_required")
        self.assertEqual(self.cli("cleanup", "--repo", REPO, "--ledger", self.ledger)["reason"], "ledger_required")
        preview.save_ledger(self.ledger, EMPTY)
        self.assertEqual(self.cli(*self.plan)["reason"], "artifact_required")
        self.artifact.write_text(json.dumps(_artifact()))
        self.assertEqual(self.cli(*self.plan, "--site-bytes", "1", expected=3)["reason"], "artifact_size_mismatch")
        self.policy.unlink()
        self.assertEqual(self.cli(*self.plan)["reason"], "policy_required")
        self.api.assert_not_called()
        self.policy.write_text("{}")
        self.assertEqual(self.cli(*self.plan)["reason"], "access_cost_unconfirmed")
        self.api.assert_not_called()
        self.fetch.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_workflow_uses_manual_ledger_input_and_exports_only_rehearsal_records(self):
        source = (ROOT / ".github/workflows/careboard-demo.yml").read_text()
        plan, cleanup = source.split("\n  preview:\n", 1)[1].split("\n  cleanup:\n", 1)
        for job in (plan, cleanup):
            self.assertIn("vars.CAREBOARD_PREVIEW_LEDGER", job)
            self.assertIn('--ledger "$RUNNER_TEMP/input-ledger.json"', job)
            self.assertIn('--ledger-out "$RUNNER_TEMP/preview-ledger.json"', job)
            self.assertIn("runner.temp }}/preview-ledger.json", job)
            self.assertNotIn("input-", job.split("uses: actions/upload-artifact@", 1)[1])
            self.assertNotRegex(job, r"secrets\.|actions: (read|write)|actions/cache|actions/download-artifact")
        self.assertIn("vars.CAREBOARD_PREVIEW_ARTIFACT", plan)
        self.assertIn("vars.CAREBOARD_PREVIEW_POLICY", plan)
        self.assertIn('--artifact "$RUNNER_TEMP/input-artifact.json"', plan)
        self.assertNotIn("--site-bytes", plan)


if __name__ == "__main__":
    unittest.main()
