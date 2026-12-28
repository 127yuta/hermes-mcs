"""Inspect saved release evidence offline. This module cannot collect, register or deploy anything."""
from datetime import UTC, datetime
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.development import release_install_only as install  # noqa: E402
from scripts.development.careboard_demo.cloudflare import deploy as demo  # noqa: E402
from scripts.development.check_release_publish_config import REQUIRED_VARS  # noqa: E402
from scripts.development.manual_site import publish as manual  # noqa: E402
from scripts.development.release_tag_checks import INSTALL, LANES, POLICY, REPO, tag_run  # noqa: E402

sys.path.insert(0, str(ROOT / "ci"))
try:
    import published_release
finally:
    sys.path.pop(0)

PUBLISH_INPUTS = ("release-core.json", "compatibility-payloads.json")
ACTIONS_BOT_ID = 41898282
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


def _check_author(document):
    # release-notes.yml creates the draft. The repository owner uploads the two files.
    author = document["author"]["id"]
    install.require(type(author) is int and author == ACTIONS_BOT_ID, "unexpected release author")


def install_draft(api, commit, ci_id, install_id, *, checks=None):
    """Resolve the unique draft by ID. The public tag endpoint can return 404 for a draft."""
    number = None
    for page in range(1, 101):
        rows = api(f"releases?per_page=100&page={page}")
        install.require(isinstance(rows, list) and len(rows) <= 100, "invalid release list")
        for row in rows:
            install.require(isinstance(row["tag_name"], str) and row["tag_name"], "invalid release tag")
            if row["tag_name"] == install.TAG:
                install.require(number is None and row["draft"] is True and install.positive(row["id"]),
                                "ambiguous draft")
                number = row["id"]
        if len(rows) < 100:
            break
    else:
        raise ValueError("incomplete release list")
    install.require(number is not None, "missing draft")
    tagged = api(f"releases/tags/{install.TAG}", allow_missing=True)
    install.require(tagged is None or tagged["draft"] is True and tagged["id"] == number, "conflicting release")
    pin = published_release._pin(api, install.TAG, commit, number, None)
    document = api(f"releases/{number}")
    _check_author(document)
    files = install.assets(api, pin, document, ci_id, install_id, draft=True, checks=checks)
    # Empty or interrupted uploads may be completed by the operator. Public proof requires both files.
    rows = document["assets"]
    return number, install.uploaded(rows, files, partial=True), install.attachment_pins(rows)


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


def _site(name, site, tag, commit, first, blockers, *, manual_approved=False):
    """Only the live address, version, traffic, content and operations can establish delivery."""
    target = demo.settings() if name == "demo" else {"worker": manual.WORKER, "url": f"https://{manual.HOST}/"}
    checks = ("content", "headers", "marker") + (("not_found",) if name == "manual" else ())
    version_id = site.get("version_id")
    enabled = site.get("enabled") is True
    if tag == install.TAG and name == "manual":
        operator = site.get("route") == "operator"
        missing = site.get("enabled") is False and site.get("missing") is True
        if not missing and (operator or not enabled):
            blockers.append("manual_route_unavailable")
        if operator:
            enabled = manual_approved and missing and _passed(site.get("checks"), ("account",))
    valid = True
    for check, result in (
        ("settings", first and name == "manual" or enabled),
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
    dedicated = tag == install.TAG
    try:
        if (not manual.SHA.fullmatch(release_sha) or now.utcoffset() is None
                or manual.version(tag) < manual.version("v1.5.2")):
            raise ValueError("target")
    except _INVALID:
        return dict.fromkeys(("tag_exists", "tag_checks", "publish_eligible", "github_verified", "publication_verified",
                              "reinstall_eligible", "reinstall_verified",
                              "demo_verified", "manual_verified", "first_delivery_verified"), False) | {
                                  "install_only": dedicated, "blockers": ["publication_target"], "refs": {}}

    now = now.astimezone(UTC)

    def read(path, **_options):
        # A missing observation is different from a recorded 404 (explicit JSON null).
        return facts["github"][path]

    for key, workflow, lanes in (("ci", "ci", LANES), ("install", "fresh-install", INSTALL)):
        try:
            result = tag_run(facts[key], workflow, tag, release_sha, lanes)
        except _INVALID:
            result = None
        if result and not (dedicated and key == "install" and result["workflow_id"] != install.INSTALL_WORKFLOW_ID):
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
    declared = dedicated and facts.get("distribution") == install.DISTRIBUTION
    approved = declared and facts.get("approved") is True
    if dedicated and not approved:
        blockers.append("install_only_scope")
    if not first and not immutable_ready:
        blockers.append("immutable_setting_unconfirmed")
    if not first and not dedicated and not settings:
        blockers.append("publisher_config")
    if not first and not dedicated and not inputs:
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
        if declared and tag_checks:
            try:
                refs["release_id"], refs["draft_asset_ids"], refs["attachment_pins"] = install_draft(
                    read, release_sha, refs["ci"]["run_id"], refs["install"]["run_id"], checks=refs)
            except _INVALID:
                blockers.append("install_draft")
    verified = _passed(facts.get("github_checks"), ("title", "body", "assets", "display"))
    if not verified:
        blockers.append("github_checks")

    if dedicated and immutable:
        try:
            _check_author(document)
            refs["install_receipt"] = install.verify_public(read, release, document, checks=refs)
            refs["attachment_pins"] = install.attachment_pins(document["assets"])
        except _INVALID:
            blockers.append("install_receipt")
    elif immutable:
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
            site = _site(name, _object(facts.get(name)), tag, release_sha, first, blockers,
                         manual_approved=approved and facts.get("manual_approved") is True)
            if site:
                refs[name] = site
        except (*_INVALID, OSError, demo.Stop):
            blockers.append(f"{name}_settings")

    registered = "publisher" in refs
    eligible = tag_checks and immutable_ready and (release is None or immutable)
    reinstall_eligible = approved and eligible and ("draft_asset_ids" in refs or "install_receipt" in refs)
    reinstall = reinstall_eligible and verified and "install_receipt" in refs
    # A partially completed launch may have left one healthy Worker. Preserve that observation.
    delivered = release is not None and (not first or (tag_checks and "build" in refs)) and (not dedicated or reinstall)
    demo_verified = delivered and "demo" in refs
    manual_verified = delivered and "manual" in refs and (first or registered or reinstall)
    return {
        "install_only": dedicated, "first_delivery": first,
        "tag_exists": _object(facts.get("github")).get(f"git/ref/tags/{tag}") is not None,
        "tag_checks": tag_checks, "publish_eligible": not dedicated and eligible and settings and inputs,
        "reinstall_eligible": reinstall_eligible, "reinstall_verified": reinstall,
        "github_verified": release is not None and verified, "publication_verified": registered,
        "demo_verified": demo_verified, "manual_verified": manual_verified,
        "first_delivery_verified": first and demo_verified and manual_verified and "first_delivery" not in blockers,
        "blockers": blockers, "refs": refs,
    }
