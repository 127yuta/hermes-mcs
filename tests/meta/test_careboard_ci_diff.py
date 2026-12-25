"""Build synthetic Git object graphs without hooks, credentials, author settings or network access."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/ci_diff.py"
spec = importlib.util.spec_from_file_location("ci_diff", SCRIPT)
diff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diff)


class ChangedPathsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "--quiet", "--template=", "--object-format=sha1")
        self.blob = self.git("hash-object", "-w", "--stdin", data=b"synthetic\n")

    def git(self, *args, data=b""):
        env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "HOME": str(self.repo), "GIT_ALLOW_PROTOCOL": ""}
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
                              cwd=self.repo, input=data, capture_output=True, env=env, timeout=15,
                              check=True).stdout.decode("ascii").strip()

    def snapshot(self, names, *parents):
        self.git("read-tree", "--empty")
        index = "".join(f"100644 {self.blob}\t{name}\0" for name in names)
        self.git("update-index", "-z", "--index-info", data=index.encode())
        tree = self.git("write-tree")
        links = "".join(f"parent {item}\n" for item in parents)
        synthetic = "Fixture <fixture@example.invalid> 1000000000 +0000"
        content = f"tree {tree}\n{links}author {synthetic}\ncommitter {synthetic}\n\nfixture\n"
        sha = self.git("hash-object", "-w", "-t", "commit", "--stdin", data=content.encode())
        (self.repo / ".git/HEAD").write_text(sha + "\n", encoding="ascii")
        return sha

    def test_cumulative_main_diff_covers_superseded_pushes_and_both_rename_paths(self):
        first = self.snapshot(["mcs/core/previous.py"])
        middle = self.snapshot(["mcs/core/current.py"], first)
        last = self.snapshot(["mcs/core/current.py", "docs/手 順.md"], middle)
        with patch.dict(os.environ, {"GIT_DIR": str(self.repo / "unrelated")}):
            self.assertEqual(["docs/手 順.md", "mcs/core/current.py", "mcs/core/previous.py"],
                             diff.changed_paths(self.repo, last, base=first))
        self.assertEqual(["docs/手 順.md"], diff.changed_paths(self.repo, last, base=middle))
        self.assertEqual([], diff.changed_paths(self.repo, last, base=last))
        (self.repo / ".git/shallow").write_text(middle + "\n")
        self.assertIsNone(diff.changed_paths(self.repo, last, base=first))

    def test_missing_invalid_or_diverged_successful_base_does_not_use_last_push(self):
        unrelated = self.snapshot(["mcs/core/other.py"])
        last = self.snapshot(["README.md"])
        for base in (None, "", "HEAD", "0" * 40, "f" * 40, unrelated):
            with self.subTest(base=base):
                self.assertIsNone(diff.changed_paths(self.repo, last, base=base))

    def test_pr_compares_merge_result_with_first_parent_even_at_fetch_depth_two(self):
        origin = self.snapshot([])
        base = self.snapshot(["README.md", "mcs/core/removed.py"], origin)
        branch = self.snapshot(["docs/guide.md"], origin)
        candidate = self.snapshot(["README.md", "docs/guide.md", "mcs/core/merged.py"], base, branch)
        shallow = self.repo / ".git/shallow"
        shallow.write_text(f"{base}\n{branch}\n")
        self.assertEqual(["docs/guide.md", "mcs/core/merged.py", "mcs/core/removed.py"],
                         diff.changed_paths(self.repo, candidate, base=base, head=branch))
        shallow.write_text(candidate + "\n")
        self.assertIsNone(diff.changed_paths(self.repo, candidate, base=base, head=branch))
        with self.assertRaises(ValueError):
            diff.changed_paths(self.repo, candidate, base=branch, head=base)

    def test_a_synchronized_branch_has_the_same_changes_as_the_merge_it_replaces(self):
        origin = self.snapshot(["mcs/core/removed.py"])
        base = self.snapshot(["README.md", "mcs/core/removed.py"], origin)
        branch = self.snapshot(["docs/guide.md"], origin)
        files = ["README.md", "docs/guide.md"]
        merge = self.snapshot(files, base, branch)
        changes = diff.changed_paths(self.repo, merge, base=base, head=branch)
        head = self.snapshot(files, branch, base)
        shallow = self.repo / ".git/shallow"
        shallow.write_text(f"{base}\n{branch}\n")
        self.assertEqual(["docs/guide.md", "mcs/core/removed.py"], changes)
        self.assertEqual(changes, diff.changed_paths(self.repo, head, base=base))
        shallow.unlink()
        moved = self.snapshot(["README.md", "mcs/core/next.py"], base)
        (self.repo / ".git/HEAD").write_text(head + "\n", encoding="ascii")
        self.assertIsNone(diff.changed_paths(self.repo, head, base=moved))

    def test_wrong_checkout_or_invalid_sha_is_rejected_even_when_there_is_no_base(self):
        first = self.snapshot([])
        last = self.snapshot(["README.md"], first)
        for sha in (None, "--help", "HEAD", last[:12], last + "\n", "g" * 40, first):
            with self.subTest(sha=sha), self.assertRaises(ValueError):
                diff.changed_paths(self.repo, sha, base=None)
        with self.assertRaises(ValueError):
            diff.changed_paths(self.repo / "missing", last, base=first)

    def test_only_a_two_parent_merge_with_the_pr_head_second_is_accepted(self):
        base = self.snapshot(["README.md"])
        branch = self.snapshot(["example.md"], base)
        candidate = self.snapshot([], base, branch)
        for first, second in ((branch, base), ("HEAD", branch), (base, ""), (None, branch),
                              (base, "b" * 40)):
            with self.subTest(base=first, head=second), self.assertRaises(ValueError):
                diff.changed_paths(self.repo, candidate, base=first, head=second)
        for parents in ((), (base,), (base, branch, candidate)):
            other = self.snapshot(["other.md"], *parents)
            with self.subTest(count=len(parents)), self.assertRaises(ValueError):
                diff.changed_paths(self.repo, other, base=base, head=branch)

    def test_stacked_pr_virtual_merge_of_the_lower_pr_is_accepted(self):
        trunk = self.snapshot(["mcs/core/trunk.py"])
        base = self.snapshot(["mcs/core/trunk.py", "README.md"], trunk)
        virtual_base = self.snapshot(["mcs/core/trunk.py", "README.md"], trunk, base)
        branch = self.snapshot(["mcs/core/trunk.py", "README.md", "docs/guide.md"], base)
        candidate = self.snapshot(["mcs/core/trunk.py", "README.md", "docs/guide.md"], virtual_base, branch)
        self.assertEqual(["docs/guide.md"], diff.changed_paths(self.repo, candidate, base=base, head=branch))

    def test_pr_uses_the_merge_first_parent_when_the_event_base_is_stale(self):
        trunk = self.snapshot(["mcs/core/trunk.py"])
        stale = self.snapshot(["mcs/core/trunk.py", "README.md"], trunk)
        moved = self.snapshot(["mcs/core/trunk.py", "mcs/core/next.py", "README.md"], stale)
        branch = self.snapshot(["mcs/core/trunk.py", "README.md", "docs/guide.md"], stale)
        candidate = self.snapshot(["mcs/core/trunk.py", "mcs/core/next.py", "README.md", "docs/guide.md"],
                                  moved, branch)
        shallow = self.repo / ".git/shallow"
        shallow.write_text(f"{moved}\n{branch}\n")
        self.assertEqual(["docs/guide.md"], diff.changed_paths(self.repo, candidate, base=stale, head=branch))

    def test_malformed_or_failed_diff_cannot_be_read_as_an_empty_diff(self):
        sha = "a" * 40
        for result in (b"README.md", b"abc\0\0", b"\0", b"\xff\0",
                       subprocess.TimeoutExpired("git", 60), subprocess.CalledProcessError(1, "git")):
            with self.subTest(result=result), patch.object(diff, "_git", side_effect=[sha.encode(), b"", result]):
                self.assertIsNone(diff.changed_paths(self.repo, sha, base="b" * 40))


if __name__ == "__main__":
    unittest.main()
