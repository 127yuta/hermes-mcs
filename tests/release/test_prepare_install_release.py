"""Exercise the install-only operator against the real assessment and a local GitHub fixture."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT), str(Path(__file__).resolve().parent),
                               str(ROOT / "scripts/development"), *sys.path]):
    import prepare_install_release as operator
    import test_install_readiness as readiness
    from test_install_only_release import COMMIT, PIN, REPO, TAG, attachment


class Client:
    """No network. Mutations can fail before or after GitHub records a change."""

    def __init__(self, source, folder):
        self.source = source
        self.source.data.update(owner=deepcopy(REPO["owner"]), repository=dict(REPO, default_branch="main", private=False))
        self.folder = folder
        self.writes = []
        self.lose_response = False
        self.offline = False

    def get(self, path, *, allow_missing=False):
        return deepcopy(self.source.api(path, allow_missing=allow_missing))

    def unique(self):
        return deepcopy(self.source.release)

    def attachments(self, number):
        assert number == PIN["release_id"]
        return deepcopy(self.source.release["assets"])

    def intent(self, operation):
        path = self.folder / f"mac-{PIN['release_id']}-{operation}.intent"
        assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
        self.writes.append(operation)
        if self.offline:
            raise OSError("interrupted")

    def upload(self, document, name, data):
        assert document == self.source.release
        self.intent(name)
        rows = self.source.release["assets"]
        rows.append(attachment(81 + len(rows), name, data))
        if self.lose_response:
            raise OSError("response lost")
        return deepcopy(rows[-1])

    def publish(self, number):
        assert number == PIN["release_id"]
        self.intent("publish")
        self.source.release.update(draft=False, immutable=True, published_at="2026-01-02T00:00:00Z")
        self.source.data[f"releases/tags/{TAG}"] = self.source.release
        if self.lose_response:
            raise OSError("response lost")
        return deepcopy(self.source.release)


class OperatorTest(unittest.TestCase):
    def setUp(self):
        self.case = readiness.InstallAssessmentTest()
        self.source, self.facts = self.case.inputs(published=False)
        self.facts["operations"] = {k: dict(status="verified", sha=COMMIT, ref=f"receipt:{n}")
                                    for n, k in enumerate(("production", "tag", "merge"), 1)}
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(operator.state, "DEFAULT", Path(temp.name)))
        self.folder = operator.state.directory(Path(temp.name), ROOT, operator.VERSION, create=True)
        self.client = Client(self.source, self.folder)
        self.files = self.source.prepare()
        self.report = None

    def refresh(self, *, age=0):
        updated = self.case.assess(self.source, self.facts, prior=self.report)
        updated["updated_at"] = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
        operator.state.save(self.folder, updated, self.report["revision"] if self.report else 0)
        self.report = operator.state.load(self.folder)[0]

    def run_action(self, action, *, reason="合成の配布", confirm=True):
        return operator.execute(self.client, self.folder, action, COMMIT, PIN["release_id"],
                                confirm=confirm, reason=reason)

    def test_only_the_missing_file_is_uploaded_once_and_rechecked_before_publication(self):
        name, body = next(iter(self.files.items()))
        self.source.release["assets"] = [attachment(81, name, body)]
        self.refresh()
        missing = sorted(self.files.keys() - {name})
        self.assertEqual(self.run_action("plan")["missing"], missing)
        self.assertEqual(self.client.writes, [])
        self.client.lose_response = True
        uploaded = self.run_action("attach")
        self.assertEqual(uploaded["missing"], [])
        self.assertEqual(uploaded["asset_ids"][name], 81)
        self.assertEqual(self.run_action("attach"), uploaded)
        with self.assertRaisesRegex(ValueError, "refresh_attachments"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, missing)
        self.refresh()
        self.assertFalse(self.run_action("publish")["draft"])
        self.assertEqual(self.run_action("check")["asset_ids"], uploaded["asset_ids"])
        with self.assertRaisesRegex(ValueError, "already_published"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, [*missing, "publish"])
        self.assertEqual(len(list(self.folder.glob("*.verified"))), 2)
        for path in self.folder.glob("mac-*"):
            self.assertNotIn("合成の配布".encode(), path.read_bytes())

    def test_an_interrupted_request_with_no_visible_effect_cannot_be_blindly_retried(self):
        self.refresh()
        self.client.offline = True
        with self.assertRaisesRegex(ValueError, "check_attachment"):
            self.run_action("attach")
        self.client.offline = False
        with self.assertRaises(FileExistsError):
            self.run_action("attach")
        self.assertEqual(self.client.writes, [next(iter(self.files))])
        self.assertEqual(len(list(self.folder.glob("*.verified"))), 0)

    def test_an_upload_response_and_the_observed_attachment_must_identify_the_same_object(self):
        self.refresh()
        upload = self.client.upload

        def replace(document, name, data):
            response = upload(document, name, data)
            if response["id"] == 81:
                self.source.release["assets"][-1]["id"] = 108
            return response

        with patch.object(self.client, "upload", replace), self.assertRaisesRegex(ValueError, "upload_changed"):
            self.run_action("attach")
        self.assertEqual(self.client.writes, [next(iter(self.files))])
        self.refresh()
        self.assertEqual(len(self.run_action("plan")["missing"]), 1)
        with self.assertRaises(FileExistsError):
            self.run_action("attach")
        self.assertEqual(len(self.client.writes), 1)

    def test_a_different_state_directory_cannot_retry_an_unresolved_publication(self):
        self.refresh()
        self.run_action("attach")
        self.refresh()
        self.client.offline = True
        with self.assertRaisesRegex(ValueError, "check_publication"):
            self.run_action("publish")
        self.client.offline = False
        with TemporaryDirectory() as other:
            self.folder = self.client.folder = operator.state.directory(Path(other), ROOT, operator.VERSION, create=True)
            self.report = None
            self.refresh()
            self.assertTrue(self.run_action("plan")["draft"])
            for action in ("publish", "attach"):
                with self.assertRaisesRegex(ValueError, "use_default_state"):
                    self.run_action(action)
        self.assertEqual(self.client.writes.count("publish"), 1)

    def test_only_a_genuine_404_is_absence_of_the_optional_branch(self):
        api = operator.github
        with patch.object(api, "github_repo_slug", return_value=operator.REPO):
            client = operator.GitHub("fixture")
        with patch.object(api, "github_request", return_value=(200, None)), self.assertRaises(api.PublishApiError):
            client.get(f"git/ref/heads/{TAG}", allow_missing=True)
        with patch.object(api, "github_request", side_effect=api.PublishApiError("missing", 404)):
            self.assertIsNone(client.get(f"git/ref/heads/{TAG}", allow_missing=True))

    def test_stale_decision_or_missing_confirmation_stops_before_upload(self):
        self.refresh(age=901)
        with self.assertRaisesRegex(ValueError, "refresh_readiness"):
            self.run_action("attach")
        self.refresh()
        for args in (dict(reason="  "), dict(confirm=False)):
            with self.assertRaisesRegex(ValueError, "confirm_human_required"):
                self.run_action("attach", **args)
        with self.assertRaisesRegex(ValueError, "still_draft"):
            self.run_action("check")
        with self.assertRaisesRegex(ValueError, "refresh_attachments"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, [])

    def test_failed_runs_changed_owner_unlocked_or_new_main_cannot_write(self):
        self.refresh()
        for path, bad in (("owner", dict(id=1)), ("immutable-releases", dict(enabled=False)),
                          ("git/ref/heads/main", dict(ref="refs/heads/main", object=dict(type="commit", sha="d" * 40))),
                          ("actions/runs/75", dict(self.source.data["actions/runs/75"], conclusion="failure"))):
            with self.subTest(path=path), patch.dict(self.source.data, {path: bad}), self.assertRaises(ValueError):
                self.run_action("attach")
        self.assertEqual(self.client.writes, [])

    def test_replaced_attachment_extra_row_and_modified_history_stop_publication(self):
        self.refresh()
        self.run_action("attach")
        self.refresh()
        row = self.source.release["assets"][0]
        with patch.dict(row, id=12345), self.assertRaisesRegex(ValueError, "attachment_changed"):
            self.run_action("publish")
        with (patch.object(self.client, "attachments", return_value=[row]),
              self.assertRaisesRegex(ValueError, "asset_list_changed")):
            self.run_action("publish")
        saved = self.folder / "revision-000001.json"
        saved.write_bytes(saved.read_bytes().replace(b'"revision": 1', b'"revision": 9'))
        with self.assertRaisesRegex(ValueError, "corrupt_state"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, list(self.files))

    def test_replaced_file_before_a_refresh_cannot_become_the_published_file(self):
        self.refresh()
        self.run_action("attach")
        self.source.release["assets"][0]["id"] = 108
        self.refresh()
        with self.assertRaisesRegex(ValueError, "changed_write_receipt"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, list(self.files))

    def test_draft_and_publish_pass_the_latest_choice_as_an_api_enum(self):
        api = operator.github
        with patch.object(api, "github_request", side_effect=[
                (201, {"id": 65}), (200, {"id": 65, "draft": False, "prerelease": False})]) as send:
            api.github_create_draft(operator.REPO, tag_name=TAG, target_commitish=COMMIT, token="fixture")
            api.github_publish_release(operator.REPO, 65, "fixture")
        self.assertEqual([(call.args[0], call.kwargs["body"]["make_latest"]) for call in send.call_args_list],
                         [("POST", "false"), ("PATCH", "false")])
