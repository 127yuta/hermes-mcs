"""Prepare, publish once, or check the existing manual for the install-only release on a trusted Mac."""
import argparse
from datetime import UTC, datetime
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.development import release_install_only as install, release_sites  # noqa: E402
from scripts.development.careboard_demo.cloudflare import deploy as demo  # noqa: E402
from scripts.development.manual_site import publish as manual  # noqa: E402
from scripts.development.manual_site.publish import cf_cli, load, require  # noqa: E402
from mcs_util import valid_text  # noqa: E402

URL = f"https://{manual.HOST}"
PREVIOUS = manual.identity(next(row for row in load((manual.HERE / "editions.json").read_bytes())
                                if row["tag"] == "v1.5.2"))


def github(path, *, allow_missing=False):
    """Use the operator's existing gh login only for reads in the official repository."""
    return demo.gh_api("--hostname", "github.com", f"repos/{install.REPO}/{path}", allow_missing=allow_missing)


def source(commit, number):
    """Run the generator only from a clean checkout of the reviewed main commit."""
    require(manual.SHA.fullmatch(commit), "invalid reviewed commit")
    head = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=manual.ROOT,
                                   stderr=subprocess.DEVNULL, text=True).strip()
    require(head == commit and not subprocess.check_output(["git", "status", "--porcelain"], cwd=manual.ROOT,
                                                          stderr=subprocess.DEVNULL), "wrong or dirty checkout")
    main = github("git/ref/heads/main")
    require(main["ref"] == "refs/heads/main" and main["object"]["type"] == "commit"
            and main["object"]["sha"] == commit, "main changed")
    pin, release = manual.requested_release(github, number)
    require(pin["commit"] == commit, "release does not match main")
    return manual.install_publisher(github, pin, release)


