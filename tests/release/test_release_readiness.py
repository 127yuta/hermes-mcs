"""End-to-end decisions using synthetic evidence, private temporary files, and no network or application."""
from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "scripts/development"), *sys.path]):
    import release_readiness as ready
    import release_readiness_inventory as inventory
    import release_readiness_policy as policy
    import release_readiness_state as state

OLD, NEW, FINAL = ("1" * 40, "2" * 40, "3" * 40)
PINS = dict(zip(inventory.PINS, (OLD, OLD, NEW, NEW, FINAL, FINAL, None), strict=True))
FIXED = datetime(2030, 1, 1, tzinfo=UTC)
VERSION = "1.5.3"


def plan(mode="prepare", **overrides):
    defaults = dict(changelog_exists=False, official=True, price_days=22)
    return policy.plan(mode, VERSION, **(defaults | overrides))


def passed(**fields):
    return {"kind": "measured", "result": "passed", "sha": NEW, "ref": "run:7",
            "run_id": 7, "attempt": 1, **fields}


def snapshot():
    return {"version": VERSION, "mode": "prepare", "updated_at": FIXED.isoformat(timespec="seconds"),
            "inventory": {}, "pins": PINS, "acceptance": {"TECHNICAL_ACCEPTED": False},
            "next": ["verify"], "blockers": ["unverified"], "approvals": {}, "operations": {},
            "production": {"after_update": {}}, "publication": {}, "evidence": {"checks": {}}}


