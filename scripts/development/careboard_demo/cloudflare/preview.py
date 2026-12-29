"""Check PR preview plans and cleanup candidates without deploying or deleting live Workers (#1470)."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from functools import partial
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import urllib.parse

HERE = Path(__file__).resolve().parent
DEMO, REPO = HERE.parent, HERE.parents[3]
sys.path[:0] = [str(REPO), str(REPO / "ci")]
try:
    from pr_branch_sync import GitHubError, gh_api
    from scripts.development.careboard_demo import inspect_artifact, site_layout
    from scripts.development.careboard_demo.cloudflare import cf_cli, deploy
finally:
    del sys.path[:2]

LEDGER_SCHEMA = 1
MAX_ACTIVE_PREVIEWS = 3
DEFAULT_TTL_HOURS = 24
MAX_TTL_HOURS = 72
MAX_PREVIEW_BYTES = site_layout.LIMIT_BYTES
MAX_TOTAL_PREVIEW_BYTES = 60 * 1024 * 1024
PREVIEW_WORKER_PREFIX = "machisoi-demo-preview-pr-"
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REPO = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_WORKER_NAME = re.compile(r"^[a-z0-9-]{1,63}$")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HTTPS_ORIGIN = re.compile(rf"https://(?:{_LABEL}\.)+[a-z]{{2,63}}/")
_ACCESS_HOST = re.compile(r"^[a-z0-9-]+\.cloudflareaccess\.com$")
_COST_FLAGS = ("additional_seat_billing", "paid_tier_required", "dynamic_worker_auth")
_POLICY_KEYS = {*_COST_FLAGS, "no_additional_cost", "workers_dev_url", "versioned_url", "aliases"}
_ENTRY_KEYS = {
    "preview_id", "repo", "pr_number", "head_sha", "merge_commit_sha", "short_sha", "worker_name",
    "approved_sha", "created_at", "expires_at", "bytes", "site_digest", "commit", "generator_commit", "state",
}
_RETIRE_REASONS = ("expired", "pr_closed", "pr_merged", "stale_head_sha", "stale_merge_sha")

EXIT = {
    "planned": 0,
    "dry_run": 0,
    "prepared": 0,
    "local_only": 0,
    "noop": 0,
    "refused": 3,
    "failed": 4,
}


class PreviewStop(Exception):
    """Fail-closed preview refusal with a fixed machine-readable reason."""

    def __init__(self, state: str, reason: str, **details):
        super().__init__(f"{state}:{reason}")
        self.state = state
        self.reason = reason
        self.details = details


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return _utc_now(dt).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise PreviewStop("refused", "invalid_timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise PreviewStop("refused", "invalid_timestamp") from exc


def preview_worker_name(pr_number: int) -> str:
    """Derive a dedicated preview Worker name isolated from the public demo Worker."""
    if type(pr_number) is not int or pr_number <= 0:
        raise PreviewStop("refused", "invalid_pr_number")
    name = f"{PREVIEW_WORKER_PREFIX}{pr_number}"
    if not _WORKER_NAME.fullmatch(name):
        raise PreviewStop("refused", "invalid_worker_name")
    return name


def _read_record(path: Path | None, kind: str) -> dict:
    """Only operator-supplied JSON, never a default size or an implicitly empty ledger."""
    if path is None or not path.exists():
        raise PreviewStop("local_only", f"{kind}_required")
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError
        data = json.loads(path.read_bytes(), object_pairs_hook=cf_cli._unique)
    except (OSError, ValueError, RecursionError) as exc:
        raise PreviewStop("refused", f"{kind}_unreadable") from exc
    if not isinstance(data, dict):
        raise PreviewStop("refused", f"{kind}_invalid")
    return data


def load_ledger(path: Path) -> dict:
    """Read an explicitly handed-over simulation ledger. Validate identities before use."""
    data = _read_record(path, "ledger")
    if (data.keys() != {"schema", "entries"} or type(data["schema"]) is not int
            or data["schema"] != LEDGER_SCHEMA or not isinstance(data["entries"], list)
            or not all(isinstance(item, dict) for item in data["entries"])):
        raise PreviewStop("refused", "ledger_invalid")
    return data


def save_ledger(path: Path, ledger: dict) -> None:
    """Replace only a complete simulation record, including after an interrupted run."""
    if not isinstance(ledger, dict) or ledger.get("schema") != LEDGER_SCHEMA:
        raise PreviewStop("refused", "ledger_invalid")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as file:
            temporary = Path(file.name)
            json.dump(ledger, file, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            file.write("\n")
        temporary.replace(path)
    except (OSError, ValueError) as exc:
        raise PreviewStop("failed", "ledger_write_failed") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _check_identity(repo: str, pr_number: int) -> None:
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise PreviewStop("refused", "invalid_repo")
    preview_worker_name(pr_number)


def _pr_record(api, repo: str, pr_number: int) -> dict:
    """Use the same identity check for a plan, a close relay, and a periodic sweep."""
    try:
        pr = api(f"repos/{repo}/pulls/{pr_number}")
    except (GitHubError, OSError) as exc:
        raise PreviewStop("refused", "github_unavailable") from exc
    if not isinstance(pr, dict):
        raise PreviewStop("refused", "github_answer")
    if type(pr.get("number")) is not int or pr["number"] != pr_number:
        raise PreviewStop("refused", "pr_number_mismatch")
    if pr.get("state") not in ("open", "closed"):
        raise PreviewStop("refused", "github_answer")
    base, head = pr.get("base"), pr.get("head")
    if not isinstance(base, dict) or not isinstance(head, dict):
        raise PreviewStop("refused", "github_answer")
    base_repo, head_repo = base.get("repo"), head.get("repo")
    if (not isinstance(base_repo, dict) or not isinstance(base_repo.get("full_name"), str)
            or base_repo["full_name"].casefold() != repo.casefold()):
        raise PreviewStop("refused", "repo_mismatch")
    if (not isinstance(head_repo, dict) or not isinstance(head_repo.get("full_name"), str)
            or head_repo["full_name"].casefold() != repo.casefold() or head_repo.get("fork") is not False):
        raise PreviewStop("refused", "fork_refused")
    if base.get("ref") != "main":
        raise PreviewStop("refused", "invalid_base_branch")
    return pr


def _check_revision(pr: dict, expected_head_sha: str, expected_merge_sha: str) -> None:
    if pr["state"] != "open" or pr.get("merged_at") or pr.get("merged") is True:
        raise PreviewStop("refused", "pr_not_open")
    actual_head = pr["head"].get("sha")
    if actual_head != expected_head_sha:
        raise PreviewStop("refused", "stale_head_sha")
    if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
        raise PreviewStop("refused", "pr_conflict")
    if pr.get("mergeable") is not True:
        raise PreviewStop("refused", "mergeability_unknown")
    if pr.get("merge_commit_sha") != expected_merge_sha:
        raise PreviewStop("refused", "stale_merge_sha")


def verify_pr_target(api, repo: str, pr_number: int, expected_head_sha: str, *,
                     expected_merge_sha: str = "", approved_sha: str = "") -> dict:
    """Re-verify repo, PR state, head SHA, merge candidate SHA, approval binding, and reject forks."""
    _check_identity(repo, pr_number)
    for value, field in ((expected_head_sha, "head"), (expected_merge_sha, "merge"), (approved_sha, "approved")):
        if not isinstance(value, str) or not _SHA40.fullmatch(value):
            raise PreviewStop("refused", f"invalid_{field}_sha")
    if approved_sha != expected_head_sha:
        raise PreviewStop("refused", "approval_stale")
    pr = _pr_record(api, repo, pr_number)
    _check_revision(pr, expected_head_sha, expected_merge_sha)
    return {
        "repo": repo,
        "pr_number": pr_number,
        "base_ref": pr["base"]["ref"],
        "head_sha": expected_head_sha,
        "short_sha": expected_head_sha[:7],
        "merge_commit_sha": expected_merge_sha,
    }


def _is_access_redirect(status: int, headers: dict) -> bool:
    if status not in (301, 302, 303, 307, 308):
        return False
    location = ""
    for key, value in (headers or {}).items():
        if str(key).lower() == "location":
            location = str(value)
            break
    if not location:
        return False
    try:
        parsed = urllib.parse.urlsplit(location)
    except ValueError:
        return False
    return (parsed.scheme == "https" and bool(_ACCESS_HOST.fullmatch(parsed.netloc.lower()))
            and (parsed.path == "/cdn-cgi/access/login" or parsed.path.startswith("/cdn-cgi/access/login/")))


def verify_static_config_for_preview(config_path: Path = HERE / cf_cli.CONFIG) -> dict:
    """Confirm the repository Cloudflare config preserves previewUrls=false and static-only safety."""
    raw = config_path.read_bytes()
    prefix, suffix = b"export default ", b";\n"
    if not (raw.startswith(prefix) and raw.endswith(suffix)):
        raise PreviewStop("refused", "cf_settings_invalid")
    try:
        parsed = json.loads(raw[len(prefix):-len(suffix)])
    except ValueError as exc:
        raise PreviewStop("refused", "cf_settings_invalid") from exc
    worker = parsed.get("worker") if isinstance(parsed, dict) else None
    if not isinstance(worker, dict) or worker.get("previewUrls") is not False:
        raise PreviewStop("refused", "preview_urls_forbidden")
    if not isinstance(worker.get("name"), str) or not _WORKER_NAME.fullmatch(worker["name"]):
        raise PreviewStop("refused", "cf_settings_invalid")
    if raw != cf_cli.config(worker["name"]):
        raise PreviewStop("refused", "cf_settings_unreviewed")
    return worker


def _preview_origins(cfg: dict, production: dict, pr_number: int) -> list[str]:
    """Check the entire operator inventory before probing even the first origin."""
    worker = cfg.get("worker_name")
    if worker == production["worker"]:
        raise PreviewStop("refused", "production_isolation_violation")
    if worker != preview_worker_name(pr_number):
        raise PreviewStop("refused", "invalid_preview_target")
    aliases = cfg.get("aliases")
    if not isinstance(aliases, list) or not all(cfg.get(key) for key in ("workers_dev_url", "versioned_url")):
        raise PreviewStop("refused", "preview_inventory_incomplete")
    primary, default, version = cfg.get("preview_url"), cfg["workers_dev_url"], cfg["versioned_url"]
    origins = [primary, default, version, *aliases]
    for origin in origins:
        if not isinstance(origin, str) or not _HTTPS_ORIGIN.fullmatch(origin):
            raise PreviewStop("refused", "invalid_preview_target")
        if origin == production.get("url"):
            raise PreviewStop("refused", "production_isolation_violation")
    if not re.fullmatch(rf"https://{worker}\.{_LABEL}\.workers\.dev/", default):
        raise PreviewStop("refused", "invalid_workers_dev_url")
    if not re.fullmatch(rf"https://{_LABEL}-{re.escape(default.removeprefix('https://'))}", version):
        raise PreviewStop("refused", "invalid_versioned_url")
    # Custom names must identify this PR. Reject any unrelated default or version host.
    for origin in (primary, *aliases):
        host = urllib.parse.urlsplit(origin).hostname
        if origin != default and (host.endswith(".workers.dev") or not re.search(rf"(?:^|[.-]){pr_number}[.-]", host)):
            raise PreviewStop("refused", "invalid_preview_alias")
    if len(set(aliases)) != len(aliases) or set(aliases).intersection((primary, default, version)):
        raise PreviewStop("refused", "invalid_preview_alias")
    return list(dict.fromkeys(origins))


def _require_free_access(preview_cfg: dict) -> None:
    if not isinstance(preview_cfg, dict):
        raise PreviewStop("refused", "access_not_protected")
    if any(preview_cfg.get(flag) is True for flag in _COST_FLAGS):
        raise PreviewStop("refused", "access_cost_refused")
    if (preview_cfg.get("no_additional_cost") is not True
            or any(preview_cfg.get(flag) is not False for flag in _COST_FLAGS)):
        raise PreviewStop("local_only", "access_cost_unconfirmed")


def verify_access_protection(preview_cfg: dict, *, production_settings: dict, fetch, pr_number: int,
                             paths: tuple[str, ...], config_path: Path = HERE / cf_cli.CONFIG) -> dict:
    """Require a no-cost, isolated inventory and denied direct reads at each configured origin."""
    verify_static_config_for_preview(config_path)
    _require_free_access(preview_cfg)
    app_id = preview_cfg.get("access_app_id")
    if (preview_cfg.get("access_enabled") is not True or not isinstance(app_id, str)
            or not re.fullmatch("[A-Za-z0-9_-]{1,128}", app_id)):
        raise PreviewStop("refused", "access_not_protected")
    origins = _preview_origins(preview_cfg, production_settings, pr_number)
    for origin in origins:
        for path in ("", *paths):
            try:
                status, headers, _ = fetch(origin + path)
            except OSError as exc:
                raise PreviewStop("refused", "access_probe_unreachable", path=path) from exc
            if status not in (401, 403) and not _is_access_redirect(status, headers):
                raise PreviewStop("refused", "access_not_protected", path=path, status=status)
    # Unauthenticated denials are a preflight, never a receipt for a real Access login.
    return {"protected": True, "origins": origins, "surfaces": len(origins) * (1 + len(paths)),
            "authenticated_verified": False}


def verify_authenticated_response(url: str, *, fetch, auth_headers: dict,
                                  expired_headers: dict | None = None,
                                  reauthenticated_headers: dict | None = None,
                                  expected_digest: str | None = None,
                                  expected_type: str = "application/json") -> dict:
    """Confirm private/no-store headers for authenticated requests and refusal after expiry/revocation."""
    status, headers, body = fetch(url, headers=auth_headers)
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if status != 200:
        raise PreviewStop("failed", "authenticated_fetch_failed", status=status)
    cache_control = lowered.get("cache-control", "").lower()
    directives = {item.strip() for item in cache_control.split(",")}
    if not {"private", "no-store"} <= directives:
        raise PreviewStop("failed", "preview_cache_not_private_no_store")
    if {"public", "immutable"} & directives:
        raise PreviewStop("failed", "preview_cache_immutable_forbidden")
    robots = lowered.get("x-robots-tag", "").lower()
    if "noindex" not in {item.strip() for item in robots.split(",")}:
        raise PreviewStop("failed", "preview_noindex_missing")
    content_type = lowered.get("content-type", "").partition(";")[0].strip().lower()
    if content_type == "text/html" and expected_type != "text/html":
        raise PreviewStop("failed", "login_html_returned_as_asset")
    if content_type != expected_type:
        raise PreviewStop("failed", "unexpected_asset_type")
    if expected_digest is not None and site_layout.digest(body) != expected_digest:
        raise PreviewStop("failed", "authenticated_asset_mismatch")

    result = {"authenticated_status": status, "cache_control": cache_control, "robots": robots}
    if expired_headers is not None:
        exp_status, exp_headers, _ = fetch(url, headers=expired_headers)
        exp_lowered = {str(k).lower(): str(v) for k, v in (exp_headers or {}).items()}
        if exp_status == 200:
            raise PreviewStop("failed", "expired_session_not_rejected")
        if not (exp_status in (401, 403) or _is_access_redirect(exp_status, exp_lowered)):
            raise PreviewStop("failed", "unexpected_expired_response", status=exp_status)
        result["expired_status"] = exp_status
    if reauthenticated_headers is not None:
        again = verify_authenticated_response(
            url, fetch=fetch, auth_headers=reauthenticated_headers, expected_type=expected_type,
            expected_digest=expected_digest,
        )
        result["reauthenticated_status"] = again["authenticated_status"]
    return result


def check_limits(ledger: dict, *, pr_number: int, site_bytes: int, ttl_hours: int,
                 now: datetime | None = None) -> datetime:
    """Enforce TTL, concurrent preview count, and storage byte caps."""
    if type(ttl_hours) is not int or not (1 <= ttl_hours <= MAX_TTL_HOURS):
        raise PreviewStop("refused", "ttl_out_of_range")
    if type(site_bytes) is not int or site_bytes <= 0 or site_bytes > MAX_PREVIEW_BYTES:
        raise PreviewStop("refused", "preview_size_limit")
    current = _utc_now(now)
    active = [
        entry for entry in ledger.get("entries", [])
        if entry["state"] in ("active", "planned") and entry["pr_number"] != pr_number
    ]
    if len(active) >= MAX_ACTIVE_PREVIEWS:
        raise PreviewStop("refused", "preview_concurrency_limit", active=len(active))
    total_bytes = sum(entry["bytes"] for entry in active) + site_bytes
    if total_bytes > MAX_TOTAL_PREVIEW_BYTES:
        raise PreviewStop("refused", "preview_storage_limit", total_bytes=total_bytes)
    return current + timedelta(hours=ttl_hours)


def prepare_preview_site(source_site: Path, output_site: Path, *, pr_number: int,
                         head_sha: str, base_branch: str = "main", repo: str = "", merge_sha: str = "") -> dict:
    """Re-pack a verified static site for authenticated preview with private, no-store headers and noindex."""
    if type(pr_number) is not int or pr_number <= 0:
        raise PreviewStop("refused", "invalid_pr_number")
    if not isinstance(head_sha, str) or not _SHA40.fullmatch(head_sha):
        raise PreviewStop("refused", "invalid_head_sha")
    if repo or merge_sha:
        _check_identity(repo, pr_number)
        if not isinstance(merge_sha, str) or not _SHA40.fullmatch(merge_sha):
            raise PreviewStop("refused", "invalid_merge_sha")
    if base_branch != "main":
        raise PreviewStop("refused", "invalid_base_branch")
    if output_site.resolve().is_relative_to(source_site.resolve()):
        raise PreviewStop("refused", "output_inside_source")
    try:
        report = inspect_artifact.inspect_artifact(source_site)
        if not report["valid"]:
            raise PreviewStop("refused", "artifact_invalid")
        parts = site_layout.read(source_site)
        page = parts.page.decode("utf-8")
        version = site_layout.read_version(site_layout.render(parts)["version.json"])
        if (site_layout.site_digest(version) != report["site_digest"] or version["commit"] != report["commit"]
                or version["commit"] not in (head_sha, merge_sha)):
            raise PreviewStop("refused", "artifact_revision_mismatch")
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise PreviewStop("refused", "artifact_invalid") from exc
    if repo and (version["tag"] != "HEAD" or version["generator"]["commit"] != version["commit"]
                 or "ci_only" in version):
        raise PreviewStop("refused", "artifact_revision_mismatch")
    manifest = f'data-manifest="{site_layout.MANIFEST}"'
    if "data-preview=" in page or "data-preview-pr=" in page or page.count(manifest) != 1:
        raise PreviewStop("refused", "preview_marker_invalid")
    noindex_tag = '<meta name="robots" content="noindex, nofollow">'
    if noindex_tag not in page:
        if "</head>" in page:
            page = page.replace("</head>", f"  {noindex_tag}\n</head>", 1)
        else:
            page = noindex_tag + "\n" + page
    short_sha = head_sha[:7]
    badge = (
        f'<div class="demo-preview-banner" role="note" data-preview-pr="{pr_number}" '
        f'data-preview-sha="{short_sha}">認証付きPRプレビュー: {base_branch} / PR #{pr_number} ({short_sha})'
        " — 共有キャッシュ無効 (private, no-store)</div>"
    )
    if "<body>" in page:
        page = page.replace("<body>", f"<body>\n{badge}", 1)
    else:
        page = badge + "\n" + page
    parts.page = page.replace(manifest, f'data-preview="true" {manifest}', 1).encode("utf-8")
    try:
        site_layout.assemble(parts, output_site, preview=True)
        inventory = {path.as_posix(): (output_site / path).stat().st_size for path in cf_cli._assets(output_site)}
        staged = site_layout.read_version((output_site / "version.json").read_bytes())
    except (OSError, ValueError) as exc:
        raise PreviewStop("failed", "preview_stage_failed") from exc
    # A handoff carries only measurements. It never includes the ZIP, map, database or credentials.
    record = {
        "state": "prepared",
        "local_only": True,
        "repo": repo,
        "pr_number": pr_number,
        "head_sha": head_sha,
        "merge_commit_sha": merge_sha,
        "short_sha": short_sha,
        "base_branch": base_branch,
        "commit": staged["commit"],
        "generator_commit": staged["generator"]["commit"],
        "site_digest": site_layout.site_digest(staged),
        "files": inventory,
        "bytes": sum(inventory.values()),
        "cache_control": "private, no-store",
        "noindex": True,
    }
    return {**record, "receipt_digest": site_layout.digest(site_layout.canonical(record))}


def _artifact_paths(record: dict, target: dict) -> tuple[str, ...]:
    """Catch mixed or edited handoff files. The operator attests their source."""
    if (not isinstance(record, dict) or record.get("state") != "prepared" or record.get("local_only") is not True
            or record.get("cache_control") != "private, no-store" or record.get("noindex") is not True):
        raise PreviewStop("refused", "artifact_invalid")
    if (any(record.get(key) != target[key] for key in ("repo", "pr_number", "head_sha", "merge_commit_sha", "short_sha"))
            or type(record["pr_number"]) is not int or record.get("base_branch") != target["base_ref"]
            or record.get("commit") not in (target["head_sha"], target["merge_commit_sha"])
            or record["commit"] != record.get("generator_commit")):
        raise PreviewStop("refused", "artifact_revision_mismatch")
    body = {k: v for k, v in record.items() if k != "receipt_digest"}
    if (not isinstance(record.get("site_digest"), str) or not _SHA256.fullmatch(record["site_digest"])
            or site_layout.digest(site_layout.canonical(body)) != record.get("receipt_digest")):
        raise PreviewStop("refused", "artifact_digest_mismatch")
    files = record.get("files")
    if (not isinstance(files, dict) or not {"index.html", "version.json", "_headers", "NOTICE.txt"} <= files.keys()
            or any(type(size) is not int or size <= 0 for size in files.values())
            or sum(files.values()) != record.get("bytes")):
        raise PreviewStop("refused", "artifact_inventory_invalid")
    paths = tuple(sorted(name for name in files if name != "_headers"))
    if (any(not site_layout._NAME.fullmatch(name) for name in paths)
            or any(not any(name.startswith(f"assets/{role}/") for name in paths)
                   for role in (*site_layout.FOLDERS, *site_layout.SUFFIXES, "manifest"))
            or not any(name.startswith("assets/runtime/") and name.endswith(
                ("/" + site_layout.WASM, "/" + site_layout.PACKED_WASM)) for name in paths)):
        raise PreviewStop("refused", "artifact_inventory_invalid")
    return paths


def _preview_id(entry: dict) -> str:
    """Bind the handoff to the full revisions, measured size, and original expiry."""
    fields = {key: entry[key] for key in _ENTRY_KEYS - {"preview_id", "state"}}
    return f"pr-{entry['pr_number']}-{site_layout.digest(site_layout.canonical(fields))}"


def _checked_ledger(path: Path, repo: str, production_worker: str, now: datetime) -> dict:
    """A ledger may identify a PR, never select an arbitrary Worker or GitHub repository."""
    ledger = load_ledger(path)
    seen = set()
    for item in ledger["entries"]:
        number = item.get("pr_number")
        if item.get("worker_name") == production_worker:
            raise PreviewStop("refused", "production_protected")
        if (item.get("repo") != repo or item.get("worker_name") != preview_worker_name(number)
                or number in seen or item.get("state") not in ("planned", "retired", "active", "deleted")):
            raise PreviewStop("refused", "ledger_target_invalid")
        seen.add(number)
        head, merge, state = item.get("head_sha"), item.get("merge_commit_sha"), item["state"]
        if (not all(isinstance(sha, str) and _SHA40.fullmatch(sha) for sha in (head, merge))
                or item.get("approved_sha") != head or item.get("short_sha") != head[:7]):
            raise PreviewStop("refused", "ledger_target_invalid")
        # Legacy job-local plans used a short ID and retained operator metadata. Never re-export it.
        if state in ("active", "deleted") or (state == "retired" and "site_digest" not in item):
            if item.get("preview_id") != f"pr-{number}-{head[:7]}":
                raise PreviewStop("refused", "ledger_target_invalid")
            for key in ("approved_by", "access_app_id", "preview_url", "deleted_at", "delete_reason"):
                item.pop(key, None)
            allowed = _ENTRY_KEYS - {"commit", "generator_commit", "site_digest"}
        else:
            if (not _ENTRY_KEYS <= item.keys() or item["preview_id"] != _preview_id(item)
                    or item["commit"] not in (head, merge)
                    or item["commit"] != item.get("generator_commit") or not isinstance(item.get("site_digest"), str)
                    or not _SHA256.fullmatch(item["site_digest"])):
                raise PreviewStop("refused", "ledger_target_invalid")
            allowed = _ENTRY_KEYS
        created, expires = _parse_iso(item.get("created_at")), _parse_iso(item.get("expires_at"))
        if (created > now or not timedelta(hours=1) <= expires - created <= timedelta(hours=MAX_TTL_HOURS)
                or type(item.get("bytes")) is not int or not 0 < item["bytes"] <= MAX_PREVIEW_BYTES):
            raise PreviewStop("refused", "ledger_limits_invalid")
        if state == "retired":
            allowed = allowed | {"retired_at", "retire_reason"}
            if (item.get("retire_reason") not in _RETIRE_REASONS
                    or not created <= _parse_iso(item.get("retired_at")) <= now):
                raise PreviewStop("refused", "ledger_retirement_invalid")
        if item.keys() != allowed:
            raise PreviewStop("refused", "ledger_invalid")
    return ledger


def plan_preview(*, api, fetch, ledger_path: Path, repo: str, pr_number: int,
                 expected_head_sha: str, preview_cfg: dict, production_settings: dict, artifact: dict,
                 expected_merge_sha: str = "", approved_sha: str = "",
                 actor: str = "", ttl_hours: int = DEFAULT_TTL_HOURS,
                 now: datetime | None = None, apply: bool = False, ledger_out: Path | None = None,
                 config_path: Path = HERE / cf_cli.CONFIG) -> dict:
    """Record at most a local rehearsal. No credentials, upload or Worker operation."""
    check_pr = partial(
        verify_pr_target, api, repo, pr_number, expected_head_sha,
        expected_merge_sha=expected_merge_sha, approved_sha=approved_sha,
    )
    target = check_pr()
    if not isinstance(actor, str) or not actor.strip():
        raise PreviewStop("local_only", "operator_required")
    paths = _artifact_paths(artifact, target)
    current = _utc_now(now)
    ledger = _checked_ledger(ledger_path, repo, production_settings["worker"], current)
    expires_at = check_limits(ledger, pr_number=pr_number, site_bytes=artifact["bytes"], ttl_hours=ttl_hours, now=current)
    access = verify_access_protection(
        preview_cfg, production_settings=production_settings, fetch=fetch, config_path=config_path,
        pr_number=pr_number, paths=paths,
    )
    # Access probes can take time. Never carry approval over a head or merge-candidate change.
    check_pr()
    if _utc_now(now) >= expires_at:
        raise PreviewStop("refused", "preview_expired")
    entry = {
        "repo": repo,
        "pr_number": pr_number,
        "head_sha": target["head_sha"],
        "merge_commit_sha": target["merge_commit_sha"],
        "short_sha": target["short_sha"],
        "worker_name": preview_worker_name(pr_number),
        "approved_sha": approved_sha,
        "created_at": _iso(current),
        "expires_at": _iso(expires_at),
        "bytes": artifact["bytes"],
        "site_digest": artifact["site_digest"],
        "commit": artifact["commit"],
        "generator_commit": artifact["generator_commit"],
        "state": "planned" if apply else "dry_run",
    }
    entry["preview_id"] = _preview_id(entry)
    if apply:
        ledger["entries"] = [item for item in ledger["entries"] if item["pr_number"] != pr_number] + [entry]
        save_ledger(ledger_out or ledger_path, ledger)
    return {
        "state": entry["state"], "local_only": True, "apply": apply,
        "target": target, "access": access, "entry": entry,
    }


def _retirement_reason(entry: dict, now: datetime, api) -> str:
    if now >= _parse_iso(entry["expires_at"]):
        return "expired"
    # --pr filters the ledger. A relay can arrive after a PR was reopened.
    pr = _pr_record(api, entry["repo"], entry["pr_number"])
    head = pr["head"].get("sha")
    if not isinstance(head, str) or not _SHA40.fullmatch(head):
        raise PreviewStop("refused", "github_answer")
    if pr["state"] == "closed":
        return "pr_merged" if pr.get("merged_at") or pr.get("merged") is True else "pr_closed"
    if not isinstance(pr.get("merge_commit_sha"), str) or not _SHA40.fullmatch(pr["merge_commit_sha"]):
        raise PreviewStop("refused", "github_answer")
    try:
        _check_revision(pr, entry["head_sha"], entry["merge_commit_sha"])
    except PreviewStop as exc:
        if exc.reason in ("stale_head_sha", "stale_merge_sha"):
            return exc.reason
        raise
    return ""


def cleanup_previews(*, ledger_path: Path, repo: str, api, production_worker: str,
                     pr_number: int | None = None, now: datetime | None = None,
                     apply: bool = False, ledger_out: Path | None = None) -> dict:
    """Reconcile only the local simulation. Even --apply has no deletion or Access hook."""
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise PreviewStop("refused", "invalid_repo")
    if pr_number is not None:
        preview_worker_name(pr_number)
    current = _utc_now(now)
    ledger = _checked_ledger(ledger_path, repo, production_worker, current)
    actions, errors = [], []
    for entry in ledger["entries"]:
        number = entry["pr_number"]
        if pr_number is not None and number != pr_number:
            continue
        identity = {"preview_id": entry["preview_id"], "pr_number": number}
        if entry["state"] in ("retired", "deleted"):
            if pr_number is not None:
                actions.append({**identity, "action": "already_retired"})
            continue
        try:
            reason = _retirement_reason(entry, current, api)
        except PreviewStop as exc:
            errors.append({**identity, "reason": exc.reason})
            continue
        if not reason:
            continue
        if apply:
            entry.update(state="retired", retired_at=_iso(current), retire_reason=reason)
        actions.append({
            **identity, "worker_name": entry["worker_name"], "reason": reason,
            "action": "recorded_retirement" if apply else "dry_run_retire", "access_preserved": True,
        })
    if apply and any(action["action"] == "recorded_retirement" for action in actions):
        save_ledger(ledger_out or ledger_path, ledger)
    state = "failed" if errors else ("dry_run" if actions else "noop")
    return {"state": state, "local_only": True, "apply": apply, "actions": actions, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    plan_cmd = sub.add_parser("plan")
    plan_cmd.add_argument("--repo", required=True)
    plan_cmd.add_argument("--pr", type=int, required=True)
    plan_cmd.add_argument("--head-sha", required=True)
    plan_cmd.add_argument("--merge-sha", required=True)
    plan_cmd.add_argument("--approved-sha", required=True)
    plan_cmd.add_argument("--actor", default="")
    plan_cmd.add_argument("--preview-url", default="")
    plan_cmd.add_argument("--worker-name", default="")
    plan_cmd.add_argument("--access-app-id", default="")
    plan_cmd.add_argument("--access-enabled", action="store_true")
    plan_cmd.add_argument("--artifact", type=Path, help="JSON from prepare with --repo and --merge-sha")
    plan_cmd.add_argument("--policy", type=Path, help=(
        "Non-secret JSON with workers_dev_url, versioned_url, aliases (use [] if none), "
        "no_additional_cost=true and additional_seat_billing, paid_tier_required, dynamic_worker_auth=false"
    ))
    plan_cmd.add_argument("--site-bytes", type=int, help="Optional cross-check only. Never supplies the measured size.")
    plan_cmd.add_argument("--ttl-hours", type=int, default=DEFAULT_TTL_HOURS)

    prep_cmd = sub.add_parser("prepare")
    prep_cmd.add_argument("--source", type=Path, required=True)
    prep_cmd.add_argument("--output", type=Path, required=True)
    prep_cmd.add_argument("--pr", type=int, required=True)
    prep_cmd.add_argument("--head-sha", required=True)
    prep_cmd.add_argument("--base-branch", default="main")
    prep_cmd.add_argument("--repo", default="", help="With --merge-sha, bind this receipt to the PR for plan")
    prep_cmd.add_argument("--merge-sha", default="")

    clean_cmd = sub.add_parser("cleanup")
    clean_cmd.add_argument("--repo", required=True)
    clean_cmd.add_argument("--pr", type=int, default=None)
    for cmd in (plan_cmd, clean_cmd):
        cmd.add_argument("--ledger", type=Path, required=True, help='First use: {"schema":1,"entries":[]}')
        cmd.add_argument("--ledger-out", type=Path, help="Write the next simulation ledger separately")
        cmd.add_argument("--apply", action="store_true", help="Record local decisions only. No deploy or deletion.")

    args = parser.parse_args(argv)
    try:
        prod = deploy.settings()
        if args.command == "prepare":
            result = prepare_preview_site(
                args.source, args.output, pr_number=args.pr, head_sha=args.head_sha,
                base_branch=args.base_branch, repo=args.repo, merge_sha=args.merge_sha,
            )
        elif not args.ledger.exists():
            raise PreviewStop("local_only", "ledger_required")
        elif args.command == "plan":
            artifact = _read_record(args.artifact, "artifact")
            if args.site_bytes is not None and args.site_bytes != artifact.get("bytes"):
                raise PreviewStop("refused", "artifact_size_mismatch")
            policy = _read_record(args.policy, "policy")
            if policy.keys() - _POLICY_KEYS:
                raise PreviewStop("refused", "policy_invalid")
            # With no cost confirmation, even the initial GitHub lookup is unnecessary.
            _require_free_access(policy)
            cfg = {
                **policy,
                "worker_name": args.worker_name or preview_worker_name(args.pr),
                "preview_url": args.preview_url,
                "access_enabled": args.access_enabled,
                "access_app_id": args.access_app_id,
            }
            result = plan_preview(
                api=gh_api, fetch=deploy._fetch, ledger_path=args.ledger,
                repo=args.repo, pr_number=args.pr, expected_head_sha=args.head_sha,
                expected_merge_sha=args.merge_sha, approved_sha=args.approved_sha,
                actor=args.actor, preview_cfg=cfg, production_settings=prod,
                artifact=artifact, ttl_hours=args.ttl_hours, apply=args.apply, ledger_out=args.ledger_out,
            )
        else:
            result = cleanup_previews(
                ledger_path=args.ledger, repo=args.repo, api=gh_api,
                production_worker=prod["worker"], pr_number=args.pr, apply=args.apply, ledger_out=args.ledger_out,
            )
    except (PreviewStop, deploy.Stop) as exc:
        payload = {"state": exc.state, "reason": exc.reason, "local_only": True, **exc.details}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return EXIT.get(exc.state, 3)
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"state": "refused", "reason": "preview_input_invalid", "local_only": True}))
        return EXIT["refused"]
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return EXIT.get(result["state"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
