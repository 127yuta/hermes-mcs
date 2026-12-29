"""Deliver one verified demo to Cloudflare, confirm it on the public address, and step back once if it is broken.

Only fixed codes, digests and version IDs are printed or recorded. cf, GitHub and the network can answer
with account IDs, mail addresses or request details, so their own words never leave this program.
"""
import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from http.client import HTTPException
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zipfile import BadZipFile, ZipFile
import zlib

HERE = Path(__file__).resolve().parent
DEMO, REPO = HERE.parent, HERE.parents[3]
sys.path[:0] = [str(REPO), str(REPO / "ci")]
try:
    from pr_branch_sync import GitHubError, gh_api
    from published_release import stable_release
    from scripts.development import release_install_only, release_notes
    from scripts.development.careboard_demo import map_input, site_layout
    from scripts.development.careboard_demo.cloudflare import cf_cli
finally:
    del sys.path[:2]

AGENT = "hermes-mcs-demo-check/1.0"  # workers.dev refuses the default agent of urllib
WORKFLOW = "careboard-demo.yml"
LAUNCH_TAG = "v1.5.2"
LAUNCH_WORKER = "machisoi-demo"
MARKER = "<!-- careboard-public -->"
EXIT = {
    **dict.fromkeys(("noop", "disabled", "frozen", "superseded", "needed", "healthy", "checked", "deployed", "rolled_back"), 0),
    **dict.fromkeys(("held", "refused"), 3),                     # nothing was changed
    **dict.fromkeys(("failed", "restored"), 4),                  # the new version failed, visitors have a working one
    **dict.fromkeys(("broken", "unknown", "restore_failed"), 5),  # what visitors get needs a look
}
# The outside world did not answer. One such run says nothing about the demo.
TRANSIENT = frozenset(("github_unavailable", "public_unreachable", "check_undecided", "cloudflare_unavailable"))
SETTLE_SECONDS = 120  # Cloudflare locations change over one after another
UNDECIDED = 75
MISSING_WORKER = (10007, 10090)
_VERSION_TAG = re.compile(r"cb-([0-9a-f]{16})")


class Stop(Exception):
    """End with a fixed state and reason. Never carries a message from another program."""
    def __init__(self, state, reason, **details):
        super().__init__(state, reason)
        self.state, self.reason, self.details = state, reason, details


@dataclass(frozen=True)
class Tools:
    """Everything outside this process, replaceable one by one."""
    api: Callable
    fetch: Callable        # url -> (status, {lower-case header: value}, body), OSError when unreachable
    cf: Callable           # cf_cli.run for Cloudflare only
    node: Callable         # (script, *arguments) -> exit code
    inspect: Callable      # site -> bool
    checkout: Callable     # () -> (commit, digest of the generator's inputs)
    clock: Callable = time.monotonic
    sleep: Callable = time.sleep
    artifact: Callable | None = None  # (repo, verified artifact ID) -> original ZIP bytes


# ---------- the real tools ----------