class PolicyTest(unittest.TestCase):
    def test_audit_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "private"
            args = ["--state-root", str(root), "record", "--mode", "audit", "--version", VERSION,
                    "--candidate-sha", NEW, "--revision", "0"]
            with self.assertRaisesRegex(ValueError, "read_only_mode"):
                ready.command(args)
            self.assertFalse(root.exists())
            self.assertFalse(plan("audit")["can_record"])

    def test_existing_notes(self):
        result = ready.assess(ROOT, VERSION, NEW, {}, mode="notes", online=True)
        self.assertEqual(result["next"], ["review_existing_notes"])
        self.assertFalse(plan("notes")["new_release"])

    def test_exception_does_not_propagate(self):
        self.assertFalse(plan(exception_version="1.5.2")["reuse_version_exception"])
        self.assertFalse(plan(exception_version=VERSION)["reuse_version_exception"])
        self.assertTrue(policy.plan("prepare", "1.5.2", changelog_exists=False, official=True,
                                    price_days=22, exception_version="1.5.2")["reuse_version_exception"])

    def test_existing_changelog(self):
        self.assertFalse(plan(changelog_exists=True)["can_build"])
        self.assertFalse(plan("supplement")["can_build"])
        self.assertFalse(plan(changelog_exists=None)["can_build"])

    def test_official_unconfirmed(self):
        for unknown in (False, None, 1, "true"):
            self.assertFalse(plan(official=unknown)["drug_confirmed"])

    def test_cloud_price_boundary(self):
        self.assertFalse(plan(price_days=21)["price_current"])
        self.assertTrue(plan(price_days=22)["price_current"])

    def test_runner_shortage_never_enables_local_pytest(self):
        for mode in policy.MODES:
            self.assertFalse(plan(mode)["production_pytest"])
        rows, blockers = policy.checks({"macos": {"result": "unrun"}}, NEW, {"macos"})
        self.assertEqual(rows["macos"], {"result": "unrun"})
        self.assertEqual(blockers, ["check_macos_unrun"])

    def test_technical_recheck(self):
        facts = {"macos": passed(kind="rerun", previous_run_id=7, previous_attempt=1, attempt=2),
                 "lint-test": passed(sha=OLD, kind="reused", reuse_review="review:8")}
        observed, blockers = policy.checks(facts, NEW, set(facts))
        self.assertFalse(blockers)
        self.assertEqual(observed["lint-test"]["sha"], OLD)
        self.assertEqual(observed["macos"]["previous_attempt"], 1)
        for key, field in (("macos", "attempt"), ("lint-test", "reuse_review")):
            row = facts[key].copy()
            del row[field]
            with self.assertRaises(ValueError):
                policy.checks({key: row}, NEW, {key})

    def test_tag_ci_missing(self):
        publication = {"publish_eligible": False, "github_verified": False, "publication_verified": False}
        result = policy.decide(technical=True, production=True, final=FINAL, publication=publication)
        self.assertTrue(result["TECHNICAL_ACCEPTED"])
        self.assertFalse(result["PUBLISH_ELIGIBLE"])
        self.assertFalse(result["PUBLICATION_VERIFIED"])

    def test_publication_proofs_and_eligibility_cannot_cross_routes(self):
        for dedicated in (True, False):
            with self.subTest(install_only=dedicated):
                # Only the other route has positive evidence.
                publication = {"install_only": dedicated, "github_verified": True,
                               "publish_eligible": dedicated, "publication_verified": dedicated,
                               "reinstall_eligible": not dedicated, "reinstall_verified": not dedicated}
                result = policy.decide(technical=True, production=True, final=FINAL, publication=publication)
                self.assertFalse(result["PUBLISH_ELIGIBLE"] or result["MAC_REINSTALL_ELIGIBLE"])
                self.assertFalse(result["PUBLICATION_VERIFIED"] or result["REINSTALL_VERIFIED"])

    def test_older_results_without_blockers_keep_distinct_follow_up_steps(self):
        pins = dict(PINS, published_sha=FINAL)
        for publication, expected in (
            ({"refs": {"install_receipt": {}}}, ["verify_install_release"]),
            ({"reinstall_eligible": True}, ["verify_install_release"]),
            ({"refs": {}, "demo_verified": True, "manual_verified": True}, ["verify_release_and_registration"]),
        ):
            with self.subTest(publication=publication):
                result = policy.decide(technical=True, production=True, final=FINAL, publication=publication)
                self.assertEqual(policy.next_steps("operate", result, pins, {}, {}, prepared=True,
                                                   publication=publication), expected)
        legacy = {"TECHNICAL_ACCEPTED": True, "PRODUCTION_VERIFIED": True, "MAC_REINSTALL_ELIGIBLE": True}
        self.assertEqual(policy.next_steps("operate", legacy, pins, {}, {}, prepared=True, publication={}),
                         ["verify_install_release"])

    def test_production_only(self):
        accepted = {"TECHNICAL_ACCEPTED": True, "PRODUCTION_VERIFIED": True}
        allowed = policy.permissions({"production": {"sha": FINAL, "ref": "issue:1"}}, PINS)
        steps = policy.next_steps("operate", accepted, PINS, allowed, {},
                                  prepared=True, publication={"refs": {}, "blockers": []})
        self.assertEqual(steps, ["confirm_tag_scope"])

    def test_each_approval_is_bound_to_its_intended_commit(self):
        tag = {"tag": {"ref": "issue:1", "sha": FINAL}}
        self.assertEqual(policy.permissions(tag, PINS), tag)
        for stale in ({"tag": "issue:1"}, {"tag": {"ref": "issue:1", "sha": NEW}}):
            with self.assertRaisesRegex(ValueError, "invalid_approval_target"):
                policy.permissions(stale, PINS)
        accepted = {"TECHNICAL_ACCEPTED": True, "PRODUCTION_VERIFIED": True}
        for code in ("immutable_setting_unconfirmed", "publisher_config", "publisher_inputs"):
            self.assertEqual(policy.next_steps("operate", accepted, PINS, tag, {}, prepared=True,
                                               publication={"refs": {}, "blockers": [code]}),
                             ["check_publisher_settings"])

    def test_confirmed_restore_requires_fresh_application_and_fresh_observations(self):
        applied = {"production": {"sha": NEW, "ref": "receipt:1", "status": "verified"}}
        undo = {"restore": {"sha": OLD, "ref": "receipt:2", "status": "verified"}}
        log = policy.operations(undo, applied, PINS)
        facts = {"production_at": 1200,
                 "recovery": dict(method="D", phase="after_update", loss_scope="bounded", backup_at=1180,
                                  production_before_sha=OLD, target_sha=NEW, update_started_at=1170,
                                  max_rpo_seconds=300, restorable=True, foreign_keys_ok=True, post_update_inputs=5,
                                  inputs_preserved=True, reintegration_verified=True, external_sends=0)}
        checks = {key: passed() for key in policy.LIVE}
        window = {"ok": True, "blockers": [], "before_end_at": 1100, "after_end_at": 1300, "window_seconds": 100}
        with patch.object(ready, "_health", side_effect=[window, {"ok": False}] * 3):
            self.assertFalse(ready._production(facts, PINS, NEW, checks, FIXED)["blockers"])
            record = ready._production(facts, PINS, NEW, checks, FIXED, log=log)
            self.assertTrue({"restore_inputs_present", "restore_approval_missing", "production_restored"}
                            <= set(record["blockers"]))
            self.assertEqual(policy.operations(applied, log, PINS), log)
            fresh = {"production": dict(applied["production"], ref="receipt:3")}
            self.assertEqual(policy.operations(fresh, log, PINS), fresh)
            with self.assertRaisesRegex(ValueError, "reapplication_unverified"):
                ready._production(facts, PINS, NEW, checks, FIXED, log=fresh, prior={"production": record})

    def test_unknown_write(self):
        writing = {"publish": {"sha": FINAL, "status": "unknown", "ref": "release:9"}}
        log = policy.operations(writing, {}, PINS)
        self.assertEqual(policy.next_steps("operate", {}, PINS, {}, log, prepared=True, publication={}),
                         ["reconcile_publish"])
        with self.assertRaisesRegex(ValueError, "previous_target"):
            policy.operations({"publish": dict(writing["publish"], sha=NEW)}, log, PINS)
        self.assertEqual(policy.operations({}, log, PINS), log)
        start = {"publish": dict(writing["publish"], status="in_progress")}
        with self.assertRaisesRegex(ValueError, "reconcile_previous_operation"):
            policy.operations(start, log, PINS)
        absent = policy.operations({"publish": dict(writing["publish"], status="absent")}, log, PINS)
        self.assertEqual(policy.operations(start, absent, PINS), start)

    def test_no_replay(self):
        done = {"tag": {"sha": FINAL, "status": "verified", "ref": "run:1"}}
        self.assertEqual(policy.operations(done, done, PINS), done)
        self.assertEqual(policy.operations({}, done, PINS), done)
        with self.assertRaisesRegex(ValueError, "already_verified"):
            policy.operations({"tag": dict(done["tag"], status="in_progress")}, done, PINS)

    def test_wrong_review_and_free_text(self):
        for review in (passed(), passed(different_thread=True), passed(different_model=True),
                       passed(different_thread=True, different_model=True, reviewer="private text"),
                       passed(sha=OLD, kind="reused", reuse_review="review:1")):
            with self.assertRaises(ValueError):
                policy.checks({"independent_review": review}, NEW, {"independent_review"})
        for invalid in ({"merge": "private text"}, {"invalid": "issue:2"}):
            with self.assertRaises(ValueError):
                policy.permissions(invalid)


