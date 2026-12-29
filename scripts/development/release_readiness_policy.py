"""Validate operator evidence and separate engineering, live, publication and delivery outcomes."""
from __future__ import annotations

import re

from release_readiness_git import SHA, VERSION
from release_readiness_inventory import FOCUS
from release_readiness_publication import LANES

MODES = ("audit", "prepare", "supplement", "notes", "operate")
ACTIONS = ("production", "merge", "tag", "publish", "demo", "manual", "restore")
REFERENCE = re.compile(r"(?:issue|run|release|artifact|review|receipt):[1-9][0-9]{0,17}"
                       r"|(?:message|decision|acceptance|registration):[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
                       r"|commit:[a-f0-9]{40}")
BASE_CHECKS = {"audit", "version", "drug_master", "cloud_price", "upgrade", "restore_test", "fresh_install",
               "documents", "distribution", "static", "independent_review", "demo_manual", *LANES}
EXTRA = {*FOCUS, "generated_document", "install_compatibility", "recovery", "runtime", "main_sync"}
LIVE = {"service", "operational_acceptance"}
RESULTS = ("passed", "failed", "unrun", "blocked")


def reference(value):
    if not isinstance(value, str) or not REFERENCE.fullmatch(value):
        raise ValueError("invalid_reference")
    return value


def positive(n):
    return type(n) is int and 0 < n < 2**53


def plan(mode, version, *, changelog_exists, official, price_days, exception_version=None):
    if mode not in MODES or not VERSION.fullmatch(version):
        raise ValueError("invalid_mode_or_version")
    release = mode not in ("audit", "notes")
    return {"can_record": release, "new_release": release,
            "can_build": mode == "prepare" and changelog_exists is False,
            "reuse_version_exception": exception_version == version == "1.5.2",
            "drug_confirmed": official is True,
            "price_current": type(price_days) is int and price_days > 21,
            "production_pytest": False}


def _target(key, pins):
    if key == "production":
        return pins["release_sha"] or pins["candidate_sha"]
    if key == "restore":
        return pins["production_before_sha"]
    if key == "merge":
        return pins["candidate_sha"]
    return pins["release_sha"]


def permissions(source, pins=None):
    if not isinstance(source, dict) or source.keys() - set(ACTIONS):
        raise ValueError("invalid_approvals")
    result = {}
    for key, item in source.items():
        if (not isinstance(item, dict) or item.keys() != {"sha", "ref"} or pins is None
                or not item["sha"] or item["sha"] != _target(key, pins)):
            raise ValueError("invalid_approval_target")
        result[key] = {"sha": item["sha"], "ref": reference(item["ref"])}
    return result


def operations(source, prior, pins):
    """Retain outcomes across checkpoints. Reconciliation is required before retrying a write."""
    log = {k: v.copy() for k, v in prior.items()}
    if not isinstance(source, dict) or source.keys() - set(ACTIONS):
        raise ValueError("invalid_actions")
    for key, row in source.items():
        if not isinstance(row, dict) or row.keys() != {"status", "sha", "ref"}:
            raise ValueError("invalid_operation")
        status, sha = row["status"], row["sha"]
        if status not in ("in_progress", "unknown", "verified", "absent") or not SHA.fullmatch(sha):
            raise ValueError("invalid_outcome")
        old = log.get(key)
        if old == row:
            continue
        if old:
            if old["status"] in ("unknown", "in_progress"):
                if old["sha"] != sha:
                    raise ValueError("reconcile_previous_target")
                if status == "in_progress":
                    raise ValueError("reconcile_previous_operation")
            restored = prior.get("restore", {}).get("status") == "verified"
            new_deployment = (key == "production" and status in ("verified", "in_progress")
                              and (old["sha"] != sha or restored and row["ref"] != old["ref"]))
            if old["status"] == "verified" and not new_deployment:
                raise ValueError("operation_already_verified")
        expected = {"production": (pins["candidate_sha"], pins["release_sha"], pins["production_verified_sha"]),
                    "restore": (pins["production_before_sha"],),
                    "merge": (pins["candidate_sha"], pins["merged_sha"])}
        if sha not in expected.get(key, (pins["release_sha"],)) and not (
                old and old["sha"] == sha and old["status"] in ("unknown", "in_progress")):
            raise ValueError("wrong_operation_target")
        log[key] = {"status": status, "sha": sha, "ref": reference(row["ref"])}
    # A fresh, independently receipted application supersedes a confirmed restore.
    # Keep the restoration intact in the preceding immutable checkpoint.
    if (prior.get("restore", {}).get("status") == "verified" and log.get("production") != prior.get("production")
            and log.get("production", {}).get("status") == "verified"):
        del log["restore"]
    return log