def _run(command, *, cwd, env, timeout, errors=subprocess.DEVNULL):
    """Return (exit code or None, output). cf and Chrome leave children behind, so stop the whole group."""
    with subprocess.Popen(list(map(str, command)), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=errors, start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
            return process.returncode, output
        except BaseException as problem:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if isinstance(problem, subprocess.TimeoutExpired):
                return None, b""
            raise


def _environment(*extra):
    return {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", *extra) if name in os.environ}


def _node(script, *arguments):
    # Without any credentials: this runs the public page in a browser. Its errors are about synthetic screens only.
    code, _ = _run(("node", DEMO / script, *arguments), cwd=DEMO, env=_environment(), timeout=600, errors=None)
    return UNDECIDED if code is None else code


def _inspect(site):
    with tempfile.TemporaryDirectory(prefix="careboard-inspect-") as private:
        code, _ = _run((sys.executable, "-IB", DEMO / "inspect_artifact.py", site, "--publishable",
                        "--output", Path(private, "report.json")), cwd=private, env=_environment(), timeout=300)
    return code == 0


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def _fetch(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay)
    request = urllib.request.Request(url, headers={"User-Agent": AGENT})
    try:
        try:
            reply = opener.open(request, timeout=30)
        except urllib.error.HTTPError as problem:
            reply = problem
        with reply:
            # The manual also verifies the deployed 404 page against the reviewed HTML.
            body = reply.read(site_layout.LIMIT_BYTES + 1) if reply.status in (200, 404) else b""
            return reply.status, {name.lower(): value for name, value in reply.headers.items()}, body
    except HTTPException:
        raise OSError("interrupted") from None


def _checkout():
    commit = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=REPO, text=True).strip()
    return commit, site_layout.generator_inputs(REPO, commit)


def _artifact(repo, number):
    code, raw = _run(("gh", "api", "--hostname", "github.com", f"repos/{repo}/actions/artifacts/{number}/zip"),
                     cwd=DEMO, env=_environment("GH_TOKEN"), timeout=60)
    if code != 0:
        raise GitHubError("publication record unavailable")
    return raw


def real_tools():
    return Tools(gh_api, _fetch, cf_cli.run, _node, _inspect, _checkout, artifact=_artifact)


# ---------- what is wanted and what is live ----------

def settings(folder=HERE):
    """Read the Worker name and address, and refuse any setting that could cost money or run code."""
    site = json.loads((folder / "site.json").read_bytes())
    url = site.get("url")
    if (site.keys() != {"worker", "url"} or not re.fullmatch(r"[a-z0-9-]{1,63}", site["worker"])
            or url is not None and not re.fullmatch(r"https://[a-z0-9.-]+/", url)):
        raise Stop("refused", "site_settings")
    if (folder / cf_cli.CONFIG).read_bytes() != cf_cli.config(site["worker"]):
        raise Stop("refused", "cf_settings")
    return site


def preview_isolation_check(worker_name: str, preview_url: str, folder=HERE) -> dict:
    """Ensure a preview target never shares the production Worker name or public URL."""
    prod = settings(folder)
    if worker_name == prod["worker"] or (
        prod.get("url") and preview_url.rstrip("/") == prod["url"].rstrip("/")
    ):
        raise Stop("refused", "production_isolation_violation")
    return prod


def _mode(env):
    """The owner's switch counts in Actions. A person at a terminal has already decided."""
    if env.get("GITHUB_ACTIONS") != "true":
        return "on"
    return {"on": "on", "frozen": "frozen"}.get(env.get("CAREBOARD_PUBLIC"), "disabled")


def _repository(env):
    repo = env.get("GITHUB_REPOSITORY") or env.get("GH_REPO") or ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise Stop("refused", "repository_unset")
    if "/" + repo.lower() in (release_notes.REPOSITORY_PATH, release_notes.PREVIOUS_REPOSITORY_PATH,
                              release_notes.FORMER_REPOSITORY_PATH):
        return release_install_only.REPO
    return repo


def _github(call, *arguments):
    try:
        return call(*arguments)
    except (GitHubError, OSError):
        raise Stop("refused", "github_unavailable") from None
    except (ValueError, KeyError, TypeError):
        raise Stop("refused", "github_answer") from None


def _identity(version):
    """Keep only checked fields, whoever wrote the file."""
    generator = version["generator"]
    edition = version["map"]["edition"]
    if (not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version["tag"])
            or any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (version["commit"], generator["commit"]))
            or not re.fullmatch(r"[0-9a-f]{64}", generator["inputs"])
            or not isinstance(edition, str) or date.fromisoformat(edition).isoformat() != edition):
        raise ValueError("unexpected identity")
    return {"tag": version["tag"], "commit": version["commit"], "map_edition": edition,
            "generator": {"commit": generator["commit"], "inputs": generator["inputs"]}}


def candidate_key(identity):
    """Known before a build. The commit of an unrelated change on main does not make a new candidate."""
    return site_layout.digest(site_layout.canonical(
        [identity["tag"], identity["commit"], identity["generator"]["inputs"]]))


def _same_candidate(actual, wanted):
    # Compare the edition separately to keep the keys stored in existing rollback holds valid.
    return actual["map_edition"] == wanted.get("map_edition") and candidate_key(actual) == candidate_key(wanted)


def read_public(url, tools):
    """Describe the live release, or return None when there is none yet."""
    if url is None:
        return None
    for wait in (0, 3, 10):
        tools.sleep(wait)
        try:
            status, _, body = tools.fetch(url + "version.json")
        except OSError:
            continue
        if status == 404:
            return None
        if status == 200:
            try:
                version = site_layout.read_version(body)
                return {**_identity(version), "digest": site_layout.site_digest(version),
                        "sha256": site_layout.digest(body)}
            except (ValueError, KeyError, TypeError):
                raise Stop("broken", "public_version") from None
    raise Stop("unknown", "public_unreachable")


def read_issue(repo, api):
    """Find the one open report. It also remembers which versions must not be delivered again."""
    pages = _github(api, "--paginate", "--slurp",
                    f"repos/{repo}/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100")
    for issue in (issue for page in pages for issue in page):
        body = issue.get("body") or ""
        if "pull_request" in issue or issue["user"]["login"] != "github-actions[bot]" or not body.startswith(MARKER):
            continue
        try:
            facts = json.loads(body.splitlines()[1].removeprefix("<!-- ").removesuffix(" -->"))
            return {"number": int(issue["number"]), "state": facts["state"], "reason": facts["reason"],
                    "hold": [[str(digest), key] for digest, key in facts["hold"]]}
        except (ValueError, KeyError, TypeError, IndexError):
            raise Stop("held", "issue_unreadable") from None
    return None


