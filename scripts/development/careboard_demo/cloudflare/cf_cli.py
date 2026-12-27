"""Run the pinned Cloudflare CLI for a static Worker, isolating the local rehearsal from credentials."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from mcs.ops import owned_process

HERE = Path(__file__).resolve().parent
CONFIG = "cloudflare.config.ts"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


@dataclass(frozen=True)
class Reply:
    code: int | None  # None means unconfirmed. Never replay a write on this basis.
    data: object = None
    error: int | None = None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate Cloudflare response field")
    return result


def config(name, missing="none"):
    """Only this literal, credential-free subset of the TypeScript config is executable."""
    if not re.fullmatch("[a-z0-9-]{1,63}", name) or missing not in ("none", "404-page"):
        raise ValueError("invalid static site settings")
    worker = {
        "name": name, "compatibilityDate": "2026-12-07", "workersDev": True, "previewUrls": False,
        "observability": {"enabled": False},
        "assets": {"htmlHandling": "auto-trailing-slash", "notFoundHandling": missing},
    }
    return ("export default " + json.dumps({"worker": worker}, indent=2) + ";\n").encode()


def _worker(stage):
    raw = (stage / CONFIG).read_bytes()
    worker = json.loads(raw.removeprefix(b"export default ").removesuffix(b";\n"), object_pairs_hook=_unique)["worker"]
    if raw != config(worker["name"], worker["assets"]["notFoundHandling"]):
        raise ValueError("unreviewed Worker configuration")
    return worker


def worker_name(stage):
    return _worker(stage)["name"]


def _assets(root):
    if not root.is_dir() or root.is_symlink():
        raise ValueError("missing static assets")
    files = set()
    for item in root.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise ValueError("unexpected asset type")
        if item.is_file():
            files.add(item.relative_to(root))
    return files


def _verify_output(stage):
    """The CLI must produce exactly the reviewed static Worker. Detect ignored files or hidden transforms."""
    output = stage / ".cloudflare/output/v1/workers"
    built = output / "default"
    actual = json.loads((built / "worker.config.json").read_bytes(), object_pairs_hook=_unique)
    if (set(output.iterdir()) != {built} or actual != _worker(stage)
            or {p.name for p in built.iterdir()} != {"worker.config.json", "assets"}):
        raise ValueError("different Worker was built")
    source, assets = stage / "site", built / "assets"
    names = _assets(source)
    if not names or names != _assets(assets) or any(
            (assets / name).read_bytes() != (source / name).read_bytes() for name in names):
        raise ValueError("different static assets were built")


def _script():
    package = HERE / "node_modules/cf"
    pinned = json.loads((HERE / "package-lock.json").read_bytes())["packages"]["node_modules/cf"]["version"]
    if json.loads((package / "package.json").read_bytes())["version"] != pinned:
        raise ValueError("wrong Cloudflare CLI version")
    return str(package / "bin/cf")


def _command(worker, action, args, dry_run):
    if action in ("deploy", "upload"):
        tag, message = args
        # Passing the directory skips framework discovery, dependency installation and delegated builds.
        command = ["deploy", "./site", "--no-provision"] if action == "deploy" else ["workers", "versions", "create", "./site"]
        return [*command, "--tag", tag, "--message", message, *(["--dry-run"] if dry_run else [])]
    if dry_run:
        raise ValueError("unexpected rehearsal")
    target = ["--worker", worker]
    if action in ("status", "history") and not args:
        return ["workers", "deployments", "list", *target, "--per-page", "1" if action == "status" else "100"]
    if action in ("version", "switch") and len(args) == 1 and UUID.fullmatch(args[0]):
        if action == "version":
            return ["workers", "versions", "get", args[0], *target]
        versions = json.dumps([{"version_id": args[0], "percentage": 100}])
        return ["workers", "deployments", "create", *target, "--strategy", "percentage", "--versions", versions]
    if action == "worker" and not args:
        return ["workers", "get", *target]
    raise ValueError("unknown Cloudflare operation")


def _failure(stderr):
    """An API 404 with exactly one explicit code is different from a missing or garbled reply."""
    try:
        # In non-interactive mode cf may log warnings before the final JSON line.
        line = stderr.rstrip(" \t\r\n").rpartition("\n")[2]
        error = json.loads(line, object_pairs_hook=_unique)["error"]
        detail, = error["errors"]
        if (error["kind"] == "api" and error["status"] == 404 and not error.get("messages")
                and not detail.get("error_chain") and type(detail["code"]) is int):
            return detail["code"]
    except (TypeError, ValueError, KeyError, AttributeError):
        pass
    return None


def _receipt(output, worker, action):
    # cf's static-project commands print a human-facing receipt. Resource commands return JSON.
    # Use only the version and target. The caller must also verify the live version and its tag.
    ids = re.findall(r"\b(Current|Worker) Version ID:\s*(\S+)", output)
    names = re.findall(r"\bUploaded[ \t]+(\S+)[ \t]+\([^\n()]+\)", output)
    urls = re.findall(r"https://\S+\.workers\.dev\S*", output)
    if names != [worker] or len(ids) != 1 or not UUID.fullmatch(ids[0][1]):
        raise ValueError("missing or ambiguous Worker version")
    if action == "upload":
        if ids[0][0] != "Worker" or urls:
            raise ValueError("unexpected preview or wrong upload response")
        return ids[0][1]
    if ids[0][0] != "Current" or len(urls) != 1 or not re.fullmatch(
            rf"https://{re.escape(worker)}\.[a-z0-9-]+\.workers\.dev", urls[0]):
        raise ValueError("unconfirmed Worker destination")
    return {"id": ids[0][1], "url": urls[0] + "/"}


def _result(stdout, worker, action, args):
    if action in ("deploy", "upload"):
        return _receipt(stdout, worker, action)
    data = json.loads(stdout, object_pairs_hook=_unique)
    if action in ("status", "history"):
        rows = data["deployments"]  # cf returns the newest deployment first.
        if not isinstance(rows, list) or not rows or action == "status" and len(rows) != 1:
            raise ValueError("missing or ambiguous deployments")
        return rows[0] if action == "status" else rows
    if action == "version" and data["id"] != args[0]:
        raise ValueError("wrong Worker version")
    if action == "worker" and data["name"] != worker:
        raise ValueError("wrong Worker")
    if action == "switch" and (not UUID.fullmatch(data["id"])
                               or data["versions"] != [{"version_id": args[0], "percentage": 100}]):
        raise ValueError("unconfirmed deployment")
    return data


def run(folder, action, *args, dry_run=False):
    """Never send the GitHub token or disclose raw CLI output. Only an operator may use the local cf login."""
    worker = worker_name(folder)
    command = ["node", _script(), *_command(worker, action, args, dry_run)]
    with tempfile.TemporaryDirectory(prefix="cf-home-") as home:
        env = dict(PATH=os.environ["PATH"], HOME=home, CF_SEND_TELEMETRY="false", CI="true", NO_COLOR="1")
        if not dry_run:
            keys = ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID")
            if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get(keys[0]):
                env.update({k: os.environ[k] for k in keys})
            else:
                env["HOME"] = os.environ["HOME"]
                if keys[1] in os.environ:
                    env[keys[1]] = os.environ[keys[1]]
        try:
            response = owned_process.run_owned(command, 300, env, cwd=folder, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return Reply(None)
    if response.returncode:
        return Reply(response.returncode, error=_failure(response.stderr))
    if dry_run:
        try:
            _verify_output(folder)
        except (OSError, KeyError, TypeError, ValueError):
            return Reply(None)
        return Reply(0)
    # cf logs static project receipts on stderr and writes resource JSON to stdout.
    output = response.stderr if action in ("deploy", "upload") else response.stdout
    try:
        return Reply(0, _result(output, worker, action, args))
    except (ValueError, KeyError, TypeError, AttributeError):
        return Reply(None)