class SupplementTest(unittest.TestCase):
    """Two PRs for one unpublished version, with separate approvals and receipts."""

    base, first, candidate, merged, release = (c * 40 for c in "45678")
    tag = "git/ref/tags/v" + VERSION

    def setUp(self):
        self.responses = {
            "tags?per_page=100&page=1": [{"name": "v1.5.2", "commit": {"sha": OLD}}],
            "releases/tags/v1.5.2": {"id": 1, "tag_name": "v1.5.2", "draft": False, "prerelease": False},
            "git/ref/tags/v1.5.2": {"ref": "refs/tags/v1.5.2", "object": {"type": "commit", "sha": OLD}},
            "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.base}},
            self.tag: None,
        }
        self.prior_commit = FINAL
        self.parents = (self.first, self.candidate)
        self.history = {(NEW, FINAL), (FINAL, self.base), (self.base, self.first),
                        (self.base, self.candidate), (self.candidate, self.merged), (self.merged, self.release)}
        capture = partial(ready.github.capture, read=lambda path, **_: self.responses.get(path))
        self.enterContext(patch.object(ready.github, "capture", side_effect=capture))
        self.enterContext(patch.object(ready.git, "_run", side_effect=self.git_read))
        self.enterContext(patch.object(ready.git, "files", return_value=set()))
        self.enterContext(patch.object(ready.git, "blob", return_value=b"## [1.5.3]\n"))
        self.enterContext(patch.object(ready, "inventory", side_effect=lambda *_: {"blockers": [], "comparisons": {}}))
        self.enterContext(patch.object(ready, "check_migrations", return_value={"blockers": []}))
        original = self.facts(NEW, FINAL, self.base)
        original["operations"]["production"] = {"status": "verified", "sha": self.base, "ref": "receipt:1"}
        self.prior = ready.assess(ROOT, VERSION, NEW, original, mode="operate", online=True, now=FIXED)
        self.responses["git/ref/heads/main"]["object"]["sha"] = self.release
        self.current = self.facts(self.candidate, self.merged, self.release)

    def git_read(self, repo, *args, **options):
        if args == ("rev-parse", "--verify", "refs/tags/v1.5.2^{commit}"):
            return OLD.encode()
        if args == ("rev-parse", "--verify", FINAL + "^{commit}"):
            return self.prior_commit.encode()
        if args == ("cat-file", "commit", self.merged):
            return ("".join(f"parent {p}\n" for p in self.parents) + "\nparent " + OLD).encode()
        if args[:2] == ("merge-base", "--is-ancestor"):
            return b"" if args[2] == args[3] or args[2:] in self.history else None
        self.fail("unexpected Git command")

    @staticmethod
    def facts(candidate, merged, release):
        return {"pins": {"merged_sha": merged, "release_sha": release},
                "approvals": {"merge": {"sha": candidate, "ref": "issue:1"}},
                "operations": {"merge": {"status": "verified", "sha": merged, "ref": "commit:" + merged}}}

    def assess(self, *, mode="supplement", online=True):
        return ready.assess(ROOT, VERSION, self.candidate, self.current, mode=mode, online=online,
                            previous_tag="v1.5.2", prior=self.prior, now=FIXED)

    def test_records_distinct_verified_merge_preserving_history_and_other_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / VERSION
            folder.mkdir(mode=0o700)
            self.prior = state.save(folder, self.prior, 0)
            result = state.save(folder, self.assess(), 1)
            self.assertEqual(state.archived(folder, 1), self.prior)
            self.assertEqual(result["previous_checksum"], self.prior["checksum"])
            self.assertEqual(result["operations"], self.prior["operations"] | self.current["operations"])
            self.assertEqual(result["approvals"], self.current["approvals"])
            self.assertIn("production_target", result["blockers"])
            self.assertIn("check_main_sync_unrun", result["blockers"])
            self.assertFalse(any(result["acceptance"].values()))
            self.prior = result
            self.assertEqual(self.assess()["operations"], result["operations"])
            self.current["operations"]["merge"]["ref"] = "receipt:3"
            with self.assertRaisesRegex(ValueError, "operation_already_verified"):
                self.assess()

    def test_prior_receipt_keeps_its_reference_and_requires_the_exact_commit(self):
        self.prior["operations"]["merge"]["ref"] = "receipt:17"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / VERSION
            folder.mkdir(mode=0o700)
            self.prior = state.save(folder, self.prior, 0)
            result = state.save(folder, self.assess(), 1)
            self.assertEqual(state.archived(folder, 1)["operations"]["merge"]["ref"], "receipt:17")
            self.assertEqual(result["operations"]["merge"], self.current["operations"]["merge"])
            self.assertEqual(result["previous_checksum"], self.prior["checksum"])
        self.prior_commit = OLD
        with self.assertRaisesRegex(ValueError, "not_a_commit"):
            self.assess()
        self.prior_commit = FINAL
        for ref in ("receipt:0", "receipt:", "commit:" + OLD, "unverified"):
            with (self.subTest(ref=ref), patch.dict(self.prior["operations"]["merge"], ref=ref),
                  self.assertRaises(ValueError)):
                self.assess()
        with patch.dict(self.current["operations"]["merge"], ref="receipt:18"), self.assertRaises(ValueError):
            self.assess()

    def test_allows_merge_at_main_tip_without_an_extra_sync_commit(self):
        self.parents = (self.base, self.candidate)
        self.responses["git/ref/heads/main"]["object"]["sha"] = self.merged
        self.current["pins"]["release_sha"] = self.merged
        self.assertEqual(self.assess()["operations"]["merge"]["sha"], self.merged)

    def test_requires_online_supplement_and_both_tag_observations(self):
        for options in ({"mode": "operate"}, {"mode": "prepare"}, {"mode": "audit"}, {"online": False}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "operation_already_verified"):
                self.assess(**options)
        for target, field, value in (
            (self.prior["inventory"], "online", False), (self.prior["publication"], "tag_exists", True),
            (self.prior["publication"], "tag_exists", None), (self.responses, self.tag, {}),
            (self.responses, self.tag, {"object": {"type": "commit", "sha": self.release}}),
            (self.responses["git/ref/heads/main"]["object"], "sha", self.merged),
        ):
            with self.subTest(field=field, value=value), patch.dict(target, {field: value}), self.assertRaises(ValueError):
                self.assess()
        missed = self.prior["inventory"]["previous"], None, {"github": {"git/ref/tags/v1.5.2": None}}
        with patch.object(ready.github, "capture", return_value=missed), self.assertRaisesRegex(
                ValueError, "operation_already_verified"):
            self.assess()

    def test_requires_approved_consistent_receipts_and_no_uncertain_operations(self):
        for record in (self.prior, self.current):
            for target, field, value in (
                (record, "approvals", {}), (record["approvals"]["merge"], "sha", OLD),
                (record["operations"]["merge"], "ref", "commit:" + OLD),
                (record["operations"]["merge"], "sha", OLD), (record["pins"], "release_sha", None),
                (record["operations"], "tag", {"sha": self.release, "status": "verified", "ref": "receipt:3"}),
                (record["operations"], "demo", {"sha": self.release, "status": "unknown", "ref": "receipt:4"}),
                (record["operations"], "demo", {"sha": self.release, "status": "in_progress", "ref": "receipt:5"}),
            ):
                with (self.subTest(prior=record is self.prior, field=field, value=value),
                      patch.dict(target, {field: value}), self.assertRaises(ValueError)):
                    self.assess()
        for status in ("unknown", "in_progress", "absent"):
            with patch.dict(self.current["operations"]["merge"], status=status), self.assertRaises(ValueError):
                self.assess()
        for previous in ({}, self.prior["operations"]):
            with patch.dict(self.current, operations=previous), self.assertRaises(ValueError):
                self.assess()
        for status in ("unknown", "in_progress"):
            with (patch.dict(self.prior["operations"]["merge"], status=status),
                  self.assertRaisesRegex(ValueError, "reconcile_previous_target")):
                self.assess()

    def test_requires_the_new_pr_head_and_continuous_history_on_both_sides(self):
        for parents in ((), (self.candidate,), (self.first, self.candidate, OLD),
                        (self.candidate, self.first), (self.first, NEW)):
            with self.subTest(parents=parents), patch.object(self, "parents", parents), self.assertRaises(ValueError):
                self.assess()
        for link in self.history:
            with (self.subTest(missing=link), patch.object(self, "history", self.history - {link}),
                  self.assertRaises(ValueError)):
                self.assess()
        self.history.add((self.candidate, self.first))
        with self.assertRaisesRegex(ValueError, "operation_already_verified"):
            self.assess()