def _numbers(tag):
    return tuple(map(int, tag[1:].split(".")))


def _objection(mine, public, issue, repo, api, digest=None):
    """Say why this release must not replace the live one, or return None."""
    if public:
        if public["tag"] == mine["tag"] and public["commit"] != mine["commit"]:
            return "held", "tag_moved"
        if _numbers(public["tag"]) > _numbers(mine["tag"]):
            return "held", "older_release"
        theirs, ours = public["generator"]["commit"], mine["generator"]["commit"]
        if theirs != ours:
            order = _github(api, f"repos/{repo}/compare/{theirs}...{ours}")
            if order["status"] == "behind":
                return "superseded", "newer_generator"
    for held, key in issue["hold"] if issue else ():
        if key == candidate_key(mine) or digest and held == digest[:16]:
            return "held", "hold"
    return None


def _record_bytes(raw, item):
    """Verify the original GitHub archive and read only its one expected file, without extracting it."""
    if len(raw) != item["size_in_bytes"] or item["digest"] != "sha256:" + site_layout.digest(raw):
        raise ValueError("publication archive mismatch")
    with ZipFile(BytesIO(raw)) as archive:
        entry, = archive.infolist()
        if (entry.filename != "publication-record.json" or entry.orig_filename != entry.filename
                or not 0 < entry.file_size <= 128 * 1024 or entry.flag_bits & 1
                or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
            raise ValueError("unexpected publication archive")
        return archive.read(entry)


def _registered_release(env, repo, tools):
    """Use the same successful attempt, record and immutable release as the manual publisher."""
    from scripts.development.manual_site import publish as manual

    def read(path, **options):
        return tools.api(f"repos/{repo}/{path}", **options)

    publisher = manual.identify(env, read, datetime.now(UTC))
    if publisher is None:
        raise Stop("disabled", "registration_skipped")

    number = publisher["artifact_id"]
    item = read(f"actions/artifacts/{number}")
    if (tools.artifact is None or item["name"] != "publication-record" or item["expired"] is not False
            or type(item["id"]) is not int or item["id"] != number or type(item["size_in_bytes"]) is not int
            or not 0 < item["size_in_bytes"] <= manual.MIB):
        raise Stop("refused", "unconfirmed_release")
    raw = tools.artifact(repo, number)
    try:
        release = manual.verify_record(_record_bytes(raw, item), publisher)
        manual.confirm_release(read, release)
    except (AttributeError, BadZipFile, EOFError, KeyError, NotImplementedError, RecursionError, TypeError, ValueError,
            zlib.error):
        raise Stop("refused", "unconfirmed_release") from None
    return release


def _resolve_release(env, repo, tools):
    """A notification can constrain the latest stable release, never select a different one."""
    requested = env.get("REQUESTED_RELEASE_ID")
    if requested and (env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
                      or env.get("PUBLISHER_RUN_ID") or env.get("PUBLISHER_RUN_ATTEMPT")):
        raise Stop("refused", "ambiguous_release_request")
    if env.get("GITHUB_EVENT_NAME") == "workflow_run":
        return _github(_registered_release, env, repo, tools)
    release = _github(stable_release, repo, tools.api)
    # The resolver checks the numeric ID. Compare its canonical spelling even if a newer tag returned 404.
    if requested and (requested != str(release["release_id"]) or _numbers(release["tag"]) <= _numbers(LAUNCH_TAG)):
        raise Stop("refused", "unconfirmed_release")
    return release


def _verify_distribution(repo, api, release):
    """An install-only release has its own proof, never a central enrollment."""
    if repo != release_install_only.REPO or release["tag"] != release_install_only.TAG:
        return None

    def read(path, **options):
        return api(f"repos/{repo}/{path}", **options)

    document = read("releases/tags/" + release["tag"])
    return release_install_only.verify_public(read, release, document)


def plan(tools, env, *, folder=HERE):
    """Compare the latest stable release with the live one. Changes nothing."""
    mode = _mode(env)
    if mode == "disabled":
        raise Stop("disabled", "not_enabled")
    target, repo = settings(folder), _repository(env)
    release = _resolve_release(env, repo, tools)
    url = target["url"]
    launch = target["worker"] == LAUNCH_WORKER and url is not None
    if launch and _numbers(release["tag"]) < _numbers(LAUNCH_TAG):
        raise Stop("disabled", "before_launch")
    commit, inputs = tools.checkout()
    try:
        edition = map_input.pinned()["edition"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise Stop("refused", "map_input") from None
    mine = {"tag": release["tag"], "commit": release["commit"], "map_edition": edition,
            "generator": {"commit": commit, "inputs": inputs}}
    public = read_public(url, tools)
    if launch and not public and env.get("GITHUB_ACTIONS") == "true":
        # Only the operator can create the new Worker. Keep scheduled and explicit health
        # checks reporting a missing site once the launch release has been published.
        if (release["tag"] == LAUNCH_TAG and env.get("GITHUB_EVENT_NAME") != "schedule"
                and env.get("FULL") != "true"):
            raise Stop("disabled", "awaiting_first_delivery")
        raise Stop("held", "worker_missing")
    result = {"release": release, "candidate": mine, "public": public, "tag": release["tag"]}
    if public and _same_candidate(public, mine):
        return {**result, "state": "noop", "reason": "current"}
    state, reason = (_objection(mine, public, read_issue(repo, tools.api), repo, tools.api)
                     or (("frozen", "frozen") if mode == "frozen" else ("needed", "outdated" if public else "absent")))
    if state == "needed":
        proof = _github(_verify_distribution, repo, tools.api, release)
        if proof:
            result["install_receipt"] = proof
    return {**result, "state": state, "reason": reason}


# ---------- Cloudflare ----------

def _query(tools, folder, *arguments):
    """Retry reads only. A missing deployment is not permission to create a Worker."""
    for wait in (0, 5, 15):
        tools.sleep(wait)
        reply = tools.cf(folder, *arguments)
        if reply.code == 0 or reply.error in MISSING_WORKER:
            return reply
    codes = [reply.error] if type(reply.error) is int else []
    raise Stop("refused", "cloudflare_unavailable", cloudflare_codes=codes)


def _only_version(deployment):
    """Return the version that gets all visitors, or None when several share them."""
    shares = [(item["version_id"], item["percentage"]) for item in deployment["versions"] if item["percentage"]]
    if len(shares) != 1 or shares[0][1] != 100 or not cf_cli.UUID.fullmatch(shares[0][0]):
        return None
    return shares[0][0]


def live_version(tools, folder, *, initial=False):
    reply = _query(tools, folder, "status")
    if reply.code != 0:
        # "No deployment" is not proof that creating a Worker would be harmless.
        if initial and (reply.code != 1 or reply.error != 10007):
            raise Stop("refused", "worker_not_absent")
        return None
    version = _only_version(reply.data)
    if version is None:
        raise Stop("refused", "shared_traffic")
    return version


def _delivered_digest(tools, folder, version):
    """Recognize our own versions by the tag they were uploaded with."""
    reply = _query(tools, folder, "version", version)
    tag = ((reply.data or {}).get("annotations") or {}).get("workers/tag") or ""
    match = _VERSION_TAG.fullmatch(tag)
    return match and match[1]


def _switch(tools, folder, version, before):
    """Read back the live version even if the command timed out. Never resend an uncertain switch."""
    tools.cf(folder, "switch", version)
    now = live_version(tools, folder)
    if now == version:
        return True
    if now == before:
        return False
    raise Stop("unknown", "live_changed")


def _confirm(tools, url, *, site=None, digest=None):
    """Use the public address like a visitor until it settles. Return None or (state, reason)."""
    limit, attempts = tools.clock() + SETTLE_SECONDS, 0
    while True:
        attempts += 1
        problem = None
        if digest:
            try:
                public = read_public(url, tools)
                if not public or public["digest"][:16] != digest:
                    problem = "broken", "another_version"
            except Stop as stop:
                problem = stop.state, stop.reason
        for name, *arguments in () if problem else (
                ("http_check.mjs", url, *(("--site", site) if site else ())), ("smoke.mjs", "--url", url)):
            code = tools.node(name, *arguments)
            if code:
                problem = (("unknown", "check_undecided") if code == UNDECIDED
                           else ("broken", "http_check" if name == "http_check.mjs" else "smoke"))
                break
        # The browser check alone can outlast the limit. Never judge by a single try.
        if not problem or attempts > 1 and tools.clock() >= limit:
            return problem
        tools.sleep(10)


def _stage(site, folder, source):
    shutil.copy(source / cf_cli.CONFIG, folder / cf_cli.CONFIG)
    staged = folder / "site"
    shutil.copytree(site, staged, symlinks=True)
    return staged


def _verified(site, digest, tools):
    """Check the copy that will be sent. Nothing inside it is ever executed here."""
    try:
        body = (site / "version.json").read_bytes()
        version = site_layout.read_version(body)
        mine = _identity(version)
        found = site_layout.site_digest(version)
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("refused", "artifact_invalid") from None
    if found != digest:
        raise Stop("refused", "digest_mismatch")
    if "ci_only" in version or not tools.inspect(site):
        raise Stop("refused", "artifact_invalid")
    return {**mine, "digest": found, "sha256": site_layout.digest(body)}


def confirms_worker(tools, stage, url, version, label):
    """Require the expected public URL without previews, even when resuming a partial delivery."""
    domain = (_query(tools, stage, "worker").data or {}).get("subdomain") or {}
    details = _query(tools, stage, "version", version).data or {}
    return (domain.get("enabled") is True and domain.get("previews_enabled") is False
            and domain.get("url") == url.rstrip("/") and details.get("id") == version
            and (details.get("annotations") or {}).get("workers/tag") == label[0])


def create_worker(tools, stage, worker, label, evidence, *, expected_url=None, before_deploy=None):
    """First delivery is a single write. Recheck absence, then corroborate its reply with live traffic."""
    if live_version(tools, stage, initial=True) is not None:
        raise Stop("refused", "worker_not_absent")
    if before_deploy is not None:
        before_deploy(worker)
    evidence["changed"] = True
    reply = tools.cf(stage, "deploy", *label)
    now = live_version(tools, stage)
    receipt = reply.data or {}
    version, url = receipt.get("id"), receipt.get("url")
    if (reply.code != 0 or not version or now != version or not isinstance(url, str)
            or not re.fullmatch(rf"https://{re.escape(worker)}\.[a-z0-9-]+\.workers\.dev/", url)
            or expected_url is not None and url != expected_url):
        raise Stop("unknown", "first_delivery")
    if not confirms_worker(tools, stage, url, version, label):
        raise Stop("unknown", "first_delivery")
    evidence.update(version=version, url=url)
    return version


def deploy(tools, env, site, expected, digest, *, route, dry_run=False, folder=HERE, evidence=None):
    """Publish a verified site once. `evidence` is filled in as facts become known, also when this stops early."""
    evidence = {} if evidence is None else evidence
    in_actions = env.get("GITHUB_ACTIONS") == "true"
    if in_actions != (route == "ci") or in_actions and env.get("GITHUB_REF") != "refs/heads/main":
        raise Stop("refused", "wrong_route")
    mode = _mode(env)
    if mode != "on":
        raise Stop(mode, "not_enabled")
    configured, repo = settings(folder), _repository(env)
    url = configured["url"]
    if url is None and route == "ci":
        raise Stop("refused", "first_delivery_is_manual")
    wanted = expected.get("candidate") or {}
    if expected.get("state") != "needed":
        raise Stop("refused", "plan_not_needed")

    with tempfile.TemporaryDirectory(prefix="careboard-deploy-") as private:
        stage = Path(private)
        mine = _verified(_stage(site, stage, folder), digest, tools)
        evidence.update(candidate=mine, settings=site_layout.digest((stage / cf_cli.CONFIG).read_bytes()),
                        release=expected["release"], tag=mine["tag"], url=url)
        if (not _same_candidate(mine, wanted)
                or route == "ci" and mine["generator"]["commit"] != env.get("GITHUB_SHA")):
            raise Stop("refused", "candidate_mismatch")

        def still_wanted():
            # Another run, a release or the owner may have been faster since the plan and since the last look.
            release = _resolve_release(env, repo, tools)
            if release != expected["release"]:
                raise Stop(*(("held", "tag_moved") if release["tag"] == expected["release"]["tag"]
                             else ("superseded", "newer_release")))
            if _github(_verify_distribution, repo, tools.api, release) != expected.get("install_receipt"):
                raise Stop("held", "release_changed")
            public = read_public(url, tools)
            if public and public["sha256"] == mine["sha256"]:
                raise Stop("noop", "current")
            if public != expected["public"]:
                raise Stop("superseded", "public_changed")
            objection = _objection(mine, public, read_issue(repo, tools.api), repo, tools.api, digest)
            if objection:
                raise Stop(*objection)
            return public

        evidence["before"] = still_wanted()
        if tools.node is _node and not (DEMO / "node_modules/playwright-core/package.json").is_file():
            raise Stop("refused", "playwright_not_installed")
        message = f"{mine['tag']} {mine['generator']['commit'][:12]}"
        label = (f"cb-{digest[:16]}", message)
        if dry_run:
            if tools.cf(stage, "deploy", *label, dry_run=True).code != 0:
                raise Stop("refused", "cf_rehearsal")
            return "checked", "dry_run"

        previous = live_version(tools, stage)
        previous_digest = previous and _delivered_digest(tools, stage, previous)
        evidence["previous_version"] = previous
        if previous and not previous_digest:
            raise Stop("refused", "unmanaged_worker")
        if url and not previous:
            raise Stop("refused", "worker_missing")
        if url:
            reply = tools.cf(stage, "upload", *label)
            version = reply.data
            if (reply.code != 0 or not version or version == previous
                    or _delivered_digest(tools, stage, version) != digest[:16]):
                raise Stop("failed", "upload")
            evidence["version"] = version
            still_wanted()
            if live_version(tools, stage) != previous:
                raise Stop("superseded", "live_changed")
            evidence["changed"] = True
            if not _switch(tools, stage, version, previous):
                evidence["changed"] = False
                raise Stop("failed", "switch")
        else:
            version = create_worker(tools, stage, configured["worker"], label, evidence)
            url = evidence["url"]

        problem = _confirm(tools, url, site=stage / "site")
        if not problem:
            return "deployed", "verified"
        if problem[0] == "unknown":
            raise Stop(*problem)
        evidence["hold"] = [digest[:16], candidate_key(mine)]
        if not previous:
            raise Stop("restore_failed", "no_previous_version")
        if live_version(tools, stage) != version:
            raise Stop("unknown", "live_changed")
        evidence.update(restored_version=previous, restored_digest=previous_digest)
        if not _switch(tools, stage, previous, version):
            raise Stop("restore_failed", "switch")
        if _confirm(tools, url, digest=previous_digest):
            raise Stop("restore_failed", problem[1])
        raise Stop("restored", problem[1])


def rollback(tools, env, *, version=None, folder=HERE, evidence=None):
    """Return to the last good version on request, and keep the one it replaces from coming back."""
    evidence = {} if evidence is None else evidence
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REF") != "refs/heads/main":
        raise Stop("refused", "wrong_route")
    mode = _mode(env)
    if mode not in ("on", "frozen"):
        raise Stop("refused", "not_enabled")
    if version and not cf_cli.UUID.fullmatch(version):
        raise Stop("refused", "version_id")
    url, repo = settings(folder)["url"], _repository(env)
    if not url:
        raise Stop("refused", "address_unset")
    evidence["url"] = url
    # A named version must stay reachable while GitHub is down.
    issue = None if version else read_issue(repo, tools.api)
    with tempfile.TemporaryDirectory(prefix="careboard-deploy-") as private:
        stage = Path(private)
        shutil.copy(folder / cf_cli.CONFIG, stage)
        current = live_version(tools, stage)
        if not current:
            raise Stop("refused", "worker_missing")
        leaving = _delivered_digest(tools, stage, current)
        if not leaving:
            raise Stop("refused", "unmanaged_worker")
        avoid = {leaving, *(held for held, _ in issue["hold"])} if issue else {leaving}
        if version:
            choices = [version]
        else:
            history = _query(tools, stage, "history").data  # newest first
            choices = dict.fromkeys(filter(None, map(_only_version, history)))
        for target in choices:
            digest = _delivered_digest(tools, stage, target) if target != current else None
            if digest and (version or digest not in avoid):
                break
        else:
            raise Stop("refused", "no_previous_version")
        try:
            public = read_public(url, tools)
        except Stop:
            public = None  # a broken page is a reason to go back, not to stay
        key = candidate_key(public) if public and public["digest"][:16] == leaving else None
        evidence.update(before=public, previous_version=current, version=target, digest=digest,
                        hold=[leaving, key], changed=True)
        if not _switch(tools, stage, target, current):
            evidence.update(changed=False, hold=None)
            raise Stop("failed", "switch")
        problem = _confirm(tools, url, digest=digest)
        if problem:
            raise Stop("unknown" if problem[0] == "unknown" else "restore_failed", problem[1])
        return "rolled_back", "requested"


# ---------- watching ----------

def _look(url, tools):
    """Compare the page, the list of assets and the smallest asset with their digests, and the rules around them."""
    def get(name):
        try:
            status, headers, body = tools.fetch(url + name)
        except OSError:
            raise Stop("unknown", "public_unreachable") from None
        if status in (403, 429) or status >= 500:
            raise Stop("unknown", "public_unreachable")
        return status, headers, body

    status, _, body = get("version.json")
    if status != 200:
        raise Stop("broken", "public_version")
    try:
        version = site_layout.read_version(body)
        manifest_digest = version["manifest"].rpartition("/")[2].removesuffix(".json")
        status, headers, page = get("")
        if status != 200 or site_layout.digest(page) != version["files"]["index.html"]:
            raise Stop("broken", "page")
        if (headers.get("content-security-policy") != "frame-ancestors 'none'"
                or headers.get("x-content-type-options") != "nosniff"
                or "must-revalidate" not in headers.get("cache-control", "")):
            raise Stop("broken", "headers")
        status, headers, body = get(version["manifest"])
        if status != 200 or site_layout.digest(body) != manifest_digest:
            raise Stop("broken", "manifest")
        if "immutable" not in headers.get("cache-control", ""):
            raise Stop("broken", "headers")
        manifest = json.loads(body)
        if manifest["map"]["edition"] != version["map"]["edition"]:
            raise Stop("broken", "manifest")
        name, asset = min(manifest["assets"].items(), key=lambda item: item[1]["bytes"])
        status, _, body = get(name)
        if status != 200 or site_layout.digest(body) != asset["sha256"]:
            raise Stop("broken", "asset")
        status, headers, _ = get("api/x")
        if status != 404 or "immutable" in headers.get("cache-control", ""):
            raise Stop("broken", "missing_page")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Stop("broken", "public_version") from None


def check(tools, env, *, full=False, folder=HERE, evidence=None):
    """Look at the live demo without credentials. `full` also downloads everything and works through the screens."""
    if _mode(env) == "disabled":
        raise Stop("disabled", "not_enabled")
    url = settings(folder)["url"]
    if not url:
        raise Stop("refused", "address_unset")
    if evidence is not None:
        evidence["url"] = url
    for wait in (10, 30, None):  # a delivery may be spreading, and one lost packet is not an outage
        try:
            _look(url, tools)
            break
        except Stop:
            if wait is None:
                raise
            tools.sleep(wait)
    problem = _confirm(tools, url) if full else None
    if problem:
        raise Stop(*problem)
    return "healthy", "verified"


# ---------- one report ----------

_EXPLANATION = {
    "restored": "新しい版に問題があったため、直前の正常な版へ戻しました。",
    "restore_failed": "新しい版に問題があり、正常な版へ戻したことも確認できていません。",
    "rolled_back": "手動の操作で前の版へ戻しました。",
    "failed": "新しい版を公開できませんでした。公開中の版は変わっていません。",
    "refused": "公開の前に止めました。公開中の版は変わっていません。",
    "held": "公開を保留しました。公開中の版は変わっていません。",
    "broken": "公開中の画面が、公開した内容と一致しません。",
    "unknown": "公開中の状態を確認できません。",
}


def _failed_before(repo, run_id, api):
    """Whether the last finished run on main failed too."""
    try:
        runs = api(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?branch=main&status=completed&per_page=20")
        ended = [run["conclusion"] for run in runs["workflow_runs"]
                 if str(run["id"]) != run_id and run["conclusion"] in ("success", "failure")]
    except (GitHubError, OSError, ValueError, KeyError, TypeError):
        return False
    return ended[:1] == ["failure"]


def notice(state, reason, env, api, *, tag=None, hold=None, current=False):
    """Decide what the unprivileged report job writes: one issue per open problem, and silence while nothing changes."""
    nothing = {"action": "none"}
    if state in ("disabled", "frozen", "superseded", "needed", "checked") or state in ("noop", "healthy") and not current:
        return nothing
    repo, run_id = env.get("GITHUB_REPOSITORY"), env.get("GITHUB_RUN_ID")
    if not repo or not run_id:
        return nothing  # a run by hand has no execution to link and no one to notify
    link = f"{env['GITHUB_SERVER_URL']}/{repo}/actions/runs/{run_id}"
    try:
        issue = read_issue(repo, api)
    except Stop:
        return nothing  # the issue cannot be read or written now. The run itself is red.
    if state in ("deployed", "noop", "healthy"):
        return {"action": "close", "number": issue["number"],
                "body": f"公開中の版が最新の正式版と一致し、確認に合格したため閉じます。[実行結果]({link})"} if issue else nothing
    holds = issue["hold"] if issue else []
    new_hold = bool(hold and hold not in holds)
    if not new_hold and (reason == "hold" or reason in TRANSIENT and (issue or not _failed_before(repo, run_id, api))):
        return nothing
    if new_hold:
        holds = [*holds, hold]
    if issue and (issue["state"], issue["reason"], issue["hold"]) == (state, reason, holds):
        return nothing
    facts = json.dumps({"state": state, "reason": reason, "hold": holds})
    kept = "\n保留した版は自動では公開しません。直した版は自動で公開します。同じ版をもう一度公開するときは、この Issue を閉じてください。\n"
    body = (f"{MARKER}\n<!-- {facts} -->\n{_EXPLANATION[state]}\n\n- 状態: `{state}`（`{reason}`）\n"
            f"- 対象: {tag or '不明'}\n- [実行結果]({link})\n{kept if holds else ''}\n"
            "直るまで Issue は増えません。最新の正式版が公開され、確認に合格すると自動で閉じます。\n")
    title = "まちそい体験版の公開で確認が必要"
    return ({"action": "edit", "number": issue["number"], "title": title, "body": body} if issue
            else {"action": "create", "title": title, "body": body})


# ---------- command line ----------

def _finish(command, tools, env, work):
    """Run one command and always leave its evidence, whatever happened."""
    evidence = {"schema": 1, "command": command, "started": datetime.now(UTC).isoformat(timespec="seconds"),
                "route": "ci" if env.get("GITHUB_ACTIONS") == "true" else "local",
                **{name: env.get("GITHUB_" + name.upper()) for name in ("run_id", "run_attempt", "actor")}}
    try:
        state, reason = work(evidence)
    except Stop as stop:
        state, reason = stop.state, stop.reason
        evidence.update(stop.details)
    except Exception as problem:  # the text could quote an answer of cf or GitHub
        trace = problem.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        evidence["error"] = f"{type(problem).__name__} {Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}"
        state, reason = "refused", "internal_error"
    if evidence.pop("changed", False) and EXIT[state] == 3:
        state = "unknown"  # it stopped after visitors may already have been moved
    evidence.update(state=state, reason=reason, finished=datetime.now(UTC).isoformat(timespec="seconds"))
    return evidence


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _publish_outputs(result, env, tools, expected, *, notice_path=None, fallback_path=None):
    outputs = {"state": result["state"], "reason": result["reason"], "tag": result.get("tag") or ""}
    current = result["state"] == "deployed" or result["state"] == "healthy" and (expected or {}).get("state") == "noop"
    need_notice = bool(env.get("GITHUB_OUTPUT") or notice_path)
    need_fallback = (result["command"] == "plan" and result["state"] == "needed"
                     and bool(env.get("GITHUB_OUTPUT") or fallback_path))
    item = (notice(result["state"], result["reason"], env, tools.api, tag=result.get("tag"),
                   hold=result.get("hold"), current=current) if need_notice else None)
    fallback = notice("failed", "job", env, tools.api, tag=result["tag"]) if need_fallback else None
    if notice_path and item is not None:
        _write_json(notice_path, item)
    if fallback_path and fallback is not None:
        _write_json(fallback_path, fallback)
    if env.get("GITHUB_OUTPUT"):
        outputs["notice"] = json.dumps(item)
        if result["command"] == "plan":
            outputs["needed"] = str(result["state"] == "needed").lower()
            outputs["plan"] = json.dumps(result)
            # A build that fails has no permission to look at issues, so prepare its report now.
            if fallback is not None:
                outputs["fallback"] = json.dumps(fallback)
        with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
            for name, value in outputs.items():
                print(f"{name}={value}", file=file)


def main(arguments=None, *, tools=None, env=os.environ, folder=HERE):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    planning = commands.add_parser("plan")
    planning.add_argument("--output", type=Path, required=True)
    planning.add_argument("--fallback-notice", type=Path)
    sending = commands.add_parser("deploy")
    sending.add_argument("--site", type=Path, required=True)
    sending.add_argument("--plan", type=Path, required=True)
    sending.add_argument("--digest", required=True)
    sending.add_argument("--route", choices=("ci", "local"), required=True)
    sending.add_argument("--dry-run", action="store_true", help="Stop after cf's own rehearsal")
    checking = commands.add_parser("check")
    checking.add_argument("--full", action="store_true", help="Also compare every file and work through the screens")
    checking.add_argument("--plan", type=Path, help="Lets a healthy, current demo close the open report")
    returning = commands.add_parser("rollback")
    returning.add_argument("--version", help="A version ID. Default: the last good one before the live version")
    for command in (sending, checking, returning):
        command.add_argument("--evidence", dest="output", type=Path, required=True)
    for command in (planning, sending, checking, returning):
        command.add_argument("--notice", type=Path)
    args = parser.parse_args(arguments)
    tools = tools or real_tools()
    expected = json.loads(args.plan.read_bytes()) if getattr(args, "plan", None) else None

    def work(evidence):
        if args.command == "plan":
            found = plan(tools, env, folder=folder)
            evidence.update(found)
            return found["state"], found["reason"]
        if args.command == "deploy":
            return deploy(tools, env, args.site, expected, args.digest, route=args.route, dry_run=args.dry_run,
                          folder=folder, evidence=evidence)
        if args.command == "check":
            return check(tools, env, full=args.full, folder=folder, evidence=evidence)
        return rollback(tools, env, version=args.version, folder=folder, evidence=evidence)

    result = _finish(args.command, tools, env, work)
    _write_json(args.output, result)
    print(result["command"], result["state"], result["reason"], result.get("tag") or "")
    if env.get("GITHUB_OUTPUT") or args.notice or getattr(args, "fallback_notice", None):
        _publish_outputs(result, env, tools, expected, notice_path=args.notice,
                         fallback_path=getattr(args, "fallback_notice", None))
    return EXIT[result["state"]]


if __name__ == "__main__":
    raise SystemExit(main())
