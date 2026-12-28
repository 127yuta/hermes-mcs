"""Update an existing manual from a verified release without running any code from its tag."""
import base64
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha1, sha256
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "mcs"))
import _mcs_path  # noqa: E402,F401 — shared flat import roots in the trusted checkout
from adapters.sdc.release_auto_contract import parse_document  # noqa: E402
from mcs_util import strict_json as load  # noqa: E402
from scripts.development import release_install_only as install  # noqa: E402
from scripts.development.careboard_demo.cloudflare import cf_cli  # noqa: E402
sys.path.insert(0, str(ROOT / "ci"))
try:
    from published_release import Unverified, site_release, site_version
finally:
    sys.path.pop(0)

PUBLISHER = ".github/workflows/release-publish.yml"
WORKER = "machisoi-manual"
SUBDOMAIN = "phcs"
HOST = f"{WORKER}.{SUBDOMAIN}.workers.dev"
DEMO = "scripts/development/careboard_demo/cloudflare/site.json"
GUIDES = "EASY_SETUP LOCAL_CHAT SETTINGS COLLECTION_DIAGNOSTICS BACKUP"
CHAPTERS = "digest practice prepare install access today chat patients handoff visits map prescriptions reports settings maintenance help errors"
SCREENS = load((HERE / "screens.json").read_bytes())
if not SCREENS or not all(re.fullmatch("[a-z][a-z0-9-]*", name) for name in SCREENS):
    raise ValueError("invalid screen name")
SOURCES = {
    "CHANGELOG.md", DEMO,
    *(f"docs/guides/{name}.md" for name in GUIDES.split()),
    *(f"docs/guides/manual/{name}.md" for name in CHAPTERS.split()),
    *(f"docs/screenshots/careboard/{name}.png" for name in SCREENS),
}
# Only the reviewed catalog in the trusted generator can add paths to the distribution.
PAST = [entry["tag"] for entry in load((HERE / "editions.json").read_bytes())]
if not PAST or PAST != sorted(set(PAST), key=site_version):
    raise ValueError("invalid manual editions")
ARTWORK = {entry["file"] for entry in load((HERE / "artwork.json").read_bytes())}
if not all(re.fullmatch(r"[0-9a-f]{64}\.(?:png|svg)", name) for name in ARTWORK):
    raise ValueError("invalid manual artwork")
