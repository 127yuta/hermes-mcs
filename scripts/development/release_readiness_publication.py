"""Inspect saved release evidence offline. This module cannot collect, register or deploy anything."""
from datetime import UTC, datetime
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.development.careboard_demo.cloudflare import deploy as demo  # noqa: E402
from scripts.development.check_release_publish_config import REQUIRED_VARS  # noqa: E402
from scripts.development.collect_release_acceptance import LANES  # noqa: E402
from scripts.development.manual_site import publish as manual  # noqa: E402
from scripts.development.release_notes import REPOSITORY_PATH  # noqa: E402

sys.path.insert(0, str(ROOT / "ci"))
try:
    import published_release
finally:
    sys.path.pop(0)

POLICY = manual.load((ROOT / "deployment/release-publisher/policy.json").read_bytes())
REPO = REPOSITORY_PATH.lstrip("/")
INSTALL = ("install (standalone)", "install (hermes)")
PUBLISH_INPUTS = ("release-core.json", "compatibility-payloads.json")
SITE_OPERATIONS = {
    "demo": ("register_patient", "visit_map", "save_memo", "prescription_history", "reset"),
    "manual": ("contents", "search", "zoom", "copy_prompt", "archive", "updates"),
}
# Malformed or incomplete snapshots must never leak service responses into the report.
_INVALID = (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, RecursionError)


def _object(value):
    return value if isinstance(value, dict) else {}


def _passed(results, keys):
    return all(_object(results).get(key) is True for key in keys)


def _tag_run(snapshot, name, tag, commit, required):
    """The collector reads one attempt. A latest-jobs list can silently mix several attempts."""
    run, workflow, listing = snapshot["run"], snapshot["workflow"], snapshot["jobs"]
    path = f".github/workflows/{name}.yml"
    if not (run["path"] == workflow["path"] == path and run["workflow_id"] == workflow["id"]
            and all(manual._positive(run[k]) for k in ("id", "workflow_id", "run_attempt"))
            and manual._positive(workflow["id"]) and (name != "ci" or workflow["id"] == POLICY["ci_workflow_id"])
            and run["event"] == "push" and run["head_branch"] == tag and run["head_sha"] == commit
            and run["status"] == "completed" and run["conclusion"] == "success"):
        return None
    for repo in (run["repository"], run["head_repository"]):
        if (repo["id"] != POLICY["repository_id"] or repo["owner"]["id"] != POLICY["repository_owner_id"]
                or repo["full_name"] != REPO):
            return None
    jobs = listing["jobs"]
    if not (isinstance(jobs, list) and manual._positive(listing["total_count"])
            and listing["total_count"] == len(jobs) <= 100):
        return None
    ids = {}
    for job in jobs:
        lane = job["name"]
        if lane not in required:
            continue
        if not (lane not in ids and manual._positive(job["id"]) and job["id"] not in ids.values()
                and manual._positive(job["run_id"]) and job["run_id"] == run["id"]
                and manual._positive(job["run_attempt"]) and job["run_attempt"] == run["run_attempt"]
                and job["head_sha"] == commit and job["status"] == "completed" and job["conclusion"] == "success"):
            return None
        ids[lane] = job["id"]
    if len(ids) == len(required):
        return {"workflow": path, "workflow_id": workflow["id"], "run_id": run["id"],
                "attempt": run["run_attempt"], "jobs": ids}


