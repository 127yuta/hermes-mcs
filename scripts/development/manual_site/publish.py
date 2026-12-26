"""Update an existing manual from a registered release without running any code from its tag."""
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
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "mcs"))
import _mcs_path  # noqa: E402,F401 — shared flat import roots in the trusted checkout
from adapters.sdc.release_auto_contract import parse_document  # noqa: E402
from mcs_util import strict_json as load  # noqa: E402
import owned_process  # noqa: E402
from update_policy import version_key  # noqa: E402

PUBLISHER = ".github/workflows/release-publish.yml"
WORKER = "machisoi-manual"
SUBDOMAIN = "phcs"
HOST = f"{WORKER}.{SUBDOMAIN}.workers.dev"
DEMO = "scripts/development/careboard_demo/cloudflare/site.json"
GUIDES = "EASY_SETUP LOCAL_CHAT SETTINGS COLLECTION_DIAGNOSTICS BACKUP"
CHAPTERS = "practice prepare install access today chat patients handoff visits map prescriptions reports settings maintenance help"
SCREENS = """
    backup-status chat checks demo-memo demo-patient demo-reset demo-result demo-start
    device-help drug-search facilities handoff-target history login-code login-passkey
    login-personal login-shared map-directory map-setup map-visits message mobile-create
    mobile-help notification-settings operator-menu patient patients prescription report-delivery
    report-missing report-review report-selected report-status route-day route-proposal
    route-stops search setup-request source staff-check staff-list system-overview task-progress
    timeline today today-phone update-time visit-confirmed visit-record visits
"""
SOURCES = {
    "CHANGELOG.md", DEMO,
    *(f"docs/guides/{name}.md" for name in GUIDES.split()),
    *(f"docs/guides/manual/{name}.md" for name in CHAPTERS.split()),
    *(f"docs/screenshots/careboard/{name}.png" for name in SCREENS.split()),
}
SITE_FILES = {
    "index.html", "404.html", "_headers", "main.js", "styles.css", "index-data.js", "mark.svg", "version.json",
    "setup/index.html", "prompt.js",
    *(f"{name}/index.html" for name in (*CHAPTERS.split(), "screens", "updates", "references")),
    *(f"images/{name}.png" for name in SCREENS.split()),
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


def identify(env, api, now):
    """Bind a successful main publisher attempt to one immutable artifact, including on manual retry."""
    run_id = env["PUBLISHER_RUN_ID"]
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
    return {"run_id": run["id"], "attempt": run["run_attempt"], "workflow_id": workflow["id"], "job_id": job["id"],
            "artifact_id": artifact["id"], "head_sha": run["head_sha"], "repo_id": repo_id, "owner_id": owner_id}


def version(tag):
    key = version_key(tag)
    require(key and key[3] and max(key[:3]) <= 2**31 - 1
            and tag == "v" + ".".join(map(str, key[:3])), "noncanonical version")
    return key


def match_public_release(api, expected):
    """Follow update_discovery's order. The publisher explicitly sets make_latest=false."""
    candidate = (version(expected["tag"]), expected["tag"])
    tags = {}
    page = 1
    while True:
        rows = api(f"tags?per_page=100&page={page}")
        require(isinstance(rows, list) and len(rows) <= 100, "invalid tag page")
        for row in rows:
            name = row["name"]
            require(isinstance(name, str) and name and name not in tags and SHA.fullmatch(row["commit"]["sha"]),
                    "unstable tag list")
            tags[name] = row["commit"]["sha"]
        if len(rows) < 100:
            break
        page += 1
    ordered = sorted(((key, name) for name in tags if (key := version_key(name)) and key[3]), reverse=True)[:10]
    require(candidate in ordered, "registered tag missing from the first ten stable tags")
    for _, name in ordered[:ordered.index(candidate) + 1]:
        release = api(f"releases/tags/{name}", allow_missing=True)
        if release is None:
            continue
        require(release["tag_name"] == name and type(release["draft"]) is bool
                and type(release["prerelease"]) is bool, "unconfirmed release")
        if release["draft"] or release["prerelease"]:
            continue
        # A higher public release without matching evidence must block this run, never fall back.
        require(name == expected["tag"] and _positive(release["id"]) and release["id"] == expected["release_id"],
                "different or unverified public release")
        ref = api(f"git/ref/tags/{name}")
        target = ref["object"]
        oid = target["sha"]
        require(ref["ref"] == f"refs/tags/{name}" and SHA.fullmatch(oid) and oid == expected["tag_object"],
                "wrong tag reference")
        if target["type"] == "tag":
            annotated = api(f"git/tags/{oid}")
            require(annotated["tag"] == name and annotated["sha"] == oid, "wrong tag object")
            target = annotated["object"]
        require(target["type"] == "commit" and tags[name] == target["sha"] == expected["commit"],
                "wrong tag commit")
        return release
    raise Refused("registered tag is not publicly released")


def confirm_release(api, expected):
    """Every automated update requires a verified registration and an immutable public release."""
    release = match_public_release(api, expected)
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
    require(record["suspended"] is False and record["publication_id"] == proof["publication_id"]
            and record["github_release_id"] == proof["github_release_id"]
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


def prepare(work, publisher, generator):
    directory = work / "manual-record"
    path = directory / "publication-record.json"
    require(list(directory.iterdir()) == [path] and path.is_file() and not path.is_symlink()
            and path.stat().st_size <= 128 * 1024, "unexpected publication artifact")
    release = verify_record(path.read_bytes(), publisher)
    confirm_release(github, release)
    current = public_version()
    if current == identity(release):
        print("The registered manual is already live.")
        return {}
    require(version(release["tag"]) > version(current["tag"]), "older release or moved tag")
    select_sources(github, release["commit"], work / "manual-source")
    (work / "manual-stage").mkdir()
    plan = {"publisher": publisher, "release": release, "current": current, "generator": generator}
    return {"plan": encode(plan), **identity(release)}


def config():
    expected = {
        "name": WORKER, "compatibility_date": "2026-12-07", "workers_dev": True, "preview_urls": False,
        "observability": {"enabled": False}, "send_metrics": False,
        "assets": {"directory": "./site", "html_handling": "auto-trailing-slash", "not_found_handling": "404-page"},
    }
    raw = (HERE / "wrangler.jsonc").read_bytes()
    require(encode(load(raw)) == encode(expected), "unexpected manual Worker configuration")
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
    """Wrangler records only the first error code. Require the single error in the original response."""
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


def wrangler_record(log, kind):
    entries = [load(line) for line in log.read_bytes().splitlines() if line.strip()]
    require(all(isinstance(entry, dict) for entry in entries), "invalid Wrangler output")
    if entries and entries[0].get("type") == "wrangler-session":
        entries = entries[1:]
    require(len(entries) == 1, "missing or ambiguous Wrangler result")
    entry = entries[0]
    require(entry.get("type") == kind and type(entry.get("version")) is int and entry["version"] == 1
            and entry.get("worker_name") == WORKER and "preview_url" not in entry and "preview_alias_url" not in entry,
            "unconfirmed manual Worker target")
    return entry


def wrangler(stage, *args):
    """Reuse the locked CLI only. Never use the demo's config, source tree, log directory or environment."""
    cli = (ROOT / DEMO).parent
    package = cli / "node_modules/wrangler"
    pinned = load((cli / "package-lock.json").read_bytes())["packages"]["node_modules/wrangler"]["version"]
    require(load((package / "package.json").read_bytes())["version"] == pinned, "wrong Wrangler version")
    with tempfile.TemporaryDirectory(dir=stage.parent) as private:
        log = Path(private, "wrangler.ndjson")
        env = {key: os.environ[key] for key in ("PATH", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN")}
        env.update(HOME=private, WRANGLER_OUTPUT_FILE_PATH=str(log), WRANGLER_SEND_METRICS="false",
                   WRANGLER_LOG_PATH=str(Path(private, "logs")), WRANGLER_HIDE_BANNER="true")
        command = ["node", str(package / "bin/wrangler.js"), *args, "--config", str(stage / "wrangler.jsonc")]
        result = owned_process.run_owned(command, 300, env, stdin=subprocess.DEVNULL, cwd=stage)
        result.check_returncode()
        if "--json" in args:
            return load(result.stdout)
        if args[:2] == ("versions", "upload"):
            entry = wrangler_record(log, "version-upload")
            version_id = entry.get("version_id")
            require(entry.get("worker_name_overridden") is False and isinstance(version_id, str)
                    and UUID.fullmatch(version_id), "unconfirmed version upload")
            return version_id
        if args[:2] == ("versions", "deploy"):
            # The CLI serializes its traffic Map as {}. Confirm 100% through live() after the switch.
            wrangler_record(log, "version-deploy")


def check_worker_version(details, version_id, expected):
    require(details["id"] == version_id and details["annotations"]["workers/tag"] == marker(expected),
            "Worker does not match the manual")


def live(stage, expected):
    versions = wrangler(stage, "deployments", "status", "--json")["versions"]
    require(len(versions) == 1 and versions[0]["percentage"] == 100, "missing or split deployment")
    active = versions[0]["version_id"]
    require(UUID.fullmatch(active), "invalid Worker version")
    check_worker_version(wrangler(stage, "versions", "view", active, "--json"), active, expected)
    return active


def deploy(stage, plan, digest):
    """Upload to an existing managed Worker. Revalidate all inputs before changing visitor traffic."""
    release, current = plan["release"], plan["current"]
    candidate = identity(release)
    require(plan["generator"] == os.environ["GITHUB_SHA"] and version(release["tag"]) > version(current["tag"]),
            "stale plan")
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    require(re.fullmatch("[0-9a-f]{32}", account), "missing manual account")
    workers = f"/client/v4/accounts/{account}/workers"
    script = f"{workers}/scripts/{WORKER}"
    settings = stage / "wrangler.jsonc"
    with settings.open("xb") as output:
        output.write(config())

    def recheck():
        require(verify_site(stage, plan) == digest and settings.read_bytes() == config(), "changed candidate")
        require(identify(os.environ, github, datetime.now(UTC)) == plan["publisher"], "publisher changed")
        confirm_release(github, release)
        require(public_version() == current, "public version changed")
        require(subdomain(workers).get("subdomain") == SUBDOMAIN, "wrong workers.dev account")
        active = live(stage, current)
        domain = subdomain(script)
        require(domain.get("name", WORKER) == WORKER and domain.get("enabled") is True
                and domain.get("previews_enabled") is False,
                "manual workers.dev must be enabled without previews")
        return active

    before = recheck()
    print(f"Previous manual version {before}", flush=True)
    uploaded = wrangler(stage, "versions", "upload", "--tag", marker(candidate), "--message", release["tag"])
    require(uploaded != before, "upload did not produce a new version")
    check_worker_version(uploaded_version(script, uploaded), uploaded, candidate)
    require(recheck() == before, "deployment changed during upload")
    print(f"Switching to manual version {uploaded}", flush=True)
    wrangler(stage, "versions", "deploy", f"{uploaded}@100", "-y", "--message", release["tag"])
    require(live(stage, candidate) == uploaded, "switch not confirmed")
    # Propagation can take time. Repeat only the public read, never the write.
    for delay in (0, 5, 15, 30, 60):
        if delay:
            time.sleep(delay)
        try:
            if public_version() == candidate:
                print(f"Confirmed {release['tag']} at https://{HOST}/")
                return
        except (ValueError, OSError, HTTPException):
            continue
    raise Refused("public version not confirmed after switching")


def main(command):
    env = os.environ
    check_route(env)
    work = Path(env["RUNNER_TEMP"])
    stage = work / "manual-stage"
    if command == "identify":
        publisher = identify(env, github, datetime.now(UTC))
        outputs = {"publisher": encode(publisher), "run_id": publisher["run_id"], "artifact_id": publisher["artifact_id"]}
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