SITE_FILES = {
    "index.html", "404.html", "_headers", "main.js", "styles.css", "index-data.js", "mark.svg", "version.json",
    "setup/index.html", "prompt.js",
    *(f"{name}/index.html" for name in (*CHAPTERS.split(), "screens", "archive", "updates", "references")),
    *(f"{folder}/{tag}/index.html" for tag in PAST for folder in ("archive", "updates")),
    *(f"images/{name}.png" for name in SCREENS),
    *(f"archive/images/{name}" for name in ARTWORK),
}
SHA = re.compile(r"[a-f0-9]{40}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MIB = 1024 * 1024


class Refused(ValueError):
    """Only fixed, non-sensitive reasons may appear in the workflow log."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@contextmanager
def request(host, path, token, timeout=30):
    """Direct HTTPS GET without proxies or redirects."""
    headers = {"User-Agent": "machisoi-manual/1", "Cache-Control": "no-cache"}
    if token is not None:
        require(token, "missing credential")
        headers["Authorization"] = f"Bearer {token}"
    with closing(HTTPSConnection(host, timeout=timeout)) as connection:
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            yield response


def read_json(response, limit):
    body = response.read(limit + 1)
    require(len(body) <= limit, "oversized response")
    value = load(body.decode("utf-8"))
    require(value is not None, "empty response")
    return value


def get(host, path, *, token=None, limit=4096, allow_missing=False):
    with request(host, path, token) as response:
        if allow_missing and response.status == 404:
            return None
        require(response.status == 200, "read failed")
        return read_json(response, limit)


def github(path, *, allow_missing=False):
    # Blob responses include line-wrapped base64. Keep release checks at the updater's 1 MiB limit.
    limit = 72 if path.startswith("git/blobs/") else 16 if path.startswith("git/trees/") else 1
    return get("api.github.com", f"/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
               token=os.environ["GH_TOKEN"], limit=limit * MIB, allow_missing=allow_missing)


def _positive(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def check_route(env):
    repo = env["GITHUB_REPOSITORY"]
    require(env.get("MACHISOI_MANUAL_PUBLIC") == "on" and env.get("GITHUB_ACTIONS") == "true"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_WORKFLOW_REF") == f"{repo}/.github/workflows/machisoi-manual.yml@refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") in ("workflow_run", "workflow_dispatch")
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "delivery not enabled on main")
    policy = load((ROOT / "deployment/release-publisher/policy.json").read_bytes())
    require(str(policy["repository_id"]) == env["GITHUB_REPOSITORY_ID"]
            and str(policy["repository_owner_id"]) == env["GITHUB_REPOSITORY_OWNER_ID"], "wrong repository")


def requested_release(api, requested):
    """A release ID is only a constraint on the highest published stable tag."""
    require(re.fullmatch(r"[1-9][0-9]{0,15}", requested) and _positive(int(requested)), "invalid release ID")
    pin, release = resolve_public_release(api)
    require(pin["release_id"] == int(requested) and release.get("immutable") is True
            and version(pin["tag"]) > version("v1.5.2"), "not the latest immutable release after launch")
    return pin, release


def install_publisher(api, pin, release):
    """The exception is a verified receipt for one tag, never a fallback for failed registration."""
    require(pin["tag"] == install.TAG, "not the install-only release")
    publisher = install.verify_public(api, pin, release)
    require(publisher["distribution"] == install.DISTRIBUTION and publisher["release"] == pin,
            "install-only release mismatch")
    return publisher


def _release_artifact(env, api, now, release):
    """Find a registration candidate, never a substitute for identify() or verify_record()."""
    published = datetime.fromisoformat(release["published_at"])
    require(now - timedelta(days=90) < published <= now, "release outside the registration window")
    records = api("actions/artifacts?name=publication-record&per_page=100")
    items = records["artifacts"]
    require(isinstance(items, list) and type(records["total_count"]) is int and len(items) == records["total_count"] <= 100,
            "incomplete registration list; specify the publisher run ID")
    repo_id = int(env["GITHUB_REPOSITORY_ID"])
    candidates = []
    for item in items:
        source = item.get("workflow_run") or {}
        if (item["name"] == "publication-record" and item["expired"] is False and _positive(item["id"])
                and published <= datetime.fromisoformat(item["created_at"]) <= now
                and now < datetime.fromisoformat(item["expires_at"])
                and source.get("head_branch") == "main" and _positive(source.get("id"))
                and source.get("repository_id") == source.get("head_repository_id") == repo_id):
            candidates.append(item)
    require(len(candidates) == 1, "no unique registration yet; check verify-register and the publisher run ID")
    return candidates[0]


def _skipped_registration(env, run, jobs):
    """Only the trusted publisher's successful routing-only attempt is a no-op, even before publication."""
    if (env["GITHUB_EVENT_NAME"] != "workflow_run" or run["event"] != "workflow_run"
            or env["GITHUB_REPOSITORY"] != install.REPO):
        return False
    skipped = {"identify", "package", "authorize-publish", "publish", "verify-register"}
    return (len(jobs) == len(skipped) + 1 == len({job["id"] for job in jobs})
            and {job["name"] for job in jobs} == skipped | {"route"}
            and all(job["status"] == "completed" and _positive(job["id"]) and job["run_id"] == run["id"]
                    and job["run_attempt"] == run["run_attempt"] and job["head_sha"] == run["head_sha"]
                    and job["conclusion"] == ("success" if job["name"] == "route" else "skipped")
                    for job in jobs))


def identify(env, api, now):
    """Bind a direct install-only request or one successful main registration to its evidence."""
    requested = env.get("REQUESTED_RELEASE_ID")
    candidate = None
    if requested:
        require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and not env.get("PUBLISHER_RUN_ID"),
                "supply either the publisher run ID or the release ID")
        pin, release = requested_release(api, requested)
        if pin["tag"] == install.TAG:
            require(env["GITHUB_REPOSITORY"] == install.REPO and not env.get("PUBLISHER_RUN_ATTEMPT"),
                    "wrong install-only request")
            return install_publisher(api, pin, release)
        candidate = _release_artifact(env, api, now, release)
    run_id = str(candidate["workflow_run"]["id"]) if candidate else env["PUBLISHER_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]{0,15}", run_id) and _positive(int(run_id)), "invalid run ID")
    workflow = api("actions/workflows/release-publish.yml")
    run = api(f"actions/runs/{run_id}")
    require(workflow["path"] == run["path"] == PUBLISHER and workflow["state"] == "active"
            and _positive(workflow["id"]) and workflow["id"] == run["workflow_id"]
            and run["event"] in ("workflow_run", "workflow_dispatch") and run["head_branch"] == "main"
            and run["status"] == "completed" and run["conclusion"] == "success" and SHA.fullmatch(run["head_sha"])
            and _positive(run["id"]) and run["id"] == int(run_id)
            and _positive(run["run_attempt"]), "unconfirmed publisher run")
    if env["GITHUB_EVENT_NAME"] == "workflow_run":
        require(env["PUBLISHER_RUN_ATTEMPT"] == str(run["run_attempt"]), "stale publisher attempt")
    repo_id, owner_id = int(env["GITHUB_REPOSITORY_ID"]), int(env["GITHUB_REPOSITORY_OWNER_ID"])
    for repo in (run["repository"], run["head_repository"]):
        require(repo["id"] == repo_id and repo["owner"]["id"] == owner_id
                and repo["full_name"] == env["GITHUB_REPOSITORY"], "foreign publisher run")

    jobs = api(f"actions/runs/{run_id}/attempts/{run['run_attempt']}/jobs?per_page=100")
    registered = [job for job in jobs["jobs"] if job["name"] == "verify-register"]
    require(jobs["total_count"] == len(jobs["jobs"]) <= 100 and len(registered) == 1, "registration job missing")
    job = registered[0]
    if job["conclusion"] == "skipped" and _skipped_registration(env, run, jobs["jobs"]):
        return None
    require(job["status"] == "completed" and job["conclusion"] == "success" and _positive(job["id"])
            and job["run_id"] == run["id"] and job["run_attempt"] == run["run_attempt"]
            and job["head_sha"] == run["head_sha"], "registration did not succeed in this attempt")

    result = api(f"actions/runs/{run_id}/artifacts?name=publication-record&per_page=100")
    require(_positive(result["total_count"]) and result["total_count"] == len(result["artifacts"]) == 1,
            "missing or ambiguous publication record")
    artifact = result["artifacts"][0]
    source = artifact["workflow_run"]
    created = datetime.fromisoformat(artifact["created_at"])
    require(artifact["name"] == "publication-record" and _positive(artifact["id"])
            and artifact["expired"] is False and now - timedelta(days=90) < created <= now
            and now < datetime.fromisoformat(artifact["expires_at"])
            and _positive(artifact["size_in_bytes"]) and artifact["size_in_bytes"] <= MIB
            and source["id"] == run["id"] and source["repository_id"] == source["head_repository_id"] == repo_id
            and source["head_branch"] == "main" and source["head_sha"] == run["head_sha"],
            "expired or mismatched publication record")
    publisher = {"run_id": run["id"], "attempt": run["run_attempt"], "workflow_id": workflow["id"], "job_id": job["id"],
                 "artifact_id": artifact["id"], "head_sha": run["head_sha"], "repo_id": repo_id, "owner_id": owner_id}
    if candidate:
        require(artifact["id"] == candidate["id"] and source["head_sha"] == candidate["workflow_run"]["head_sha"]
                and artifact["created_at"] == candidate["created_at"], "registration changed since release lookup")
        publisher["requested_release_id"] = int(requested)
    return publisher