def _registration(snapshot, record, release, now):
    """Replay only the manual's read-only registration validators against the saved responses."""
    run = snapshot["run"]
    number, attempt = run["id"], run["run_attempt"]
    # Select the saved publisher by ID, as on manual retry. verify_record binds the proof to its attempt.
    env = {"GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(POLICY["repository_id"]),
           "GITHUB_REPOSITORY_OWNER_ID": str(POLICY["repository_owner_id"]),
           "GITHUB_EVENT_NAME": "workflow_dispatch", "PUBLISHER_RUN_ID": str(number)}
    responses = {
        "actions/workflows/release-publish.yml": snapshot["workflow"],
        f"actions/runs/{number}": run,
        f"actions/runs/{number}/attempts/{attempt}/jobs?per_page=100": snapshot["jobs"],
        f"actions/runs/{number}/artifacts?name=publication-record&per_page=100": snapshot["artifacts"],
    }
    publisher = manual.identify(env, responses.__getitem__, now)
    if manual.verify_record(manual.encode(record).encode(), publisher) != release:
        raise ValueError("record")
    artifact = snapshot["artifacts"]["artifacts"][0]
    return {**{key: publisher[key] for key in ("run_id", "attempt", "workflow_id", "job_id", "artifact_id", "head_sha")},
            "workflow": manual.PUBLISHER, "event": run["event"],
            "expires_at": datetime.fromisoformat(artifact["expires_at"]).astimezone(UTC).isoformat()}


def _first_build(snapshot, commit, now):
    """Check the launch-only build and its one artifact without downloading or staging it."""
    from scripts.development import release_site_bundle as bundle

    number = snapshot["run"]["id"]
    prefix = f"repos/{bundle.REPO}/actions"
    responses = {f"{prefix}/workflows/careboard-demo.yml": snapshot["workflow"],
                 f"{prefix}/runs/{number}": snapshot["run"],
                 f"{prefix}/runs/{number}/jobs?per_page=100&filter=latest": snapshot["jobs"]}
    build = bundle._run(responses.__getitem__, "careboard-demo", number, commit, ("build",), build=True)
    listing = snapshot["artifacts"]
    artifact, = listing["artifacts"]
    source = artifact["workflow_run"]
    # The launch tool uses wall time. For saved evidence use the caller's observation time instead.
    if not (manual._positive(listing["total_count"]) and listing["total_count"] == 1
            and artifact["name"] == f"careboard-site-{number}-{build['attempt']}" and manual._positive(artifact["id"])
            and artifact["expired"] is False and manual._positive(artifact["size_in_bytes"])
            and artifact["size_in_bytes"] <= bundle.MAX_ARCHIVE and re.fullmatch("sha256:[0-9a-f]{64}", artifact["digest"])
            and datetime.fromisoformat(artifact["created_at"]) <= now < datetime.fromisoformat(artifact["expires_at"])
            and source["id"] == number and source["head_sha"] == commit and source["head_branch"] == "main"
            and source["repository_id"] == source["head_repository_id"] == POLICY["repository_id"]
            and snapshot["prepared"] is True):
        raise ValueError("build")
    return {"workflow": ".github/workflows/careboard-demo.yml", "run_id": number, "attempt": build["attempt"],
            "jobs": {"build": build["jobs"]["build"]}, "artifact_id": artifact["id"]}


def _site(name, site, tag, commit, first, blockers):
    """Only the live address, version, traffic, content and operations can establish delivery."""
    target = demo.settings() if name == "demo" else {"worker": manual.WORKER, "url": f"https://{manual.HOST}/"}
    checks = ("content", "headers", "marker") + (("not_found",) if name == "manual" else ())
    version_id = site.get("version_id")
    valid = True
    for check, result in (
        ("settings", first and name == "manual" or site.get("enabled") is True),
        ("worker", target["url"] and site.get("worker") == target["worker"] and site.get("url") == target["url"]
         and isinstance(version_id, str) and manual.UUID.fullmatch(version_id) and site.get("percentage") == 100
         and site.get("preview_urls") is False),
        ("version", site.get("tag") == tag and site.get("commit") == commit),
        ("content", _passed(site.get("checks"), checks)),
        ("operations", _passed(site.get("operations"), SITE_OPERATIONS[name])),
    ):
        if not result:
            blockers.append(f"{name}_{check}")
            valid = False
    if valid:
        return {**target, "version_id": version_id}


