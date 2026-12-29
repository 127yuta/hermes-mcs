"""Observe checkout, origin tags and published releases through bounded, owned reads."""
import re
import subprocess
import time
import urllib.error
import urllib.request

import mcs_util
import owned_process
import update_policy

# Every inherited GIT_* variable is dropped: GIT_DIR, object paths and config
# overrides would otherwise redirect or rewrite what the named checkout reads.
_GIT_ENV_DENIED = {
    "SSH_ASKPASS", "PAGER",
    "http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
}

# Refuse even the initial HTTP redirect. Only _github_origin maps the two historical repositories.
# scripts/mcs_upgrade.py keeps a self-contained copy (a test pins equality).
GIT_NO_REDIRECT_ENV = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "http.followRedirects",
    "GIT_CONFIG_VALUE_0": "false",
}

GIT_ENV = {"GIT_HTTP_LOW_SPEED_LIMIT": "1000",
           "GIT_HTTP_LOW_SPEED_TIME": "30",
           "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_CONFIG_GLOBAL": "/dev/null",
           **GIT_NO_REDIRECT_ENV}
REMOTE_TIMEOUT_S = 15
LOCAL_TIMEOUT_S = 30
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# scripts/mcs_upgrade.py keeps a self-contained copy of the release check (a test pins equality).
GITHUB_REMOTE_RE = re.compile(
    r"^(?:https://(?:[^/@?#\\\s]+@)?github\.com(?::443)?/|ssh://git@github\.com(?::22)?/|git@github\.com:)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$", re.ASCII | re.IGNORECASE)
RELEASE_TIMEOUT_S = 15
RELEASE_LIMIT = 1024 * 1024
RELEASE_CHECKS = 10    # newest tags asked about before giving up for the day


class DiscoveryError(Exception):
    """Git discovery failure with the existing sanitized diagnostic token."""


def drop_git_variables(environment) -> None:
    """Remove inherited GIT_* variables; scripts/mcs_upgrade.py keeps its own stdlib copy."""
    for key in [key for key in environment if key.startswith("GIT_")]:
        del environment[key]


def _github_origin(remote: str) -> tuple[str | None, str]:
    """Return the Release repository and the Git target for this effective origin."""
    match = GITHUB_REMOTE_RE.fullmatch(remote.removesuffix("\n"))
    if not match:
        return None, "origin"
    repository = "/".join(match.groups())
    if repository.lower() not in {"127yuta/hermes-mcs", "yusuketakuma/hermes-mcs"}:
        return repository, "origin"
    # insteadOf matches prefixes, including unrelated repositories such as hermes-mcs-tools.
    # Rebuild only the exact old URLs, preserving the transport but never copying credentials.
    prefix = {"https": "https://github.com/", "ssh": "ssh://git@github.com/",
              "git@github.com": "git@github.com:"}[remote.partition(":")[0].lower()]
    current = "127yuta/machisoi"
    return current, prefix + current + ".git"


class UnverifiedOrigin(Exception):
    """The selected Git destination cannot be verified safely."""


