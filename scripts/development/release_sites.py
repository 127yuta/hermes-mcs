"""Prepare, deliver or check the first two sites locally. Never creates a tag, release, or repository setting."""
import argparse
from dataclasses import replace
from datetime import UTC, datetime
import fcntl
from functools import partial
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.development import release_site_bundle as bundle  # noqa: E402
from scripts.development.careboard_demo.cloudflare import deploy as demo  # noqa: E402
from scripts.development.manual_site import publish as manual  # noqa: E402
from scripts.development.manual_site.publish import load, require  # noqa: E402

WORKERS = (demo.LAUNCH_WORKER, manual.WORKER)
LEGACY = "careboard-demo"


def _url(worker):
    return f"https://{worker}.{manual.SUBDOMAIN}.workers.dev/"


def _record(work, event, worker=None, version=None):
    # Persist intent before writing. An interrupted delivery must be reconciled, never replayed.
    item = {"time": datetime.now(UTC).isoformat(timespec="seconds"), "event": event,
            "worker": worker, "version": version}
    with (work / "events.jsonl").open("a", encoding="utf-8") as log:
        print(manual.encode(item), file=log, flush=True)
        os.fsync(log.fileno())
    print(event, _url(worker) if worker else "", version or "", flush=True)


def _label(worker, release, candidate):
    tag = ("cb-" + candidate["digest"][:16] if worker == demo.LAUNCH_WORKER
           else manual.marker(manual.identity(release)))
    return (tag, f"{release['tag']} {release['commit'][:12]}")


def _check_account(tools, root):
    """Bind the selected Cloudflare CLI account to the known live site. Only ever read that Worker."""
    old = root / LEGACY
    old.mkdir(exist_ok=True)
    (old / demo.cf_cli.CONFIG).write_bytes(demo.cf_cli.config(LEGACY))
    domain = (demo._query(tools, old, "worker").data or {}).get("subdomain") or {}
    require(domain.get("enabled") is True and domain.get("url") == _url(LEGACY).rstrip("/"),
            "unconfirmed workers.dev subdomain")
    live = demo.live_version(tools, old)
    public = demo.read_public(_url(LEGACY), tools)
    require(live and public and public["tag"] == "v1.5.1"
            and demo._delivered_digest(tools, old, live) == public["digest"][:16],
            "unconfirmed phcs account or changed legacy demo")


def _ready(tools, root, plan):
    verified = bundle.verify_runs(tools.api, **plan["inputs"])
    require(verified == plan["verified"], "release, checks or artifact changed")
    switch = tools.api(f"repos/{bundle.REPO}/actions/variables/CAREBOARD_PUBLIC")
    require(switch["name"] == "CAREBOARD_PUBLIC" and switch["value"] == "on", "demo delivery paused")
    candidate = plan["sites"]["candidate"]
    hold = demo._objection(candidate, None, demo.read_issue(bundle.REPO, tools.api),
                           bundle.REPO, tools.api, candidate["digest"])
    if hold:
        raise demo.Stop(*hold)
    _check_account(tools, root)
    require(bundle.inspect_sites(tools, root, verified, candidate["digest"]) == plan["sites"], "site changed")


def _active(tools, root, worker, plan):
    folder = root / worker
    active = demo.live_version(tools, folder, initial=True)
    if active is None:
        return None
    label = _label(worker, plan["verified"]["release"], plan["sites"]["candidate"])
    require(demo.confirms_worker(tools, folder, _url(worker), active, label),
            "existing Worker is a different version or destination")
    return active


def _manual_files(tools, site):
    """Verify the canonical paths used by Workers, including the actual response for an unknown path."""
    policy = dict(line.strip().split(": ", 1) for line in (site / "_headers").read_text().splitlines()[1:] if line)
    for name in sorted(manual.SITE_FILES - {"_headers"}):
        missing = name == "404.html"
        path = "not-a-manual-page/" if missing else name.removesuffix("index.html")
        status, headers, body = tools.fetch(_url(manual.WORKER) + path)
        if status != (404 if missing else 200) or body != (site / name).read_bytes():
            return False
        if name == "index.html" and any(headers.get(k.lower()) != v for k, v in policy.items()):
            return False
    return True