def version(tag):
    try:
        return site_version(tag)
    except Unverified as exc:
        raise Refused(str(exc)) from None


def resolve_public_release(api, expected=None):
    """Resolve the public release, optionally constrained by a previous observation."""
    try:
        return site_release(api, expected)
    except Unverified as exc:
        raise Refused(str(exc)) from None


def confirm_release(api, expected):
    """The central registration path cannot stand in for the install-only receipt."""
    require(expected["tag"] != install.TAG, "install-only release requires its release ID")
    _, release = resolve_public_release(api, expected)
    require(release.get("immutable") is True, "different or unverified public release")


def verify_record(raw, publisher):
    """Check both v3 documents and their bindings, including facts outside each individual schema."""
    require(len(raw) <= 128 * 1024, "oversized publication record")
    doc = load(raw.decode("utf-8"))
    require(doc.keys() == {"schema_version", "dry_run", "record", "verification"}
            and doc["schema_version"] == "mcs.release-publication-record.local.v1"
            and doc["dry_run"] is False, "not a registration")
    record = parse_document(encode(doc["record"]), "PublicationRecord", max_bytes=128 * 1024)
    proof = parse_document(encode(doc["verification"]), "GithubVerification", max_bytes=128 * 1024)
    source = record["source"]
    require(source["tag"] != install.TAG, "install-only release cannot use registration")
    require(record["suspended"] is False and record["publication_id"] == proof["publication_id"]
            and record["github_release_id"] == proof["github_release_id"]
            and ("requested_release_id" not in publisher or record["github_release_id"] == publisher["requested_release_id"])
            and source == proof["source"] and source["repository_id"] == publisher["repo_id"]
            and source["repository_owner_id"] == publisher["owner_id"]
            and source["commit"] == record["release"]["source_commit"]
            and proof["publisher_run_id"] == publisher["run_id"]
            and proof["publisher_run_attempt"] == publisher["attempt"], "registration mismatch")
    assets = {a["name"]: a for a in record["assets"]}
    required = {"hermes-mcs.bundle", "release-core.json", "release-attestation.initial.json",
                "release-acceptance.json", "compatibility.json"}
    require(required <= assets.keys() and len(assets) == len(record["assets"]) == len(proof["assets"])
            and len({a["asset_id"] for a in assets.values()}) == len(assets)
            and {a["name"]: a for a in proof["assets"]} == {n: dict(a, verified=True) for n, a in assets.items()},
            "asset evidence mismatch")
    bundle = assets["hermes-mcs.bundle"]
    require(bundle["sha256"] == record["release"]["artifact_sha256"]
            and bundle["size"] == record["release"]["artifact_size"], "bundle mismatch")
    return {"tag": source["tag"], "commit": source["commit"], "tag_object": source["tag_oid"],
            "release_id": record["github_release_id"]}


