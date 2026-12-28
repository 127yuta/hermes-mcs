"""Attach approved files to the existing v1.5.3 draft, or publish that exact draft.

This operator never creates a release, moves a tag, updates Latest, or registers
an automatic update. Reads and writes are pinned to the owner and the reviewed
main commit. An interrupted request is reconciled by ID, never blindly retried.
"""
import argparse
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
import release_publish_api as github  # noqa: E402
import release_readiness_policy as policy  # noqa: E402
import release_readiness_state as state  # noqa: E402
from release_readiness_publication import REPO, _check_author, install, published_release  # noqa: E402

VERSION = install.TAG[1:]
BASE = f"{github.GITHUB_API}/repos/{REPO}"
require = install.require


class GitHub:
    """Use only the publisher's fixed GitHub endpoints and transport."""

    def __init__(self, token):
        require(token and github.github_repo_slug() == REPO, "owner_login_required")
        self.token = token

    def get(self, path, *, allow_missing=False):
        endpoint = BASE + "/" + path
        if path == "owner":
            endpoint = github.GITHUB_API + "/user"
        elif path == "repository":
            endpoint = BASE
        return github._github_call("GET", endpoint, self.token, not_found_none=allow_missing, expect=(200,))[1]

    def unique(self):
        return github.github_find_release_by_tag(REPO, install.TAG, self.token)

    def attachments(self, number):
        return github.github_list_assets(REPO, number, self.token)

    def upload(self, document, name, data):
        return github.github_upload_asset(document, name, data, self.token)

    def publish(self, number):
        return github.github_publish_release(REPO, number, self.token)


def authorize(report, commit, number, *, writing):
    """No single flag or successful workflow grants permission to publish."""
    pins = report["pins"]
    evidence, accepted = report["publication"], report["acceptance"]
    refs = evidence["refs"]
    require(report["version"] == VERSION and report["mode"] == "operate"
            and report["inventory"]["online"] is True and not report["production"]["blockers"]
            and evidence["immutable_enabled"] is True
            and evidence["install_only"] is True and evidence["tag_checks"] is True
            and evidence["reinstall_eligible"] is True and evidence["tag_exists"] is True
            and policy.SHA.fullmatch(commit) and policy.SHA.fullmatch(pins["merged_sha"])
            and pins["production_verified_sha"] == pins["release_sha"] == commit
            and install.positive(number) and refs["release_id"] == number, "wrong_candidate")
    approvals = policy.permissions(report["approvals"], pins)
    require(all(approvals.get(k, {}).get("sha") == commit for k in ("production", "tag", "publish")),
            "approval_required")
    require(all(accepted[k] is True for k in ("TECHNICAL_ACCEPTED", "PRODUCTION_VERIFIED", "MAC_REINSTALL_ELIGIBLE"))
            and accepted["PUBLISH_ELIGIBLE"] is False, "gate_closed")
    log = policy.operations(report["operations"], {}, pins)
    if writing:
        require(report["next"] == ["review_publish_preconditions"] and pins["published_sha"] is None
                and accepted["PUBLICATION_VERIFIED"] is accepted["REINSTALL_VERIFIED"] is False
                and all(row["status"] not in ("in_progress", "unknown") for row in log.values())
                and all(log[k]["status"] == "verified" and log[k]["sha"] == commit for k in ("production", "tag"))
                and log.get("publish", {}).get("status", "absent") == "absent"
                and log.get("restore", {}).get("status") != "verified", "reconcile_first")
    else:
        require(pins["published_sha"] in (None, commit), "wrong_publication")
    return refs


