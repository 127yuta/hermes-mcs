"""Rebuild the exact install-only release using local synthetic Git, Actions and asset replies."""
import base64
from copy import deepcopy
from hashlib import sha1, sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts.development import release_install_only as install


COMMIT = "c" * 40
TAG = install.TAG
PIN = {"tag": TAG, "commit": COMMIT, "tag_object": "a" * 40, "release_id": 65}
REPO = {"id": install.POLICY["repository_id"], "owner": {"id": install.POLICY["repository_owner_id"]},
        "full_name": install.REPO}


def checks(name, number, workflow_id, lanes):
    path = f".github/workflows/{name}.yml"
    result = dict(status="completed", conclusion="success", head_sha=COMMIT, run_attempt=2)
    prefix = f"actions/runs/{number}"
    jobs = [dict(result, name=lane, run_id=number, id=number * 100 + n) for n, lane in enumerate(lanes)]
    return {
        f"actions/workflows/{name}.yml": dict(id=workflow_id, path=path),
        prefix: dict(result, id=number, workflow_id=workflow_id, path=path, event="push", head_branch=TAG,
                     repository=deepcopy(REPO), head_repository=deepcopy(REPO)),
        f"{prefix}/attempts/2/jobs?per_page=100": {"jobs": jobs, "total_count": len(jobs)},
    }


def contents(path, data):
    oid = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    value = {"type": "file", "path": path, "size": len(data), "sha": oid,
             "content": base64.encodebytes(data).decode(), "encoding": "base64"}
    return {f"contents/{path}?ref={COMMIT}": value}


def attachment(index, name, data):
    return {"name": name, "id": index, "size": len(data), "digest": "sha256:" + sha256(data).hexdigest(),
            "state": "uploaded", "uploader": deepcopy(REPO["owner"])}


class Source:
    def __init__(self):
        body = f"![guide](https://github.com/{install.REPO}/releases/download/{TAG}/{install.IMAGE})\n"
        self.pin = dict(PIN)
        self.release = dict(tag_name=TAG, target_commitish=COMMIT, id=PIN["release_id"], name="配布",
                            body=body.replace("\n", "\r\n"), assets=[], draft=True, prerelease=False,
                            immutable=False, published_at=None, created_at="2026-01-01T00:00:00Z")
        self.data = {
            f"git/ref/heads/{TAG}": None,
            f"git/ref/tags/{TAG}": {"ref": f"refs/tags/{TAG}", "object": {"type": "tag", "sha": PIN["tag_object"]}},
            f"git/tags/{PIN['tag_object']}": {"tag": TAG, "sha": PIN["tag_object"],
                                              "object": {"type": "commit", "sha": COMMIT}},
            "tags?per_page=100&page=1": [{"name": TAG, "commit": {"sha": COMMIT}}],
            f"releases/tags/{TAG}": self.release,
            **checks("ci", 75, install.POLICY["ci_workflow_id"], install.LANES),
            **checks("fresh-install", 76, install.INSTALL_WORKFLOW_ID, install.INSTALL),
            **contents(install.TITLE, "配布\n".encode()),
            **contents(install.NOTES, body.encode()),
            **contents(install.DIRECTORY + install.IMAGE, b"\x89PNG\r\n\x1a\nplaceholder"),
            **contents("deployment/sdc-release-owner.json", b'{"fixture":true}\n'),
        }

    def api(self, path, *, allow_missing=False):
        if not allow_missing and self.data[path] is None:
            raise ValueError("unobserved fixture")
        return self.data[path]

    def prepare(self):
        return install.assets(self.api, self.pin, self.release, 75, 76, draft=True)

    def publish(self):
        files = self.prepare()
        rows = [attachment(n, name, raw) for n, (name, raw) in enumerate(files.items(), 81)]
        self.release.update(assets=rows, draft=False, immutable=True, published_at="2026-01-02T00:00:00Z")
        return files

    def verify(self):
        return install.verify_public(self.api, self.pin, self.release)


