"""Pin the first pair of public sites to one reviewed release, two tag runs and one read-only build."""
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import stat
import subprocess
from zipfile import ZipFile

from scripts.development.careboard_demo.cloudflare import deploy as demo
from scripts.development.collect_release_acceptance import LANES
from scripts.development.manual_site import publish as manual
from scripts.development.manual_site.publish import MIB, load, require

REPO = "127yuta/hermes-mcs"
TAG = demo.LAUNCH_TAG
POLICY = load((demo.REPO / "deployment/release-publisher/policy.json").read_bytes())
MAX_ARCHIVE = 128 * MIB
_SITE_PATH = re.compile(r"(site-stable|manual-site|careboard-reports)/([A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*)")


def github(*args, allow_missing=False):
    """Use gh's existing identity for Actions. Check published releases as a public reader."""
    if allow_missing:
        return manual.get("api.github.com", "/" + args[0], limit=MIB, allow_missing=True)
    return demo.gh_api("--hostname", "github.com", *args)


def public_release(api, commit):
    # Query release records anonymously while pinning the tag and commit using the trusted repository.
    release, published = manual.resolve_public_release(lambda path, **opts: api(f"repos/{REPO}/{path}", **opts))
    require(release["tag"] == TAG and release["commit"] == commit, "latest release is not the reviewed v1.5.2")
    require(datetime.fromisoformat(published["published_at"]) <= datetime.now(UTC), "release not yet published")
    return release


def _run(api, name, number, commit, required, *, build=False):
    """Allow a successful rerun of failed jobs only. Every required result still names the same run and SHA."""
    require(manual._positive(number), "invalid workflow run number")
    prefix = f"repos/{REPO}/actions"
    workflow = api(f"{prefix}/workflows/{name}.yml")
    run = api(f"{prefix}/runs/{number}")
    path = f".github/workflows/{name}.yml"
    event, branch = ("workflow_dispatch", "main") if build else ("push", TAG)
    require(workflow["path"] == run["path"] == path and workflow["id"] == run["workflow_id"]
            and manual._positive(workflow["id"]) and run["id"] == number and run["event"] == event
            and run["head_branch"] == branch and run["head_sha"] == commit and manual._positive(run["run_attempt"])
            and run["status"] == "completed" and run["conclusion"] == "success", f"unverified {name} run")
    for repo in (run["repository"], run["head_repository"]):
        require(repo["id"] == POLICY["repository_id"] and repo["owner"]["id"] == POLICY["repository_owner_id"]
                and repo["full_name"] == REPO, "foreign workflow run")
    result = api(f"{prefix}/runs/{number}/jobs?per_page=100&filter=latest")
    jobs = {job["name"]: job for job in result["jobs"]}
    require(len(jobs) == result["total_count"] == len(result["jobs"]) <= 100, "ambiguous job list")
    for lane in required:
        job = jobs.get(lane)
        require(job and job["status"] == "completed" and job["conclusion"] == "success"
                and job["head_sha"] == commit and job["run_id"] == number and manual._positive(job["id"])
                and manual._positive(job["run_attempt"]) and job["run_attempt"] <= run["run_attempt"],
                f"missing successful {lane} job")
    if build:
        require(jobs["build"]["run_attempt"] == run["run_attempt"]
                and all(jobs[key]["conclusion"] == "skipped" for key in ("resolve", "deploy")),
                "not a build-only run")
    return {"id": number, "attempt": run["run_attempt"], "jobs": {lane: jobs[lane]["id"] for lane in required}}


def _artifact(api, build, commit):
    number, attempt = build["id"], build["attempt"]
    name = f"careboard-site-{number}-{attempt}"
    listing = api(f"repos/{REPO}/actions/runs/{number}/artifacts?name={name}&per_page=100")
    require(listing["total_count"] == len(listing["artifacts"]) == 1, "missing or ambiguous site archive")
    item = listing["artifacts"][0]
    source = item["workflow_run"]
    now = datetime.now(UTC)
    require(item["name"] == name and manual._positive(item["id"]) and item["expired"] is False
            and datetime.fromisoformat(item["created_at"]) <= now < datetime.fromisoformat(item["expires_at"])
            and manual._positive(item["size_in_bytes"]) and item["size_in_bytes"] <= MAX_ARCHIVE
            and re.fullmatch("sha256:[0-9a-f]{64}", item["digest"])
            and source["id"] == number and source["head_branch"] == "main" and source["head_sha"] == commit
            and source["repository_id"] == source["head_repository_id"] == POLICY["repository_id"],
            "unverified site archive")
    return {key: item[key] for key in ("id", "size_in_bytes", "digest")}