def observe(client, commit, number, refs):
    """Re-read the complete list as well as the individual object and its attachments."""
    get = client.get
    owner = install.POLICY["repository_owner_id"]
    repository = get("repository")
    require(repository["full_name"] == REPO and repository["id"] == install.POLICY["repository_id"]
            and repository["owner"]["id"] == get("owner")["id"] == owner
            and repository["default_branch"] == "main" and repository["private"] is False,
            "wrong_repository_or_owner")
    require(get("immutable-releases")["enabled"] is True, "immutable_disabled")
    listing = client.unique()
    require(listing and listing["id"] == number, "release_changed")
    document = get(f"releases/{number}")
    _check_author(document)
    draft = document["draft"]
    require(type(draft) is bool and listing["draft"] is draft, "draft_changed")
    by_tag = get(f"releases/tags/{install.TAG}", allow_missing=True)
    require((draft and by_tag is None) or (by_tag and by_tag["id"] == number and by_tag["draft"] is draft),
            "tag_changed")
    pin = published_release._pin(get, install.TAG, commit, number, refs | {"commit": commit})
    if draft:
        files = install.assets(get, pin, document, refs["ci"]["run_id"], refs["install"]["run_id"],
                               draft=True, checks=refs)
        ids = install.uploaded(document["assets"], files, partial=True)
        recorded = refs["draft_asset_ids"]
    else:
        receipt = install.verify_public(get, pin, document, checks=refs)
        require(refs.get("install_receipt", receipt) == receipt, "receipt_changed")
        ids, files = receipt["asset_ids"], {}
        recorded = refs.get("draft_asset_ids", {})
    current = install.attachment_pins(document["assets"])
    require(isinstance(recorded, dict) and all(install.positive(n) and ids.get(k) == n
                                              for k, n in recorded.items())
            and set(recorded) <= refs["attachment_pins"].keys()
            and all(current.get(k) == pin for k, pin in refs["attachment_pins"].items()),
            "attachment_changed")
    # The embedded list can be truncated. A different full list always stops the write.
    complete = client.attachments(number)
    require(len(complete) == len(ids) and sorted(complete, key=lambda a: a["id"]) ==
            sorted(document["assets"], key=lambda a: a["id"]), "asset_list_changed")
    main = get("git/ref/heads/main")
    require(main["ref"] == "refs/heads/main" and main["object"]["type"] == "commit"
            and main["object"]["sha"] == commit, "main_changed")
    return document, files, ids


def _checkpoint(folder):
    report = state._load(folder)
    require(report and not state._stale(folder, report), "repair_state_first")
    row = report
    while row["revision"] > 1:
        prior = state.archived(folder, row["revision"] - 1)
        require(prior["checksum"] == row["previous_checksum"], "changed_checkpoint")
        row = prior
    require(row["previous_checksum"] is None, "incomplete_history")
    return report


def _fresh(report):
    age = datetime.now(UTC) - datetime.fromisoformat(report["updated_at"])
    require(0 <= age.total_seconds() <= 900, "refresh_readiness")


def _record(path, record):
    """Append one durable journal entry. No credentials or response bodies."""
    raw = json.dumps(record | {"at": datetime.now(UTC).isoformat()}, sort_keys=True).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return sha256(raw).hexdigest()


def _upload(client, document, name, data):
    """Validate against the bytes sent and retain only the asset identity and digest."""
    response = client.upload(document, name, data)
    install.uploaded([response], {name: data})
    return install.attachment_pins([response])[name]


def _upload_receipt(evidence, pin, document, ids):
    """Require exactly the intended addition, including the ID returned by the POST when available."""
    name, before = evidence["operation"], evidence["asset_ids"]
    require(document["draft"] is True and before.items() <= ids.items()
            and ids.keys() - before.keys() == {name}, "check_attachment")
    current = install.attachment_pins(document["assets"])[name]
    if pin is not None:
        require(install.positive(pin["id"]) and pin == current, "upload_changed")
    return evidence | {"asset_ids": ids, "attachment": current}


def _write_once(folder, report, reason, operation, before, send, read):
    """A later call may reconcile an unknown outcome. It cannot repeat this mutation."""
    _fresh(report)
    refs = report["publication"]["refs"]
    intent = folder / f"mac-{refs['release_id']}-{operation}.intent"
    evidence = {
        "revision": report["revision"], "checksum": report["checksum"],
        "commit": report["pins"]["release_sha"], "release_id": refs["release_id"],
        "tag_object": refs["tag_object"], "asset_ids": before, "operation": operation,
        "approval": report["approvals"]["publish"]["ref"], "reason_sha256": sha256(reason.encode()).hexdigest(),
    }
    intent_hash = _record(intent, evidence)
    try:
        response = send()
    except github.PublishApiError as error:
        missing = "GITHUB_PUBLISH_RESPONSE_MISSING" if operation == "publish" else "GITHUB_UPLOAD_RESPONSE_MISSING"
        if error.code not in ("TRANSPORT_ERROR", missing) or error.status is not None:
            raise
        response = None
    except OSError:
        response = None
    # Persist a validated POST result before even the first follow-up GET.
    if operation != "publish" and response is not None:
        _record(intent.with_suffix(".response"), {"intent_sha256": intent_hash, "attachment": response})
    document, files, ids = read()
    if operation == "publish":
        require(document["draft"] is False and ids == before, "check_publication")
        if response is not None:
            require(response["id"] == refs["release_id"] and response["draft"] is False, "publication_changed")
        receipt = evidence
    else:
        receipt = _upload_receipt(evidence, response, document, ids)
    _record(intent.with_suffix(".verified"), receipt)
    return document, files, ids