class InventoryTest(unittest.TestCase):
    def test_reuse_requires_current_cycle_and_unaffected_inputs(self):
        for key in ("version", "upgrade", "restore_test", "fresh_install"):
            with self.assertRaisesRegex(ValueError, "requires_exact_evidence"):
                policy.checks({key: passed(kind="reused", reuse_review="review:1")}, NEW, {key})
        evidence = {"hermes-integration": passed(kind="reused", reuse_review="review:1")}
        with (patch.object(inventory.git, "commit", side_effect=lambda _, sha: sha),
              patch.object(inventory.git, "is_ancestor", return_value=True),
              patch.object(inventory.git, "changed", return_value={"README.md"}) as changed):
            self.assertFalse(inventory.reuse_blockers(ROOT, OLD, FINAL, evidence))
            self.assertIn("unrelated_evidence_hermes-integration",
                          inventory.reuse_blockers(ROOT, NEW, FINAL, evidence))
            changed.return_value = {"mcs/core/ledger.py"}
            self.assertIn("outdated_evidence_hermes-integration",
                          inventory.reuse_blockers(ROOT, OLD, FINAL, evidence))

    def test_postmerge_delta(self):
        with (patch.object(inventory.git, "commit"), patch.object(inventory.git, "is_ancestor", return_value=True),
              patch.object(inventory, "manifest_matches", return_value=True),
              patch.object(inventory.git, "changed", return_value={"mcs/homecare/core/migrations/0071.sql",
                                                                 "mcs/ops/settings_config.py"})):
            result = inventory.inventory(ROOT, PINS)
        self.assertIn("verify_final_in_production", result["blockers"])
        changes = result["comparisons"]["integration"]
        self.assertEqual(changes["categories"], {"migration": 1, "configuration": 1})
        self.assertTrue({"database", "recovery", "install_compatibility"} <= set(changes["extra_checks"]))

    def test_generated_prose_must_match(self):
        def page(text):
            return "".join(f"<!-- BEGIN GENERATED:{name} -->{text}<!-- END GENERATED:{name} -->"
                           for name in ("cli", "modules", "stats", "signals")).encode()
        with (patch.object(inventory.git, "changed", return_value={inventory.DEV_DOC}),
              patch.object(inventory.git, "tree", return_value={inventory.DEV_DOC: ("100644", OLD, 1)}),
              patch.object(inventory.git, "blob", side_effect=[page("old"), page("new"),
                                                            page("old"), page("new") + b"changed"])):
            first, second = (inventory.classify(ROOT, OLD, NEW) for _ in range(2))
        self.assertEqual(first["categories"], {"generated_document": 1})
        self.assertTrue(first["reapply"])
        self.assertEqual(second["categories"], {"documentation": 1})

    def test_existing_diagram_sources_need_fresh_frontend_checks(self):
        paths = {"docs/assets/diagrams/flow-overview.html", "docs/assets/diagrams/runtime-topology.html"}
        files = {path: ("100644", OLD, 10) for path in paths}
        with (patch.object(inventory.git, "changed", return_value=paths),
              patch.object(inventory.git, "tree", return_value=files)):
            diff = inventory.classify(ROOT, OLD, NEW)
            self.assertEqual(diff["categories"], {"documentation": 2})
            self.assertIn("frontend", diff["extra_checks"])
            self.assertTrue(inventory._affected(ROOT, OLD, NEW, "frontend"))

    def test_unknown_or_replaced_diagram_still_blocks(self):
        path = "docs/assets/diagrams/flow-overview.html"
        files = {path: ("100644", OLD, 10)}
        for invalid in ({}, {path: ("120000", NEW, 10)}, {path: ("100755", NEW, 10)}):
            for before, after in ((files, invalid), (invalid, files)):
                with (self.subTest(before=before, after=after),
                      patch.object(inventory.git, "changed", return_value={path}),
                      patch.object(inventory.git, "tree", side_effect=[before, after])):
                    self.assertEqual(inventory.classify(ROOT, OLD, NEW)["categories"], {"unclassified": 1})
        with patch.object(inventory.git, "changed", return_value={
                "docs/assets/diagrams/unknown.html", "docs/flow-overview.html", "docs/assets/diagrams/x/flow-overview.html"}):
            self.assertEqual(inventory.classify(ROOT, OLD, NEW)["categories"], {"unclassified": 3})

    def test_unknown_or_unrelated_change(self):
        with (patch.object(inventory.git, "commit"), patch.object(inventory.git, "is_ancestor", return_value=False),
              patch.object(inventory, "manifest_matches", return_value=False),
              patch.object(inventory.git, "changed", return_value={"unrecognized.xyz"})):
            result = inventory.inventory(ROOT, PINS | {"published_sha": OLD})
        self.assertTrue({"candidate_not_merged", "published_sha_mismatch", "unclassified_release_change",
                         "candidate_manifest", "release_manifest"} <= set(result["blockers"]))


class StateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "release-state"
        self.folder = state.directory(self.root, ROOT, VERSION, create=True)

    def test_atomic_checkpoints_and_history(self):
        first = state.save(self.folder, snapshot(), 0)
        for name in ("state.json", "report.md", *(p + ".json" for p in state.PARTS)):
            self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o600)
        self.assertEqual(state.load(self.folder), (first, []))
        with self.assertRaisesRegex(ValueError, "stale_revision"):
            state.save(self.folder, snapshot(), 0)
        newer = dict(snapshot(), updated_at="2030-01-01T00:01:00+00:00", acceptance={"TECHNICAL_ACCEPTED": True})
        state.save(self.folder, newer, 1)
        self.assertEqual(ready.history(self.folder)["first_observed_seconds"], {"TECHNICAL_ACCEPTED": 60})
        (self.folder / "revision-000001.json").write_text("{}")
        with self.assertRaises((ValueError, KeyError)):
            ready.history(self.folder)

    def test_interrupted_views_require_explicit_repair(self):
        write = state._write

        def interrupted(path, data):
            if path.name == "evidence.json":
                raise OSError
            write(path, data)
        with patch.object(state, "_write", side_effect=interrupted), self.assertRaises(OSError):
            state.save(self.folder, snapshot(), 0)
        old, stale = state.load(self.folder)
        self.assertIn("evidence.json", stale)
        self.assertFalse((self.folder / "evidence.json").exists())
        with self.assertRaisesRegex(ValueError, "repair_views"):
            state.save(self.folder, snapshot(), 1)
        self.assertEqual(state.load(self.folder, repair=True), (old, stale))
        self.assertEqual(state.load(self.folder), (old, []))
        self.assertFalse((self.folder / "revision-000001.json").exists())

    def test_assess_reads_unknown_operations_without_writing(self):
        unknown = {"tag": {"sha": FINAL, "status": "unknown", "ref": "run:4"}}
        saved = state.save(self.folder, dict(snapshot(), operations=unknown), 0)
        with patch.object(ready, "assess", return_value={"blockers": ["reconcile_tag"]}) as call:
            args = ["--state-root", str(self.root), "assess", "--mode", "operate",
                    "--version", VERSION, "--candidate-sha", NEW, "--online"]
            self.assertEqual(ready.command(args)[1], 2)
            self.assertEqual(call.call_args.kwargs["prior"]["operations"], unknown)
        self.assertEqual(state.load(self.folder), (saved, []))

    def test_offline_reconciliation_preserves_registration_and_locked_sha(self):
        prior = snapshot()
        pin = {"tag": "v1.5.2", "commit": OLD, "release_id": 1, "tag_object": OLD}
        prior["inventory"]["previous"] = pin
        prior["publication"]["tag_exists"] = True
        receipt = {"asset_ids": {"image": 10, "receipt": 11}, "receipt_sha256": "a" * 64}
        prior["publication"]["refs"] = {"tag_object": FINAL, "release_id": 2, "install_receipt": receipt}
        disconnected = {"tag_exists": False, "refs": {}, "tag_checks": False}
        ready._publication_history(disconnected, prior, False)
        self.assertTrue(disconnected["tag_exists"])
        self.assertEqual(disconnected["refs"], prior["publication"]["refs"])
        self.assertFalse(disconnected["tag_checks"])
        for key, changed in (("tag_object", OLD), ("release_id", 3),
                             ("install_receipt", dict(receipt, receipt_sha256="b" * 64)),
                             ("install_receipt", dict(receipt, asset_ids={"image": 10, "receipt": 12}))):
            replacement = dict(disconnected, refs=disconnected["refs"] | {key: changed})
            with self.assertRaisesRegex(ValueError, "historical_pin_changed"):
                ready._publication_history(replacement, prior, True)
        with self.assertRaisesRegex(ValueError, "tag_mismatch"):
            ready._publication_history(dict(disconnected, tag_exists=False), prior, True)
        self.assertEqual(ready._previous_snapshot({"tag": pin["tag"], "commit": OLD}, prior, False), pin)
        with self.assertRaisesRegex(ValueError, "previous_release_changed"):
            ready._previous_snapshot(pin | {"release_id": 4}, prior, True)
        with self.assertRaisesRegex(ValueError, "tagged_target_changed"):
            ready._resume_pins(PINS | {"release_sha": None}, NEW, prior, {})
        fixed = PINS | {"production_before_sha": "4"*40}
        with self.assertRaisesRegex(ValueError, "historical_pin_changed"):
            ready._resume_pins(fixed, NEW, prior, {})
        ready._resume_pins(fixed, NEW, prior, {"before_correction": "decision:aaaa0000-aaaa-0000-0000-aaaa00000000"})

    def test_first_interrupted_record_only_cleans_recognized_temporary_files(self):
        path = self.folder / ".release-tmp-abc12345"
        path.write_bytes(b"partial")
        path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "state_missing"):
            state.load(self.folder)
        self.assertTrue(path.is_file())
        self.assertEqual(state.load(self.folder, repair=True), (None, []))
        self.assertFalse(path.exists())
        unrelated = self.folder / "other"
        unrelated.touch()
        with self.assertRaisesRegex(ValueError, "state_missing"):
            state.load(self.folder, repair=True)
        self.assertTrue(unrelated.is_file())

    def test_report_distinguishes_empty_disabled_and_missing_baselines(self):
        data = snapshot()
        data["production"]["after_update"]["areas"] = {
            "local_llm": {"status": "not_applicable"}, "notifications": {"status": "no_observations"},
            "patient_context": {"status": "no_baseline"}}
        state.save(self.folder, data, 0)
        report = (self.folder / "report.md").read_text()
        for label in ("観測対象なし（0件）", "対象外", "比較元なし"):
            self.assertIn(label, report)

    def test_only_known_diagnostic_codes_are_printed(self):
        for error, code in (("main_release_mismatch", "main_release_mismatch"),
                            ("private details", "unverified_input_or_state")):
            with patch.object(ready, "command", side_effect=ValueError(error)), patch("sys.stderr", io.StringIO()) as err:
                self.assertEqual(ready.main([]), 1)
                self.assertIn(code, err.getvalue())
                self.assertNotIn("private details", err.getvalue())

    def test_untrusted_paths_and_permissions(self):
        for root in (ROOT / "record", Path.home() / ".mcs" / "record", Path("relative")):
            with self.assertRaises(ValueError):
                state.directory(root, ROOT, VERSION)
        with self.assertRaises(ValueError):
            state.directory(self.root, ROOT, "../1.5.3")
        (self.root / "1.5.4").symlink_to(self.folder, target_is_directory=True)
        with self.assertRaises(ValueError):
            state.directory(self.root, ROOT, "1.5.4")
        state.save(self.folder, snapshot(), 0)
        record = self.folder / "state.json"
        record.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "unsafe_file"):
            state.load(self.folder)
        record.chmod(0o600)
        os.link(record, self.root / "alias")
        with self.assertRaisesRegex(ValueError, "unsafe_file"):
            state.load(self.folder)

    def test_missing_authoritative_file_is_not_a_clean_resume(self):
        state.save(self.folder, snapshot(), 0)
        (self.folder / "state.json").unlink()
        with self.assertRaisesRegex(ValueError, "state_missing"):
            state.load(self.folder)

    def test_malformed_json(self):
        for raw in (b'{"ok":1,"ok":0}', b'[]', b'{"x":NaN}'):
            with self.assertRaises(ValueError):
                state.decode(raw)

    def test_no_raw_evidence_escapes(self):
        sentinel = "NON_PUBLIC_SYNTHETIC_TEXT"
        facts = {"publication": {"github": {"misc": sentinel}},
                 "after_update": {"sha": NEW, "phase": sentinel},
                 "recovery": {"method": sentinel}, "evidence": {"audit": {"result": "unrun", "ref": sentinel}}}
        with (patch.object(ready.git, "commit", return_value=OLD),
              patch.object(ready.git, "files", return_value=set()),
              patch.object(ready.git, "blob", return_value=b"## [1.5.3]\n"),
              patch.object(ready, "inventory", return_value={"blockers": [], "comparisons": {}}),
              patch.object(ready, "check_migrations", return_value={"blockers": []})):
            result = ready.assess(ROOT, VERSION, NEW, facts, mode="prepare", previous_tag="v1.5.2", now=FIXED)
        self.assertFalse(result["evidence"]["plan"]["can_build"])
        self.assertFalse(result["acceptance"]["TECHNICAL_ACCEPTED"])
        state.save(self.folder, result, 0)
        for path in self.folder.iterdir():
            self.assertNotIn(sentinel, path.read_text())
        self.assertIn("official_release_unconfirmed", result["blockers"])