def checks(rows, target, required):
    if not isinstance(rows, dict) or rows.keys() - (BASE_CHECKS | EXTRA | LIVE):
        raise ValueError("unexpected_check")
    observed, blocked = {}, []
    for key, row in rows.items():
        if not isinstance(row, dict) or row.keys() - {"result", "kind", "sha", "ref", "run_id", "attempt",
                                                      "reuse_review", "previous_run_id", "previous_attempt",
                                                      "different_model", "different_thread", "reviewer"}:
            raise ValueError("unexpected_evidence")
        result = row.get("result")
        if result not in RESULTS:
            raise ValueError("invalid_result")
        if result == "unrun":
            observed[key] = {"result": result}
            continue
        kind, sha = row.get("kind"), row.get("sha")
        if kind not in ("measured", "rerun", "reused") or not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise ValueError("invalid_origin")
        item = {"result": result, "kind": kind, "sha": sha, "ref": reference(row["ref"])}
        if kind == "reused":
            item["reuse_review"] = reference(row.get("reuse_review"))
            if key in LIVE | {"independent_review", "main_sync", "distribution", "generated_document",
                              "version", "upgrade", "restore_test", "fresh_install"}:
                raise ValueError("requires_exact_evidence")
        elif sha != target:
            raise ValueError("wrong_evidence_target")
        if key in LANES or key == "fresh_install" or row.keys() & {"run_id", "attempt"}:
            if not positive(row.get("run_id")) or not positive(row.get("attempt")):
                raise ValueError("invalid_run")
            item.update(run_id=row["run_id"], attempt=row["attempt"])
        if kind == "rerun":
            if (not positive(row.get("previous_run_id")) or not positive(row.get("previous_attempt"))
                    or "run_id" not in item or row["run_id"] == row["previous_run_id"]
                    and row["attempt"] <= row["previous_attempt"]):
                raise ValueError("unverified_rerun")
            item.update(previous_run_id=row["previous_run_id"], previous_attempt=row["previous_attempt"])
        if key == "independent_review" and result == "passed":
            if not all(row.get(k) is True for k in ("different_model", "different_thread")):
                raise ValueError("dependent_review")
            item.update(reviewer=reference(row["reviewer"]), different_model=True, different_thread=True)
        observed[key] = item
    for key in sorted(required | (observed.keys() - LIVE)):
        row = observed.setdefault(key, {"result": "unrun"})
        if row["result"] != "passed":
            blocked.append("check_" + key + "_" + row["result"])
    return observed, blocked


def required_checks(comparisons, merged):
    required = BASE_CHECKS.copy()
    for diff in comparisons.values():
        required.update(diff["extra_checks"])
        if diff["categories"].get("runtime"):
            required.add("runtime")
    if merged:
        required.add("main_sync")
    return required


def _install_only(publication, acceptance=None):
    """Only older assessments need their route inferred from the evidence they retained."""
    if "install_only" in publication:
        return publication["install_only"] is True
    return ((acceptance or {}).get("MAC_REINSTALL_ELIGIBLE") is True
            or publication.get("reinstall_eligible") is True or publication.get("reinstall_verified") is True
            or "install_receipt" in (publication.get("refs") or {})
            or bool({"install_only_scope", "install_receipt"} & set(publication.get("blockers") or ())))


def decide(*, technical, production, final, publication):
    """Automatic eligibility and observed publication are independent of permission to act."""
    dedicated = _install_only(publication)
    eligible = bool(technical and production and final and dedicated and publication.get("reinstall_eligible") is True)
    github = bool(final and publication.get("github_verified") is True)
    reinstall = eligible and github and publication.get("reinstall_verified") is True
    return {"TECHNICAL_ACCEPTED": technical, "PRODUCTION_VERIFIED": production,
            "PUBLISH_ELIGIBLE": bool(final and not dedicated and publication.get("publish_eligible") is True),
            "MAC_REINSTALL_ELIGIBLE": eligible,
            "REINSTALL_VERIFIED": reinstall,
            "PUBLICATION_VERIFIED": reinstall if dedicated else github and publication.get("publication_verified") is True}


