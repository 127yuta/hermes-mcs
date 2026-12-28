"""Offline publication decisions for the Mac reinstall release, separate from central registration."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(Path(__file__).resolve().parent), str(ROOT / "scripts/development"), *sys.path]):
    import release_readiness_github as github
    import release_readiness_policy as policy
    import release_readiness_publication as check
    from test_install_only_release import COMMIT, PIN, TAG, Source, install
    import test_release_readiness_publication as central


def observations(*, published=True):
    source = Source()
    if published:
        source.publish()
    sites = central.observations(TAG)
    facts = {name: sites[name] for name in ("demo", "manual", "github_checks")}
    facts.update(distribution="mac-reinstall", approved=True, manual_approved=True,
                 immutable_enabled=True, github=source.data)
    for site in ("demo", "manual"):
        facts[site]["commit"] = COMMIT
    facts["manual"].update(enabled=False, route="operator")
    facts["manual"]["checks"]["account"] = True
    # The operator-selected attempts and the API responses used to rebuild the receipt
    # must be independent. Changing one should not update the other through aliasing.
    for key, workflow, number in (("ci", "ci", 75), ("install", "fresh-install", 76)):
        prefix = f"actions/runs/{number}"
        facts[key] = deepcopy({"workflow": source.api(f"actions/workflows/{workflow}.yml"),
                               "run": source.api(prefix),
                               "jobs": source.api(prefix + "/attempts/2/jobs?per_page=100")})
    return source, facts


def inspect(facts):
    return check.check_publication("1.5.3", COMMIT, facts, now=central.NOW)


def decide(report, *, final=COMMIT):
    return policy.decide(technical=True, production=True, final=final, publication=report)


def next_steps(report, *, published=True, permissions=None, **acceptance):
    pins = {"merged_sha": COMMIT, "release_sha": COMMIT, "published_sha": COMMIT if published else None}
    return policy.next_steps("operate", decide(report) | acceptance, pins, permissions or {}, {},
                             prepared=True, publication=report)


class InstallReadinessTest(unittest.TestCase):
    def test_tag_checks_allow_reinstallation_before_publication_but_do_not_prove_it(self):
        _, facts = observations(published=False)
        report = inspect(facts)
        self.assertTrue(report["install_only"])
        self.assertTrue(report["tag_checks"] and report["reinstall_eligible"])
        self.assertEqual(report["refs"]["tag_object"], PIN["tag_object"])
        for name, number, workflow in (("ci", 75, install.POLICY["ci_workflow_id"]),
                                       ("install", 76, install.INSTALL_WORKFLOW_ID)):
            ref = report["refs"][name]
            self.assertEqual((ref["run_id"], ref["attempt"], ref["workflow_id"]), (number, 2, workflow))
        self.assertNotIn("install_receipt", report["refs"])
        self.assertFalse(report["publish_eligible"] or report["publication_verified"] or report["reinstall_verified"])
        acceptance = decide(report)
        self.assertTrue(acceptance["MAC_REINSTALL_ELIGIBLE"])
        self.assertFalse(acceptance["PUBLISH_ELIGIBLE"] or acceptance["REINSTALL_VERIFIED"]
                         or acceptance["PUBLICATION_VERIFIED"])
        self.assertEqual(next_steps(report, published=False), ["confirm_publish_scope"])
        approval = {"publish": {"sha": COMMIT, "ref": "issue:1"}}
        self.assertEqual(next_steps(report, published=False, permissions=approval), ["review_publish_preconditions"])

    def test_the_tag_selects_the_route_even_before_the_release_commit_is_known(self):
        report = check.check_publication("1.5.3", None, {}, now=central.NOW)
        self.assertTrue(report["install_only"])
        self.assertEqual(report["blockers"], ["publication_target"])
        self.assertFalse(decide(report, final=None)["PUBLICATION_VERIFIED"])

    def test_before_publication_scope_settings_and_both_tag_runs_still_gate_the_release(self):
        _, facts = observations(published=False)
        for key, step in (("approved", "confirm_install_only_scope"), ("distribution", "confirm_install_only_scope"),
                          ("immutable_enabled", "check_install_release_settings"),
                          ("ci", "check_tag_ci_and_install"), ("install", "check_tag_ci_and_install")):
            with self.subTest(missing=key):
                report = inspect({k: v for k, v in facts.items() if k != key})
                self.assertTrue(report["install_only"])
                self.assertEqual(next_steps(report, published=False), [step])
        del facts["github"]["git/ref/tags/" + TAG]
        self.assertEqual(next_steps(inspect(facts), published=False), ["confirm_tag_scope"])

    def test_an_unverified_reinstall_never_suggests_central_registration_or_site_deployment(self):
        _, facts = observations()
        permissions = {site: {"sha": COMMIT, "ref": "issue:1"} for site in ("demo", "manual")}
        for key in ("ci", "install", "immutable_enabled", "github_checks", "github"):
            with self.subTest(missing=key):
                report = inspect({k: v for k, v in facts.items() if k != key})
                self.assertFalse(report["reinstall_verified"])
                self.assertEqual(next_steps(report, permissions=permissions), ["verify_install_release"])
                del report["blockers"]
                self.assertEqual(next_steps(report, permissions=permissions), ["verify_install_release"])
                self.assertEqual(next_steps(report, permissions=permissions, REINSTALL_VERIFIED=True,
                                            PUBLICATION_VERIFIED=True), ["verify_install_release"])
        self.assertEqual(next_steps(inspect(dict(facts, approved=False))), ["confirm_install_only_scope"])

    def test_verified_reinstall_still_needs_production_checks_and_separate_site_permissions(self):
        _, facts = observations()
        report = inspect(facts)
        self.assertEqual(next_steps(report, TECHNICAL_ACCEPTED=False), ["resolve_technical_checks"])
        self.assertEqual(next_steps(report, PRODUCTION_VERIFIED=False), ["confirm_production_scope"])
        self.assertEqual(next_steps(report, PUBLICATION_VERIFIED=False), ["verify_install_release"])
        self.assertEqual(next_steps(report), ["review_post_publication_health"])
        approval = {"manual": {"sha": COMMIT, "ref": "issue:1"}}
        report = inspect(dict(facts, manual_approved=False))
        self.assertEqual(next_steps(report), ["confirm_manual_scope"])
        self.assertEqual(next_steps(report, permissions=approval), ["review_manual_preconditions"])

    def test_public_receipt_and_operator_manual_are_bound_to_the_verified_release(self):
        source, facts = observations()
        facts["manual"]["account"] = "private-synthetic-field"
        before = deepcopy(facts)
        with patch("subprocess.Popen", side_effect=AssertionError("process")), \
                patch("socket.create_connection", side_effect=AssertionError("network")):
            report = inspect(facts)
        self.assertEqual(facts, before)
        self.assertNotIn("private-synthetic-field", json.dumps(report))
        self.assertEqual(report["blockers"], [])
        self.assertEqual(report["refs"]["install_receipt"], source.verify())
        self.assertNotIn("publisher", report["refs"])
        self.assertTrue(all(report[k] for k in ("tag_checks", "reinstall_eligible", "github_verified",
                                                "reinstall_verified", "manual_verified", "demo_verified")))
        self.assertFalse(report["publish_eligible"] or report["publication_verified"] or report["first_delivery_verified"])
        accepted = decide(report)
        self.assertFalse(accepted["PUBLISH_ELIGIBLE"])
        for key in ("MAC_REINSTALL_ELIGIBLE", "REINSTALL_VERIFIED", "PUBLICATION_VERIFIED"):
            self.assertTrue(accepted[key])
            self.assertFalse(decide(report, final=None)[key])

    def test_a_central_record_and_publisher_settings_cannot_replace_authorization(self):
        # Start with a matching, otherwise valid central registration for this tag.
        facts = central.observations(TAG)
        facts["install"]["workflow"]["id"] = facts["install"]["run"]["workflow_id"] = install.INSTALL_WORKFLOW_ID
        for scope in ({}, {"distribution": "mac-reinstall"}, {"approved": True},
                      {"approved": True, "distribution": "automatic"},
                      {"approved": 1, "distribution": "mac-reinstall"}):
            with self.subTest(scope=scope):
                report = central.inspect({**facts, **scope}, TAG)
                self.assertTrue(report["tag_checks"] and report["github_verified"])
                self.assertIn("install_only_scope", report["blockers"])
                self.assertNotIn("publisher", report["refs"])
                self.assertFalse(report["publish_eligible"] or report["publication_verified"])
                self.assertFalse(report["reinstall_eligible"] or report["reinstall_verified"])
        report = central.inspect({**facts, "approved": True, "distribution": "mac-reinstall"}, TAG)
        self.assertTrue(report["reinstall_eligible"])
        self.assertFalse(report["publish_eligible"] or report["publication_verified"] or report["reinstall_verified"])

    def test_missing_or_invalid_observations_never_enable_reinstallation(self):
        _, facts = observations()
        for malformed in (None, {}, [], dict.fromkeys(facts, "private-synthetic-field")):
            report = inspect(malformed)
            self.assertFalse(report["reinstall_eligible"] or report["reinstall_verified"])
            self.assertNotIn("private-synthetic-field", json.dumps(report))
        for key in ("approved", "immutable_enabled", "distribution", "github", "ci", "install"):
            for value in (None, 1, False):
                with self.subTest(key=key, value=value):
                    trial = dict(facts)
                    if value is None:
                        del trial[key]
                    else:
                        trial[key] = value
                    report = inspect(trial)
                    self.assertFalse(report["reinstall_eligible"] or report["reinstall_verified"])
                    self.assertFalse(report["publish_eligible"] or report["manual_verified"])

    def test_both_selected_attempts_must_be_trusted_and_match_the_public_receipt(self):
        _, facts = observations()
        for key in ("ci", "install"):
            for defect in ("workflow", "owner", "attempt", "other_attempt", "other_job"):
                with self.subTest(key=key, defect=defect):
                    trial = deepcopy(facts)
                    snapshot = trial[key]
                    run, jobs = snapshot["run"], snapshot["jobs"]["jobs"]
                    if defect == "workflow":
                        run["workflow_id"] = snapshot["workflow"]["id"] = 901
                    elif defect == "owner":
                        run["head_repository"]["owner"]["id"] = 901
                    elif defect == "attempt":
                        jobs[0]["run_attempt"] = 1
                    elif defect == "other_attempt":
                        run["run_attempt"] = 3
                        for job in jobs:
                            job["run_attempt"] = 3
                    else:
                        jobs[0]["id"] = 999999
                    report = inspect(trial)
                    self.assertIs(report["tag_checks"], defect in ("other_attempt", "other_job"))
                    if not report["tag_checks"]:
                        self.assertFalse(report["reinstall_eligible"])
                    self.assertNotIn("install_receipt", report["refs"])
                    self.assertFalse(report["reinstall_verified"] or report["manual_verified"])
                    self.assertFalse(decide(report)["PUBLICATION_VERIFIED"])

    def test_reinstall_eligibility_requires_two_distinct_runs_and_the_exact_tag(self):
        _, facts = observations(published=False)
        for issue in ("tag_run_collision", "tag_reference"):
            with self.subTest(issue=issue):
                trial = deepcopy(facts)
                if issue == "tag_run_collision":
                    trial["install"]["run"]["id"] = trial["ci"]["run"]["id"]
                    for job in trial["install"]["jobs"]["jobs"]:
                        job["run_id"] = trial["ci"]["run"]["id"]
                else:
                    del trial["github"]["git/ref/tags/" + TAG]
                report = inspect(trial)
                self.assertIn(issue, report["blockers"])
                self.assertFalse(report["tag_checks"] or report["reinstall_eligible"] or report["publish_eligible"])

    def test_neither_an_unverified_release_nor_a_supplied_receipt_counts(self):
        source, facts = observations()
        facts["install_receipt"] = source.verify()
        for defect in ("mutable", "missing_branch_observation", "wrong_tag", "missing_receipt", "uploader", "digest"):
            with self.subTest(defect=defect):
                trial = deepcopy(facts)
                api = trial["github"]
                release = api["releases/tags/" + TAG]
                if defect == "mutable":
                    release["immutable"] = False
                elif defect == "missing_branch_observation":
                    del api["git/ref/heads/" + TAG]
                elif defect == "wrong_tag":
                    api["git/tags/" + PIN["tag_object"]]["object"]["sha"] = "f" * 40
                elif defect == "missing_receipt":
                    release["assets"].pop()
                elif defect == "uploader":
                    release["assets"][-1]["uploader"]["id"] = 901
                else:
                    release["assets"][-1]["digest"] = "sha256:" + "0" * 64
                report = inspect(trial)
                self.assertNotIn("install_receipt", report["refs"])
                self.assertFalse(report["reinstall_verified"] or report["manual_verified"] or report["demo_verified"])
                if defect in ("mutable", "wrong_tag"):
                    self.assertFalse(report["reinstall_eligible"])
        for key in facts["github_checks"]:
            trial = deepcopy(facts)
            del trial["github_checks"][key]
            report = inspect(trial)
            self.assertIn("github_checks", report["blockers"])
            self.assertFalse(report["github_verified"] or report["reinstall_verified"] or report["manual_verified"])

    def test_operator_manual_requires_its_own_approval_account_and_every_live_check(self):
        _, facts = observations()
        manual = facts["manual"]
        for section, keys in ((None, ("manual_approved",)), ("manual", ("enabled", "route", "worker", "version_id")),
                              ("checks", tuple(manual["checks"])), ("operations", check.SITE_OPERATIONS["manual"])):
            for key in keys:
                with self.subTest(section=section, key=key):
                    trial = deepcopy(facts)
                    target = trial if section is None else trial["manual"]
                    if section in ("checks", "operations"):
                        target = target[section]
                    del target[key]
                    report = inspect(trial)
                    self.assertTrue(report["reinstall_verified"] and report["demo_verified"])
                    self.assertFalse(report["manual_verified"])
        for approval, account in ((1, True), (True, 1), (False, True), (True, False)):
            with self.subTest(approval=approval, account=account):
                trial = deepcopy(facts)
                trial["manual_approved"] = approval
                trial["manual"]["checks"]["account"] = account
                self.assertFalse(inspect(trial)["manual_verified"])
        for enabled in (True, None, 0, "off"):
            with self.subTest(enabled=enabled):
                trial = deepcopy(facts)
                trial["manual"]["enabled"] = enabled
                self.assertFalse(inspect(trial)["manual_verified"])

    def test_enabled_automatic_manual_uses_the_same_verified_reinstall_receipt(self):
        _, facts = observations()
        facts["manual"]["enabled"] = True
        del facts["manual"]["route"], facts["manual"]["checks"]["account"], facts["manual_approved"]
        report = inspect(facts)
        self.assertTrue(report["manual_verified"] and report["reinstall_verified"])
        self.assertFalse(report["publication_verified"] or report["publish_eligible"])
        del facts["github"]["git/ref/heads/" + TAG]
        self.assertFalse(inspect(facts)["manual_verified"])

    def test_operator_route_and_reinstall_receipt_cannot_substitute_for_another_version(self):
        source, _ = observations()
        facts = central.observations()
        facts.update(approved=True, manual_approved=True, distribution="mac-reinstall", install_receipt=source.verify())
        facts["manual"].update(enabled=False, route="operator")
        facts["manual"]["checks"]["account"] = True
        report = central.inspect(facts)
        self.assertTrue(report["publication_verified"] and decide(report)["PUBLICATION_VERIFIED"])
        self.assertFalse(report["manual_verified"] or report["reinstall_eligible"] or report["reinstall_verified"])
        self.assertFalse(decide(report)["MAC_REINSTALL_ELIGIBLE"] or decide(report)["REINSTALL_VERIFIED"])
        del facts["record"]
        self.assertFalse(decide(central.inspect(facts))["PUBLICATION_VERIFIED"])


class InstallCaptureTest(unittest.TestCase):
    def capture(self, setting, *, dedicated=True):
        source, facts = observations()
        prior = "d" * 40
        manual = "actions/variables/MACHISOI_MANUAL_PUBLIC"
        source.data["tags?per_page=100&page=1"].append({"name": "v1.5.2", "commit": {"sha": prior}})
        source.data.update({
            "releases/tags/v1.5.2": {"tag_name": "v1.5.2", "id": 64, "draft": False, "prerelease": False},
            "git/ref/tags/v1.5.2": {"ref": "refs/tags/v1.5.2", "object": {"type": "commit", "sha": prior}},
            "immutable-releases": {"enabled": True},
            "actions/variables/CAREBOARD_PUBLIC": {"value": "on"}, manual: setting,
        })
        reads = Counter()

        def read(path, **options):
            reads[path] += 1
            if path == manual and isinstance(setting, OSError):
                raise setting
            return source.api(path, **options)

        supplied = {"runs": {"ci": 75, "install": 76}, "publication": facts}
        if dedicated:
            supplied["distribution"] = "mac-reinstall"
        previous, published, snapshot = github.capture("1.5.3", supplied, read=read)
        self.assertEqual(previous["tag"], "v1.5.2")
        self.assertEqual(published, PIN)
        self.assertTrue(snapshot.keys().isdisjoint(("approved", "manual_approved", "distribution", "install_receipt")))
        self.assertFalse(inspect(snapshot)["reinstall_verified"])
        return snapshot, reads

    def test_only_the_declared_distribution_captures_receipt_sources_once_for_offline_replay(self):
        snapshot, reads = self.capture(None)
        self.assertEqual(set(reads.values()), {1})
        for path in install.FILES:
            self.assertIn(f"contents/{path}?ref={COMMIT}", snapshot["github"])
        self.assertIs(snapshot["manual"]["enabled"], False)
        report = inspect(dict(snapshot, distribution="mac-reinstall", approved=True, manual_approved=True))
        self.assertTrue(report["manual_verified"] and report["reinstall_verified"])
        other, reads = self.capture(None, dedicated=False)
        self.assertIsNone(other["manual"]["enabled"])
        self.assertFalse(any(path.startswith("contents/") for path in reads))
        self.assertFalse(inspect(dict(other, distribution="mac-reinstall", approved=True))["reinstall_verified"])

    def test_an_unknown_automation_setting_is_not_a_confirmed_manual_route(self):
        for setting, expected in (({"value": "off"}, True), ({"value": "on"}, False), (OSError(), False),
                                  ({}, False), ({"value": False}, False), ({"value": ""}, False),
                                  ({"value": "unknown"}, False)):
            with self.subTest(setting=setting):
                snapshot, _ = self.capture(setting)
                report = inspect(dict(snapshot, distribution="mac-reinstall", approved=True, manual_approved=True))
                self.assertTrue(report["reinstall_verified"])
                self.assertIs(report["manual_verified"], expected)