def select_sources(api, commit, source):
    """Read only enumerated regular blobs. No checkout, archive extraction or executable from the tag."""
    data = api(f"git/commits/{commit}")
    tree = data["tree"]["sha"]
    require(data["sha"] == commit and SHA.fullmatch(tree), "wrong source commit")
    listing = api(f"git/trees/{tree}?recursive=1")
    items = [item for item in listing["tree"] if item["path"] in SOURCES]
    require(listing["sha"] == tree and listing["truncated"] is False
            and len(items) == len(SOURCES) and {item["path"] for item in items} == SOURCES,
            "missing release material")
    source.mkdir()
    for item in items:
        name, oid, size = item["path"], item["sha"], item["size"]
        limit = 50 if name == "CHANGELOG.md" else 10 if name.endswith(".png") else 1
        require(item["mode"] == "100644" and item["type"] == "blob" and SHA.fullmatch(oid)
                and _positive(size) and size <= limit * MIB, "invalid release file")
        blob = api(f"git/blobs/{oid}")
        require(blob["encoding"] == "base64" and blob["sha"] == oid and blob["size"] == size, "wrong blob")
        content = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
        # This is the Git object ID, independently of transport and release authentication.
        digest = sha1(f"blob {size}\0".encode(), usedforsecurity=False)
        digest.update(content)
        require(len(content) == size and digest.hexdigest() == oid, "wrong blob content")
        if name == DEMO:
            require(load(content) == {"worker": "machisoi-demo", "url": "https://machisoi-demo.phcs.workers.dev/"},
                    "unexpected demo URL")
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def checked_version(value):
    require(type(value) is dict and value.keys() == {"tag", "commit"} and isinstance(value["commit"], str)
            and SHA.fullmatch(value["commit"]), "invalid manual version")
    version(value["tag"])
    return value


def public_version():
    return checked_version(get(HOST, "/version.json"))


def identity(release):
    return {"tag": release["tag"], "commit": release["commit"]}


def marker(value):
    return "manual-" + sha256(f"{value['tag']}@{value['commit']}".encode("ascii")).hexdigest()[:16]


def _confirm_publisher(publisher, release):
    observed = identify(os.environ, github, datetime.now(UTC))
    require(observed is not None and encode(observed) == encode(publisher), "publisher changed")
    if observed.get("distribution") == install.DISTRIBUTION:
        require(encode(observed["release"]) == encode(release), "install-only release changed")
    else:
        confirm_release(github, release)


