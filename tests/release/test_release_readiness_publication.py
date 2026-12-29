"""Synthetic observations for tag checks, publication and both live sites. Never contact a service."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "scripts/development"), str(ROOT / "tests/meta"), *sys.path]):
    import release_readiness_policy as policy
    import release_readiness_publication as check
    from test_manual_publish import COMMIT, HEAD, OID, registration

NOW = datetime(2030, 1, 2, tzinfo=UTC)
TAG = "v1.5.4"
REPO = {"id": check.POLICY["repository_id"], "owner": {"id": check.POLICY["repository_owner_id"]},
        "full_name": check.REPO}


def run(number, workflow, jobs, *, branch=TAG, event="push", sha=COMMIT):
    path = f".github/workflows/{workflow}.yml"
    workflow_id = check.POLICY["ci_workflow_id"] if workflow == "ci" else 1000 + number
    completed = {"status": "completed", "conclusion": "success", "run_attempt": 2, "head_sha": sha}
    return {
        "workflow": {"id": workflow_id, "path": path, "state": "active"},
        "run": {**completed, "id": number, "workflow_id": workflow_id, "path": path, "head_branch": branch,
                "event": event, "repository": deepcopy(REPO), "head_repository": deepcopy(REPO)},
        "jobs": {"total_count": len(jobs), "jobs": [
            dict(completed, name=name, id=100 * number + index, run_id=number)
            for index, name in enumerate(jobs)]},
    }


def artifact(number, name, sha):
    return {"total_count": 1, "artifacts": [{
        "id": number + 30, "name": name, "digest": "sha256:" + "4" * 64,
        "size_in_bytes": 2000, "expired": False, "created_at": (NOW - timedelta(hours=1)).isoformat(),
        "expires_at": (NOW + timedelta(days=1)).isoformat(),
        "workflow_run": {"id": number, "head_branch": "main", "head_sha": sha,
                         "repository_id": REPO["id"], "head_repository_id": REPO["id"]},
    }]}


def observations(tag=TAG):
    first = tag == "v1.5.2"
    facts = {
        "immutable_enabled": not first,
        "ci": run(51, "ci", check.LANES, branch=tag),
        "install": run(52, "fresh-install", ("install (standalone)", "install (hermes)"), branch=tag),
        "github": {
            "tags?per_page=100&page=1": [{"name": tag, "commit": {"sha": COMMIT}}],
            f"git/ref/tags/{tag}": {"ref": f"refs/tags/{tag}", "object": {"type": "tag", "sha": OID}},
            f"git/tags/{OID}": {"sha": OID, "tag": tag, "object": {"type": "commit", "sha": COMMIT}},
            f"releases/tags/{tag}": {"id": 42, "tag_name": tag, "draft": False, "prerelease": False,
                                     "immutable": not first, "published_at": (NOW - timedelta(days=1)).isoformat()},
        },
        "github_checks": {"title": True, "body": True, "display": True, "assets": True},
    }
    for index, name in enumerate(("demo", "manual"), 1):
        worker = "machisoi-" + name
        facts[name] = {
            "tag": tag, "commit": COMMIT, "enabled": not first or name == "demo",
            "worker": worker, "url": f"https://{worker}.phcs.workers.dev/",
            "version_id": f"{index:08d}-0000-4000-8000-000000000001", "percentage": 100, "preview_urls": False,
            "checks": {"content": True, "headers": True, "marker": True, "not_found": True},
            "operations": dict.fromkeys(check.SITE_OPERATIONS[name], True),
        }
    if first:
        build = run(53, "careboard-demo", ("build", "resolve", "deploy"), branch="main", event="workflow_dispatch")
        for job in build["jobs"]["jobs"][1:]:
            job["conclusion"] = "skipped"
        build.update(artifacts=artifact(53, "careboard-site-53-2", COMMIT), prepared=True, both_sites_verified=True)
        facts["build"] = build
    else:
        facts["config"] = dict.fromkeys(("main_only", *check.REQUIRED_VARS, *check.PUBLISH_INPUTS), True)
        publisher = run(71, "release-publish", ("verify-register",), branch="main", event="workflow_run", sha=HEAD)
        publisher["artifacts"] = artifact(71, "publication-record", HEAD)
        facts["publisher"] = publisher
        facts["record"] = registration()
        for key in ("record", "verification"):
            facts["record"][key]["source"].update(repository_id=REPO["id"],
                                                  repository_owner_id=REPO["owner"]["id"], tag=tag)
    return facts


def inspect(facts, tag=TAG):
    return check.check_publication(tag[1:], COMMIT, facts, now=NOW)


class PublicationTest(unittest.TestCase):
    def test_mutable_or_unverified_settings_prevent_automatic_publication(self):
        for setting in (None, 1, False):
            facts = observations()
            facts["immutable_enabled"] = setting
            report = inspect(facts)
            self.assertTrue(report["tag_checks"])
            self.assertFalse(report["publish_eligible"])
            self.assertIn("immutable_setting_unconfirmed", report["blockers"])

    def test_success_redacts_responses_and_preserves_inputs(self):
        facts = observations()
        facts["ci"]["run"]["extra"] = facts["manual"]["account"] = "private-synthetic-field"
        before = deepcopy(facts)
        with patch("subprocess.Popen", side_effect=AssertionError("process")), \
                patch("socket.create_connection", side_effect=AssertionError("network")):
            report = inspect(facts)
        self.assertEqual(before, facts)
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["install_only"])
        self.assertTrue(all(report[key] for key in ("tag_checks", "publish_eligible", "github_verified",
                                                    "publication_verified", "demo_verified", "manual_verified")))
        self.assertFalse(report["first_delivery_verified"])
        self.assertEqual(report["refs"]["ci"]["attempt"], 2)
        self.assertEqual(report["refs"]["publisher"]["artifact_id"], 101)
        self.assertNotIn("private-synthetic-field", json.dumps(report))

    def test_unobserved_and_malformed_inputs_do_not_pass(self):
        for data in ({}, None, dict.fromkeys(observations(), ["private-synthetic-field"])):
            report = inspect(data)
            self.assertFalse(any(v for k, v in report.items() if k not in ("blockers", "refs")))
            self.assertNotIn("private-synthetic-field", json.dumps(report))
        for invalid in ("v01.5.3", "v1.5.1", "v1.5.3-rc"):
            self.assertEqual(inspect(observations(), invalid)["blockers"], ["publication_target"])

    def test_tag_and_install_require_complete_single_attempt(self):
        for key in ("ci", "install"):
            for field, updates in (
                ("run", {"event": "pull_request"}), ("run", {"head_branch": "main"}),
                ("run", {"path": ".github/workflows/other.yml"}), ("run", {"head_sha": HEAD}),
                ("run", {"head_repository": {"id": 111}}), ("run", {"conclusion": "cancelled"}),
                ("job", {"head_sha": HEAD}), ("job", {"run_id": 61}), ("job", {"run_attempt": 1}),
                ("job", {"id": True}), ("job", {"conclusion": "skipped"}), ("job", {"status": "queued"}),
                ("jobs", {"total_count": 0}),
            ):
                with self.subTest(key=key, field=field, change=updates):
                    facts = observations()
                    part = facts[key]
                    (part["jobs"]["jobs"][0] if field == "job" else part[field]).update(updates)
                    report = inspect(facts)
                    self.assertIn("tag_" + key, report["blockers"])
                    self.assertFalse(report["tag_checks"])
                    self.assertFalse(report["publish_eligible"])

    def test_missing_duplicate_and_wrong_tag_reference(self):
        for scenario in ("missing", "duplicate", "same_id", "moved"):
            with self.subTest(scenario=scenario):
                facts = observations()
                listing = facts["ci"]["jobs"]
                jobs = listing["jobs"]
                if scenario == "missing":
                    jobs.pop()
                elif scenario == "duplicate":
                    jobs.append(dict(jobs[0], id=76))
                elif scenario == "same_id":
                    jobs[1]["id"] = jobs[0]["id"]
                else:
                    facts["github"][f"git/tags/{OID}"]["object"]["sha"] = HEAD
                listing["total_count"] = len(jobs)
                self.assertFalse(inspect(facts)["tag_checks"])

    def test_config_is_not_registration_and_no_value_is_reproduced(self):
        for key in observations()["config"]:
            with self.subTest(key=key):
                facts = observations()
                facts["config"][key] = "private-synthetic-field"
                report = inspect(facts)
                self.assertFalse(report["publish_eligible"])
                self.assertTrue(report["publication_verified"])
                self.assertNotIn("private-synthetic-field", json.dumps(report))

    def test_no_draft_prerelease_future_or_older_release(self):
        for change in ({"draft": True}, {"prerelease": True}, {"published_at": (NOW + timedelta(days=1)).isoformat()},
                       {"tag_name": "v1.5.2"}, {"newer": True}):
            with self.subTest(change=change):
                facts = observations()
                github = facts["github"]
                release = github["releases/tags/" + TAG]
                if "newer" in change:
                    github["tags?per_page=100&page=1"].append({"name": "v1.5.5", "commit": {"sha": HEAD}})
                    github["releases/tags/v1.5.5"] = dict(release, tag_name="v1.5.5")
                else:
                    release.update(change)
                report = inspect(facts)
                self.assertFalse(report["github_verified"])
                self.assertFalse(report["publication_verified"])
                self.assertFalse(report["demo_verified"])

    def test_rendering_and_registration_are_separate_observations(self):
        facts = observations()
        del facts["github_checks"]["display"]
        report = inspect(facts)
        self.assertFalse(report["github_verified"])
        self.assertIn("github_checks", report["blockers"])
        self.assertTrue(report["publication_verified"])

    def test_enabling_immutable_does_not_change_a_mutable_release(self):
        facts = observations()
        facts["github"]["releases/tags/" + TAG]["immutable"] = False
        report = inspect(facts)
        self.assertTrue(report["github_verified"])
        self.assertFalse(report["publish_eligible"])
        self.assertFalse(report["publication_verified"])

    def test_registration_limits_apply_to_manual_only(self):
        for field, change in (
            ("release", {"immutable": False}), ("run", {"head_branch": "other"}),
            ("job", {"name": "publish"}), ("job", {"run_attempt": 1}), ("job", {"conclusion": "failure"}),
            ("artifact", {"expired": True}), ("artifact", {"expires_at": NOW.isoformat()}),
            ("artifact", {"created_at": (NOW - timedelta(days=90)).isoformat()}),
            ("record", {"dry_run": True}), ("proof", {"publisher_run_id": 88}), ("proof", {"publisher_run_attempt": 1}),
            ("source", {"tag_oid": "f" * 40}),
        ):
            with self.subTest(field=field, change=change):
                facts = observations()
                pub = facts["publisher"]
                targets = {"release": facts["github"]["releases/tags/" + TAG], "run": pub["run"],
                           "job": pub["jobs"]["jobs"][0], "artifact": pub["artifacts"]["artifacts"][0],
                           "record": facts["record"], "proof": facts["record"]["verification"],
                           "source": facts["record"]["record"]["source"]}
                targets[field].update(change)
                report = inspect(facts)
                self.assertTrue(report["github_verified"])
                self.assertTrue(report["demo_verified"])
                self.assertFalse(report["publication_verified"])
                self.assertFalse(report["manual_verified"])

    def test_each_live_site_needs_its_own_delivery_and_operations(self):
        for name, other in (("demo", "manual"), ("manual", "demo")):
            for changes in ({"worker": "machisoi-" + other}, {"url": "https://invalid.example/"},
                            {"enabled": False}, {"version_id": "unconfirmed"}, {"percentage": 50},
                            {"preview_urls": True}, {"commit": HEAD}, {"tag": "v1.5.2"},
                            {"operations": {}}, {"checks": {}}):
                with self.subTest(site=name, change=changes):
                    facts = observations()
                    facts[name].update(changes)
                    report = inspect(facts)
                    self.assertFalse(report[name + "_verified"])
                    self.assertTrue(report[other + "_verified"])

    def test_first_delivery_only_uses_confirmed_build_and_both_workers(self):
        tag = "v1.5.2"
        facts = observations(tag)
        report = inspect(facts, tag)
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["install_only"])
        self.assertTrue(report["first_delivery_verified"])
        self.assertFalse(report["publication_verified"])
        self.assertFalse(report["publish_eligible"])
        pins = dict(merged_sha=COMMIT, release_sha=COMMIT, published_sha=COMMIT)

        def follow_up(result):
            accepted = policy.decide(technical=True, production=True, final=COMMIT, publication=result)
            return policy.next_steps("operate", accepted, pins, {}, {}, prepared=True, publication=result)

        self.assertEqual(follow_up(report), ["review_post_publication_health"])
        for field, change in (("build", {"prepared": False}), ("build", {"both_sites_verified": False}),
                              ("run", {"head_sha": HEAD}), ("deploy", {"conclusion": "success"}),
                              ("artifact", {"name": "careboard-site-53-1"})):
            with self.subTest(field=field):
                trial = deepcopy(facts)
                build = trial["build"]
                {"build": build, "run": build["run"], "deploy": build["jobs"]["jobs"][2],
                 "artifact": build["artifacts"]["artifacts"][0]}[field].update(change)
                self.assertFalse(inspect(trial, tag)["first_delivery_verified"])
        partial = deepcopy(facts)
        partial["build"]["both_sites_verified"] = False
        del partial["manual"]
        state = inspect(partial, tag)
        self.assertTrue(state["demo_verified"])
        self.assertFalse(state["manual_verified"])
        self.assertFalse(state["first_delivery_verified"])
        self.assertEqual(follow_up(state), ["verify_first_delivery"])
        later = observations()
        later["build"] = facts["build"]
        del later["publisher"]
        self.assertFalse(inspect(later)["manual_verified"])