class ResolverTest(unittest.TestCase):
    def test_previous_release_after_publication(self):
        responses = {"tags?per_page=100&page=1": [], "immutable-releases": {"enabled": False}}
        current = "1.5.4"
        for n, (version, sha) in enumerate((("1.5.2", OLD), (current, NEW)), start=1):
            tag = "v" + version
            responses["tags?per_page=100&page=1"].append({"name": tag, "commit": {"sha": sha}})
            responses["releases/tags/" + tag] = {"id": n, "tag_name": tag, "draft": False, "prerelease": False}
            responses["git/ref/tags/" + tag] = {"ref": "refs/tags/" + tag, "object": {"type": "commit", "sha": sha}}

        def read(path, **_):
            return responses.get(path)
        prior, published, facts = ready.github.capture(current, {"publication": {"ci": "untrusted"}}, read=read)
        self.assertEqual((prior["commit"], published["commit"]), (OLD, NEW))
        self.assertNotIn("ci", facts)
        self.assertFalse(facts["immutable_enabled"])
        responses["releases/tags/v" + current]["draft"] = True
        previous, released, _ = ready.github.capture(current, {}, read=read)
        self.assertEqual(previous, prior)
        self.assertIsNone(released)
        responses["git/ref/heads/main"] = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": FINAL}}
        inputs = {"pins": {"release_sha": NEW}}
        with (patch.object(ready.git, "commit", return_value=FINAL),
              patch.object(ready.git, "is_ancestor", return_value=True) as ancestor):
            ready.github.capture(current, inputs, read=read, repo=ROOT)
            ancestor.assert_called_once_with(ROOT, NEW, FINAL)
            ancestor.return_value = False
            with self.assertRaisesRegex(ValueError, "main_release_mismatch"):
                ready.github.capture(current, inputs, read=read, repo=ROOT)

    def test_actual_production_requires_bounded_windows(self):
        facts = {"recovery": {"method": "C", "phase": "after_update", "loss_scope": "none", "backup_at": 501,
                              "restorable": True, "foreign_keys_ok": True, "post_update_inputs": 0,
                              "external_sends": 0}, "production_at": 600}
        checks = {key: {"result": "passed"} for key in policy.LIVE}
        window = {"ok": True, "blockers": [], "before_end_at": 510, "after_end_at": 650, "window_seconds": 60}
        with patch.object(ready, "_health", side_effect=[window, {"ok": False}]):
            result = ready._production(facts, PINS, NEW, checks, FIXED)
        self.assertIn("wrong_update_interval", result["blockers"])