def prepare(work, publisher, generator):
    if publisher.get("distribution") == install.DISTRIBUTION:
        release = publisher["release"]
        _confirm_publisher(publisher, release)
    else:
        directory = work / "manual-record"
        path = directory / "publication-record.json"
        require(list(directory.iterdir()) == [path] and path.is_file() and not path.is_symlink()
                and path.stat().st_size <= 128 * 1024, "unexpected publication artifact")
        release = verify_record(path.read_bytes(), publisher)
        confirm_release(github, release)
    current = public_version()
    if current == identity(release):
        print("The verified manual is already live.")
        return {}
    require(version(release["tag"]) > version(current["tag"]), "older release or moved tag")
    select_sources(github, release["commit"], work / "manual-source")
    (work / "manual-stage").mkdir()
    plan = {"publisher": publisher, "release": release, "current": current, "generator": generator}
    return {"plan": encode(plan), **identity(release)}


def config():
    raw = (HERE / cf_cli.CONFIG).read_bytes()
    require(raw == cf_cli.config(WORKER, "404-page"), "unexpected manual Worker configuration")
    return raw


def verify_site(stage, plan):
    site = stage / "site"
    require(site.is_dir() and not site.is_symlink(), "missing site")
    files = {}
    for path in site.rglob("*"):
        name = path.relative_to(site).as_posix()
        require(not path.is_symlink() and not path.name.startswith("."), "unexpected site entry")
        if path.is_dir():
            continue
        require(name in SITE_FILES and path.is_file() and path.stat().st_size > 0, "unexpected site file")
        files[name] = sha256(path.read_bytes()).hexdigest()
    require(files.keys() == SITE_FILES, "incomplete site")
    require(checked_version(load((site / "version.json").read_bytes())) == identity(plan["release"]),
            "candidate version mismatch")
    return sha256(encode({"plan": plan, "files": files}).encode() + config()).hexdigest()


def cloudflare_result(reply):
    require(isinstance(reply, dict) and reply.get("success") is True and reply.get("errors", []) == []
            and isinstance(reply.get("result"), dict), "unconfirmed Cloudflare response")
    return reply["result"]


def subdomain(path):
    return cloudflare_result(get("api.cloudflare.com", f"{path}/subdomain", token=os.environ["CLOUDFLARE_API_TOKEN"]))


def only_version_missing(reply):
    """Require the single error and Retry-After semantics of the original HTTP response."""
    if not (isinstance(reply, dict) and reply.keys() <= {"success", "errors", "result", "messages"}
            and reply.get("success") is False and reply.get("result") is None and reply.get("messages", []) == []):
        return False
    errors = reply.get("errors")
    if not isinstance(errors, list) or len(errors) != 1 or not isinstance(errors[0], dict):
        return False
    error = errors[0]
    return (error.keys() <= {"code", "message", "error_chain"} and error.get("error_chain", []) == []
            and isinstance(error.get("message", ""), str) and type(error.get("code")) is int and error["code"] == 100146)


def uploaded_version(script, version_id):
    """Only a just-uploaded version can need time to become readable."""
    path = f"{script}/versions/{version_id}"
    deadline = time.monotonic() + 12
    for delay in (0, 0.5, 1.5, 2.5):
        if delay:
            require(time.monotonic() + delay < deadline, "new Worker version unavailable")
            time.sleep(delay)
        remaining = deadline - time.monotonic()
        require(remaining > 0, "new Worker version unavailable")
        with request("api.cloudflare.com", path, os.environ["CLOUDFLARE_API_TOKEN"], remaining) as response:
            if response.status == 200:
                return cloudflare_result(read_json(response, MIB))
            require(response.status == 404 and response.getheader("Retry-After") is None
                    and only_version_missing(read_json(response, MIB)), "unconfirmed new Worker version")
    raise Refused("new Worker version unavailable")


def cf(stage, action, *args):
    """Pin this job to the manual. Cloudflare writes use only the shared CLI."""
    require((stage / cf_cli.CONFIG).read_bytes() == config(), "different manual configuration")
    reply = cf_cli.run(stage, action, *args)
    require(reply.code == 0, "unconfirmed Cloudflare CLI result")
    return reply.data


def check_worker_version(details, version_id, expected):
    require(details["id"] == version_id and details["annotations"]["workers/tag"] == marker(expected),
            "Worker does not match the manual")


