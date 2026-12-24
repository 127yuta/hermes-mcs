"""地図取得の失敗応答は合成のメモリストリームで検査する。"""
import io
import unittest
from unittest.mock import patch
import urllib.error

import homecare_map_source as source


class MapSourceTest(unittest.TestCase):
    def test_http_error_closes_unread_body_and_keeps_status_for_retry(self):
        for code, name in ((403, "kyushu.geojson"), (503, "kyushu-261221.osm.pbf")):
            with self.subTest(code=code), patch.object(source, "no_proxy_opener") as opener:
                body = io.BytesIO(b"synthetic response")
                error = urllib.error.HTTPError(source._url("kyushu", name), code, "synthetic", {}, body)
                self.addCleanup(error.close)
                opener.return_value.open.side_effect = error
                with self.assertRaises(source.MapError) as raised:
                    source._open("kyushu", name)
                self.assertTrue(body.closed)
                self.assertEqual(raised.exception.args, ("network",))
                self.assertIs(raised.exception.__cause__, error)
                self.assertEqual(raised.exception.__cause__.code, code)

    def test_failed_close_does_not_replace_the_original_status(self):
        error = urllib.error.HTTPError("https://example.invalid/", 403, "synthetic", {}, io.BytesIO())
        self.addCleanup(error.close)
        with (patch.object(source, "no_proxy_opener") as opener,
              patch.object(error, "close", side_effect=ConnectionResetError) as close):
            opener.return_value.open.side_effect = error
            with self.assertRaisesRegex(source.MapError, "^network$") as raised:
                source._open("kyushu", "index.html")
            close.assert_called_once_with()
            self.assertIs(raised.exception.__cause__, error)
