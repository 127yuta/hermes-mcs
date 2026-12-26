"""Pin the latest stable release from synthetic GitHub answers."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

CI = Path(__file__).resolve().parents[2] / "ci"
sys.path.insert(0, str(CI))
try:
    spec = importlib.util.spec_from_file_location("published_release", CI / "published_release.py")
    published = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(published)
finally:
    sys.path.remove(str(CI))
REPO = "example/board"
COMMIT, TAG_OBJECT = "a" * 40, "b" * 40


def github(*, release=None, ref=None, annotated=None):
    answers = {
        "tags?per_page=100&page=1": [{"name": "v1.5.1", "commit": {"sha": COMMIT}}],
        "releases/tags/v1.5.1": {"tag_name": "v1.5.1", "id": 7, "draft": False, "prerelease": False, **(release or {})},
        "git/ref/tags/v1.5.1": {"ref": "refs/tags/v1.5.1", "object": {"type": "tag", "sha": TAG_OBJECT}, **(ref or {})},
        f"git/tags/{TAG_OBJECT}": {"tag": "v1.5.1", "sha": TAG_OBJECT, "object": {"type": "commit", "sha": COMMIT},
                                  **(annotated or {})},
    }
    return lambda path, **opts: answers[path.removeprefix(f"repos/{REPO}/")]


class StableReleaseTest(unittest.TestCase):
    def test_annotated_and_lightweight_tags_lead_to_the_released_commit(self):
        expected = {"tag": "v1.5.1", "release_id": 7, "tag_object": TAG_OBJECT, "commit": COMMIT}
        self.assertEqual(published.stable_release(REPO, github()), expected)
        lightweight = github(ref={"object": {"type": "commit", "sha": COMMIT}})
        self.assertEqual(published.stable_release(REPO, lightweight), {**expected, "tag_object": COMMIT})

    def test_drafts_prereleases_and_unclear_tags_are_never_the_stable_release(self):
        cases = {
            "draft": {"release": {"draft": True}}, "prerelease": {"release": {"prerelease": True}},
            "unknown state": {"release": {"draft": None}}, "candidate": {"release": {"tag_name": "v1.5.1-rc1"}},
            "no tag": {"release": {"tag_name": None}}, "no id": {"release": {"id": None}},
            "similar tag": {"ref": {"ref": "refs/tags/v1.5.10"}},
            "tree": {"ref": {"object": {"type": "tree", "sha": COMMIT}}},
            "short": {"ref": {"object": {"type": "tag", "sha": "b" * 7}}},
            "empty": {"ref": {"object": None}},
            "renamed": {"annotated": {"tag": "v1.5.0"}},
            "nested": {"annotated": {"object": {"type": "tag", "sha": COMMIT}}},
        }
        for name, change in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                published.stable_release(REPO, github(**change))
        with self.assertRaises(ValueError):
            published.stable_release("example/board/../other", github())

    def test_a_newer_release_wins_even_when_an_older_release_is_marked_latest(self):
        replies = {
            "tags?per_page=100&page=1": [
                {"name": tag, "commit": {"sha": COMMIT}}
                for tag in ("v1.5.9", "v1.5.10", "v1.5.11", "v1.5.12", "v1.5.13-rc1")
            ],
            "releases/tags/v1.5.12": None,
            "releases/tags/v1.5.11": {"tag_name": "v1.5.11", "id": 11, "draft": True, "prerelease": False},
            "releases/tags/v1.5.10": {"tag_name": "v1.5.10", "id": 10, "draft": False, "prerelease": False},
            "git/ref/tags/v1.5.10": {"ref": "refs/tags/v1.5.10", "object": {"type": "commit", "sha": COMMIT}},
            "releases/latest": {"tag_name": "v1.5.9", "id": 9, "draft": False, "prerelease": False},
        }
        seen = []

        def api(path, *, allow_missing=False):
            key = path.removeprefix(f"repos/{REPO}/")
            self.assertEqual(allow_missing, key.startswith("releases/tags/"))
            seen.append(key)
            return replies[key]

        self.assertEqual(published.stable_release(REPO, api)["tag"], "v1.5.10")
        self.assertEqual(seen, list(replies)[:-1])
        replies["releases/tags/v1.5.12"] = {"tag_name": "v1.5.12", "draft": None, "prerelease": False}
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            published.stable_release(REPO, api)

    def test_only_an_explicit_404_is_a_missing_release(self):
        path = "repos/example/board/releases/tags/v1.5.3"
        for code, answer, expected in (
            (1, "HTTP/2.0 404 Not Found\n\n{}", None),
            (0, "HTTP/2.0 200 OK\nDate: now\n\n{\"id\": 12}", {"id": 12}),
            (1, "HTTP/2.0 403 Forbidden\n\n{}", "error"),
            (1, "HTTP/2.0 500 Error\n\n{}", "error"),
            (1, '{"status":"404"}', "error"),
            (0, "HTTP/2.0 200 OK\n\nnull", "error"),
            (0, "HTTP/2.0 200 OK\n\n", "error"),
        ):
            response = subprocess.CompletedProcess([], code, stdout=answer, stderr="Not Found")
            with self.subTest(answer=answer), patch("subprocess.run", return_value=response) as run:
                if expected == "error":
                    with self.assertRaises(published.GitHubError):
                        published.gh_api(path, allow_missing=True)
                else:
                    self.assertEqual(published.gh_api(path, allow_missing=True), expected)
                self.assertEqual(run.call_args.args[0], ["gh", "api", "--include", path])
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, stdout="{}", stderr="missing")):
            with self.assertRaises(published.GitHubError):
                published.gh_api(path)

    def test_a_refused_request_is_not_mistaken_for_a_missing_release(self):
        def refused(path):
            raise published.GitHubError("rate limit")
        with self.assertRaises(published.GitHubError):
            published.stable_release(REPO, refused)


if __name__ == "__main__":
    unittest.main()