def build(root, pin):
    """Use the same reviewed files, tests, generator, pinned dependencies and static Worker rehearsal."""
    material, stage = root / "manual-source", root / "manual-stage"
    manual.select_sources(github, pin["commit"], material)
    stage.mkdir()
    manual.configure(stage)
    package = "node_modules/marked"
    locked = load((manual.HERE / "package-lock.json").read_bytes())["packages"][package]["version"]
    require(load((manual.HERE / package / "package.json").read_bytes())["version"] == locked,
            "wrong manual generator dependency")
    env = dict(PATH=os.environ["PATH"], HOME=str(root), TMPDIR=str(root))
    for command in (["npm", "test"], ["node", "build.mjs", "--source", material, "--out", stage / "site",
                                      "--tag", pin["tag"], "--commit", pin["commit"]]):
        subprocess.run(command, cwd=manual.HERE, env=env, check=True, timeout=300, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return stage


def target(stage, current):
    """The account is identified by its unique workers.dev hostname. Never create or reconfigure a Worker."""
    worker = manual.cf(stage, "worker")
    domain = worker["subdomain"]
    require(worker["name"] == manual.WORKER and domain["url"] == URL, "different Worker or account")
    manual.check_domain(domain)
    return manual.live(stage, current)


def _private(directory):
    require(not directory.is_symlink() and directory.is_dir() and directory.stat().st_uid == os.getuid()
            and not directory.stat().st_mode & 0o077 and not directory.resolve().is_relative_to(manual.ROOT),
            "use a private directory outside the checkout")


def _save(path, data):
    """Create once and flush before any external write, including on an interrupted attempt."""
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as stream:
        print(manual.encode(data), file=stream, flush=True)
        os.fsync(stream.fileno())


def _prepared(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and not info.st_mode & 0o077 and info.st_size <= 16 * 1024, "invalid private plan")
    return load(path.read_bytes())


def _publish(stage, prepared, args):
    """An unresolved upload also bars a replay from a different work directory or checkout."""
    plan, digest = prepared["plan"], prepared["digest"]
    pin = plan["release"]
    receipts = Path.home() / ".machisoi-manual"
    receipts.mkdir(mode=0o700, exist_ok=True)
    _private(receipts)
    require(not any(receipts.glob(f"{install.TAG}-*.json")), "prior delivery attempt recorded")
    switch_recorded = False

    def record(event, version):
        _save(receipts / f"{install.TAG}-{event}.json",
              {"event": event, "time": datetime.now(UTC).isoformat(), "version": version,
               "reason": args.reason, "confirm_human": True, **prepared})

    def write(action, *values):
        nonlocal switch_recorded
        # A 404 with insufficient variable access must not enable this route.
        listing = github("actions/variables?per_page=1")
        require(isinstance(listing, dict) and type(listing.get("total_count")) is int
                and listing["total_count"] >= 0 and isinstance(listing.get("variables"), list)
                and len(listing["variables"]) == min(listing["total_count"], 1)
                and all(isinstance(row, dict) and isinstance(row.get("name"), str)
                        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", row["name"])
                        and row["name"].upper() != "MACHISOI_MANUAL_PUBLIC"
                        for row in listing["variables"])
                and github("actions/variables/MACHISOI_MANUAL_PUBLIC", allow_missing=True) is None,
                "manual delivery requires MACHISOI_MANUAL_PUBLIC to be unset")
        record(action, plan["active"] if action == "upload" else values[0])
        switch_recorded = action == "switch"
        reply = manual.cf(stage, action, *values)
        if action == "upload":
            record("uploaded", reply)
        return reply

    def confirm_source():
        require(source(pin["commit"], str(pin["release_id"])) == plan["publisher"], "release evidence changed")

    def match(observed):
        active = target(stage, observed)
        require(observed != plan["current"] or active == plan["active"], "previous Worker changed")
        return active

    version = manual.deliver(stage, plan, digest, confirm_source=confirm_source, target=match,
                             read_upload=lambda number: manual.cf(stage, "version", number), write=write)
    _confirm(stage, prepared, version)
    if switch_recorded:
        record("confirmed", version)


def _confirm(stage, prepared, active):
    """Check every public body, the headers and the real 404 response, including on an apparent no-op."""
    candidate = manual.identity(prepared["plan"]["release"])
    require(release_sites._manual_files(demo.real_tools(), stage / "site"), "manual content not confirmed")
    require(manual.verify_site(stage, prepared["plan"]) == prepared["digest"]
            and manual.public_version() == candidate and target(stage, candidate) == active, "live manual changed")
    print("confirmed", URL, install.TAG, active)


def run(args):
    require(os.environ.get("GITHUB_ACTIONS") != "true" and "CLOUDFLARE_API_TOKEN" not in os.environ,
            "use the local cf login only")
    if args.action == "publish":
        require(args.confirm_human is True and valid_text(args.reason, 200) and args.reason.isprintable(),
                "human confirmation and a reason are required")
    work = args.work
    require(not work.resolve().is_relative_to(manual.ROOT), "keep the plan outside the checkout")
    path = work / "plan.json"
    if args.action == "prepare":
        work.mkdir(mode=0o700)
    _private(work)
    saved = None if args.action == "prepare" else _prepared(path)
    if saved is None:
        commit, number = args.commit, args.release_id
    else:
        pin = saved["plan"]["release"]
        commit, number = pin["commit"], str(pin["release_id"])
    publisher = source(commit, number)
    pin = publisher["release"]
    candidate = manual.identity(pin)
    with tempfile.TemporaryDirectory(dir=work) as folder:
        stage = build(Path(folder).resolve(), pin)
        current = manual.public_version()
        require(current in (PREVIOUS, candidate), "unexpected existing manual")
        active = target(stage, current)
        baseline = saved["plan"] if saved else {"current": current, "active": active}
        require(baseline["current"] in (PREVIOUS, candidate) and manual.UUID.fullmatch(baseline["active"])
                and (current == candidate or (current == baseline["current"] and active == baseline["active"])),
                "stale manual plan")
        plan = {"publisher": publisher, "release": pin, "generator": commit, "url": URL,
                "current": baseline["current"], "active": baseline["active"]}
        prepared = {"plan": plan, "digest": manual.verify_site(stage, plan)}
        require(saved is None or manual.encode(saved) == manual.encode(prepared), "prepared site or evidence changed")
        if current == candidate:
            _confirm(stage, prepared, active)
        else:
            require(args.action != "check", "the prepared manual is not live")
            reply = cf_cli.run(stage, "deploy", manual.marker(candidate), install.TAG, dry_run=True)
            require(reply.code == 0 and manual.verify_site(stage, plan) == prepared["digest"],
                    "static Worker rehearsal failed")
            if args.action == "publish":
                _publish(stage, prepared, args)
        if args.action == "prepare":
            _save(path, prepared)
            print("prepared", URL, install.TAG, commit, prepared["digest"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "check", "publish"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("--work", type=Path, required=True, help="private plan directory outside the checkout")
        if action == "prepare":
            command.add_argument("--commit", required=True, help="reviewed main commit (40 hex digits)")
            command.add_argument("--release-id", required=True, help="published GitHub Release ID")
        if action == "publish":
            command.add_argument("--confirm-human", action="store_true", required=True)
            command.add_argument("--reason", required=True, help="approval reason, no private data, 1–200 characters")
    args = parser.parse_args(argv)
    try:
        run(args)
        return 0
    except Exception as exc:
        # gh, cf, Git and build diagnostics can include private details.
        reason = str(exc) if isinstance(exc, manual.Refused) else type(exc).__name__
        print("Stopped:", reason, "Check the plan, ~/.machisoi-manual receipts and live Worker. Do not replay writes.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