def _match_writes(folder, commit, refs, document, ids):
    """An asset checked after upload is pinned even before the next assessment."""
    number = refs["release_id"]
    prefix = f"mac-{number}-"
    current = install.attachment_pins(document["assets"])
    for path in folder.glob(prefix + "*.verified"):
        row = state.decode(state._read(path))
        require(row["release_id"] == number and row["commit"] == commit
                and row["tag_object"] == refs["tag_object"]
                and path.name == prefix + row["operation"] + ".verified"
                and row["asset_ids"].items() <= ids.items()
                and ("attachment" not in row or row["attachment"] == current.get(row["operation"]))
                and (not document["draft"] if row["operation"] == "publish" else row["operation"] in row["asset_ids"]),
                "changed_write_receipt")


def _pending_upload(folder, report, document, ids):
    """Only a validated response tied to its original intent can be reconciled on a later invocation."""
    refs = report["publication"]["refs"]
    prefix = f"mac-{refs['release_id']}-"
    intents = set(folder.glob(prefix + "*.intent"))
    intents.update(path.with_suffix(".intent") for path in folder.glob(prefix + "*.response"))
    if not document["draft"]:
        # The immutable public release can still be inspected after a lost PATCH.
        intents.discard(folder / f"{prefix}publish.intent")
    pending = [path for path in intents if state._read(path.with_suffix(".verified")) is None]
    if not pending:
        return None, None
    if len(pending) != 1:
        raise FileExistsError("reconcile_first")
    intent, = pending
    raw, result = state._read(intent), state._read(intent.with_suffix(".response"))
    if raw is None or result is None:
        raise FileExistsError("reconcile_first")
    evidence, response = state.decode(raw), state.decode(result)
    revision = evidence["revision"]
    require(install.positive(revision) and revision <= report["revision"], "changed_write_intent")
    original = report if revision == report["revision"] else state.archived(folder, revision)
    require(response["intent_sha256"] == sha256(raw).hexdigest() and response["attachment"] is not None
            and evidence["checksum"] == original["checksum"]
            and evidence["approval"] == original["approvals"]["publish"]["ref"]
            and evidence["commit"] == report["pins"]["release_sha"]
            and evidence["release_id"] == refs["release_id"] and evidence["tag_object"] == refs["tag_object"]
            and intent.name == prefix + evidence["operation"] + ".intent", "changed_write_intent")
    return intent, _upload_receipt(evidence, response["attachment"], document, ids)


def execute(client, folder, action, commit, number, *, confirm=False, reason=""):
    writing = action in ("attach", "publish")
    require(writing or action in ("plan", "check"), "unknown_operation")
    require(not writing or confirm is True and reason.strip(), "confirm_human_required")
    if writing:
        require(folder == state.directory(state.DEFAULT, ROOT, VERSION), "use_default_state")
    with state._lock(folder, exclusive=writing):
        report = _checkpoint(folder)
        refs = authorize(report, commit, number, writing=writing)

        def read():
            document, files, ids = observe(client, commit, number, refs)
            _match_writes(folder, commit, refs, document, ids)
            return document, files, ids

        document, files, ids = read()
        if writing:
            require(document["draft"] is True, "already_published")
            _fresh(report)
        intent, pending = _pending_upload(folder, report, document, ids)
        if action == "attach":
            if pending:
                _record(intent.with_suffix(".verified"), pending)
            for name in files:
                if name not in ids:
                    upload = partial(_upload, client, document, name, files[name])
                    document, files, ids = _write_once(folder, report, reason, name, ids, upload, read)
        elif action == "publish":
            require(not pending, "reconcile_first")
            require(ids == refs["draft_asset_ids"] and ids.keys() == files.keys(), "refresh_attachments")
            document, files, ids = _write_once(folder, report, reason, "publish", ids,
                                                lambda: client.publish(number), read)
        if action == "check":
            require(document["draft"] is False, "still_draft")
        result = {"version": VERSION, "commit": commit, "release_id": number, "draft": document["draft"],
                  "asset_ids": ids, "missing": sorted(files.keys() - ids.keys())}
        if action == "plan" and pending:
            result["pending_attachment"] = pending["operation"]
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "attach", "publish", "check"))
    parser.add_argument("--state-root", type=Path, default=state.DEFAULT)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--release-id", type=int, required=True)
    parser.add_argument("--confirm-human", action="store_true")
    parser.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    try:
        folder = state.directory(args.state_root, ROOT, VERSION)
        os.environ.setdefault("MCS_PUBLISH_GITHUB_REPO", REPO)
        result = execute(GitHub(os.environ.get("GITHUB_TOKEN")), folder, args.action, args.sha, args.release_id,
                         confirm=args.confirm_human, reason=args.reason)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RuntimeError, OverflowError) as err:
        # Service responses and operator inputs do not belong in diagnostics.
        print(json.dumps({"stopped": type(err).__name__, "reconcile_before_retry": True}), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
