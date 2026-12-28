"""Offline publication decisions for the Mac reinstall release, separate from central registration."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from functools import partial
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(Path(__file__).resolve().parent), str(ROOT / "scripts/development"), *sys.path]):
    import release_readiness as ready
    import release_readiness_github as github
    import release_readiness_policy as policy
    import release_readiness_publication as check
    from test_install_only_release import COMMIT, PIN, TAG, Source, attachment, contents, install
    from test_release_readiness_health import _window
    import test_release_readiness_publication as central

PREVIOUS = "d" * 40
PUBLISHED = int(datetime.fromisoformat("2026-01-02T00:00:00Z").timestamp())
MANUAL = "actions/variables/MACHISOI_MANUAL_PUBLIC"
LIST = "releases?per_page=100&page=1"
DRAFT = f"releases/{PIN['release_id']}"


def observations(*, published=True):
    source = Source()
    source.release["author"] = {"id": 41898282}
    for number in (75, 76):
        source.data[f"actions/runs/{number}"].update(created_at="2026-01-01T23:30:00Z",
                                                    updated_at="2026-01-01T23:50:00Z")
    if published:
        source.publish()
    else:
        source.data.update({f"releases/tags/{TAG}": None, LIST: [source.release], DRAFT: source.release})
    sites = central.observations(TAG)
    facts = {name: sites[name] for name in ("demo", "manual", "github_checks")}
    facts.update(distribution="mac-reinstall", approved=True, manual_approved=True,
                 immutable_enabled=True, github=source.data)
    for site in ("demo", "manual"):
        facts[site]["commit"] = COMMIT
    facts["manual"].update(enabled=False, missing=True, route="operator")
    facts["manual"]["checks"]["account"] = True
    # The operator-selected attempts and the API responses used to rebuild the receipt
    # must be independent. Changing one should not update the other through aliasing.
    for key, workflow, number in (("ci", "ci", 75), ("install", "fresh-install", 76)):
        prefix = f"actions/runs/{number}"
        facts[key] = deepcopy({"workflow": source.api(f"actions/workflows/{workflow}.yml"),
                               "run": source.api(prefix),
                               "jobs": source.api(prefix + "/attempts/2/jobs?per_page=100")})
    return source, facts


def endpoints(source, setting=None):
    source.data["tags?per_page=100&page=1"].append({"name": "v1.5.2", "commit": {"sha": PREVIOUS}})
    source.data.update({
        "releases/tags/v1.5.2": {"tag_name": "v1.5.2", "id": 64, "draft": False, "prerelease": False},
        "git/ref/tags/v1.5.2": {"ref": "refs/tags/v1.5.2", "object": {"type": "commit", "sha": PREVIOUS}},
        "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": COMMIT}},
        "immutable-releases": {"enabled": True},
        "actions/variables/CAREBOARD_PUBLIC": {"value": "on"}, MANUAL: setting,
    })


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
        self.assertEqual(report["refs"]["release_id"], PIN["release_id"])
        self.assertEqual(report["refs"]["draft_asset_ids"], {})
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

    def test_draft_identity_sources_and_attachment_list_are_all_required(self):
        source, facts = observations(published=False)
        files = source.prepare()
        rows = [attachment(n, name, raw) for n, (name, raw) in enumerate(files.items(), 81)]
        for length in range(3):
            trial = deepcopy(facts)
            trial["github"][DRAFT]["assets"] = rows[:length]
            report = inspect(trial)
            self.assertTrue(decide(report)["MAC_REINSTALL_ELIGIBLE"])
            self.assertEqual(report["refs"]["draft_asset_ids"], {r["name"]: r["id"] for r in rows[:length]})
            self.assertFalse(report["reinstall_verified"])
        for changes in ({"name": "other"}, {"body": "other"}, {"author": {"id": 42}}, {"author": {}},
                        {"author": {"id": 41898282.0}}, {"target_commitish": "main"}, {"draft": False},
                        {"immutable": True}, {"prerelease": True}, {"assets": None}, {"assets": rows + [rows[0]]},
                        {"assets": [rows[0], rows[0]]}, {"assets": [dict(rows[0], name="extra")]},
                        {"assets": [dict(rows[0], digest="sha256:" + "0" * 64)]},
                        {"assets": [dict(rows[0], uploader={"id": 41898282})]}):
            with self.subTest(changes=changes):
                trial = deepcopy(facts)
                trial["github"][DRAFT] = dict(trial["github"][DRAFT], **changes)
                report = inspect(trial)
                self.assertIn("install_draft", report["blockers"])
                self.assertFalse(decide(report)["MAC_REINSTALL_ELIGIBLE"])
                self.assertEqual(next_steps(report, published=False), ["check_install_draft"])

    def test_ambiguous_tag_or_draft_never_enables_distribution(self):
        _, facts = observations(published=False)
        for fault in ("branch", "branch_unknown", "same_job", "unobserved", "missing", "duplicate", "later_page",
                      "other_id", "missing_source", "public_conflict"):
            with self.subTest(fault=fault):
                trial = deepcopy(facts)
                api = trial["github"]
                if fault == "branch":
                    api[f"git/ref/heads/{TAG}"] = {"ref": f"refs/heads/{TAG}"}
                elif fault == "branch_unknown":
                    del api[f"git/ref/heads/{TAG}"]
                elif fault == "same_job":
                    job_id = trial["ci"]["jobs"]["jobs"][0]["id"]
                    trial["install"]["jobs"]["jobs"][0]["id"] = job_id
                    api["actions/runs/76/attempts/2/jobs?per_page=100"]["jobs"][0]["id"] = job_id
                elif fault == "unobserved":
                    del api[DRAFT]
                elif fault == "missing":
                    api[LIST] = []
                elif fault == "duplicate":
                    api[LIST].append(dict(api[DRAFT], id=66))
                elif fault == "later_page":
                    api[LIST].extend({"tag_name": f"other-{n}"} for n in range(99))
                    api["releases?per_page=100&page=2"] = [dict(api[DRAFT], id=66)]
                elif fault == "other_id":
                    api[DRAFT] = dict(api[DRAFT], id=66)
                elif fault == "missing_source":
                    del api[f"contents/{install.NOTES}?ref={COMMIT}"]
                else:
                    api[f"releases/tags/{TAG}"] = dict(api[DRAFT], draft=False)
                report = inspect(trial)
                self.assertFalse(report["reinstall_eligible"] or decide(report)["MAC_REINSTALL_ELIGIBLE"])
                self.assertNotIn("review_publish_preconditions", next_steps(report, published=False))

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
        for key in ("technical", "production"):
            result = policy.decide(final=COMMIT, publication=report,
                                   **{"technical": True, "production": True, key: False})
            self.assertFalse(result["MAC_REINSTALL_ELIGIBLE"] or result["PUBLICATION_VERIFIED"]
                             or result["REINSTALL_VERIFIED"])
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
        self.assertFalse(report["reinstall_eligible"])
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
        for defect in ("mutable", "missing_branch_observation", "wrong_tag", "missing_receipt", "uploader", "digest",
                       "author"):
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
                elif defect == "author":
                    release["author"]["id"] = 901
                else:
                    release["assets"][-1]["digest"] = "sha256:" + "0" * 64
                report = inspect(trial)
                self.assertNotIn("install_receipt", report["refs"])
                self.assertFalse(report["reinstall_verified"] or report["manual_verified"] or report["demo_verified"])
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
        for section, keys in ((None, ("manual_approved",)), ("manual", ("enabled", "missing", "route", "worker", "version_id")),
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


class InstallAssessmentTest(unittest.TestCase):
    """Use the real assessment, policy, recovery and health checks against a synthetic official repository."""

    def inputs(self, *, published=True, applied=PUBLISHED - 3600):
        source, publication = observations(published=published)
        endpoints(source)
        checks = {name: {"kind": "measured", "sha": COMMIT, "ref": "run:7", "result": "passed",
                         "run_id": 7, "attempt": 1} for name in policy.BASE_CHECKS | policy.LIVE | {"main_sync"}}
        checks["independent_review"].update(different_model=True, different_thread=True, reviewer="review:7")

        def health(phase, stamp):
            return dict(sha=COMMIT, phase=phase, same_conditions=True, before=_window(stamp - 10),
                        after=_window(stamp + 110), cycle_seconds=60)

        facts = {
            "distribution": install.DISTRIBUTION, "official_confirmed": True, "price_days": 45,
            "pins": dict(production_before_sha=PREVIOUS, production_verified_sha=COMMIT, merged_sha=COMMIT,
                         release_sha=COMMIT),
            "approvals": {name: {"sha": COMMIT, "ref": f"issue:{n}"} for n, name in enumerate(
                ("production", "tag", "publish", "manual"), 1)},
            "evidence": checks, "production_at": applied, "after_update": health("after_update", applied),
            "recovery": dict(method="C", phase="after_update", loss_scope="none", backup_at=applied - 10,
                             update_started_at=applied - 20, max_rpo_seconds=300, post_update_inputs=0,
                             production_before_sha=PREVIOUS, target_sha=COMMIT, restorable=True, foreign_keys_ok=True,
                             external_sends=0),
            "runs": {"ci": 75, "install": 76}, "publication": publication,
        }
        if published:
            facts["after_publish"] = health("after_publish", PUBLISHED)
        return source, facts

    def assess(self, source, facts, *, prior=None):
        capture = partial(github.capture, read=source.api)
        with (patch("subprocess.Popen", side_effect=AssertionError("process")),
              patch("socket.create_connection", side_effect=AssertionError("network")),
              patch.object(ready.github, "capture", side_effect=capture),
              patch.object(ready.git, "commit", side_effect=lambda _, ref: PREVIOUS if ref.endswith("v1.5.2") else COMMIT),
              patch.object(ready.git, "files", return_value=set()),
              patch.object(ready.git, "blob", return_value=b"## [1.5.3]\n"),
              patch.object(ready, "inventory", return_value={"blockers": [], "comparisons": {}}),
              patch.object(ready, "check_migrations", return_value={"blockers": []}),
              patch.object(ready, "_scope", return_value={"blockers": []})):
            return ready.assess(ROOT, "1.5.3", COMMIT, facts, mode="operate", online=True, prior=prior, now=central.NOW)

    def test_official_production_then_tag_runs_then_publication_then_sites(self):
        draft = self.assess(*self.inputs(published=False))
        self.assertEqual(draft["next"], ["review_publish_preconditions"])
        self.assertIsNone(draft["pins"]["published_sha"])
        self.assertEqual(draft["publication"]["refs"]["release_id"], PIN["release_id"])
        self.assertTrue(draft["acceptance"]["MAC_REINSTALL_ELIGIBLE"])
        self.assertFalse(draft["acceptance"]["PUBLICATION_VERIFIED"] or draft["acceptance"]["PUBLISH_ELIGIBLE"])
        source, facts = self.inputs()
        result = self.assess(source, facts, prior=draft)
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["next"], ["review_post_publication_health"])
        self.assertEqual(result["publication"]["refs"]["install_receipt"], source.verify())
        self.assertTrue(result["acceptance"]["PRODUCTION_VERIFIED"] and result["acceptance"]["REINSTALL_VERIFIED"]
                        and result["acceptance"]["PUBLICATION_VERIFIED"])
        self.assertTrue(result["publication"]["demo_verified"] and result["publication"]["manual_verified"])

    def test_each_missing_permission_holds_the_release_even_with_valid_public_assets(self):
        for published in (False, True):
            for action, reason in (("production", "production_scope_unconfirmed"), ("tag", "tag_scope_unconfirmed"),
                                   ("publish", "install_only_scope")):
                with self.subTest(published=published, action=action):
                    source, facts = self.inputs(published=published)
                    del facts["approvals"][action]
                    result = self.assess(source, facts)
                    self.assertIn(reason, result["blockers"])
                    self.assertFalse(result["acceptance"]["MAC_REINSTALL_ELIGIBLE"]
                                     or result["acceptance"]["PUBLICATION_VERIFIED"])
                    self.assertFalse(result["publication"]["demo_verified"] or result["publication"]["manual_verified"])
                    self.assertNotIn(result["next"], (["review_publish_preconditions"], ["review_post_publication_health"]))

    def test_tag_and_checks_come_before_the_request_to_approve_publication(self):
        source, facts = self.inputs(published=False)
        del facts["approvals"]["publish"], facts["approvals"]["tag"]
        del facts["runs"]["ci"]
        with patch.dict(source.data, {f"git/ref/tags/{TAG}": None}):
            self.assertEqual(self.assess(source, facts)["next"], ["confirm_tag_scope"])
        facts["approvals"]["tag"] = {"sha": COMMIT, "ref": "issue:2"}
        self.assertEqual(self.assess(source, facts)["next"], ["check_tag_ci_and_install"])
        facts["runs"]["ci"] = 75
        self.assertEqual(self.assess(source, facts)["next"], ["confirm_install_only_scope"])

    def test_conflicting_operation_receipts_never_suggest_replaying_publication(self):
        for published, action, status in ((False, "publish", "verified"), (False, "publish", "unknown"),
                                          (True, "publish", "absent"), (True, "tag", "absent")):
            with self.subTest(published=published, action=action, status=status):
                source, facts = self.inputs(published=published)
                facts["operations"] = {action: {"status": status, "sha": COMMIT, "ref": "receipt:2"}}
                result = self.assess(source, facts)
                self.assertIn("reconcile_" + action, result["blockers"])
                self.assertEqual(result["next"], ["reconcile_" + action])
                self.assertFalse(result["acceptance"]["MAC_REINSTALL_ELIGIBLE"])

    def test_production_and_both_push_attempts_must_precede_publication(self):
        for applied, reason in ((PUBLISHED + 3600, "production_after_publication"),
                                (PUBLISHED - 60, "production_after_publication"),
                                (PUBLISHED - 1850, "tag_check_time")):
            with self.subTest(applied=applied):
                result = self.assess(*self.inputs(applied=applied))
                self.assertIn(reason, result["blockers"])
                self.assertFalse(result["acceptance"]["PUBLICATION_VERIFIED"])
                self.assertNotIn("review_production_preconditions", result["next"])
        for number in (75, 76):
            for field, stamp in (("created_at", None), ("created_at", "2026-01-01T23:20:00"),
                                 ("updated_at", "2026-01-02T00:00:01Z"), ("updated_at", "2026-01-01T22:00:00Z")):
                with self.subTest(number=number, field=field, stamp=stamp):
                    source, facts = self.inputs()
                    source.data[f"actions/runs/{number}"][field] = stamp
                    result = self.assess(source, facts)
                    self.assertIn("tag_check_time", result["blockers"])
                    self.assertFalse(result["acceptance"]["MAC_REINSTALL_ELIGIBLE"])

    def test_draft_and_published_commit_must_match_official_main(self):
        for published in (False, True):
            source, facts = self.inputs(published=published)
            source.data["git/ref/heads/main"]["object"]["sha"] = PREVIOUS
            with self.subTest(published=published), self.assertRaisesRegex(ValueError, "main_release_mismatch"):
                self.assess(source, facts)

    def test_premerge_application_never_becomes_proof_when_main_is_updated(self):
        source, facts = self.inputs(published=False)
        applied = {"status": "verified", "sha": COMMIT, "ref": "receipt:7"}
        facts["operations"] = {"merge": dict(applied, status="absent"), "production": applied}
        early = self.assess(source, facts)
        self.assertIn("production_main_unconfirmed", early["production"]["blockers"])
        self.assertFalse(early["acceptance"]["PRODUCTION_VERIFIED"])
        self.assertEqual(early["next"], ["reconcile_merge"])
        facts["operations"]["merge"] = dict(applied, ref="receipt:8")
        later = self.assess(source, facts, prior=early)
        for attempt in (later, self.assess(*self.inputs(), prior=later)):
            self.assertIn("production_before_main", attempt["production"]["blockers"])
            self.assertFalse(attempt["acceptance"]["MAC_REINSTALL_ELIGIBLE"])
            self.assertFalse(attempt["acceptance"]["PUBLICATION_VERIFIED"])

        # Changing a timestamp cannot turn the same early receipt into a new application.
        earlier = dict(early, updated_at="2026-01-01T00:01:00+00:00")
        retried = self.assess(source, facts, prior=earlier)
        self.assertLess(retried["production"]["unmerged_at"], retried["production"]["applied_at"])
        self.assertIn("production_before_main", retried["production"]["blockers"])
        self.assertFalse(retried["acceptance"]["MAC_REINSTALL_ELIGIBLE"])

    def test_only_new_files_can_be_added_after_a_partial_upload(self):
        source, facts = self.inputs(published=False)
        rows = [attachment(n, name, raw) for n, (name, raw) in enumerate(source.prepare().items(), 81)]
        source.release["assets"] = rows[:1]
        partial = self.assess(source, facts)
        source.release["assets"] = []
        with self.assertRaisesRegex(ValueError, "historical_pin_changed"):
            self.assess(source, facts, prior=partial)
        source.release["assets"] = rows
        complete = self.assess(source, facts, prior=partial)
        self.assertEqual(complete["next"], ["review_publish_preconditions"])
        self.assertTrue(self.assess(*self.inputs(), prior=complete)["acceptance"]["PUBLICATION_VERIFIED"])
        for published in (False, True):
            for changed in ("image", "receipt", "receipt_content"):
                with self.subTest(published=published, changed=changed):
                    other, fresh = self.inputs(published=False)
                    if changed == "receipt_content":
                        other.data.update(contents("deployment/sdc-release-owner.json", b'{"other":true}'))
                    other.release["assets"] = [attachment(n, name, raw)
                                               for n, (name, raw) in enumerate(other.prepare().items(), 81)]
                    if published:
                        other.publish()
                        other.data[f"releases/tags/{TAG}"] = other.release
                    if changed != "receipt_content":
                        other.release["assets"][int(changed == "receipt")]["id"] = 91
                    with self.assertRaisesRegex(ValueError, "historical_pin_changed"):
                        self.assess(other, fresh, prior=complete)

    def test_changed_ids_or_rebuilt_receipt_cannot_replace_the_publication_record(self):
        for change in ("image_id", "receipt_id", "receipt_digest"):
            with self.subTest(change=change):
                source, facts = self.inputs()
                saved = self.assess(source, facts)
                if change == "receipt_digest":
                    source.data.update(contents("deployment/sdc-release-owner.json", b'{"changed":true}'))
                    source.release.update(draft=True, immutable=False, published_at=None)
                    source.publish()
                else:
                    source.release["assets"][int(change == "receipt_id")]["id"] = 99
                self.assertNotEqual(source.verify(), saved["publication"]["refs"]["install_receipt"])
                with self.assertRaisesRegex(ValueError, "historical_pin_changed"):
                    self.assess(source, facts, prior=saved)


class InstallCaptureTest(unittest.TestCase):
    def capture(self, setting, *, dedicated=True, draft=False):
        source, facts = observations(published=not draft)
        endpoints(source, setting)
        reads = Counter()

        def read(path, **options):
            reads[path] += 1
            if path == MANUAL and isinstance(setting, OSError):
                raise setting
            return source.api(path, **options)

        supplied = {"runs": {"ci": 75, "install": 76}, "publication": facts, "pins": {"release_sha": COMMIT}}
        if dedicated:
            supplied["distribution"] = "mac-reinstall"
        previous, published, snapshot = github.capture("1.5.3", supplied, read=read)
        self.assertEqual(previous["tag"], "v1.5.2")
        self.assertEqual(published, None if draft else PIN)
        self.assertTrue(snapshot.keys().isdisjoint(("approved", "manual_approved", "distribution", "install_receipt")))
        self.assertFalse(inspect(snapshot)["reinstall_verified"])
        return snapshot, reads

    def test_only_the_declared_distribution_captures_receipt_sources_once_for_offline_replay(self):
        snapshot, reads = self.capture(None)
        self.assertEqual(set(reads.values()), {1})
        for path in install.FILES:
            self.assertIn(f"contents/{path}?ref={COMMIT}", snapshot["github"])
        self.assertIs(snapshot["manual"]["enabled"], False)
        self.assertIs(snapshot["manual"]["missing"], True)
        report = inspect(dict(snapshot, distribution="mac-reinstall", approved=True, manual_approved=True))
        self.assertTrue(report["manual_verified"] and report["reinstall_verified"])
        other, reads = self.capture(None, dedicated=False)
        self.assertIsNone(other["manual"]["enabled"])
        self.assertFalse(any(path.startswith("contents/") for path in reads))
        self.assertFalse(inspect(dict(other, distribution="mac-reinstall", approved=True))["reinstall_verified"])

    def test_draft_uses_the_unique_release_id_and_captures_sources_once(self):
        snapshot, reads = self.capture(None, draft=True)
        self.assertEqual(set(reads.values()), {1})
        self.assertTrue({LIST, DRAFT, f"git/ref/heads/{TAG}"} <= reads.keys())
        report = inspect(dict(snapshot, distribution=install.DISTRIBUTION, approved=True))
        self.assertTrue(report["reinstall_eligible"])
        self.assertFalse(report["reinstall_verified"] or report["manual_verified"] or report["demo_verified"])
        self.assertEqual(report["refs"]["release_id"], PIN["release_id"])

    def test_explicit_off_and_unknown_settings_cannot_use_the_operator_route(self):
        for setting in ({"value": "off"}, {"value": "on"}, OSError(), {}, {"value": False},
                        {"value": ""}, {"value": "unknown"}):
            with self.subTest(setting=setting):
                snapshot, _ = self.capture(setting)
                self.assertIs(snapshot["manual"]["missing"], False)
                report = inspect(dict(snapshot, distribution="mac-reinstall", approved=True, manual_approved=True))
                self.assertTrue(report["reinstall_verified"])
                self.assertFalse(report["manual_verified"])
                self.assertEqual(next_steps(report, permissions={"manual": {"sha": COMMIT, "ref": "issue:1"}}),
                                 ["check_manual_settings"])
                if setting != {"value": "on"}:
                    del snapshot["manual"]["route"]
                    automatic = inspect(dict(snapshot, distribution="mac-reinstall", approved=True))
                    self.assertFalse(automatic["manual_verified"])
                    self.assertEqual(next_steps(automatic), ["check_manual_settings"])
