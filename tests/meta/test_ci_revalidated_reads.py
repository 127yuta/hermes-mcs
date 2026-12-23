"""Check that authenticated CI reads revalidate with GitHub before using any saved bytes."""
from email.message import Message
from io import BytesIO
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.response import addinfourl

from ci.auto_merge import GitHubAPI, GitHubAPIError


PR = "/repos/owner/repo/pulls/1"


def response(data=b'{"head":{"sha":"first"}}', *, tag='"one"', code=200, policy="private"):
    headers = Message()
    if tag:
        headers["ETag"] = tag
    headers["Cache-Control"] = policy
    if code != 200:
        return HTTPError(PR, code, "fixture", headers, BytesIO(b"" if code == 304 else data))
    return addinfourl(BytesIO(data), headers, PR, code=200)


class RevalidatedReads(unittest.TestCase):
    def session(self, *answers):
        api = GitHubAPI("synthetic", "owner/repo")
        api.opener.open = Mock(side_effect=answers)
        return api

    @staticmethod
    def tags(api):
        return [args[0].get_header("If-none-match") for args, _ in api.opener.open.call_args_list]

    def test_current_head_rechecked_including_on_a_304(self):
        api = self.session(response(), response(code=304),
                           response(b'{"head":{"sha":"second"}}', tag='W/"two"'),
                           response(code=304, tag='W/"two"'))
        api.get(PR)["head"]["sha"] = "caller edit"
        self.assertEqual([api.get(PR)["head"]["sha"] for _ in range(3)], ["first", "second", "second"])
        self.assertEqual(self.tags(api), [None, '"one"', '"one"', 'W/"two"'])

    def test_pages_and_writes_do_not_share_a_validator(self):
        api = self.session(response(), response(), response(code=304), response(), response())
        api.get(PR + "?page=1")
        api.get(PR + "?page=2")
        api.get(PR + "?page=1")
        api.post(PR + "?page=1", {})
        api.get(PR + "?page=2")
        self.assertEqual(self.tags(api), [None, None, '"one"', None, None])

    def test_error_is_never_approval_or_a_fallback_to_an_old_head(self):
        for error in (response(code=403), response(code=500), response(code=304, tag='"other"'),
                      response(b'{'), URLError("unavailable")):
            with self.subTest(error=repr(error)):
                api = self.session(response(), error, response(code=304))
                api.get(PR)
                for _ in range(2):
                    with self.assertRaises(GitHubAPIError):
                        api.get(PR)
                self.assertEqual(self.tags(api), [None, '"one"', None])

    def test_no_store_missing_tags_and_large_responses_are_not_retained(self):
        private = response()
        private.headers["Cache-Control"] = "no-store"
        for answer in (private, response(policy="private, No-Store"), response(tag=None), response(tag="*"),
                       response(b'"' + b'x' * (256 * 1024) + b'"')):
            with self.subTest(tags=answer.headers.items()):
                api = self.session(answer, response())
                api.get(PR)
                api.get(PR)
                self.assertEqual(self.tags(api), [None, None])

    def test_changed_reply_without_a_validator_drops_the_previous_entry(self):
        api = self.session(response(), response(b'{"approved":false}', tag=None), response(code=304))
        api.get(PR)
        self.assertEqual(api.get(PR), {"approved": False})
        with self.assertRaises(GitHubAPIError):
            api.get(PR)
        self.assertEqual(self.tags(api), [None, '"one"', None])

    def test_old_entries_are_evicted(self):
        api = self.session(*(response() for _ in range(18)))
        for page in range(17):
            api.get(f"{PR}?page={page}")
        api.get(PR + "?page=0")
        self.assertIsNone(self.tags(api)[-1])
