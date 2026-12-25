"""Resolve the latest published GitHub release: its tag for PR checks, its exact commit for the demo."""
from __future__ import annotations

import os
import re
import sys

from pr_branch_sync import GitHubError, gh_api

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
_SHA = re.compile(r"[0-9a-f]{40}")


def published_release_tag(env, api=gh_api) -> str:
    """Return the latest non-draft, non-prerelease tag name, or '' when unavailable."""
    repo = env.get("GH_REPO") or env.get("GITHUB_REPOSITORY") or ""
    if not _REPO.fullmatch(repo):
        return ""
    try:
        release = api(f"repos/{repo}/releases/latest")
    except (GitHubError, OSError, ValueError) as exc:
        print(f"warning: could not resolve published release tag: {exc}", file=sys.stderr)
        return ""
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        return ""
    tag = release.get("tag_name")
    return tag if isinstance(tag, str) else ""


def _target(data) -> tuple[str, str]:
    kind, sha = data["object"]["type"], data["object"]["sha"]
    if kind not in ("commit", "tag") or not _SHA.fullmatch(sha):
        raise ValueError("unexpected tag target")
    return kind, sha


def stable_release(repo: str, api=gh_api) -> dict:
    """Pin the latest stable release to its tag object and commit.

    Raises GitHubError when GitHub cannot answer and ValueError when the answer is not a stable release.
    """
    if not _REPO.fullmatch(repo):
        raise ValueError("unexpected repository")
    release = api(f"repos/{repo}/releases/latest")
    try:
        tag, number = release["tag_name"], release["id"]
        if (release["draft"] is not False or release["prerelease"] is not False or type(number) is not int
                or not _TAG.fullmatch(tag)):
            raise ValueError("not a stable release")
        ref = api(f"repos/{repo}/git/ref/tags/{tag}")
        if ref["ref"] != f"refs/tags/{tag}":
            raise ValueError("another tag was returned")
        kind, tag_object = _target(ref)
        commit = tag_object
        if kind == "tag":
            annotated = api(f"repos/{repo}/git/tags/{tag_object}")
            kind, commit = _target(annotated)
            if annotated["tag"] != tag or kind != "commit":
                raise ValueError("the tag does not name a commit")
    except (KeyError, TypeError):
        raise ValueError("incomplete release") from None
    return {"tag": tag, "release_id": number, "tag_object": tag_object, "commit": commit}


if __name__ == "__main__":
    if sys.argv[1:] == ["--stable"]:
        for key, value in stable_release(os.environ["GITHUB_REPOSITORY"]).items():
            print(f"{key}={value}")
    else:
        print("tag=" + published_release_tag(os.environ))