def live(stage, expected):
    versions = cf(stage, "status")["versions"]
    require(len(versions) == 1 and versions[0]["percentage"] == 100, "missing or split deployment")
    active = versions[0]["version_id"]
    require(UUID.fullmatch(active), "invalid Worker version")
    check_worker_version(cf(stage, "version", active), active, expected)
    return active


def configure(stage):
    with (stage / cf_cli.CONFIG).open("xb") as output:
        output.write(config())


def check_domain(domain):
    require(domain.get("name", WORKER) == WORKER and domain.get("enabled") is True
            and domain.get("previews_enabled") is False, "manual workers.dev must be enabled without previews")


def deliver(stage, plan, digest, *, confirm_source, target, read_upload, write):
    """Keep upload, last-minute checks and the one traffic switch identical for both callers."""
    release, current = plan["release"], plan["current"]
    candidate = identity(release)
    require(version(release["tag"]) > version(current["tag"]), "stale plan")

    def recheck(*, allow_current=False):
        require(verify_site(stage, plan) == digest and (stage / cf_cli.CONFIG).read_bytes() == config(),
                "changed candidate")
        confirm_source()
        observed = public_version()
        require(observed == current or (allow_current and observed == candidate), "public version changed")
        return observed, target(observed)

    observed, before = recheck(allow_current=True)
    if observed == candidate:
        print("Another delivery already published the verified manual.")
        return before
    print(f"Previous manual version {before}", flush=True)
    uploaded = write("upload", marker(candidate), release["tag"])
    require(uploaded != before, "upload did not produce a new version")
    check_worker_version(read_upload(uploaded), uploaded, candidate)
    require(recheck() == (current, before), "deployment changed during upload")
    print(f"Switching to manual version {uploaded}", flush=True)
    write("switch", uploaded)
    require(live(stage, candidate) == uploaded, "switch not confirmed")
    # Propagation can take time. Repeat only the public read, never the write.
    for delay in (0, 5, 15, 30, 60):
        if delay:
            time.sleep(delay)
        try:
            if public_version() == candidate:
                print(f"Confirmed {release['tag']} at https://{HOST}/version.json")
                return uploaded
        except (ValueError, OSError, HTTPException):
            continue
    raise Refused("public version not confirmed after switching")


def deploy(stage, plan, digest):
    """Actions always uses the dedicated account and rechecks the original trigger."""
    require(plan["generator"] == os.environ["GITHUB_SHA"], "stale plan")
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    require(re.fullmatch("[0-9a-f]{32}", account), "missing manual account")
    workers = f"/client/v4/accounts/{account}/workers"
    script = f"{workers}/scripts/{WORKER}"
    configure(stage)

    def target(observed):
        require(subdomain(workers).get("subdomain") == SUBDOMAIN, "wrong workers.dev account")
        active = live(stage, observed)
        check_domain(subdomain(script))
        return active

    deliver(stage, plan, digest, confirm_source=lambda: _confirm_publisher(plan["publisher"], plan["release"]),
            target=target,
            read_upload=lambda version_id: uploaded_version(script, version_id),
            write=lambda action, *args: cf(stage, action, *args))


def main(command):
    env = os.environ
    check_route(env)
    work = Path(env["RUNNER_TEMP"])
    stage = work / "manual-stage"
    if command == "identify":
        publisher = identify(env, github, datetime.now(UTC))
        if publisher is None:
            print("The install-only route skipped registration. No manual delivery requested.")
            return
        outputs = {"publisher": encode(publisher)}
        if "artifact_id" in publisher:
            outputs.update(run_id=publisher["run_id"], artifact_id=publisher["artifact_id"])
    elif command == "prepare":
        outputs = prepare(work, load(env["PUBLISHER"]), env["GITHUB_SHA"])
    elif command == "verify":
        outputs = {"digest": verify_site(stage, load(env["PLAN"]))}
    elif command == "deploy":
        deploy(stage, load(env["PLAN"]), env["DIGEST"])
        return
    else:
        raise Refused("unknown command")
    with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for key, value in outputs.items():
            print(f"{key}={value}", file=output)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Refused as exc:
        sys.exit(f"Manual publication stopped: {exc}")
    except (KeyError, TypeError, ValueError, AttributeError, OSError, HTTPException, subprocess.SubprocessError):
        # API replies, environment variables and vendor diagnostics can contain sensitive data.
        sys.exit("Manual publication stopped. Check the workflow step and current Worker state before retrying.")
