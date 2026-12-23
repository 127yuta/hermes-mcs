"""Resolve the latest published GitHub release tag for PR hygiene checks."""
from __future__ import annotations

import os
import re
import sys

from pr_branch_sync import GitHubError, gh_api

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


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


if __name__ == "__main__":
    print("tag=" + published_release_tag(os.environ))
