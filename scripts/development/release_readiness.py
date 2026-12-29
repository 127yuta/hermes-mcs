#!/usr/bin/env python3
"""Assess a pinned MCS release, or explicitly record a private checkpoint. No deployment or Git writes."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_readiness_git as git  # noqa: E402
import release_readiness_github as github  # noqa: E402
from release_readiness_health import check_health, check_recovery  # noqa: E402
from release_readiness_inventory import PINS, inventory, reuse_blockers  # noqa: E402
from release_readiness_migrations import check_migrations  # noqa: E402
import release_readiness_policy as policy  # noqa: E402
from release_readiness_publication import PUBLISH_INPUTS, check_publication, install, published_release  # noqa: E402
from release_readiness_scope import check_scope  # noqa: E402
import release_readiness_state as state  # noqa: E402

FIELDS = {"pins", "approvals", "operations", "evidence", "references", "scope", "publication", "runs",
          "official_confirmed", "price_days", "exception_version", "recovery", "after_update", "after_publish",
          "production_at", "published_at", "ddl_extraction", "distribution"}

_DIAGNOSTICS = frozenset({
    "invalid_version", "invalid_request", "invalid_approval_target", "invalid_origin", "invalid_pin",
    "main_release_mismatch", "previous_release_changed", "historical_pin_changed", "previous_changed",
    "conflicting_pin", "tag_mismatch", "tagged_target_changed", "target_superseded", "release_resolver_unavailable",
    "operation_already_verified", "reconcile_previous_target", "reconcile_previous_operation",
    "reapplication_unverified", "wrong_operation_target", "wrong_evidence_target", "requires_exact_evidence",
    "stale_revision", "stale_or_incomplete_checkpoint", "repair_views_first", "unsafe_directory", "unsafe_file",
    "state_inside_checkout", "state_missing", "corrupt_state", "broken_history", "read_only_mode",
    "git_unverified", "git_unavailable", "previous_required", "invalid_reference", "facts_too_large",
})


def _observations(repo, version, target, facts, online, previous_tag):
    if online:
        previous, release, observations = github.capture(version, facts, repo=repo)
        if previous_tag and previous["tag"] != previous_tag:
            raise ValueError("previous_changed")
    else:
        if not previous_tag or not previous_tag.startswith("v") or not git.VERSION.fullmatch(previous_tag[1:]):
            raise ValueError("previous_required")
        previous = {"tag": previous_tag, "commit": git.commit(repo, "refs/tags/" + previous_tag)}
        release, observations = None, dict(facts.get("publication", {}))
    if git.commit(repo, "refs/tags/" + previous["tag"]) != previous["commit"]:
        raise ValueError("tag_mismatch")
    if release and git.commit(repo, "refs/tags/v" + version) != release["commit"]:
        raise ValueError("tag_mismatch")
    config = dict(observations.get("config", {}))
    files = git.files(repo, target)
    for name in PUBLISH_INPUTS:
        config[name] = config.get(name) is True and f"deployment/release-publisher/{name}" in files
    observations["config"] = config
    return previous, release, observations


def _scope(repo, version, target, previous, source):
    if source is None:
        return {"ok": False, "blockers": ["scope_inventory_incomplete"]}
    if source.get("base_sha") != previous:
        return {"ok": False, "blockers": ["scope_base_unverified"]}
    result = check_scope(repo, version, target, source)
    # Persist only references and classifications. Never copy issue or PR text or file lists.
    if "issues" in result:
        result["issues"] = [{k: row[k] for k in ("number", "status", "remaining", "run_id") if k in row}
                            for row in result["issues"]]
        claims = result["claims"]
        result["claims"] = {"reviewed": len(claims["reviewed"]), "pending_topics": claims["pending_topics"],
                            "pending_lines": len(claims["pending_references"])}
    return result


def _health(source, phase, target, now):
    if not source or source.get("sha") != target:
        return {"ok": False, "blockers": [phase + "_unconfirmed"]}
    result = check_health({k: v for k, v in source.items() if k != "sha"})
    if result["phase"] != phase or (result["after_end_at"] or 0) > now.timestamp():
        result["blockers"].append(phase + "_time_or_phase")
        result["ok"] = False
    return result


def _production(facts, pins, target, checks, now, *, log=None, prior=None, approvals=None):
    update = _health(facts.get("after_update"), "after_update", target, now)
    post = _health(facts.get("after_publish"), "after_publish", target, now)
    applied = facts.get("production_at")
    published = facts.get("published_at")
    for stamp in (applied, published):
        if stamp is not None and (not policy.positive(stamp) or stamp > now.timestamp()):
            raise ValueError("invalid_time")
    log = log or {}
    before = pins["production_before_sha"]
    recovery = check_recovery(facts.get("recovery", {}), before=before, target=target,
                              as_of=applied or int(now.timestamp()))
    backup = recovery.get("backup_at")
    if not before or before == target:
        recovery["blockers"].append("production_before_unverified")
        recovery["ok"] = False
    restore = log.get("restore", {}).get("status")
    previous_restore = prior["production"].get("restored_at") if prior else None
    restored_at = None
    if restore == "verified":
        restored_at = previous_restore or int(now.timestamp())
    elif previous_restore and (not applied or applied <= previous_restore or not backup or backup <= previous_restore):
        raise ValueError("reapplication_unverified")
    blockers = recovery["blockers"] + update["blockers"]
    if restore in ("verified", "unknown", "in_progress"):
        blockers.append("production_restored" if restored_at else "production_restore_unconfirmed")
        blockers.extend(recovery["restore_blockers"])
        if not (approvals or {}).get("restore"):
            blockers.append("restore_scope_unconfirmed")
    if log.get("production", {}).get("status") in ("in_progress", "unknown", "absent"):
        blockers.append("application_not_confirmed")
    if not backup or backup > (applied or now.timestamp()):
        blockers.append("backup_time_unverified")
        recovery["ok"] = False
    if not applied or recovery["phase"] != "after_update":
        blockers.append("actual_application_unverified")
    if not pins["production_before_sha"] or pins["production_verified_sha"] != target:
        blockers.append("production_target")
    for key in policy.LIVE:
        if checks.get(key, {}).get("result") != "passed":
            blockers.append("check_" + key)
    for phase, observed, stamp in (("update", update, applied), ("publish", post, published)):
        if observed["ok"] and (not stamp or not observed["before_end_at"] <= stamp <=
                               observed["after_end_at"] - observed["window_seconds"]):
            observed["ok"] = False
            observed["blockers"].append("wrong_" + phase + "_interval")
            if phase == "update":
                blockers.append("wrong_update_interval")
    return {"applied_at": applied, "published_at": published, "restored_at": restored_at,
            "recovery": recovery, "after_update": update,
            "after_publish": post, "blockers": sorted(set(blockers))}


def _resume_pins(pins, candidate, prior, refs):
    """Carry historical facts, never an earlier decision or live verification."""
    if not prior:
        return
    old = prior["pins"]
    fixed = (old["published_sha"] or prior["publication"].get("tag_exists")
             or any(prior["operations"].get(action, {}).get("status") in ("verified", "in_progress", "unknown")
                    for action in ("tag", "publish")))
    if fixed and (candidate != old["candidate_sha"] or pins["release_sha"] != old["release_sha"]
                  or pins["merged_sha"] != old["merged_sha"]):
        raise ValueError("tagged_target_changed")
    if old["production_before_sha"] and old["production_before_sha"] != pins["production_before_sha"]:
        correction = refs.get("before_correction")
        if (not pins["production_before_sha"] or not correction
                or not policy.reference(correction).startswith("decision:")):
            raise ValueError("historical_pin_changed")


def _previous_snapshot(previous, prior, online):
    if not prior:
        return previous
    old = prior["inventory"]["previous"]
    if (any(previous[k] != old[k] for k in ("tag", "commit"))
            or online and old.get("tag_object") and previous != old):
        raise ValueError("previous_release_changed")
    # Local history cannot re-establish the public release ID or tag object.
    return previous if online else old


def _confirmed_untagged_merge(pins, approvals, log, *, previous_repo=None):
    merged = pins["merged_sha"]
    result = log.get("merge")
    if (not merged or not pins["release_sha"] or pins["published_sha"] is not None or "merge" not in approvals
            or not isinstance(result, dict) or result.keys() != {"status", "sha", "ref"}
            or result["status"] != "verified" or result["sha"] != merged):
        return False
    ref = policy.reference(result["ref"])
    # An immutable prior receipt cannot be replaced with a commit reference.
    # Resolve the recorded SHA independently. Never override a conflicting SHA.
    if ref != "commit:" + merged and not (
            previous_repo is not None and ref.startswith("receipt:") and git.commit(previous_repo, merged) == merged):
        return False
    return all(row["status"] == "absent" or (key not in ("tag", "publish") and row["status"] == "verified")
               for key, row in log.items())


def _supplement_history(repo, old, pins):
    candidate, merged = pins["candidate_sha"], pins["merged_sha"]
    base = old["release_sha"]
    parents = git.parents(repo, merged)
    return (len(parents) == 2 and parents[1] == candidate and candidate != base
            and git.is_ancestor(repo, old["candidate_sha"], old["merged_sha"])
            and git.is_ancestor(repo, old["merged_sha"], base)
            and git.is_ancestor(repo, base, parents[0]) and git.is_ancestor(repo, base, candidate)
            and not git.is_ancestor(repo, candidate, parents[0])
            and git.is_ancestor(repo, candidate, merged)
            and git.is_ancestor(repo, merged, pins["release_sha"]))


def _operations(repo, version, pins, approvals, source, observations, *, prior, mode, online):
    previous = prior["operations"] if prior else {}
    if (mode != "supplement" or previous.get("merge", {}).get("status") != "verified"
            or not pins["merged_sha"] or pins["merged_sha"] == prior["pins"]["merged_sha"]):
        return policy.operations(source, previous, pins)

    # A separate PR may follow a confirmed merge before tagging. The previous
    # receipt stays in the immutable revision. Every other operation still applies.
    old = prior["pins"]
    if (not online or prior["version"] != version or prior["inventory"].get("online") is not True
            or prior["publication"].get("tag_exists") is not False
            or observations.get("github", {}).get(f"git/ref/tags/v{version}", False) is not None
            or pins["candidate_sha"] == old["candidate_sha"]
            or not _confirmed_untagged_merge(old, policy.permissions(prior["approvals"], old), previous,
                                             previous_repo=repo)):
        raise ValueError("operation_already_verified")
    log = policy.operations(source, {k: v for k, v in previous.items() if k != "merge"}, pins)
    if not _confirmed_untagged_merge(pins, approvals, log) or not _supplement_history(repo, old, pins):
        raise ValueError("operation_already_verified")
    return log


def _publication_history(result, prior, online):
    """Retain identifiers through outages without carrying forward any passing verdict."""
    if not prior:
        return
    previous = prior["publication"]
    if previous.get("tag_exists"):
        if online and not result["tag_exists"]:
            raise ValueError("tag_mismatch")
        result["tag_exists"] = True
    for key in ("tag_object", "release_id", "install_receipt"):
        old = previous.get("refs", {}).get(key)
        if old is None:
            continue
        if online and result["refs"].get(key) != old:
            raise ValueError("historical_pin_changed")
        result["refs"][key] = old

    # An interrupted draft can gain files, but cannot lose or exchange a checked
    # file. Keep the observed identities even across an offline checkpoint.
    old_refs = previous.get("refs", {})
    assets = old_refs.get("attachment_pins") or {
        name: {"id": number} for name, number in old_refs.get("draft_asset_ids", {}).items()}
    if assets:
        if not online:
            result["refs"]["attachment_pins"] = assets
        else:
            current = result["refs"].get("attachment_pins", {})
            for name, pin in assets.items():
                if not pin.items() <= current.get(name, {}).items():
                    raise ValueError("historical_pin_changed")


def _main_before_production(pins, log, production, prior, *, online, now):
    """A later merge must not retroactively legitimize a pre-merge deployment."""
    merge = log.get("merge")
    prior_production = (prior or {}).get("production", {})
    early = prior_production.get("unmerged_at")
    receipt = prior_production.get("unmerged_receipt")
    application = log.get("production", {})
    if prior and (not prior["pins"]["merged_sha"] or not prior["pins"]["release_sha"]
                  or prior["operations"].get("merge", {}).get("status", "verified") != "verified"):
        early = datetime.fromisoformat(prior["updated_at"]).timestamp()
        previous = prior["operations"].get("production", {})
        if previous.get("status") == "verified":
            receipt = previous
    if not pins["merged_sha"] or not pins["release_sha"] or merge and (
            merge["status"] != "verified" or merge["sha"] not in (pins["candidate_sha"], pins["merged_sha"])):
        early = now.timestamp()
        if application.get("status") == "verified":
            receipt = application
        production["blockers"].append("production_main_unconfirmed")
    elif not online:
        production["blockers"].append("production_main_unconfirmed")
    if early is not None:
        production["unmerged_at"] = int(early)
        if receipt:
            production["unmerged_receipt"] = receipt
        if receipt == application or (production["applied_at"] and production["applied_at"] <= early):
            production["blockers"].append("production_before_main")


def _install_sequence(pins, approvals, log, production, publication, observations, *, online, now, prior):
    """Bind both push runs to the verified production window and the GitHub publication time."""
    _main_before_production(pins, log, production, prior, online=online, now=now)
    if "production" not in approvals:
        production["blockers"].append("production_scope_unconfirmed")
    if "production" in log and log["production"]["sha"] != pins["release_sha"]:
        production["blockers"].append("production_target")
    end = production["after_update"].get("after_end_at")
    published = production["published_at"]
    if published and ((end or 0) > published or (production["applied_at"] or 0) >= published):
        production["blockers"].append("production_after_publication")
    production["blockers"] = sorted(set(production["blockers"]))

    pending = []
    if publication["tag_exists"] and "tag" not in approvals:
        pending.append("tag_scope_unconfirmed")
    for action, exists in (("tag", publication["tag_exists"]), ("publish", pins["published_sha"])):
        if action in log and log[action]["status"] != ("verified" if exists else "absent"):
            pending.append("reconcile_" + action)
    if publication["tag_checks"]:
        try:
            # created_at belongs to the original push, even when the selected attempt is a rerun.
            for key in ("ci", "install"):
                run = observations[key]["run"]
                start, finish = (datetime.fromisoformat(run[k]) for k in ("created_at", "updated_at"))
                if not (start.utcoffset() is not None and finish.utcoffset() is not None and end
                        and end <= start.timestamp() <= finish.timestamp() <= (published or now.timestamp())):
                    raise ValueError("tag_check_time")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            pending.append("tag_check_time")
    publication["blockers"].extend(pending)
    if pending or production["blockers"]:
        for key in ("reinstall_eligible", "reinstall_verified", "demo_verified", "manual_verified"):
            publication[key] = False


def assess(repo, version, candidate, facts, *, mode, previous_tag=None, online=False, prior=None, now=None):
    now = now or datetime.now(UTC)
    if not git.VERSION.fullmatch(version) or len(version) > 32 or facts.keys() - FIELDS:
        raise ValueError("invalid_request")
    if "distribution" in facts and (facts["distribution"] != install.DISTRIBUTION or "v" + version != install.TAG):
        raise ValueError("invalid_request")
    if mode == "notes":
        return {"version": version, "mode": mode, "next": ["review_existing_notes"]}
    extra = facts.get("pins", {})
    if not isinstance(extra, dict) or extra.keys() - set(PINS):
        raise ValueError("invalid_pin")
    refs = facts.get("references", {})
    if not isinstance(refs, dict) or refs.keys() - {
            "acceptance", "registration", "approval", "business_review", "before_correction"}:
        raise ValueError("unknown_reference")
    pins = dict.fromkeys(PINS) | extra
    if prior:
        for key in ("production_before_sha", "merged_sha", "release_sha"):
            if key not in extra and (key == "production_before_sha" or candidate == prior["pins"]["candidate_sha"]):
                pins[key] = prior["pins"][key]
    _resume_pins(pins, candidate, prior, refs)
    target = pins["release_sha"] or candidate
    for sha in (candidate, target, *(v for v in pins.values() if v is not None)):
        if not isinstance(sha, str) or not git.SHA.fullmatch(sha):
            raise ValueError("invalid_sha")
    previous, released, observations = _observations(repo, version, target, facts | {"pins": pins}, online, previous_tag)
    previous = _previous_snapshot(previous, prior, online)
    published = released["commit"] if released else None
    if prior and prior["pins"]["published_sha"]:
        if online and published != prior["pins"]["published_sha"]:
            raise ValueError("historical_pin_changed")
        published = prior["pins"]["published_sha"]
    derived = {"candidate_sha": candidate, "previous_release_sha": previous["commit"],
               "published_sha": published}
    for key, value in derived.items():
        if pins[key] and pins[key] != value:
            raise ValueError("conflicting_pin")
        pins[key] = value
    approvals = policy.permissions(facts.get("approvals", {}), pins)
    # A saved publication snapshot cannot supply its own permission. An operator
    # must specify this edition and show a receipt tied to the exact release SHA.
    observations.update(distribution=facts.get("distribution"), approved=online and "publish" in approvals,
                        manual_approved=online and "manual" in approvals)
    log = _operations(repo, version, pins, approvals, facts.get("operations", {}), observations,
                      prior=prior, mode=mode, online=online)
    if (log.get("restore", {}).get("status") in ("verified", "in_progress", "unknown")
            or log.get("production", {}).get("status") in ("in_progress", "unknown", "absent")):
        pins["production_verified_sha"] = None
    data = inventory(repo, pins)
    data["previous"] = previous
    data["online"] = online
    data["migrations"] = check_migrations(repo, previous["tag"], previous["commit"], version, target,
                                          extraction=facts.get("ddl_extraction"))
    data["scope"] = _scope(repo, version, target, previous["commit"], facts.get("scope"))
    changelog = git.blob(repo, target, "CHANGELOG.md").decode()
    plan = policy.plan(mode, version, changelog_exists=bool(re.search(r"^## \[" + re.escape(version) + r"\]", changelog, re.M)),
                       official=facts.get("official_confirmed"), price_days=facts.get("price_days"),
                       exception_version=facts.get("exception_version"))
    required = policy.required_checks(data["comparisons"], bool(pins["merged_sha"]))
    checks, pending = policy.checks(facts.get("evidence", {}), target, required)
    pending.extend(reuse_blockers(repo, previous["commit"], target, checks))
    technical = [b for b in data["blockers"] if b not in ("verify_final_in_production", "published_sha_mismatch")]
    technical += data["migrations"]["blockers"] + data["scope"]["blockers"] + pending
    if not online:
        technical.append("official_release_unconfirmed")
    if not plan["price_current"]:
        technical.append("cloud_price_expiring_or_unknown")
    if not plan["drug_confirmed"]:
        technical.append("drug_master_unverified")
    if released:
        stamp = datetime.fromisoformat(observations["github"][f"releases/tags/v{version}"]["published_at"])
        if (stamp.utcoffset() is None or stamp > now
                or facts.get("published_at", int(stamp.timestamp())) != int(stamp.timestamp())):
            raise ValueError("publication_time_mismatch")
        facts = facts | {"published_at": int(stamp.timestamp())}
    production = _production(facts, pins, target, checks, now, log=log, prior=prior, approvals=approvals)
    publication = check_publication(version, pins["release_sha"], observations, now=now)
    _publication_history(publication, prior, online)
    publication["immutable_enabled"] = observations.get("immutable_enabled") if online else None
    publication["site_settings"] = {k: observations[k]["enabled"] if online else None for k in ("demo", "manual")}
    if publication["install_only"]:
        publication["site_settings"]["manual_missing"] = observations["manual"].get("missing") if online else None
        _install_sequence(pins, approvals, log, production, publication, observations, online=online, now=now,
                          prior=prior)
    if not released or pins["published_sha"] != pins["release_sha"]:
        for key in ("publication_verified", "github_verified", "reinstall_verified", "demo_verified", "manual_verified",
                    "first_delivery_verified"):
            publication[key] = False
        if released or pins["published_sha"]:
            publication["reinstall_eligible"] = False
    acceptance = policy.decide(technical=not technical, production=not production["blockers"],
                               final=online and pins["release_sha"], publication=publication)
    blockers = technical + data["blockers"] + production["blockers"] + publication["blockers"]
    if released:
        blockers.extend(production["after_publish"]["blockers"])
    blockers.extend("reconcile_" + k for k, row in log.items() if row["status"] in ("unknown", "in_progress"))
    return {"version": version, "mode": mode, "updated_at": now.astimezone(UTC).isoformat(timespec="seconds"),
            "pins": pins, "inventory": data, "evidence": {"checks": checks, "plan": plan,
            "references": {k: policy.reference(v) for k, v in refs.items()}}, "approvals": approvals, "operations": log,
            "production": production, "publication": publication, "acceptance": acceptance,
            "blockers": sorted(set(blockers)),
            "next": policy.next_steps(mode, acceptance, pins, approvals, log,
                                      prepared=production["recovery"]["ok"], publication=publication)}


def history(folder):
    current, stale = state.load(folder)
    if not current or stale:
        raise ValueError("history_not_ready")
    timeline, checksum, first = [], None, {}
    for number in range(1, current["revision"] + 1):
        if number == current["revision"]:
            row = current
        else:
            row = state.archived(folder, number)
        if row["previous_checksum"] != checksum:
            raise ValueError("broken_history")
        checksum = row["checksum"]
        elapsed = (datetime.fromisoformat(row["updated_at"]) - datetime.fromisoformat(current["started_at"])).total_seconds()
        for key, passed in row["acceptance"].items():
            if passed and key not in first:
                first[key] = int(elapsed)
        checks = list(row["evidence"]["checks"].values())
        phase = "after_publish" if row["pins"]["published_sha"] else "after_update"
        areas = row["production"][phase].get("areas", {})
        timeline.append({"revision": number, "elapsed_seconds": int(elapsed),
                         "blockers": len(row["blockers"]), "failed": sum(x["result"] == "failed" for x in checks),
                         "rerun": sum(x.get("kind") == "rerun" for x in checks),
                         "reused": sum(x.get("kind") == "reused" for x in checks),
                         "phase": phase, "quality": {k: r["status"] for k, r in areas.items()}})
    return {"version": current["version"], "first_observed_seconds": first, "timeline": timeline}


def _read_facts(path):
    if path is None:
        return {}
    with (sys.stdin.buffer if path == "-" else Path(path).open("rb")) as stream:
        raw = stream.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("facts_too_large")
    return state.decode(raw)


def command(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--state-root", type=Path, default=state.DEFAULT)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("assess", "record", "resume", "repair", "history"):
        sub = actions.add_parser(name)
        sub.add_argument("--version", required=True, metavar="X.Y.Z")
        if name in ("assess", "record"):
            sub.add_argument("--candidate-sha", required=True)
            sub.add_argument("--mode", choices=policy.MODES, required=True)
            sub.add_argument("--facts", metavar="FILE", help="Read sanitized operator evidence from FILE or -")
            sub.add_argument("--previous-tag", metavar="vX.Y.Z", help="Rehearsal input, or expected baseline with --online")
            sub.add_argument("--online", action="store_true", help="Read the official release and specified workflow IDs via gh")
        if name == "record":
            sub.add_argument("--revision", type=int, required=True, help="Expected current revision, initially 0")
    args = parser.parse_args(argv)
    version = args.version
    if not git.VERSION.fullmatch(version) or len(version) > 32:
        raise ValueError("invalid_version")
    repo = args.repo.resolve()
    folder = state.directory(args.state_root, repo, version)
    if args.action == "history":
        return history(folder), 0
    if args.action in ("resume", "repair"):
        previous, stale = state.load(folder, repair=args.action == "repair")
        if not previous:
            return {"status": "not_started"}, 2
        return {"snapshot": previous, "views_repaired" if args.action == "repair" else "stale_views": stale,
                "requires_reconciliation": True}, 2 if stale and args.action != "repair" else 0
    recording = args.action == "record"
    if recording and args.mode in ("audit", "notes"):
        raise ValueError("read_only_mode")
    previous = None
    if args.mode != "notes":
        previous, stale = state.load(folder)
        if stale or recording and args.revision != (previous["revision"] if previous else 0):
            raise ValueError("stale_or_incomplete_checkpoint")
    result = assess(repo, version, args.candidate_sha, _read_facts(args.facts), mode=args.mode,
                    previous_tag=args.previous_tag, online=args.online, prior=previous)
    if recording:
        folder = state.directory(args.state_root, repo, version, create=True)
        result = state.save(folder, result, args.revision)
    return result, 2 if result.get("blockers") else 0


def main(argv=None):
    try:
        result, code = command(argv)
    except (OSError, KeyError, TypeError, AttributeError, IndexError, RecursionError, OverflowError,
            ValueError, published_release.GitHubError) as exc:
        # Never render subprocess stderr, user-supplied fields or host paths on failure.
        reason = str(exc) if type(exc) is ValueError and str(exc) in _DIAGNOSTICS else "unverified_input_or_state"
        if isinstance(exc, published_release.GitHubError):
            reason = "github_unavailable"
        print(json.dumps({"error": reason, "action": "check_pins_facts_and_revision"}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