def next_steps(mode, acceptance, pins, permissions, log, *, prepared, publication):
    if mode in ("audit", "notes"):
        return ["report_audit" if mode == "audit" else "review_existing_notes"]
    uncertain = [f"reconcile_{k}" for k, v in log.items() if v["status"] in ("in_progress", "unknown")]
    if uncertain:
        return sorted(uncertain)
    if pins["published_sha"] and pins["published_sha"] != pins["release_sha"]:
        return ["reconcile_publish"]
    if not acceptance["TECHNICAL_ACCEPTED"]:
        return ["resolve_technical_checks"]
    verified = {k for k, row in log.items() if row["status"] == "verified"}
    dedicated = _install_only(publication, acceptance)
    blockers = set(publication.get("blockers") or ())
    refs = publication.get("refs") or {}

    def allowed(action):
        approval = permissions.get(action)
        bound = isinstance(approval, dict) and approval.get("sha") == _target(action, pins) and approval.get("ref")
        return ["check_" + action + "_receipt" if action in verified else
                "confirm_" + action + "_scope" if not bound or mode != "operate"
                else "review_" + action + "_preconditions"]

    # The install-only release must be applied from the official, synchronized main.
    if dedicated or acceptance["PRODUCTION_VERIFIED"]:
        if not pins["merged_sha"]:
            return allowed("merge")
        if not pins["release_sha"]:
            return ["verify_main_sync"]
        if dedicated and "merge" in log and "merge" not in verified:
            return ["reconcile_merge"]
    if not acceptance["PRODUCTION_VERIFIED"]:
        if not prepared:
            return ["verify_recovery_plan"]
        if dedicated and publication.get("tag_exists") and "production" in permissions:
            return ["check_production_receipt"]
        if "restore" in verified or log.get("production", {}).get("sha") != _target("production", pins):
            verified.discard("production")
        return allowed("production")
    if dedicated:
        for action in ("tag", "publish"):
            if "reconcile_" + action in blockers:
                return ["reconcile_" + action]
        if "tag_scope_unconfirmed" in blockers:
            return ["confirm_tag_scope"]
        if "tag_check_time" in blockers:
            return ["check_tag_ci_and_install"]
    if not pins["published_sha"]:
        tagged = refs.get("tag_object")
        if not tagged and "tag_reference" in blockers and ("tag" in verified or publication.get("tag_exists")):
            return ["reconcile_tag"]
        if dedicated and "immutable_setting_unconfirmed" in blockers:
            return ["check_install_release_settings"]
        if not tagged:
            if not dedicated and {"publisher_config", "publisher_inputs", "immutable_setting_unconfirmed"} & blockers:
                return ["check_publisher_settings"]
            return allowed("tag")
        if dedicated and publication.get("tag_checks") is not True:
            return ["check_tag_ci_and_install"]
        if "install_draft" in blockers:
            return ["check_install_draft"]
        if "install_only_scope" in blockers:
            return ["confirm_install_only_scope"]
        if dedicated and acceptance.get("MAC_REINSTALL_ELIGIBLE") is not True:
            return ["check_tag_ci_and_install"]
        if not dedicated and acceptance.get("PUBLISH_ELIGIBLE") is not True:
            return ["check_tag_ci_and_publisher"]
        return allowed("publish")
    result = []
    if dedicated:
        if "install_only_scope" in blockers:
            return ["confirm_install_only_scope"]
        if (publication.get("reinstall_verified") is not True or acceptance.get("REINSTALL_VERIFIED") is not True
                or acceptance.get("PUBLICATION_VERIFIED") is not True):
            return ["verify_install_release"]
    elif publication.get("first_delivery") or publication.get("first_delivery_verified"):
        if not publication.get("github_verified") or not publication.get("first_delivery_verified"):
            return ["verify_first_delivery"]
    elif acceptance.get("PUBLICATION_VERIFIED") is not True:
        result.append("verify_release_and_registration")
    for site in ("demo", "manual"):
        if site == "manual" and "manual_route_unavailable" in blockers:
            result.append("check_manual_settings")
        elif publication.get(site + "_verified") is not True:
            result.extend(allowed(site))
    return result or ["review_post_publication_health"]