def check_publication(version: str, release_sha: str, facts: dict, *, now: datetime) -> dict:
    """Return independent observations, never an authorization or an official acceptance document."""
    facts = _object(facts)
    tag = f"v{version}"
    blockers, refs = [], {}
    first = tag == "v1.5.2"
    try:
        if (not manual.SHA.fullmatch(release_sha) or now.utcoffset() is None
                or manual.version(tag) < manual.version("v1.5.2")):
            raise ValueError("target")
    except _INVALID:
        return dict.fromkeys(("tag_exists", "tag_checks", "publish_eligible", "github_verified", "publication_verified",
                              "demo_verified", "manual_verified", "first_delivery_verified"), False) | {
                                  "blockers": ["publication_target"], "refs": {}}

    now = now.astimezone(UTC)

    def read(path, **_options):
        # A missing observation is different from a recorded 404 (explicit JSON null).
        return facts["github"][path]

    for key, workflow, lanes in (("ci", "ci", LANES), ("install", "fresh-install", INSTALL)):
        try:
            result = _tag_run(facts[key], workflow, tag, release_sha, lanes)
        except _INVALID:
            result = None
        if result:
            refs[key] = result
        else:
            blockers.append(f"tag_{key}")
    tag_checks = "ci" in refs and "install" in refs
    if tag_checks and refs["ci"]["run_id"] == refs["install"]["run_id"]:
        blockers.append("tag_run_collision")
        tag_checks = False
    try:
        refs["tag_object"] = published_release._pin(read, tag, release_sha, None, None)["tag_object"]
    except _INVALID:
        blockers.append("tag_reference")
        tag_checks = False

    config = _object(facts.get("config"))
    settings = _passed(config, ("main_only", *REQUIRED_VARS))
    inputs = _passed(config, PUBLISH_INPUTS)
    immutable_ready = facts.get("immutable_enabled") is True
    if not first and not immutable_ready:
        blockers.append("immutable_setting_unconfirmed")
    if not first and not settings:
        blockers.append("publisher_config")
    if not first and not inputs:
        blockers.append("publisher_inputs")

    release, immutable = None, False
    try:
        pin, document = manual.resolve_public_release(read)
        if (pin["tag"] == tag and pin["commit"] == release_sha and pin["tag_object"] == refs["tag_object"]
                and datetime.fromisoformat(document["published_at"]) <= now):
            release, immutable = pin, document.get("immutable") is True
            refs["release_id"] = pin["release_id"]
    except _INVALID:
        pass
    if not release:
        blockers.append("github_release")
    verified = _passed(facts.get("github_checks"), ("title", "body", "assets", "display"))
    if not verified:
        blockers.append("github_checks")

    if immutable:
        try:
            refs["publisher"] = _registration(facts["publisher"], facts["record"], release, now)
        except _INVALID:
            if not first:
                blockers.append("publication_record")
    elif not first:
        blockers.append("github_immutable")

    if first:
        try:
            refs["build"] = _first_build(facts["build"], release_sha, now)
        except (*_INVALID, ImportError):
            blockers.append("first_build")
        if _object(facts.get("build")).get("both_sites_verified") is not True:
            blockers.append("first_delivery")
    for name in SITE_OPERATIONS:
        try:
            site = _site(name, _object(facts.get(name)), tag, release_sha, first, blockers)
            if site:
                refs[name] = site
        except (*_INVALID, OSError, demo.Stop):
            blockers.append(f"{name}_settings")

    registered = "publisher" in refs
    # A partially completed launch may have left one healthy Worker. Preserve that observation.
    delivered = release is not None and (not first or (tag_checks and "build" in refs))
    demo_verified = delivered and "demo" in refs
    manual_verified = delivered and "manual" in refs and (first or registered)
    return {
        "tag_exists": _object(facts.get("github")).get(f"git/ref/tags/{tag}") is not None,
        "tag_checks": tag_checks, "publish_eligible": tag_checks and settings and inputs and immutable_ready
        and (release is None or immutable),
        "github_verified": release is not None and verified, "publication_verified": registered,
        "demo_verified": demo_verified, "manual_verified": manual_verified,
        "first_delivery_verified": first and demo_verified and manual_verified and "first_delivery" not in blockers,
        "blockers": blockers, "refs": refs,
    }