def _run_git(args, timeout, run, env):
    """Resolve origin locally within the same budget as the network command."""
    if args[0] not in ("ls-remote", "fetch") or "origin" not in args:
        return run(args, timeout, env)
    deadline = time.monotonic() + timeout

    def remaining():
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise subprocess.TimeoutExpired(args, timeout)
        return budget

    lookup = ["remote", "get-url", "origin"]
    origin = run(lookup, min(timeout, LOCAL_TIMEOUT_S), env)
    if origin.returncode:
        # A failed lookup is never a partial fetch, even when moved tags are tolerated.
        raise subprocess.CalledProcessError(origin.returncode, lookup)
    _, target = _github_origin(origin.stdout)
    url = origin.stdout.removesuffix("\n") if target == "origin" else target
    if url.lower().startswith(("https://", "http://")):
        # A matching http.<url> setting outranks the general ban. A user-specific
        # setting could still win if we stripped credentials from an unmapped URL.
        if not re.fullmatch(r"https?://[^/@?#\\\s]+(?:/[^@?#\\\s]*)?", url, re.IGNORECASE):
            raise UnverifiedOrigin
        env = {**env, "GIT_CONFIG_COUNT": "2",
               "GIT_CONFIG_KEY_1": f"http.{url}.followRedirects", "GIT_CONFIG_VALUE_1": "false"}
    if target != "origin":
        # A literal URL goes through Git's insteadOf rules again. Expand it locally
        # and refuse any change to the generated destination before contacting it.
        resolved = run(["ls-remote", "--get-url", target], min(remaining(), LOCAL_TIMEOUT_S), env)
        if resolved.returncode or resolved.stdout.removesuffix("\n") != target:
            raise UnverifiedOrigin
    command = list(args)
    command[command.index("origin")] = target
    return run(command, remaining(), env)


def git(args: list[str], timeout: int = LOCAL_TIMEOUT_S, *,
        checkout, environment) -> subprocess.CompletedProcess:
    env = {key: value for key, value in environment.items() if key not in _GIT_ENV_DENIED}
    drop_git_variables(env)
    env.update(GIT_ENV)

    def run(command, budget, environment):
        return owned_process.run_owned(["/usr/bin/git", "-C", checkout, *command], budget, environment)

    try:
        result = _run_git(args, timeout, run, env)
        if result.returncode != 0:
            result.stderr = f"exit={result.returncode}"
        return result
    except UnverifiedOrigin:
        raise DiscoveryError(f"git_failed: {args[0]} (origin_unverified)") from None
    except subprocess.CalledProcessError as e:
        if e.cmd == ["remote", "get-url", "origin"]:
            raise DiscoveryError(f"git_failed: {args[0]} (origin_unverified)") from None
        raise DiscoveryError(f"git_failed: {args[0]} (exit={e.returncode})") from None
    except subprocess.TimeoutExpired as e:
        raise DiscoveryError("git_timeout: " + " ".join(args[:1])) from e
    except OSError as e:
        raise DiscoveryError("git_spawn_failed") from e


def git_output(args: list[str], timeout: int = LOCAL_TIMEOUT_S, *,
               checkout, environment) -> str:
    r = git(args, timeout, checkout=checkout, environment=environment)
    if r.returncode != 0:
        raise DiscoveryError("git_failed: " + " ".join(args[:1])
                          + f" (exit={r.returncode})")
    return r.stdout