def _confirm(tools, folder, worker, plan):
    site = folder / "site"
    if worker == demo.LAUNCH_WORKER:
        result = demo._confirm(tools, _url(worker), site=site)
        if result:
            raise demo.Stop(*result)
        require(demo.read_public(_url(worker), tools)["sha256"] == plan["sites"]["candidate"]["sha256"],
                "demo changed after delivery")
        return
    for delay in (0, 5, 15, 30, 60):
        if delay:
            tools.sleep(delay)
        try:
            if _manual_files(tools, site):
                return
        except OSError:
            continue
    raise manual.Refused("manual content not confirmed")


def _mark_started(work, worker):
    """Record one attempt only after the last read and before calling cf deploy."""
    marker = work / (worker + ".started")
    require(not marker.exists(), "unresolved earlier delivery attempt")
    marker.touch(mode=0o600, exist_ok=False)
    _record(work, "starting", worker)


def deliver(tools, root, work, plan, *, publish):
    """Validate both targets before changing either. A matching Worker is only ever read."""
    _check_account(tools, root)
    release = plan["verified"]["release"]
    versions = {worker: _active(tools, root, worker, plan) for worker in WORKERS}
    for worker in sorted(WORKERS, key=lambda key: versions[key] is None):
        folder = root / worker
        version = versions[worker]
        if version is None:
            require(publish, "site has not been delivered")
            _ready(tools, root, plan)
            for other, current in versions.items():
                if current:
                    require(_active(tools, root, other, plan) == current, "other Worker changed")
            label = _label(worker, release, plan["sites"]["candidate"])
            version = demo.create_worker(tools, folder, worker, label, {}, expected_url=_url(worker),
                                         before_deploy=partial(_mark_started, work))
            versions[worker] = version
            _record(work, "created", worker, version)
        _confirm(tools, folder, worker, plan)
        require(_active(tools, root, worker, plan) == version, "Worker changed while checking")
        _record(work, "confirmed", worker, version)


def _rehearse(tools, root, plan):
    for worker in WORKERS:
        label = _label(worker, plan["verified"]["release"], plan["sites"]["candidate"])
        reply = tools.cf(root / worker, "deploy", *label, dry_run=True)
        require(reply.code == 0, "Cloudflare CLI could not stage the site")


def run(args, tools):
    require(os.environ.get("GITHUB_ACTIONS") != "true", "first delivery is local only")
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=demo.REPO),
            "review and commit the release checkout first")
    require((demo.DEMO / "node_modules/playwright-core/package.json").is_file(), "missing demo browser driver")
    work = args.work
    require(not work.is_symlink() and not work.resolve().is_relative_to(demo.REPO),
            "use a private work directory outside the checkout")
    if args.action == "prepare":
        work.mkdir(mode=0o700)
    require(work.is_dir() and work.stat().st_uid == os.getuid() and not work.stat().st_mode & 0o077,
            "use a private work directory")
    archive, receipt = work / "sites.zip", work / "plan.json"
    with (work / "lock").open("a") as lock, tempfile.TemporaryDirectory(dir=work) as temporary:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        root = Path(temporary)
        if args.action == "prepare":
            inputs = {name: getattr(args, name) for name in ("commit", "ci", "install", "build")}
            verified = bundle.verify_runs(tools.api, **inputs)
            bundle.download(verified["artifact"], archive)
            plan = {"inputs": inputs, "verified": verified, "sites": bundle.sites(tools, archive, verified, root)}
            _rehearse(tools, root, plan)
            with receipt.open("x", encoding="utf-8") as output:
                print(manual.encode(plan), file=output)
            _record(work, "prepared")
        else:
            plan = load(receipt.read_bytes())
            require(plan["verified"] == bundle.verify_runs(tools.api, **plan["inputs"]), "stale release plan")
            require(plan["sites"] == bundle.sites(tools, archive, plan["verified"], root), "site changed")
            deliver(tools, root, work, plan, publish=args.action == "publish")
            _record(work, "both_sites_verified")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "check", "publish"):
        command = commands.add_parser(action)
        command.add_argument("--work", type=Path, required=True)
        if action == "prepare":
            command.add_argument("--commit", required=True, help="reviewed v1.5.2 commit (40 hex digits)")
            for name in ("ci", "install", "build"):
                command.add_argument("--" + name, type=int, required=True, help="GitHub Actions run ID")
    args = parser.parse_args(argv)
    try:
        run(args, replace(demo.real_tools(), api=bundle.github))
        return 0
    except (manual.Refused, demo.Stop) as exc:
        reason = str(exc) if isinstance(exc, manual.Refused) else exc.reason
    except Exception as exc:
        reason = type(exc).__name__  # Never print service responses or secrets.
    print("Stopped:", reason, "Inspect the delivery record and live versions before retrying.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
