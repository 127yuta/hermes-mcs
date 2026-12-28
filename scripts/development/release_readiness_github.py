"""Read the canonical public release and optional exact GitHub workflow observations. Never write."""
from __future__ import annotations

import release_readiness_git as git
from release_readiness_policy import positive
from release_readiness_publication import REPO, install, published_release


def _read(path, **options):
    return published_release.gh_api(f"repos/{REPO}/{path}", **options)


def _setting(read, path, key, expected, *, explicit_off=False):
    try:
        response = read(path, allow_missing=True)
    except (published_release.GitHubError, OSError, ValueError):
        return None
    if response is None:
        return False if explicit_off else None
    if not isinstance(response, dict) or type(response.get(key)) is not type(expected):
        return None
    if explicit_off and response[key] not in ("on", "off"):
        return None
    return response[key] == expected


def capture(version, facts, *, repo=None, read=_read):
    """Use the same stable-version resolver as the installer and site publisher.

    After release, resolve the immediately preceding version again without treating
    the new release itself as a migration origin. Never fall back to /latest.
    """
    if not hasattr(published_release, "site_release"):
        raise ValueError("release_resolver_unavailable")
    tag = "v" + version
    cache = {}

    def api(path, **options):
        if path not in cache:
            cache[path] = read(path, **options)
        return cache[path]

    newest, document = published_release.site_release(api)
    published = None
    if newest["tag"] == tag:
        published = newest
        previous, _ = published_release.site_release(
            lambda path, **opts: None if path == f"releases/tags/{tag}" else api(path, **opts))
    else:
        previous = newest
    if published_release.site_version(previous["tag"]) >= published_release.site_version(tag):
        raise ValueError("target_superseded")
    ref = api(f"git/ref/tags/{tag}", allow_missing=True)
    if ref and ref["object"]["type"] == "tag":
        oid = ref["object"]["sha"]
        if not git.SHA.fullmatch(oid):
            raise ValueError("invalid_tag_object")
        api(f"git/tags/{oid}")
    source = facts.get("publication", {})
    dedicated = tag == install.TAG and facts.get("distribution") == install.DISTRIBUTION
    publication = {k: source[k] for k in ("config", "record", "github_checks") if k in source}
    publication["immutable_enabled"] = _setting(read, "immutable-releases", "enabled", True)
    for key, name in (("demo", "CAREBOARD_PUBLIC"), ("manual", "MACHISOI_MANUAL_PUBLIC")):
        publication[key] = dict(source.get(key, {}))
        publication[key]["enabled"] = _setting(read, "actions/variables/" + name, "value", "on",
                                                explicit_off=dedicated and key == "manual")
    publication["github"] = cache
    if dedicated and published:
        # Preserve only GitHub responses in the transient cache. The verdict
        # is recomputed against the two operator-selected workflow attempts.
        try:
            install.verify_public(api, published, document)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            pass
    if facts.get("pins", {}).get("release_sha") and not published:
        main = read("git/ref/heads/main")
        target = facts["pins"]["release_sha"]
        head = main["object"]["sha"]
        if main["ref"] != "refs/heads/main" or main["object"]["type"] != "commit":
            raise ValueError("main_release_mismatch")
        if head != target:
            # After tagging, the publisher accepts a newer main that contains the tag.
            # The first two-site build specifically requires main to remain at v1.5.2.
            if (not ref or repo is None or version == "1.5.2" or dedicated
                    or not git.is_ancestor(repo, target, git.commit(repo, head))):
                raise ValueError("main_release_mismatch")
            published_release._pin(api, tag, target, None, None)
    for key, workflow in (("ci", "ci"), ("install", "fresh-install"), ("publisher", "release-publish"),
                          ("build", "careboard-demo")):
        run_id = facts.get("runs", {}).get(key)
        if run_id is None:
            continue
        if not positive(run_id):
            raise ValueError("invalid_run")
        prefix = f"actions/runs/{run_id}"
        run = api(prefix)
        attempt = run["run_attempt"]
        if run["id"] != run_id or not positive(attempt):
            raise ValueError("unexpected_run")
        jobs = (prefix + "/jobs?per_page=100&filter=latest" if key == "build"
                else f"{prefix}/attempts/{attempt}/jobs?per_page=100")
        snapshot = {"run": run, "workflow": api(f"actions/workflows/{workflow}.yml"), "jobs": api(jobs)}
        if key in ("publisher", "build"):
            name = "publication-record" if key == "publisher" else f"careboard-site-{run_id}-{attempt}"
            snapshot["artifacts"] = read(f"{prefix}/artifacts?name={name}&per_page=100")
        if key == "build":
            for field in ("prepared", "both_sites_verified"):
                snapshot[field] = source.get(key, {}).get(field) is True
        publication[key] = snapshot
    return previous, published, publication
