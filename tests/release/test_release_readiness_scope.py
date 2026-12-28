"""一時リポジトリと合成した GitHub 応答で、対象版と目視結果の結び付きを確認する。"""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/development"))
import release_readiness_scope as scope  # noqa: E402


CODE = "mcs/sample.py"
TEST = "tests/test_sample.py"
CHANGE = "changes/archive/1.6.0/item.json"
VERSION = "1.6.0"
DATE = "2026-10-01T00:00:00Z"


def history_reference(number, kind="Issue"):
    path = "issues" if kind == "Issue" else "pull"
    return {"__typename": kind, "number": number, "url": f"https://github.com/127yuta/machisoi/{path}/{number}"}


class HistoricalReferenceTest(unittest.TestCase):
    subjects = (b"Merge pull request #12 from fixture/example\n"
                b"fix: repeated issue (#13)\nfix: another reference (#13)\n"
                b"feat: squash (#14)\nfix: same number as merge (#12)\n")

    def required(self, rows, *, issues=None, pulls=None):
        blockers = set()
        with patch.object(scope.git, "_run", return_value=self.subjects):
            required = scope._historical_pulls(Path("."), "a" * 40, "b" * 40, rows,
                                                issues or {}, pulls or {}, blockers)
        return required, blockers

    def test_only_verified_issue_suffixes_are_removed(self):
        issue = history_reference(13)
        self.assertEqual(self.required([], issues={13: issue}), ({12, 13, 14}, set()))
        self.assertEqual(self.required([issue, history_reference(14, "PullRequest")]), ({12, 14}, set()))
        self.assertEqual(self.required([issue], issues={13: {"number": 13}}), ({12, 14}, set()))
        self.assertEqual(self.required([history_reference(12, "PullRequest")]), ({12, 13, 14}, set()))

    def test_ambiguous_or_contradictory_type_evidence_never_hides_a_pr(self):
        issue = history_reference(13)
        for rows in (
            None, {}, [None], [issue, issue], [issue, history_reference(13, "PullRequest")],
            [history_reference(12)], [history_reference(15)], [dict(issue, number=True)],
            [dict(issue, number="13")], [dict(issue, number=14)], [dict(issue, __typename="PullRequest")],
            [dict(issue, __typename="unknown")], [dict(issue, pull_request={})], [{"number": 13}],
            [dict(issue, url="https://github.com/other/machisoi/issues/13")],
            [dict(issue, url=issue["url"] + "?redirect=1")], [dict(issue, url=history_reference(13, "PullRequest")["url"])],
        ):
            with self.subTest(rows=rows):
                required, blockers = self.required(rows)
                self.assertTrue(blockers)
                self.assertEqual(required, {12, 13, 14})
        for rows, issues, pulls in (
            ([issue], {}, {13: {"number": 13}}),
            ([issue], {13: {"number": 13, "pull_request": {}}}, {}),
            ([issue], {13: {"number": 13, "__typename": "PullRequest"}}, {}),
            ([history_reference(13, "PullRequest")], {13: {"number": 13}}, {}),
        ):
            self.assertEqual(self.required(rows, issues=issues, pulls=pulls),
                             ({12, 13, 14}, {"scope_history_unverified"}))


class ReleaseReadinessScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name)

        def git(*args):
            env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
            return subprocess.check_output(
                ["/usr/bin/git", "-c", "user.email=fixture@example.invalid", "-c", "user.name=Fixture",
                 "-c", "core.hooksPath=/dev/null", *args], cwd=cls.repo, env=env, text=True,
            ).strip()

        def snapshot(*parents, subject="fixture"):
            git("add", ".")
            return git("commit-tree", git("write-tree"), "-m", subject, *parents)

        git("init", "-q", "--template=")
        (cls.repo / "README.md").write_text("旧版\n")
        cls.base = snapshot()
        change = {
            "category": "added", "title": "合成例", "summary": "薬局以外の職種は未提供です。",
            "upgrade": "移行後は再起動してください。", "details": [],
            "refs": [CODE, "mcs/", "#10", "#11", cls.base[:12]],
        }
        for path, body in {
            CODE: "enabled = False\n", TEST: "from mcs.sample import enabled\ndef test_disabled():\n    assert not enabled\n",
            "README.md": "薬局以外は未提供です。\n通知と表現候補は既定で無効です。\n移行後に旧版へ戻せません。\n再起動が必要です。\n",
            "CHANGELOG.md": "## [1.6.0]\n既定で無効です。\n## [1.5.0]\n既定で有効です。\n",
            "docs/roadmap/tasks.md": "#10 は v1.7.0 へ延期。\n#10 は v1.7.0 へ延期しません。\n",
            "docs/guides/example.md": "表現候補は初期設定で無効です。\n",
            CHANGE: json.dumps(change),
            "changes/archive/1.5.0/old.json": "{}",
        }.items():
            (cls.repo / path).parent.mkdir(exist_ok=True, parents=True)
            (cls.repo / path).write_text(body)
        cls.sha = snapshot("-p", cls.base)
        cls.merged = snapshot("-p", cls.sha, subject="Merge pull request #12 from fixture/example")
        cls.omitted = snapshot("-p", cls.merged, subject="feat: 合成例 (#13)")
        (cls.repo / CODE).unlink()
        (cls.repo / "changes/test.json").write_text(json.dumps(change | {"refs": ["no-such-file.py"]}))
        cls.bad_sha = snapshot("-p", cls.sha)

    def setUp(self):
        issue = {
            "number": 10, "state": "closed", "updated_at": DATE, "labels": [{"name": "v1.6.0"}],
            "body": "### 完了と判断する条件\n合成例の要件\n### タスク\n- [x] 修正\n"
                    "### 必要になりそうなこと\n- [ ] 実機作業\n### 経緯\nv1.7.0 へ延期\n",
        }
        pull = {"number": 11, "body": "<!-- Closes #99 -->\n\nCloses #10\n`Related: #99`\n",
                "merged_at": DATE, "merge_commit_sha": self.sha}
        evidence = {"candidate_sha": self.sha, "implementation": [CODE], "tests": [TEST]}
        self.facts = {
            "complete": True, "issues": [issue], "pulls": [pull], "base_sha": self.base,
            "reviews": [dict(evidence, number=10, issue_updated_at=DATE, status="verified", remaining=[],
                             changes=[CHANGE], verification={"head_sha": self.sha, "id": 77,
                                                            "conclusion": "success", "status": "completed"})],
            "claims": [dict(evidence, topic=topic, documents=[f"README.md#L{i}"], matches=True)
                       for i, topic in enumerate(("availability", "defaults", "migration", "restart"), 1)],
        }

        self.facts["claims"][1]["documents"].extend(["CHANGELOG.md#L2", "docs/guides/example.md#L1"])

    def check(self, facts=None, sha=None):
        return scope.check_scope(self.repo, VERSION, sha or self.sha, self.facts if facts is None else facts)

    def test_complete_flag_cannot_hide_merged_or_squashed_pulls(self):
        self.assertEqual(scope.git.pull_numbers(self.repo, self.base, self.omitted), {12, 13})
        report = self.check(sha=self.omitted)
        self.assertIn("scope_historical_pull_missing", report["blockers"])
        self.assertEqual(report["missing_pulls"], [12, 13])
        empty = dict(self.facts, issues=[], reviews=[], pulls=[])
        self.assertIn("scope_inventory_empty", self.check(empty)["blockers"])

    def test_historical_issue_neither_requires_current_review_nor_resolves_a_current_link(self):
        for row in self.facts["reviews"] + self.facts["claims"]:
            row["candidate_sha"] = self.omitted
        self.facts["reviews"][0]["verification"]["head_sha"] = self.omitted
        self.facts["historical_references"] = [history_reference(13)]
        self.assertEqual(self.check(sha=self.omitted)["missing_pulls"], [12])
        self.facts["pulls"].append({"number": 12, "merged_at": DATE, "merge_commit_sha": self.merged, "body": ""})
        report = self.check(sha=self.omitted)
        self.assertTrue(report["ok"], report)
        self.assertEqual([row["number"] for row in report["issues"]], [10])
        self.assertEqual(report["pulls"], [11, 12])
        self.assertNotIn("https://github.com", json.dumps(report))
        self.facts["pulls"][-1]["body"] = "Closes #13"
        self.assertIn("scope_linked_issue_missing", self.check(sha=self.omitted)["blockers"])

    def test_fixed_candidate_and_filtered_report(self):
        self.facts["issues"][0]["body"] += "合成の自由記述\n"
        self.facts["pulls"][0]["body"] += "合成の自由記述\n"
        result = self.check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["issues"][0]["requirements"], [2, 4])
        self.assertEqual(result["issues"][0]["run_id"], 77)
        self.assertEqual(result["counts"]["verified"], 1)
        self.assertEqual(result["changes"], {"total": 1, "resolved": 1})
        self.assertNotIn("合成の自由記述", json.dumps(result, ensure_ascii=False))

    def test_closed_and_related_never_suffice(self):
        self.facts["pulls"][0]["body"] = "Related: #10, #12\n"
        del self.facts["reviews"]
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["status"], "owner_pending")
        self.assertIn("scope_linked_issue_missing", result["blockers"])
        self.assertEqual(result["issues"][0]["pulls"], [{"number": 11, "link": "related"}])

    def test_open_candidate_pull_and_local_issue_urls(self):
        self.facts["pulls"][0] = {
            "number": 11, "state": "open", "head": {"sha": self.sha},
            "body": "Fixes https://github.com/127yuta/machisoi/issues/10\n"
                    "Related: other/project#52\nCloses yusuketakuma/hermes-mcs#12",
        }
        result = self.check()
        self.assertEqual(result["pulls"], [11])
        self.assertEqual(result["issues"][0]["pulls"], [{"number": 11, "link": "closes"}])
        self.assertIn("scope_linked_issue_missing", result["blockers"])

    def test_repository_rename_preserves_issue_links_only_in_this_project(self):
        for path in ("127yuta/machisoi", "127yuta/hermes-mcs", "yusuketakuma/hermes-mcs"):
            with self.subTest(path=path):
                self.facts["pulls"][0]["body"] = (
                    f"Fixes {path}#10\nRelated: other/machisoi#42\nCloses 127yuta/hermes-mcs-other#43")
                result = self.check()
                self.assertEqual(result["issues"][0]["pulls"], [{"number": 11, "link": "closes"}])
                self.assertNotIn("scope_linked_issue_missing", result["blockers"])

    def test_proof_must_match_current_issue_candidate_and_test(self):
        for fields, expected in [
            ({"verification": {"id": 1, "head_sha": self.base, "status": "completed",
                               "conclusion": "success"}}, "unverified"),
            ({"tests": [CODE]}, "unverified"),
            ({"tests": ["tests/test_unknown.py"]}, "unverified"),
            ({"candidate_sha": self.base}, "owner_pending"),
            ({"issue_updated_at": "earlier"}, "owner_pending"),
            ({"implementation": ["../untrusted"]}, "owner_pending"),
            ({"changes": ["changes/archive/1.5.0/old.json"]}, "owner_pending"),
            ({"status": "required_missing", "remaining": [2]}, "required_missing"),
            ({"status": "device_pending"}, "device_pending"),
            ({"status": "partial", "remaining": [4]}, "partial"),
        ]:
            with self.subTest(fields=fields):
                facts = deepcopy(self.facts)
                facts["reviews"][0].update(fields)
                result = self.check(facts)
                self.assertFalse(result["ok"])
                self.assertEqual(result["issues"][0]["status"], expected)

    def test_open_task_remains_partial(self):
        issue = self.facts["issues"][0]
        issue["body"] = issue["body"].replace("[x]", "[ ]")
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["status"], "partial")
        self.assertEqual(result["issues"][0]["remaining"], [4])

    def test_deferral_needs_remaining_work_and_a_decision_for_the_future_version(self):
        review = self.facts["reviews"][0]
        review.update(status="deferred", deferred_to="1.7.0", remaining=[2])
        for evidence, expected in [(8, True), ("docs/roadmap/tasks.md#L1", True),
                                   ("docs/roadmap/tasks.md#L2", False), ("README.md#L2", False),
                                   (42, False), (True, False)]:
            with self.subTest(evidence=evidence):
                review["decision"] = evidence
                result = self.check()
                self.assertEqual(result["ok"], expected)
        review.update(decision=8, remaining=[])
        self.assertIn("scope_deferral_unconfirmed", self.check()["blockers"])
        review.update(deferred_to="1.6.0", remaining=[2])
        self.assertFalse(self.check()["ok"])

    def test_missing_or_contradictory_claims_never_pass_by_keyword(self):
        for proof in ({"matches": None}, {"matches": False}, {"matches": 1},
                      {"candidate_sha": self.base}, {"documents": ["README.md#L100"]},
                      {"documents": ["CHANGELOG.md#L4"]}, {"tests": ["README.md"]},
                      {"implementation": [TEST]}):
            with self.subTest(proof=proof):
                facts = deepcopy(self.facts)
                facts["claims"][1].update(proof)
                result = self.check(facts)
                self.assertFalse(result["ok"])
                self.assertIn("defaults", result["claims"]["pending_topics"])
        self.facts["claims"].pop()
        self.assertIn("restart", self.check()["claims"]["pending_topics"])

    def test_one_document_does_not_cover_a_second_claim_on_the_same_topic(self):
        self.facts["claims"][1]["documents"].pop()
        result = self.check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["claims"]["pending_references"],
                         [{"topic": "defaults", "document": "docs/guides/example.md#L1"}])

    def test_ambiguous_scope_or_unknown_remaining_work_is_not_counted_as_verified(self):
        for issue, review in [({"labels": ["v1.7.0"]}, {}), ({}, {"remaining": [100]})]:
            with self.subTest(issue=issue, review=review):
                facts = deepcopy(self.facts)
                facts["issues"][0].update(issue)
                facts["reviews"][0].update(review)
                result = self.check(facts)
                self.assertFalse(result["ok"])
                self.assertEqual(result["counts"]["verified"], 0)

    def test_inventory_and_history_fail_closed(self):
        self.assertIn("scope_inventory_incomplete", self.check({})["blockers"])
        self.assertIn("scope_change_unresolved", self.check(sha=self.bad_sha)["blockers"])
        self.assertIn("scope_candidate_unverified", self.check(sha="HEAD")["blockers"])
        self.facts["base_sha"] = self.bad_sha
        self.facts["pulls"][0]["merge_commit_sha"] = self.bad_sha
        self.facts["issues"] *= 2
        result = self.check()
        self.assertIn("scope_invalid_or_duplicate_entry", result["blockers"])
        self.assertIn("scope_base_unverified", result["blockers"])
        self.assertIn("scope_pull_not_in_candidate", result["blockers"])
