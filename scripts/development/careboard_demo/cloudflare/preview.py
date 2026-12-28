"""Check PR preview plans and cleanup candidates without deploying or deleting live Workers (#1470)."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from functools import partial
import json
from pathlib import Path
import re
import sys
import urllib.parse

HERE = Path(__file__).resolve().parent
DEMO, REPO = HERE.parent, HERE.parents[3]
sys.path[:0] = [str(REPO), str(REPO / "ci")]
try:
    from pr_branch_sync import GitHubError, gh_api
    from scripts.development.careboard_demo import site_layout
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
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_WORKER_NAME = re.compile(r"^[a-z0-9-]{1,63}$")
_HTTPS_ORIGIN = re.compile(r"^https://[a-z0-9.-]+/$")
_ACCESS_HOST = re.compile(r"^[a-z0-9-]+\.cloudflareaccess\.com$")

EXIT = {
    "planned": 0,
    "dry_run": 0,
    "prepared": 0,
    "verified": 0,
    "cleaned": 0,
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
    except ValueError as exc:
        raise PreviewStop("refused", "invalid_timestamp") from exc
    if parsed.tzinfo is None:
        raise PreviewStop("refused", "invalid_timestamp")
    return parsed.astimezone(UTC)


def preview_worker_name(pr_number: int) -> str:
    """Derive a dedicated preview Worker name isolated from the public demo Worker."""
    if type(pr_number) is not int or pr_number <= 0:
        raise PreviewStop("refused", "invalid_pr_number")
    name = f"{PREVIEW_WORKER_PREFIX}{pr_number}"
    if not _WORKER_NAME.fullmatch(name):
        raise PreviewStop("refused", "invalid_worker_name")
    return name


def load_ledger(path: Path) -> dict:
    """Load the preview deployment ledger, or initialize an empty one if absent."""
    if not path.exists():
        return {"schema": LEDGER_SCHEMA, "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PreviewStop("refused", "ledger_unreadable") from exc
    if (not isinstance(data, dict) or data.get("schema") != LEDGER_SCHEMA
            or not isinstance(data.get("entries"), list)):
        raise PreviewStop("refused", "ledger_invalid")
    return data


def save_ledger(path: Path, ledger: dict) -> None:
    """Persist the preview deployment ledger deterministically."""
    if not isinstance(ledger, dict) or ledger.get("schema") != LEDGER_SCHEMA:
        raise PreviewStop("refused", "ledger_invalid")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def verify_pr_target(api, repo: str, pr_number: int, expected_head_sha: str, *,
                     expected_merge_sha: str = "", approved_sha: str = "") -> dict:
    """Re-verify repo, PR state, head SHA, merge candidate SHA, approval binding, and reject forks."""
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise PreviewStop("refused", "invalid_repo")
    if type(pr_number) is not int or pr_number <= 0:
        raise PreviewStop("refused", "invalid_pr_number")
    if not isinstance(expected_head_sha, str) or not _SHA40.fullmatch(expected_head_sha):
        raise PreviewStop("refused", "invalid_head_sha")
    if not isinstance(expected_merge_sha, str) or not _SHA40.fullmatch(expected_merge_sha):
        raise PreviewStop("refused", "invalid_merge_sha")
    if not isinstance(approved_sha, str) or not _SHA40.fullmatch(approved_sha):
        raise PreviewStop("refused", "invalid_approved_sha")
    if approved_sha != expected_head_sha:
        raise PreviewStop("refused", "approval_stale")
    try:
        pr = api(f"repos/{repo}/pulls/{pr_number}")
    except (GitHubError, OSError) as exc:
        raise PreviewStop("refused", "github_unavailable") from exc
    if not isinstance(pr, dict):
        raise PreviewStop("refused", "github_answer")
    if type(pr.get("number")) is not int or pr["number"] != pr_number:
        raise PreviewStop("refused", "pr_number_mismatch")
    if pr.get("state") != "open" or pr.get("merged_at") or pr.get("merged") is True:
        raise PreviewStop("refused", "pr_not_open")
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
    actual_head = head.get("sha") or ""
    if actual_head != expected_head_sha:
        raise PreviewStop("refused", "stale_head_sha", actual_head=actual_head)
    if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
        raise PreviewStop("refused", "pr_conflict")
    if pr.get("mergeable") is not True:
        raise PreviewStop("refused", "mergeability_unknown")
    actual_merge = pr.get("merge_commit_sha") or ""
    if actual_merge != expected_merge_sha:
        raise PreviewStop("refused", "stale_merge_sha", actual_merge=actual_merge)
    return {
        "repo": repo,
        "pr_number": pr_number,
        "base_ref": base.get("ref") or "main",
        "head_ref": head.get("ref") or "",
        "head_sha": actual_head,
        "short_sha": actual_head[:7],
        "merge_commit_sha": actual_merge,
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
    parsed = urllib.parse.urlsplit(location)
    return parsed.scheme == "https" and bool(_ACCESS_HOST.fullmatch((parsed.hostname or "").lower()))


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
    if raw != cf_cli.config(worker["name"], worker.get("assets", {}).get("notFoundHandling", "none")):
        raise PreviewStop("refused", "cf_settings_unreviewed")
    return worker


def verify_access_protection(preview_cfg: dict, *, production_settings: dict, fetch,
                             config_path: Path = HERE / cf_cli.CONFIG) -> dict:
    """Fail closed unless dedicated preview surfaces are isolated from production and protected by Access."""
    verify_static_config_for_preview(config_path)
    if not isinstance(preview_cfg, dict):
        raise PreviewStop("refused", "access_not_protected")
    if (preview_cfg.get("additional_seat_billing") is True
            or preview_cfg.get("paid_tier_required") is True
            or preview_cfg.get("dynamic_worker_auth") is True):
        raise PreviewStop("refused", "access_cost_refused")
    worker = preview_cfg.get("worker_name") or ""
    preview_url = preview_cfg.get("preview_url") or ""
    if not _WORKER_NAME.fullmatch(worker) or not _HTTPS_ORIGIN.fullmatch(preview_url):
        raise PreviewStop("refused", "invalid_preview_target")
    prod_worker = production_settings.get("worker") or ""
    prod_url = production_settings.get("url") or ""
    if worker == prod_worker or (prod_url and preview_url.rstrip("/") == prod_url.rstrip("/")):
        raise PreviewStop("refused", "production_isolation_violation")
    if preview_cfg.get("access_enabled") is not True or not preview_cfg.get("access_app_id"):
        raise PreviewStop("refused", "access_not_protected")

    surfaces = [preview_url, preview_url + "version.json", preview_url + "index.html"]
    for extra_key in ("workers_dev_url", "versioned_url"):
        extra = preview_cfg.get(extra_key)
        if extra:
            surfaces.append(extra)
    for alias in preview_cfg.get("aliases") or ():
        if alias:
            surfaces.append(alias)

    checked = []
    for target in surfaces:
        try:
            status, headers, _ = fetch(target)
        except OSError as exc:
            raise PreviewStop("refused", "access_probe_unreachable", url=target) from exc
        protected = status in (401, 403) or _is_access_redirect(status, headers)
        if not protected:
            raise PreviewStop("refused", "access_not_protected", url=target, status=status)
        checked.append({"url": target, "status": status})
    return {"protected": True, "access_app_id": preview_cfg["access_app_id"], "surfaces": checked}


def verify_authenticated_response(url: str, *, fetch, auth_headers: dict,
                                  expired_headers: dict | None = None,
                                  expected_type: str = "application/json") -> dict:
    """Confirm private/no-store headers for authenticated requests and refusal after expiry/revocation."""
    status, headers, _ = fetch(url, headers=auth_headers)
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if status != 200:
        raise PreviewStop("failed", "authenticated_fetch_failed", status=status)
    cache_control = lowered.get("cache-control", "").lower()
    if "private" not in cache_control or "no-store" not in cache_control:
        raise PreviewStop("failed", "preview_cache_not_private_no_store")
    if "public" in cache_control or "immutable" in cache_control:
        raise PreviewStop("failed", "preview_cache_immutable_forbidden")
    robots = lowered.get("x-robots-tag", "").lower()
    if "noindex" not in robots:
        raise PreviewStop("failed", "preview_noindex_missing")
    content_type = lowered.get("content-type", "").lower()
    if "text/html" in content_type and expected_type != "text/html":
        raise PreviewStop("failed", "login_html_returned_as_asset")

    result = {"authenticated_status": status, "cache_control": cache_control, "robots": robots}
    if expired_headers is not None:
        exp_status, exp_headers, _ = fetch(url, headers=expired_headers)
        exp_lowered = {str(k).lower(): str(v) for k, v in (exp_headers or {}).items()}
        if exp_status == 200:
            raise PreviewStop("failed", "expired_session_not_rejected")
        if not (exp_status in (401, 403) or _is_access_redirect(exp_status, exp_lowered)):
            raise PreviewStop("failed", "unexpected_expired_response", status=exp_status)
        result["expired_status"] = exp_status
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
        if entry.get("state") == "active" and entry.get("pr_number") != pr_number
    ]
    if len(active) >= MAX_ACTIVE_PREVIEWS:
        raise PreviewStop("refused", "preview_concurrency_limit", active=len(active))
    total_bytes = sum(int(entry.get("bytes") or 0) for entry in active) + site_bytes
    if total_bytes > MAX_TOTAL_PREVIEW_BYTES:
        raise PreviewStop("refused", "preview_storage_limit", total_bytes=total_bytes)
    return current + timedelta(hours=ttl_hours)


def prepare_preview_site(source_site: Path, output_site: Path, *, pr_number: int,
                         head_sha: str, base_branch: str = "main") -> dict:
    """Re-pack a verified static site for authenticated preview with private, no-store headers and noindex."""
    if type(pr_number) is not int or pr_number <= 0:
        raise PreviewStop("refused", "invalid_pr_number")
    if not _SHA40.fullmatch(head_sha or ""):
        raise PreviewStop("refused", "invalid_head_sha")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", base_branch or ""):
        raise PreviewStop("refused", "invalid_base_branch")
    parts = site_layout.read(source_site)
    page = parts.page.decode("utf-8")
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
    if 'data-preview-pr="' not in page:
        if "<body>" in page:
            page = page.replace("<body>", f"<body>\n{badge}", 1)
        else:
            page = badge + "\n" + page
    if 'data-preview="true"' not in page:
        page = page.replace("data-manifest=", 'data-preview="true" data-manifest=', 1)
    updated = site_layout.Parts(
        page=page.encode("utf-8"),
        top=parts.top,
        folders=parts.folders,
        files=parts.files,
        region=parts.region,
        release=parts.release,
    )
    site_layout.assemble(updated, output_site, preview=True)
    total_bytes = sum(p.stat().st_size for p in output_site.rglob("*") if p.is_file())
    return {
        "pr_number": pr_number,
        "head_sha": head_sha,
        "short_sha": short_sha,
        "base_branch": base_branch,
        "bytes": total_bytes,
        "cache_control": "private, no-store",
        "noindex": True,
    }


def plan_preview(*, api, fetch, ledger_path: Path, repo: str, pr_number: int,
                 expected_head_sha: str, preview_cfg: dict,
                 production_settings: dict, site_bytes: int,
                 expected_merge_sha: str = "", approved_sha: str = "",
                 actor: str = "", ttl_hours: int = DEFAULT_TTL_HOURS,
                 now: datetime | None = None, apply: bool = False,
                 config_path: Path = HERE / cf_cli.CONFIG) -> dict:
    """Validate PR, SHA, fork, Access protection, and limits; dry-run by default."""
    check_pr = partial(
        verify_pr_target, api, repo, pr_number, expected_head_sha,
        expected_merge_sha=expected_merge_sha, approved_sha=approved_sha,
    )
    check_pr()
    access = verify_access_protection(
        preview_cfg, production_settings=production_settings, fetch=fetch, config_path=config_path,
    )
    ledger = load_ledger(ledger_path)
    current = _utc_now(now)
    expires_at = check_limits(ledger, pr_number=pr_number, site_bytes=site_bytes, ttl_hours=ttl_hours, now=current)
    # Access probes can take time. Never record a plan for a PR that changed during the checks.
    target = check_pr()
    preview_id = f"pr-{pr_number}-{target['short_sha']}"
    entry = {
        "preview_id": preview_id,
        "repo": repo,
        "pr_number": pr_number,
        "head_sha": target["head_sha"],
        "merge_commit_sha": target["merge_commit_sha"],
        "short_sha": target["short_sha"],
        "worker_name": preview_cfg["worker_name"],
        "preview_url": preview_cfg["preview_url"],
        "access_app_id": access["access_app_id"],
        "approved_sha": approved_sha,
        "approved_by": actor,
        "created_at": _iso(current),
        "expires_at": _iso(expires_at),
        "bytes": site_bytes,
        "state": "active" if apply else "dry_run",
    }
    if apply:
        entries = [item for item in ledger["entries"] if item.get("pr_number") != pr_number]
        entries.append(entry)
        ledger["entries"] = entries
        save_ledger(ledger_path, ledger)
    return {
        "state": "planned" if apply else "dry_run",
        "apply": apply,
        "target": target,
        "access": access,
        "entry": entry,
    }


def cleanup_previews(*, ledger_path: Path, repo: str, api, delete_worker,
                     production_worker: str, pr_number: int | None = None,
                     now: datetime | None = None, apply: bool = False) -> dict:
    """Revoke expired or closed/merged preview entries from the ledger without touching production."""
    if not _REPO.fullmatch(repo or ""):
        raise PreviewStop("refused", "invalid_repo")
    ledger = load_ledger(ledger_path)
    current = _utc_now(now)
    actions = []
    errors = []
    mutated = False

    for entry in ledger["entries"]:
        if entry.get("state") != "active":
            if pr_number is not None and entry.get("pr_number") == pr_number:
                actions.append({"preview_id": entry.get("preview_id"), "pr_number": pr_number,
                                "action": "already_deleted"})
            continue
        entry_pr = entry.get("pr_number")
        if pr_number is not None and entry_pr != pr_number:
            continue
        worker = entry.get("worker_name") or ""
        if worker == production_worker:
            errors.append({"preview_id": entry.get("preview_id"), "reason": "production_protected"})
            continue

        reason = ""
        if pr_number is not None:
            reason = "pr_closed"
        else:
            expires_at = _parse_iso(entry.get("expires_at", ""))
            if current >= expires_at:
                reason = "expired"
            else:
                try:
                    pr = api(f"repos/{repo}/pulls/{entry_pr}")
                except (GitHubError, OSError):
                    errors.append({"preview_id": entry.get("preview_id"), "pr_number": entry_pr,
                                   "reason": "github_unavailable"})
                    continue
                if isinstance(pr, dict) and (pr.get("state") != "open" or pr.get("merged_at")):
                    reason = "pr_merged" if pr.get("merged_at") else "pr_closed"

        if not reason:
            continue
        if not apply:
            actions.append({
                "preview_id": entry.get("preview_id"),
                "pr_number": entry_pr,
                "worker_name": worker,
                "reason": reason,
                "action": "dry_run_delete",
                "access_preserved": True,
            })
            continue
        try:
            delete_worker(worker)
        except Exception:
            errors.append({"preview_id": entry.get("preview_id"), "pr_number": entry_pr,
                           "worker_name": worker, "reason": "cloudflare_delete_failed"})
            continue
        entry["state"] = "deleted"
        entry["deleted_at"] = _iso(current)
        entry["delete_reason"] = reason
        mutated = True
        actions.append({
            "preview_id": entry.get("preview_id"),
            "pr_number": entry_pr,
            "worker_name": worker,
            "reason": reason,
            "action": "deleted",
            "access_preserved": True,
        })

    if mutated:
        save_ledger(ledger_path, ledger)
    if pr_number is not None and not actions and not errors:
        actions.append({"pr_number": pr_number, "action": "already_deleted"})
    state = "failed" if errors else ("cleaned" if actions else "noop")
    return {"state": state, "apply": apply, "actions": actions, "errors": errors}


def _default_delete_worker(worker_name: str) -> None:
    """Placeholder deletion hook; live deletion requires dedicated preview Cloudflare credentials."""
    raise PreviewStop("refused", "preview_delete_not_configured", worker=worker_name)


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
    plan_cmd.add_argument("--preview-url", required=True)
    plan_cmd.add_argument("--worker-name", default="")
    plan_cmd.add_argument("--access-app-id", default="")
    plan_cmd.add_argument("--access-enabled", action="store_true")
    plan_cmd.add_argument("--site-bytes", type=int, default=1024 * 1024)
    plan_cmd.add_argument("--ttl-hours", type=int, default=DEFAULT_TTL_HOURS)
    plan_cmd.add_argument("--ledger", type=Path, required=True)
    plan_cmd.add_argument("--apply", action="store_true")

    prep_cmd = sub.add_parser("prepare")
    prep_cmd.add_argument("--source", type=Path, required=True)
    prep_cmd.add_argument("--output", type=Path, required=True)
    prep_cmd.add_argument("--pr", type=int, required=True)
    prep_cmd.add_argument("--head-sha", required=True)
    prep_cmd.add_argument("--base-branch", default="main")

    clean_cmd = sub.add_parser("cleanup")
    clean_cmd.add_argument("--repo", required=True)
    clean_cmd.add_argument("--ledger", type=Path, required=True)
    clean_cmd.add_argument("--pr", type=int, default=None)
    clean_cmd.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)
    try:
        prod = deploy.settings()
        if args.command == "prepare":
            result = {
                "state": "prepared",
                **prepare_preview_site(
                    args.source, args.output, pr_number=args.pr,
                    head_sha=args.head_sha, base_branch=args.base_branch,
                ),
            }
        elif args.command == "plan":
            cfg = {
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
                site_bytes=args.site_bytes, ttl_hours=args.ttl_hours, apply=args.apply,
            )
        else:
            result = cleanup_previews(
                ledger_path=args.ledger, repo=args.repo, api=gh_api,
                delete_worker=_default_delete_worker, production_worker=prod["worker"],
                pr_number=args.pr, apply=args.apply,
            )
    except PreviewStop as exc:
        payload = {"state": exc.state, "reason": exc.reason, **exc.details}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return EXIT.get(exc.state, 3)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return EXIT.get(result["state"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
