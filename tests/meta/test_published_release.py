"""Pin the latest stable release from synthetic GitHub answers."""
import importlib.util
from pathlib import Path
import sys
import unittest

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
        "releases/latest": {"tag_name": "v1.5.1", "id": 7, "draft": False, "prerelease": False, **(release or {})},
        "git/ref/tags/v1.5.1": {"ref": "refs/tags/v1.5.1", "object": {"type": "tag", "sha": TAG_OBJECT}, **(ref or {})},
        f"git/tags/{TAG_OBJECT}": {"tag": "v1.5.1", "object": {"type": "commit", "sha": COMMIT}, **(annotated or {})},
    }
    return lambda path: answers[path.removeprefix(f"repos/{REPO}/")]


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

    def test_a_refused_request_is_not_mistaken_for_a_missing_release(self):
        def refused(path):
            raise published.GitHubError("rate limit")
        with self.assertRaises(published.GitHubError):
            published.stable_release(REPO, refused)


if __name__ == "__main__":
    unittest.main()
