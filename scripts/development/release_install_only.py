"""Rebuild the release receipt for the approved new-install/Mac reinstall distribution.

Only the explicitly designated tag follows this path. The receipt records public
GitHub observations, never a central registration or automatic update approval.
The caller resolves the exact git ref and (for sites) the highest stable release.
"""
import base64
from datetime import UTC, datetime
from hashlib import sha1, sha256
import json
import re

from scripts.development.release_tag_checks import INSTALL, LANES, POLICY, REPO, positive, tag_run


TAG = "v1.5.3"
DISTRIBUTION = "mac-reinstall"
INSTALL_WORKFLOW_ID = 427519096
DIRECTORY = f"docs/releases/{TAG}/"
TITLE = DIRECTORY + f"release-title-{TAG[1:]}.txt"
NOTES = DIRECTORY + f"release-notes-{TAG[1:]}.md"
IMAGE = "manual-start.png"
FILES = (TITLE, NOTES, DIRECTORY + IMAGE, "deployment/sdc-release-owner.json")
RECEIPT = f"machisoi-{TAG}-mac-ci-{{ci}}-install-{{install}}.json"
_RECEIPT_NAME = re.compile(re.escape(RECEIPT).replace(r"\{ci\}", r"([1-9][0-9]{0,15})")
                           .replace(r"\{install\}", r"([1-9][0-9]{0,15})"))
_SHA = re.compile(r"[0-9a-f]{40}")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _exact(value, expected):
    return type(value) is type(expected) and value == expected


def _read_source(api, path, commit):
    """Use the committed bytes, not the generator's copy or an asset URL."""
    require(path in FILES and _SHA.fullmatch(commit), "unexpected source")
    file = api(f"contents/{path}?ref={commit}")
    require(file["path"] == path and file["type"] == "file" and file["encoding"] == "base64"
            and not file.get("target") and not file.get("submodule_git_url")
            and positive(file["size"]) and file["size"] <= 512 * 1024, "invalid source")
    raw = base64.b64decode(file["content"].replace("\n", ""), validate=True)
    header = f"blob {len(raw)}\0".encode()
    require(len(raw) == file["size"] and sha1(header + raw).hexdigest() == file["sha"], "changed source")
    return raw


def _checked_run(api, run_id, workflow, commit, lanes):
    require(positive(run_id), "missing check")
    prefix = f"actions/runs/{run_id}"
    run = api(prefix)
    attempt = run["run_attempt"]
    require(run["id"] == run_id and positive(attempt), "wrong attempt")
    definition = api(f"actions/workflows/{workflow}.yml")
    require(definition["id"] == (INSTALL_WORKFLOW_ID if workflow == "fresh-install" else POLICY["ci_workflow_id"]),
            "wrong workflow")
    jobs = api(f"{prefix}/attempts/{attempt}/jobs?per_page=100")
    result = tag_run({"run": run, "workflow": definition, "jobs": jobs}, workflow, TAG, commit, lanes)
    require(result is not None, "incomplete tag checks")
    return result


def _release(pin, release, *, draft):
    require(pin.keys() == {"tag", "commit", "tag_object", "release_id"}
            and pin["tag"] == release["tag_name"] == TAG
            and all(_SHA.fullmatch(pin[key]) for key in ("commit", "tag_object"))
            and positive(pin["release_id"]) and _exact(release["id"], pin["release_id"])
            and release["target_commitish"] == pin["commit"] and release["draft"] is draft
            and release["prerelease"] is False and release["immutable"] is (not draft), "wrong release")
    if draft:
        require(release["published_at"] is None, "release no longer a draft")
    else:
        created, published = (datetime.fromisoformat(release[key]) for key in ("created_at", "published_at"))
        require(created <= published <= datetime.now(UTC), "invalid publication time")


def _text(value):
    return value.replace("\r\n", "\n").rstrip("\n")


def assets(api, pin, release, ci_id, install_id, *, draft, checks=None):
    """Return the only two allowed attachments after checking both push workflows."""
    _release(pin, release, draft=draft)
    commit = pin["commit"]
    require(ci_id != install_id and api(f"git/ref/heads/{TAG}", allow_missing=True) is None,
            "ambiguous tag checks")
    ci = _checked_run(api, ci_id, "ci", commit, LANES)
    install = _checked_run(api, install_id, "fresh-install", commit, INSTALL)
    if checks is not None:
        require(ci == checks["ci"] and install == checks["install"], "different tag runs")
    require(set(ci["jobs"].values()).isdisjoint(install["jobs"].values()), "duplicate job ID")
    source = {path: _read_source(api, path, commit) for path in FILES}
    require(_text(release["name"]) == _text(source[TITLE].decode())
            and _text(release["body"]) == _text(source[NOTES].decode()), "release notes differ")
    require(f"https://github.com/{REPO}/releases/download/{TAG}/{IMAGE}" in release["body"]
            and source[DIRECTORY + IMAGE].startswith(b"\x89PNG\r\n\x1a\n"), "invalid release image")
    receipt = {
        "schema": "machisoi.install-release.v1",
        "distribution": DISTRIBUTION, "automatic_update": False, "central_registration": False,
        "repository": REPO, "repository_id": POLICY["repository_id"], "owner_id": POLICY["repository_owner_id"],
        "release": pin, "ci": ci, "install": install,
        "sources": {path: {"size": len(data), "sha256": sha256(data).hexdigest()} for path, data in source.items()},
    }
    name = RECEIPT.format(ci=ci_id, install=install_id)
    data = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    return {IMAGE: source[DIRECTORY + IMAGE], name: data.encode()}


def uploaded(observed, expected, *, partial=False):
    """Check the entire list even when a draft upload was interrupted."""
    ids = {}
    require(isinstance(observed, list) and len(observed) <= len(expected), "unexpected attachments")
    for row in observed:
        name, number = row["name"], row["id"]
        require(name in expected and name not in ids and positive(number) and number not in ids.values()
                and row["state"] == "uploaded" and _exact(row["uploader"]["id"], POLICY["repository_owner_id"])
                and _exact(row["size"], len(expected[name]))
                and row["digest"] == "sha256:" + sha256(expected[name]).hexdigest(), "attachment mismatch")
        ids[name] = number
    require(partial or ids.keys() == expected.keys(), "missing attachments")
    return ids


def attachment_pins(rows):
    """Retain the identity and bytes of each asset already validated by uploaded()."""
    return {row["name"]: {"id": row["id"], "digest": row["digest"]} for row in rows}


def verify_public(api, pin, release, *, checks=None):
    """Bind approved files to this immutable version. Never trust a receipt supplied by the caller."""
    _release(pin, release, draft=False)
    rows = release["assets"]
    require(isinstance(rows, list) and len(rows) == 2, "missing attachments")
    names = [row["name"] for row in rows if row["name"] != IMAGE]
    match = _RECEIPT_NAME.fullmatch(names[0]) if len(names) == 1 else None
    require(match, "missing install receipt")
    ci_id, install_id = map(int, match.groups())
    expected = assets(api, pin, release, ci_id, install_id, draft=False, checks=checks)
    ids = uploaded(rows, expected)
    return {"distribution": DISTRIBUTION, "release": pin, "asset_ids": ids,
            "receipt_sha256": sha256(expected[names[0]]).hexdigest()}