class ReceiptTest(unittest.TestCase):
    def test_publication_has_one_canonical_image_and_a_public_receipt_without_registration(self):
        world = Source()
        self.assertEqual(world.prepare(), world.prepare())
        files = world.publish()
        name = f"machisoi-{TAG}-mac-ci-75-install-76.json"
        self.assertEqual(set(files), {"manual-start.png", name})
        receipt = json.loads(files[name])
        self.assertFalse(receipt["automatic_update"] or receipt["central_registration"])
        self.assertEqual(receipt["distribution"], "mac-reinstall")
        self.assertEqual(receipt["release"], PIN)
        self.assertEqual(set(receipt["ci"]["jobs"]), set(install.LANES))
        self.assertEqual(set(receipt["install"]["jobs"]), set(install.INSTALL))
        self.assertEqual(set(receipt["sources"]), set(install.FILES))
        world.release["assets"].reverse()
        self.assertEqual(world.verify(), {"distribution": "mac-reinstall", "release": PIN,
                                          "asset_ids": {"manual-start.png": 81, name: 82},
                                          "receipt_sha256": sha256(files[name]).hexdigest()})

    def test_cannot_reuse_an_incomplete_draft_or_another_owners_upload(self):
        world = Source()
        files = world.prepare()
        present = [attachment(10, install.IMAGE, files[install.IMAGE])]
        self.assertEqual(install.uploaded(present, files, partial=True), {install.IMAGE: 10})
        with self.assertRaises(ValueError):
            install.uploaded(present, files)
        for fields in ({"uploader": {"id": 1}}, {"digest": ""}, {"state": "starter"}, {"size": 1}, {"id": True}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                install.uploaded([dict(present[0], **fields)], files, partial=True)

    def test_publication_and_draft_are_never_interchangeable(self):
        world = Source()
        with self.assertRaises(ValueError):
            world.verify()
        world.publish()
        with self.assertRaises(ValueError):
            world.prepare()
        for key, value in (("name", "wrong title"), ("body", "wrong notes"), ("immutable", False), ("draft", True),
                           ("prerelease", True), ("id", 66), ("tag_name", "v1.5.4"), ("target_commitish", "main"),
                           ("created_at", "2026-01-03T00:00:00Z"), ("published_at", "2099-01-01T00:00:00Z")):
            with self.subTest(key=key), patch.dict(world.release, {key: value}), self.assertRaises(ValueError):
                world.verify()

    def test_an_existing_receipt_cannot_be_replayed_after_moving_or_replacing_the_release(self):
        world = Source()
        world.publish()
        for key, value in (("tag_object", "d" * 40), ("release_id", 66)):
            with self.subTest(key=key), patch.dict(world.pin, {key: value}), patch.dict(
                    world.release, {"id": world.pin["release_id"]}), self.assertRaises(ValueError):
                world.verify()
        image, receipt = world.release["assets"]
        for rows in ([image], [image, receipt, receipt], [receipt, receipt], [image, dict(receipt, id=image["id"])],
                     [image, dict(receipt, name="machisoi-v1.5.3-mac-ci-075-install-76.json")],
                     [image, dict(receipt, digest="sha256:" + "0" * 64)]):
            with patch.dict(world.release, assets=rows), self.assertRaises(ValueError):
                world.verify()

    def test_check_names_alone_do_not_prove_repository_workflow_attempt_and_success(self):
        world = Source()
        world.publish()
        for number in (75, 76):
            prefix = f"actions/runs/{number}"
            run = world.data[prefix]
            jobs = world.data[prefix + "/attempts/2/jobs?per_page=100"]
            workflow = world.data["actions/workflows/" + run["path"].split("/")[-1]]
            for target, fields in (
                (run, {"head_sha": "b" * 40}), (run, {"event": "pull_request"}), (run, {"head_branch": "main"}),
                (run, {"head_repository": dict(REPO, id=123)}), (run, {"repository": dict(REPO, owner={"id": 12})}),
                (workflow, {"path": "fork.yml"}), (run, {"id": number + 100}),
                (jobs, {"total_count": len(jobs["jobs"]) + 1}), (jobs["jobs"][0], {"run_attempt": 1}),
                (jobs["jobs"][0], {"conclusion": "cancelled"}), (jobs["jobs"][0], {"run_id": number + 1}),
                (jobs["jobs"][0], {"id": jobs["jobs"][1]["id"]}), (jobs["jobs"][0], {"name": "skipped"}),
            ):
                with self.subTest(number=number, fields=fields), patch.dict(target, fields), self.assertRaises(ValueError):
                    world.verify()
            with patch.dict(run, workflow_id=12), patch.dict(workflow, id=12), self.assertRaises(ValueError):
                world.verify()
        with patch.dict(world.data, {f"git/ref/heads/{TAG}": {}}), self.assertRaises(ValueError):
            world.verify()

    def test_changed_or_malformed_sources_are_not_used(self):
        world = Source()
        world.publish()
        for path in install.FILES:
            blob = world.data[f"contents/{path}?ref={COMMIT}"]
            for fields in ({"type": "symlink"}, {"content": "!!!"}, {"path": "other"}, {"sha": "d" * 40},
                           {"encoding": "unknown"}, {"size": blob["size"] + 1}):
                with self.subTest(path=path, fields=fields), patch.dict(blob, fields), self.assertRaises(ValueError):
                    world.verify()
        world.data.update(contents("deployment/sdc-release-owner.json", b'{"new":true}'))
        with self.assertRaises(ValueError):
            world.verify()


if __name__ == "__main__":
    unittest.main()
