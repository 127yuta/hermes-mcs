"""Keep the PR approval baseline and resolve public sites by highest released stable version."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

from pr_branch_sync import GitHubError, gh_api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcs/ops/update"))
try:
    from update_policy import version_key
finally:
    sys.path.pop(0)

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


class Unverified(ValueError):
    """The first public stable release or its tag could not be confirmed."""


def _check(condition, reason):
    if not condition:
        raise Unverified(reason)


def site_version(tag):
    """Only canonical version tags may identify a published site."""
    key = version_key(tag)
    _check(key and key[3] and max(key[:3]) <= 2**31 - 1
           and tag == "v" + ".".join(map(str, key[:3])), "noncanonical version")
    return key


def _stable_tags(api):
    tags = {}
    page = 1
    while True:
        rows = api(f"tags?per_page=100&page={page}")
        _check(isinstance(rows, list) and len(rows) <= 100, "invalid tag page")
        for row in rows:
            name, commit = row["name"], row["commit"]["sha"]
            _check(isinstance(name, str) and name and name not in tags and _SHA.fullmatch(commit), "unstable tag list")
            tags[name] = commit
        if len(rows) < 100:
            break
        page += 1
    # Match update_discovery. The release publisher explicitly sets make_latest=false.
    ordered = sorted(((key, name) for name in tags if (key := version_key(name)) and key[3]), reverse=True)
    return {name: tags[name] for _, name in ordered[:10]}


def _pin(api, tag, commit, release_id, expected):
    ref = api(f"git/ref/tags/{tag}")
    target = ref["object"]
    oid = target["sha"]
    _check(ref["ref"] == f"refs/tags/{tag}" and _SHA.fullmatch(oid), "wrong tag reference")
    if expected is not None:
        _check(oid == expected["tag_object"], "wrong tag reference")
    if target["type"] == "tag":
        annotated = api(f"git/tags/{oid}")
        _check(annotated["tag"] == tag and annotated["sha"] == oid, "wrong tag object")
        target = annotated["object"]
    _check(target["type"] == "commit" and target["sha"] == commit, "wrong tag commit")
    if expected is not None:
        _check(commit == expected["commit"], "wrong tag commit")
    return {"tag": tag, "release_id": release_id, "tag_object": oid, "commit": commit}


def _publication(api, tag):
    release = api(f"releases/tags/{tag}", allow_missing=True)
    if release is None:
        return None
    _check(release["tag_name"] == tag and type(release["draft"]) is bool
           and type(release["prerelease"]) is bool, "unconfirmed release")
    return None if release["draft"] or release["prerelease"] else release


def site_release(api, expected=None):
    """Pin the highest published version. A registered release is a constraint, never a fallback."""
    try:
        tags = _stable_tags(api)
        if expected is not None:
            site_version(expected["tag"])
            _check(expected["tag"] in tags, "registered tag missing from the first ten stable tags")
        for tag, commit in tags.items():
            release = _publication(api, tag)
            if release is None:
                if expected is not None and tag == expected["tag"]:
                    break
                continue
            site_version(tag)
            number = release["id"]
            _check(type(number) is int and 0 < number <= 2**53 - 1
                   and (expected is None or tag == expected["tag"] and number == expected["release_id"]),
                   "different or unverified public release")
            return _pin(api, tag, commit, number, expected), release
        raise Unverified("tag is not publicly released")
    except (KeyError, TypeError):
        raise Unverified("incomplete release") from None


def stable_release(repo: str, api=gh_api) -> dict:
    """Resolve the demo and its compatibility checks against one public release."""
    if not _REPO.fullmatch(repo):
        raise ValueError("unexpected repository")
    pin, _ = site_release(lambda path, **options: api(f"repos/{repo}/{path}", **options))
    return pin


if __name__ == "__main__":
    if sys.argv[1:] == ["--stable"]:
        for key, value in stable_release(os.environ["GITHUB_REPOSITORY"]).items():
            print(f"{key}={value}")
    else:
        print("tag=" + published_release_tag(os.environ))