def verify_runs(api, *, commit, ci, install, build):
    """Return the same evidence before and immediately prior to each write, or stop."""
    require(isinstance(commit, str) and manual.SHA.fullmatch(commit), "invalid reviewed commit")
    release = public_release(api, commit)
    checks = _run(api, "ci", ci, commit, LANES)
    installs = _run(api, "fresh-install", install, commit, ("install (standalone)", "install (hermes)"))
    package = _run(api, "careboard-demo", build, commit, ("build",), build=True)
    return {"release": release, "ci": checks, "install": installs, "build": package,
            "artifact": _artifact(api, package, commit)}


def download(artifact, path):
    """Keep the original ZIP. gh run download would discard the bytes covered by GitHub's digest."""
    with path.open("xb") as output:
        subprocess.run(["gh", "api", "--hostname", "github.com",
                        f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip"],
                       stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=300, check=True)


def _unpack(artifact, path, root):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == artifact["size_in_bytes"]
            and path.stat().st_size <= MAX_ARCHIVE, "unexpected archive size")
    data = path.read_bytes()
    require("sha256:" + sha256(data).hexdigest() == artifact["digest"], "archive digest mismatch")
    names = set()
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        require(0 < len(entries) <= 4096 and sum(e.file_size for e in entries) <= 2 * MAX_ARCHIVE,
                "unexpected archive contents")
        for entry in entries:
            name = entry.filename
            kind = stat.S_IFMT(entry.external_attr >> 16)
            require(name == entry.orig_filename and _SITE_PATH.fullmatch(name) and name.casefold() not in names
                    and kind in (0, stat.S_IFREG) and 0 < entry.file_size <= demo.site_layout.LIMIT_BYTES,
                    "unexpected archive entry")
            names.add(name.casefold())
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(archive.read(entry))


def sites(tools, archive: Path, receipt, root: Path):
    """Stage only the two static trees. Neither reports nor programs from the archive can be executed."""
    release = receipt["release"]
    _unpack(receipt["artifact"], archive, root)
    reports = root / "careboard-reports"
    run = load((reports / "stable-run.json").read_bytes())
    checks = load((reports / "stable-checks.json").read_bytes())["checks"]
    require(run["schema"] == 1 and run["level"] == "pages" and run["variant"] == "stable"
            and run["failure"] is None and run["tag"] == release["tag"] == TAG
            and run["commit"] == run["generator_commit"] == release["commit"]
            and all(checks[key]["exit"] == 0 for key in ("acceptance", "smoke", "http_cf")),
            "incomplete demo checks")
    for worker, directory, config in (
        (demo.LAUNCH_WORKER, "site-stable", (demo.HERE / demo.cf_cli.CONFIG).read_bytes()),
        (manual.WORKER, "manual-site", manual.config()),
    ):
        folder = root / worker
        folder.mkdir()
        (root / directory).rename(folder / "site")
        (folder / demo.cf_cli.CONFIG).write_bytes(config)
    return inspect_sites(tools, root, receipt, run["digest"])


def inspect_sites(tools, root, receipt, digest):
    """Check the exact trees and both Worker settings again immediately before deployment."""
    release = receipt["release"]
    commit, inputs = tools.checkout()
    require(commit == release["commit"], "use the reviewed release checkout")
    target = demo.settings()
    require(target == {"worker": demo.LAUNCH_WORKER, "url": f"https://{demo.LAUNCH_WORKER}.{manual.SUBDOMAIN}.workers.dev/"},
            "wrong demo destination")
    for worker, config in ((demo.LAUNCH_WORKER, (demo.HERE / demo.cf_cli.CONFIG).read_bytes()),
                           (manual.WORKER, manual.config())):
        path = root / worker / demo.cf_cli.CONFIG
        require(not path.is_symlink() and path.read_bytes() == config, "Worker settings changed")
    site = root / demo.LAUNCH_WORKER / "site"
    candidate = demo._verified(site, digest, tools)
    require(manual.identity(candidate) == manual.identity(release)
            and candidate["generator"] == {"commit": commit, "inputs": inputs}, "wrong demo identity")
    manual_digest = manual.verify_site(root / manual.WORKER, receipt)
    return {"candidate": candidate, "manual_digest": manual_digest}