def remote_tag_sha(tag: str, *, checkout, environment) -> str | None:
    """Peeled commit sha for <tag> at origin, or None when origin has no
    such tag; a failed query raises DiscoveryError. Queries both the
    ref and its ^{} peel — a lightweight tag returns only the direct
    line, whose sha IS the commit (S15)."""
    r = git(["ls-remote", "origin",
              f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
             timeout=REMOTE_TIMEOUT_S, checkout=checkout, environment=environment)
    if r.returncode != 0:
        # a failed query is not "the tag moved": None stays "no such ref at origin"
        raise DiscoveryError(f"git_failed: ls-remote (exit={r.returncode})")
    direct = peeled = None
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/tags/{tag}^{{}}":
            peeled = sha.strip()
        elif ref == f"refs/tags/{tag}":
            direct = sha.strip()
    sha = peeled or direct
    return sha if sha and COMMIT_SHA_RE.fullmatch(sha) else None


def github_repository(*, checkout, environment) -> str:
    """The origin's ``owner/name`` on github.com; any other origin cannot confirm a release."""
    remote = git_output(["remote", "get-url", "origin"], checkout=checkout, environment=environment)
    repository, _ = _github_origin(remote)
    if repository is None:
        raise DiscoveryError("release_unconfirmed: origin")
    return repository


def release_published(repository: str, tag: str, include_prerelease: bool = False) -> bool:
    """Whether GitHub publicly serves a Release for <tag>. A draft or a bare tag
    answers 404 without credentials; any other failure is unconfirmed and raises."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/releases/tags/{tag}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "mcs-update"})
    try:
        with mcs_util.no_proxy_opener(mcs_util.NoRedirect).open(request, timeout=RELEASE_TIMEOUT_S) as response:
            raw = response.read(RELEASE_LIMIT + 1)
        if len(raw) > RELEASE_LIMIT:
            raise ValueError("too large")
        release = mcs_util.strict_json(raw.decode("utf-8"))
        if (release["tag_name"] != tag or type(release["draft"]) is not bool
                or type(release["prerelease"]) is not bool):
            raise ValueError("release_unconfirmed")
        return not release["draft"] and (include_prerelease or not release["prerelease"])
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            return False
        raise DiscoveryError(f"release_unconfirmed: http {error.code}") from None
    except Exception as error:  # noqa: BLE001 -- network, TLS and malformed answers all mean "ask again later"
        raise DiscoveryError("release_unconfirmed: " + type(error).__name__) from None


def still_published(tag, include_prerelease=False, *, checkout, environment) -> bool:
    """``release_published`` for the repository this checkout updates from."""
    return release_published(github_repository(checkout=checkout, environment=environment), tag, include_prerelease)


def detect_latest(include_prerelease: bool = False, *, checkout,
                  environment) -> tuple[str | None, str | None]:
    """(tag, peeled commit sha) of the semver-max tag at origin that has a published Release.
    Peeled ^{} lines win over the direct tag-object line (B2); a
    lightweight tag only has the direct line, which IS the commit."""
    r = git(["ls-remote", "--tags", "origin"], timeout=REMOTE_TIMEOUT_S, checkout=checkout, environment=environment)
    if r.returncode != 0:
        raise DiscoveryError("ls-remote failed: " + r.stderr.strip()[:200])
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        sha = sha.strip()
        if not ref.startswith("refs/tags/") or not COMMIT_SHA_RE.fullmatch(sha):
            continue
        name = ref[len("refs/tags/"):]
        if name.endswith("^{}"):
            peeled[name[:-3]] = sha
        else:
            direct[name] = sha
    keys = {name: update_policy.version_key(name) for name in direct}
    # the name breaks ties, so v1.2.3 and 1.2.3 never pick randomly
    newest = sorted((name for name, key in keys.items() if key and (include_prerelease or key[3])),
                    key=lambda name: (keys[name], name), reverse=True)
    if not newest:
        return None, None
    repository = github_repository(checkout=checkout, environment=environment)
    for name in newest[:RELEASE_CHECKS]:
        if release_published(repository, name, include_prerelease):
            return name, peeled.get(name) or direct[name]
    if len(newest) > RELEASE_CHECKS:
        raise DiscoveryError("release_unconfirmed: too many unpublished tags")
    return None, None


def current_version(*, checkout, environment) -> tuple[str | None, str | None]:
    """(nearest ancestor release tag under update_policy.release_tag, HEAD sha).
    Tags that only look like versions (v1garbage) are excluded by name, so an
    older valid release behind them is still found; None when there is none."""
    patterns = ["--match", "v[0-9]*", "--match", "[0-9]*"]
    try:
        names = git_output(["tag", "--list", "v[0-9]*", "[0-9]*"],
                           checkout=checkout, environment=environment).split()
        # refnames cannot hold *, ? or [, so a tag name is its own exact pattern
        excludes = [arg for name in names if not update_policy.release_tag(name)
                    for arg in ("--exclude", name)]
        tag = git_output(["describe", "--tags", "--abbrev=0", *patterns, *excludes],
                         checkout=checkout, environment=environment).strip()
    except DiscoveryError:
        tag = None
    if not update_policy.release_tag(tag):
        tag = None
    return tag, git_output(["rev-parse", "HEAD"], checkout=checkout, environment=environment).strip()
