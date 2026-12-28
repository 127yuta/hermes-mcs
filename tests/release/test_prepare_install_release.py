"""Exercise the install-only operator against the real assessment and a local GitHub fixture."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from http.client import HTTPResponse
from io import BytesIO
import json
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


def wire_response(data, *, missing=0, unfinished_chunk=False, reset=False):
    """Exercise HTTPResponse's bounded read on a synthetic stream without opening a socket."""
    if unfinished_chunk:
        header = b"Transfer-Encoding: chunked"
        data = b"%x\r\n" % (len(data) + missing) + data + (b"" if missing else b"\r\n")
    else:
        header = b"Content-Length: %d" % (len(data) + missing)

    class Wire(BytesIO):
        def readline(self, *args):
            if reset and self.tell() == len(self.getbuffer()):
                raise ConnectionResetError()
            return super().readline(*args)

    class Stream:
        def makefile(self, mode):
            return Wire(b"HTTP/1.1 201 Created\r\n" + header + b"\r\n\r\n" + data)

    response = HTTPResponse(Stream())
    response.begin()
    return response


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

    def interrupt_after_upload(self, name):
        get = self.client.get
        path = self.folder / f"mac-{PIN['release_id']}-{name}.response"

        def interrupted(endpoint, **options):
            if name in self.client.writes:
                self.assertEqual(path.exists(), not self.client.lose_response)
                raise OSError("follow-up GET lost")
            return get(endpoint, **options)

        with patch.object(self.client, "get", interrupted), self.assertRaisesRegex(OSError, "follow-up GET lost"):
            self.run_action("attach")
        self.assertFalse(path.with_suffix(".verified").exists())
        return path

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

    def test_response_is_durable_before_get_and_attach_resumes_only_the_missing_upload(self):
        self.refresh()
        first, second = self.files
        response = self.interrupt_after_upload(first)
        saved = operator.state.decode(operator.state._read(response))
        self.assertEqual(response.stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved["attachment"], {"id": 81, "digest": self.source.release["assets"][0]["digest"]})
        self.assertEqual(set(saved), {"intent_sha256", "attachment", "at"})
        self.refresh()
        planned = self.run_action("plan")
        self.assertEqual(planned["asset_ids"], {first: 81})
        self.assertEqual(planned["pending_attachment"], first)
        self.assertEqual(planned["missing"], [second])
        for args in (dict(reason=" "), dict(confirm=False)):
            with self.assertRaisesRegex(ValueError, "confirm_human_required"):
                self.run_action("attach", **args)
        with patch.object(operator, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(UTC) + timedelta(seconds=901)
            with self.assertRaisesRegex(ValueError, "refresh_readiness"):
                self.run_action("attach")
        self.assertFalse(response.with_suffix(".verified").exists())
        self.assertEqual(self.client.writes, [first])
        result = self.run_action("attach", reason="合成の再開")
        self.assertEqual(result["asset_ids"], {first: 81, second: 82})
        receipt = operator.state.decode(operator.state._read(response.with_suffix(".verified")))
        self.assertEqual(receipt["revision"], 1)
        self.assertEqual(receipt["asset_ids"], {first: 81})
        self.assertEqual(self.run_action("attach"), result)
        self.assertNotIn("pending_attachment", self.run_action("plan"))
        self.assertEqual(self.client.writes, [first, second])

    def test_last_upload_must_be_reconciled_by_attach_before_publish_even_after_refresh(self):
        self.refresh()
        first, second = self.files
        response = self.interrupt_after_upload(second)
        self.refresh()
        plan = self.run_action("plan")
        self.assertEqual(plan["pending_attachment"], second)
        self.assertEqual(plan["missing"], [])
        with self.assertRaisesRegex(ValueError, "reconcile_first"):
            self.run_action("publish")
        self.assertFalse(response.with_suffix(".verified").exists())
        self.assertEqual(self.run_action("attach")["asset_ids"], {first: 81, second: 82})
        self.assertTrue(response.with_suffix(".verified").is_file())
        self.assertFalse(self.run_action("publish")["draft"])
        self.assertEqual(self.client.writes, [first, second, "publish"])

    def upload_with_body(self, body, status=201):
        upload = self.client.upload

        def send(document, name, data):
            def opener(request, *, timeout):
                self.assertEqual(request.get_method(), "POST")
                upload(document, name, request.data)
                payload = body(name)
                response = BytesIO(payload) if isinstance(payload, bytes) else payload
                response.status = status
                return response

            url = f"https://uploads.github.com/repos/{operator.REPO}/releases/{document['id']}/assets"
            with patch.object(operator.github, "github_repo_slug", return_value=operator.REPO):
                return operator.github.github_upload_asset(dict(document, upload_url=url), name, data,
                                                           "synthetic", opener=opener)

        return patch.object(self.client, "upload", send)

    def test_empty_and_truncated_created_bodies_use_the_immediate_listing_once(self):
        self.refresh()
        first, second = self.files
        with self.upload_with_body({first: b"", second: wire_response(b'{"id":', missing=18)}.__getitem__):
            result = self.run_action("attach")
            self.assertEqual(result["asset_ids"], {first: 81, second: 82})
            self.assertEqual(self.run_action("attach"), result)
        self.assertEqual(self.client.writes, [first, second])
        self.assertEqual(len(list(self.folder.glob("*.verified"))), 2)
        self.assertFalse(list(self.folder.glob("*.response")))

    def test_interruption_before_the_first_value_rechecks_the_upload_once(self):
        self.refresh()
        first, second = self.files
        starts = {first: b'{', second: b'{"id"'}
        with self.upload_with_body(lambda name: wire_response(starts[name], missing=12)):
            result = self.run_action("attach")
            self.assertEqual(result["asset_ids"], {first: 81, second: 82})
            self.assertEqual(self.run_action("attach"), result)
        self.assertEqual(self.client.writes, [first, second])

    def test_interruption_before_the_first_value_rechecks_publication_once(self):
        self.refresh()
        self.run_action("attach")
        self.refresh()
        publish = self.client.publish

        def response(request, *, timeout):
            self.assertEqual(request.get_method(), "PATCH")
            publish(PIN["release_id"])
            stream = wire_response(b'{"id":', missing=14)
            stream.status = 200
            return stream

        def send(number):
            return operator.github.github_publish_release(operator.REPO, number, "synthetic", opener=response)

        with patch.object(self.client, "publish", send):
            self.assertFalse(self.run_action("publish")["draft"])
        self.assertTrue((self.folder / f"mac-{PIN['release_id']}-publish.verified").is_file())
        self.assertEqual(self.client.writes, [*self.files, "publish"])

    def test_lost_first_value_requires_a_short_successful_write_and_no_id_digits(self):
        url = "https://api.github.com/repos/test/test/releases/1"
        for method, status, payload, missing in (
            ("GET", 200, b'{"id":', 8), ("PATCH", 202, b'{"id":', 8), ("PATCH", 200, b'{"id":', 0),
            ("PATCH", 200, b'{"id":9', 8), ("PATCH", 200, b'{"id":9999,"draft":', 8),
            ("PATCH", 200, b'{"id"::', 8), ("PATCH", 200, b'{"id":\x00', 8),
        ):
            stream = wire_response(payload, missing=missing)
            stream.status = status
            with self.subTest(method=method, status=status, prefix=payload, missing=missing), \
                    self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                operator.github.github_request(method, url, token="synthetic", opener=lambda *a, **kw: stream)

    def test_incomplete_first_key_does_not_hide_a_raw_control_character(self):
        for method, status, domain in (("POST", 201, "uploads"), ("PATCH", 200, "api")):
            url = f"https://{domain}.github.com/repos/test/test/releases/1"
            for control in (b"\t", b"\r", b"\n"):
                for key in (b'{"', b'{"id'):
                    stream = wire_response(key + control, missing=10)
                    stream.status = status
                    with self.subTest(method=method, control=control, key=key), \
                            self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                        operator.github.github_request(method, url, token="synthetic", opener=lambda *a, **kw: stream)
                # Whitespace in the object, outside the key, remains valid.
                stream = wire_response(control + b'{' + control + b'"id"' + control + b':' + control, missing=10)
                stream.status = status
                self.assertEqual(operator.github.github_request(
                    method, url, token="synthetic", opener=lambda *a, **kw: stream
                ), (status, None))

    def test_missing_chunk_terminator_cannot_erase_a_complete_returned_id(self):
        self.refresh()
        first = next(iter(self.files))
        payload = json.dumps(attachment(9999, first, self.files[first])).encode()
        with self.upload_with_body(lambda _: wire_response(payload, unfinished_chunk=True)):
            with self.assertRaisesRegex(ValueError, "upload_changed"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))
        with self.assertRaisesRegex(ValueError, "upload_changed"):
            self.run_action("plan")
        self.assertEqual(self.client.writes, [first])

    def test_malformed_document_with_complete_framing_is_not_a_lost_upload(self):
        self.refresh()
        payload = b'{"id":9999,"name":"other","label":'
        with self.upload_with_body(lambda _: wire_response(payload)):
            with self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))
        with self.assertRaisesRegex(FileExistsError, "reconcile_first"):
            self.run_action("publish")

    def test_chunk_cut_or_reset_does_not_discard_a_received_asset_identity(self):
        payload = b'{"id":9999}'
        url = "https://uploads.github.com/repos/test/test/releases/1/assets"
        for mode in ({"reset": True}, {"missing": 1}):
            with self.subTest(mode=mode):
                response = wire_response(payload, unfinished_chunk=True, **mode)
                result = operator.github.github_request("POST", url, token="synthetic", opener=lambda *a, **kw: response)
                self.assertEqual(result, (201, {"id": 9999}))

    def test_known_invalid_response_is_rejected_even_when_the_transfer_was_short(self):
        for payload in (b'{"id":9999}x', b'{"id":9999,"id":81,"label":nu', b'{"id":81,"label":null,"label":nu',
                        b'{"id":81,"detail":[[[[[[[[[0]]]]]]]]],"label":nu', b'{"id":81,"label":nX',
                        b'{"id":81,"label":"\x01\xe3\x81', b'{"id":81,"label":"\xff', b'{"id":81,"size":1e',
                        b'{"id":81,"unrelated":"broken', b'{"id":9'):
            with self.subTest(payload=payload), self.assertRaisesRegex(operator.github.PublishApiError,
                                                                     "GITHUB_RESPONSE_INVALID"):
                response = wire_response(payload, missing=10)
                operator.github.github_request("POST", "https://uploads.github.com/repos/test/test/releases/1/assets",
                                               token="synthetic", opener=lambda *a, **kw: response)

    def test_mismatched_pin_before_interrupted_label_stops_upload_and_publication(self):
        self.refresh()
        name = next(iter(self.files))
        payload = json.dumps(attachment(9999, name, self.files[name])).encode()[:-1] + b',"label":nu'
        with self.upload_with_body(lambda _: wire_response(payload, missing=3)):
            with self.assertRaisesRegex(ValueError, "upload_changed"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))
        for action in ("attach", "publish"):
            with self.assertRaisesRegex(ValueError, "upload_changed"):
                self.run_action(action)
        self.assertEqual(self.client.writes, [name])

    def test_matching_pin_before_interrupted_label_is_reconciled_once(self):
        self.refresh()
        first, second = self.files
        tails = {first: b',"label":nu', second: ',"label":"合成'.encode()[:-1]}

        def body(name):
            item = attachment(81 if name == first else 82, name, self.files[name])
            return wire_response(json.dumps(item).encode()[:-1] + tails[name], missing=10)

        with self.upload_with_body(body):
            self.assertEqual(self.run_action("attach")["asset_ids"], {first: 81, second: 82})
        self.assertEqual(len(list(self.folder.glob("*.response"))), 2)
        self.assertEqual(self.client.writes, [first, second])

    def test_short_transport_preserves_complete_json_and_rejects_duplicate_fields(self):
        url = "https://uploads.github.com/repos/test/test/releases/1/assets"
        api = operator.github
        for wire in ({"missing": 3}, {"unfinished_chunk": True}):
            with self.subTest(wire=wire):
                response = wire_response(b'{"id":81}', **wire)
                self.assertEqual(api.github_request("POST", url, token="synthetic", opener=lambda *a, **kw: response),
                                 (201, {"id": 81}))
                response = wire_response(b'{"id":81,"id":82}', **wire)
                with self.assertRaisesRegex(api.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                    api.github_request("POST", url, token="synthetic", opener=lambda *a, **kw: response)

    def test_short_http_body_in_a_literal_or_utf8_character_can_be_reconciled(self):
        self.refresh()
        first, second = self.files
        prefixes = {first: b'{"label":nu', second: '{"label":"合成'.encode()[:-1]}
        with self.upload_with_body(lambda name: wire_response(prefixes[name], missing=20)):
            result = self.run_action("attach")
            self.assertEqual(result["asset_ids"], {first: 81, second: 82})
            self.assertEqual(self.run_action("attach"), result)
        self.assertEqual(self.client.writes, [first, second])

    def test_invalid_created_document_is_not_a_lost_body(self):
        self.refresh()
        with self.upload_with_body(lambda name: b'{"state":"uploaded","name":"other"}'):
            with self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_UPLOAD_INVALID"):
                self.run_action("attach")
        with self.assertRaisesRegex(FileExistsError, "reconcile_first"):
            self.run_action("attach")
        self.assertEqual(self.client.writes, [next(iter(self.files))])

    def test_wrong_http_status_is_not_a_lost_created_body(self):
        self.refresh()
        with self.upload_with_body(lambda name: b"", 502):
            with self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_STATUS_502"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))

    def test_read_interruption_does_not_erase_the_upload_status(self):
        class Interrupted(BytesIO):
            def read(self, limit):
                raise ConnectionResetError()

        for status in (200, 201, 202):
            with self.subTest(status=status), Interrupted() as stream:
                stream.status = status
                result = operator.github.github_request("POST", "https://uploads.github.com/repos/test/test/releases/1/assets",
                                                        token="synthetic", opener=lambda *a, **kw: stream)
                self.assertEqual(result, (status, None))
        self.refresh()
        with self.upload_with_body(lambda _: Interrupted(), 202):
            with self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_STATUS_202"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))
        with self.assertRaisesRegex(FileExistsError, "reconcile_first"):
            self.run_action("attach")
        self.assertEqual(self.client.writes, [next(iter(self.files))])

    def test_a_complete_but_invalid_json_response_cannot_be_replaced_by_a_listing(self):
        self.refresh()
        with self.upload_with_body(lambda _: b'{"id":9999,"name":"other","name":"other"}'):
            with self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.verified")))
        with self.assertRaisesRegex(FileExistsError, "reconcile_first"):
            self.run_action("publish")

    def test_unsupported_json_structure_and_null_are_not_missing_bodies(self):
        for payload in (b'{"id":9999,"detail":[[[[[[[[[0]]]]]]]]]}', b'null', b'{"id":9999}x'):
            with self.subTest(payload=payload), self.assertRaisesRegex(operator.github.PublishApiError, "GITHUB_RESPONSE_INVALID"):
                operator.github.github_request("PATCH", "https://api.github.com/repos/test/test/releases/1",
                                               token="synthetic", opener=lambda *a, **kw: BytesIO(payload))

    def test_missing_response_and_missing_get_never_allow_recovery_from_a_later_listing(self):
        self.refresh()
        self.client.lose_response = True
        first = next(iter(self.files))
        self.interrupt_after_upload(first)
        self.client.lose_response = False
        self.refresh()
        for action in ("plan", "attach", "publish"):
            with self.subTest(action=action), self.assertRaisesRegex(FileExistsError, "reconcile_first"):
                self.run_action(action)
        self.assertEqual(self.client.writes, [first])
        self.assertFalse(list(self.folder.glob("*.verified")))

    def test_an_invalid_post_digest_cannot_be_replaced_by_a_valid_listing(self):
        self.refresh()
        upload = self.client.upload

        def invalid(document, name, data):
            return dict(upload(document, name, data), digest="sha256:" + "0" * 64)

        with patch.object(self.client, "upload", invalid), self.assertRaisesRegex(ValueError, "attachment mismatch"):
            self.run_action("attach")
        self.assertFalse(list(self.folder.glob("*.response")))
        with self.assertRaisesRegex(FileExistsError, "reconcile_first"):
            self.run_action("attach")
        self.assertEqual(self.client.writes, [next(iter(self.files))])

    def test_interrupted_upload_cannot_be_replaced_or_extended_before_reconciliation(self):
        self.refresh()
        first, second = self.files
        self.interrupt_after_upload(first)
        changed = b"\x89PNG\r\n\x1a\nreplacement"
        rows = self.source.release["assets"]
        for replacement, content, error in (
            ([], self.files[first], "check_attachment"),
            ([dict(rows[0], id=108)], self.files[first], "upload_changed"),
            ([attachment(81, first, changed)], changed, "upload_changed"),
            ([*rows, attachment(82, second, self.files[second])], self.files[first], "check_attachment"),
        ):
            source = readiness.contents(operator.install.DIRECTORY + first, content)
            with patch.dict(self.source.release, assets=replacement), patch.dict(self.source.data, source):
                for action in ("plan", "attach", "publish"):
                    with self.subTest(action=action, error=error, count=len(replacement)), self.assertRaisesRegex(
                            ValueError, error):
                        self.run_action(action)
        rows[0]["id"] = 108
        self.refresh()
        for action in ("plan", "attach", "publish"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "upload_changed"):
                self.run_action(action)
        self.assertEqual(self.client.writes, [first])
        self.assertFalse(list(self.folder.glob("*.verified")))

    def test_a_response_cannot_complete_a_different_intent(self):
        self.refresh()
        first = next(iter(self.files))
        response = self.interrupt_after_upload(first)
        intent = response.with_suffix(".intent")
        intent.write_bytes(intent.read_bytes() + b"\n")
        for action in ("plan", "attach"):
            with self.assertRaisesRegex(ValueError, "changed_write_intent"):
                self.run_action(action)
        self.assertFalse(response.with_suffix(".verified").exists())
        self.assertEqual(self.client.writes, [first])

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
        for action in ("plan", "attach"):
            with self.assertRaisesRegex(ValueError, "upload_changed"):
                self.run_action(action)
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

    def test_check_can_observe_an_interrupted_publication_without_repeating_it(self):
        self.refresh()
        self.interrupt_after_upload(next(iter(self.files)))
        self.run_action("attach")
        self.refresh()
        get = self.client.get

        def offline_after_publication(endpoint, **options):
            if "publish" in self.client.writes:
                raise OSError("follow-up GET lost")
            return get(endpoint, **options)

        with patch.object(self.client, "get", offline_after_publication), self.assertRaises(OSError):
            self.run_action("publish")
        self.assertFalse(self.run_action("check")["draft"])
        with self.assertRaisesRegex(ValueError, "already_published"):
            self.run_action("publish")
        self.assertEqual(self.client.writes, [*self.files, "publish"])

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
