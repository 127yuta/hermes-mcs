"""Bundled announcements (#1313): generic kinds, module filtering, schedule window, status, plain text, and URL guard."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "mcs") not in sys.path:
    sys.path.insert(0, str(REPO / "mcs"))
import _mcs_path  # noqa: E402,F401

import homecare_catalog  # noqa: E402
import homecare_modules  # noqa: E402
import homecare_notifications  # noqa: E402
import homecare_records  # noqa: E402
import homecare_store  # noqa: E402
import local_chat_news  # noqa: E402
import mcs_util  # noqa: E402
import update_journal  # noqa: E402

JST = timezone(timedelta(hours=9))


def _jst(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=JST).timestamp()


def _write_notices(root: Path, notices: list[dict], *, fmt: int = 1) -> Path:
    path = root / local_chat_news.NOTICES_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"format": fmt, "notices": notices}, ensure_ascii=False), encoding="utf-8")
    return path


def _make_db(path: Path):
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(path, registry.modules)
    admin = homecare_records.create(
        db, "staff", {"name": "合成管理者A", "qualifications": ["pharmacy.pharmacist"]}, actor=None, registry=registry
    )["staff_id"]
    member = homecare_records.create(
        db, "staff", {"name": "合成職員B", "qualifications": ["core.clerk"]}, actor=admin, registry=registry
    )["staff_id"]
    return db, admin, member


def _server(data: Path, *, modules: tuple[str, ...] | None = None, allowed=None):
    registry = None
    if modules is not None:
        registry = SimpleNamespace(modules=tuple(SimpleNamespace(name=name) for name in ("core", *modules)))
    return SimpleNamespace(
        live_ledger=None,
        homecare=data / "homecare.db",
        status_path=data / "status.json",
        allowed=allowed,
        tailnet_host="synthetic.invalid",
        homecare_registry=registry,
    )


def _read(data: Path, user, *, modules: tuple[str, ...] | None = None, query: str = "", allowed=None):
    server = _server(data, modules=modules, allowed=allowed)
    sent = []
    handler = SimpleNamespace(
        server=server,
        user=user,
        _audit=lambda *a, **k: True,
        _json=lambda status, body: sent.append((status, json.loads(json.dumps(body)))),
        _send=lambda status: sent.append((status, None)),
        _error=lambda status, code: sent.append((status, code)),
    )
    local_chat_news.read(handler, query)
    [answer] = sent
    return answer


class LocalChatNewsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        (self.root / ".git").mkdir()
        (self.root / ".git/HEAD").write_text("a" * 40, encoding="utf-8")
        self.enterContext(patch.object(mcs_util, "_load_config", lambda *_a, **_k: {}))
        local_chat_news._read_bundled_notices.cache_clear()

    def tearDown(self):
        local_chat_news._read_bundled_notices.cache_clear()
        self._tmp.cleanup()

    def test_bundled_repo_notices_file_matches_schema(self):
        repo_notices = REPO / local_chat_news.NOTICES_RELPATH
        self.assertTrue(repo_notices.is_file())
        doc = json.loads(repo_notices.read_text(encoding="utf-8"))
        self.assertEqual(local_chat_news.validate_bundled_notices(doc), [])

    def test_generic_kinds_coexist_with_release_notices(self):
        now = _jst(2026, 4, 1, 10, 0)
        update_journal.save_state(str(self.data / "update_state.json"), {
            **update_journal.default_state(),
            "applied": [{"tag": "v1.5.2", "at": now - 3600}],
        })
        _write_notices(self.root, [
            {"id": "pol-1", "kind": "policy_change", "title": "制度の改定案内",
             "body": "訪問間隔の目安を確認してください。", "published_on": "2026-04-01",
             "effective_on": "2026-04-15", "source_url": "https://www.mhlw.go.jp/stf/example.html",
             "source_label": "厚生労働省 通知"},
            {"id": "guide-1", "kind": "usage_guide", "title": "処方入力の使い方",
             "body": "新しい入力画面の手順を案内します。", "published_on": "2026-03-31"},
            {"id": "maint-1", "kind": "maintenance", "title": "夜間メンテナンス予定",
             "body": "23時から10分ほど停止します。", "published_on": "2026-03-30"},
            {"id": "office-1", "kind": "office_notice", "title": "事業所内の連絡",
             "body": "棚卸しの日程を共有します。", "published_on": "2026-03-29"},
        ])
        res = local_chat_news.items(self.data, now=now, modules=("pharmacy",))
        kinds = [item["kind"] for item in res["items"]]
        self.assertEqual(kinds, ["updated", "policy_change", "usage_guide", "maintenance", "office_notice"])
        policy = res["items"][1]
        self.assertEqual(policy["label"], "制度・運用")
        self.assertEqual(policy["tone"], "info")
        self.assertEqual(policy["effective_on"], "2026-04-15")
        self.assertEqual(policy["source_url"], "https://www.mhlw.go.jp/stf/example.html")
        self.assertEqual(policy["source_label"], "厚生労働省 通知")
        maint = res["items"][3]
        self.assertEqual(maint["tone"], "warn")
        self.assertEqual(maint["severity"], "important")

    def test_module_filtering_supports_pharmacy_nursing_caremanager_and_common(self):
        now = _jst(2026, 4, 2, 9, 0)
        _write_notices(self.root, [
            {"id": "all-professions", "kind": "usage_guide", "title": "全職種共通の案内",
             "body": "どの職種でも表示されます。", "published_on": "2026-04-01", "modules": []},
            {"id": "rx-only", "kind": "policy_change", "title": "薬局向けの改定",
             "body": "薬局モジュール向けです。", "published_on": "2026-04-01", "modules": ["pharmacy"]},
            {"id": "nurse-cm", "kind": "policy_change", "title": "看護・ケアマネ向け案内",
             "body": "訪問看護と居宅介護支援向けです。", "published_on": "2026-04-01",
             "modules": ["nursing", "caremanager"]},
        ])
        for enabled, expected_ids in (
            (("pharmacy",), ["all-professions", "rx-only"]),
            (("nursing",), ["all-professions", "nurse-cm"]),
            (("caremanager",), ["all-professions", "nurse-cm"]),
            (("pharmacy", "nursing"), ["all-professions", "nurse-cm", "rx-only"]),
            ((), ["all-professions"]),
        ):
            with self.subTest(enabled=enabled):
                found = local_chat_news.items(self.data, now=now, modules=enabled)["items"]
                self.assertEqual(sorted(item["notice_id"] for item in found), expected_ids)

        # Handler read() respects server.homecare_registry for non-pharmacy modules too.
        with patch.object(local_chat_news.time, "time", lambda: now):
            status, body = _read(self.data, {"staff_id": 2, "admin": 0}, modules=("nursing",))
        self.assertEqual(status, 200)
        self.assertEqual(sorted(item["notice_id"] for item in body["items"]), ["all-professions", "nurse-cm"])

        # Without a registry, config.json homecare.modules is used after the same installation check.
        injected = {"caremanager": homecare_modules.Module("caremanager", "合成ケアマネ")}
        with patch.object(mcs_util, "_load_config", lambda *_a, **_k: {"homecare": {"modules": ["caremanager"]}}), \
                patch.dict(homecare_catalog.AVAILABLE, injected), \
                patch.object(homecare_catalog, "permitted_modules", lambda: frozenset({"caremanager"})):
            found_cfg = local_chat_news.items(self.data, now=now)["items"]
        self.assertEqual(sorted(item["notice_id"] for item in found_cfg), ["all-professions", "nurse-cm"])
        with patch.object(mcs_util, "_load_config", lambda *_a, **_k: {"homecare": {"modules": ["unknown"]}}):
            unknown_cfg = local_chat_news.items(self.data, now=now)["items"]
        self.assertEqual([item["notice_id"] for item in unknown_cfg], ["all-professions"])
        with patch.object(mcs_util, "config_read_state", lambda *_a, **_k: ({}, "unreadable")):
            unreadable_cfg = local_chat_news.items(self.data, now=now)["items"]
        self.assertEqual([item["notice_id"] for item in unreadable_cfg], ["all-professions"])

    def test_publication_and_expiration_window_in_jst(self):
        _write_notices(self.root, [
            {"id": "windowed", "kind": "maintenance", "title": "期間限定の案内",
             "body": "4月5日から4月7日まで掲載します。", "published_on": "2026-04-05",
             "effective_on": "2026-04-06", "expires_on": "2026-04-07"},
        ])
        before = _jst(2026, 4, 4, 23, 59)
        start = _jst(2026, 4, 5, 0, 0)
        last_minute = datetime(2026, 4, 7, 23, 59, 59, tzinfo=JST).timestamp()
        expired = _jst(2026, 4, 8, 0, 0)
        self.assertEqual(local_chat_news.items(self.data, now=before, modules=())["items"], [])
        self.assertEqual(len(local_chat_news.items(self.data, now=start, modules=())["items"]), 1)
        self.assertEqual(len(local_chat_news.items(self.data, now=last_minute, modules=())["items"]), 1)
        self.assertEqual(local_chat_news.items(self.data, now=expired, modules=())["items"], [])

    def test_corrected_and_retracted_statuses_and_dedupe_keys(self):
        now = _jst(2026, 4, 20, 10, 0)
        _write_notices(self.root, [
            {"id": "n-corr", "kind": "policy_change", "title": "訂正した案内",
             "body": "訂正後の本文です。", "published_on": "2026-04-01",
             "updated_on": "2026-04-19", "status": "corrected", "status_note": "適用日を4月25日に訂正"},
            {"id": "n-retr", "kind": "office_notice", "title": "取り消した案内",
             "body": "", "published_on": "2026-04-18", "status": "retracted",
             "status_note": "予定を中止しました"},
        ])
        found = {item["notice_id"]: item for item in local_chat_news.items(self.data, now=now, modules=())["items"]}
        corr = found["n-corr"]
        self.assertEqual(corr["key"], "sysnotice:policy_change:n-corr:corrected")
        self.assertEqual(corr["status"], "corrected")
        self.assertTrue(corr["summary"].startswith("【訂正】"))
        self.assertEqual(corr["at"], _jst(2026, 4, 19, 0, 0))

        retr = found["n-retr"]
        self.assertEqual(retr["key"], "sysnotice:office_notice:n-retr:retracted")
        self.assertEqual(retr["status"], "retracted")
        self.assertEqual(retr["severity"], "info")
        self.assertEqual(retr["summary"], "【取消】予定を中止しました")

    def test_plain_text_preserves_html_literally_and_rejects_nul(self):
        now = _jst(2026, 4, 2, 10, 0)
        markup = "<img src=x onerror=alert(1)><script>alert(2)</script>"
        _write_notices(self.root, [
            {"id": "html-literal", "kind": "usage_guide", "title": f"見出し {markup}",
             "body": f"本文1行目\n{markup}", "published_on": "2026-04-01",
             "status_note": markup, "source_label": markup,
             "source_url": "https://example.invalid/guide"},
            {"id": "nul-bad", "kind": "usage_guide", "title": "無効\x00文字",
             "body": "拒否される", "published_on": "2026-04-01"},
        ])
        found = local_chat_news.items(self.data, now=now, modules=())["items"]
        self.assertEqual([item["notice_id"] for item in found], ["html-literal"])
        self.assertIn(markup, found[0]["title"])
        self.assertIn(markup, found[0]["body"])
        self.assertEqual(found[0]["source_label"], markup)

    def test_unsafe_urls_are_rejected_and_https_urls_accepted(self):
        for good in (
            "https://www.mhlw.go.jp/stf/seisakunitsuite/bunya/0000188411.html",
            "https://example.invalid/path?a=1#sec",
            "https://sub.example.invalid:8443/doc",
        ):
            self.assertEqual(local_chat_news.safe_https_url(good), good)
        for bad in (
            "",
            "http://example.invalid/insecure",
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "//example.invalid/proto-relative",
            "https://user:pass@example.invalid/secret",
            "https://localhost/admin",
            "https://example.invalid/space path",
            "https://example.invalid/ctrl\nline",
            "https://example.invalid:99999/badport",
            123,
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(local_chat_news.safe_https_url(bad))

        doc = {"format": 1, "notices": [
            {"id": "bad-url", "kind": "policy_change", "title": "不正URL",
             "body": "出典が不正です。", "published_on": "2026-04-01",
             "source_url": "javascript:alert(1)"},
        ]}
        self.assertEqual(local_chat_news.validate_bundled_notices(doc), ["notices[0]: invalid_source_url"])

        # Runtime fails safe by stripping the unsafe URL while never emitting javascript:.
        _write_notices(self.root, doc["notices"])
        [item] = local_chat_news.items(self.data, now=_jst(2026, 4, 2), modules=())["items"]
        self.assertIsNone(item["source_url"])
        self.assertIsNone(item["url"])

    def test_spoofed_release_kinds_duplicates_corrupt_json_and_symlinks_fail_closed(self):
        now = _jst(2026, 4, 2, 10, 0)
        _write_notices(self.root, [
            {"id": "spoof-avail", "kind": "available", "title": "偽の版更新",
             "body": "拒否", "published_on": "2026-04-01"},
            {"id": "spoof-upd", "kind": "updated", "title": "偽の更新済み",
             "body": "拒否", "published_on": "2026-04-01"},
            {"id": "bad-dates", "kind": "maintenance", "title": "逆転日付",
             "body": "拒否", "published_on": "2026-04-05", "expires_on": "2026-04-04"},
            {"id": "dup-1", "kind": "office_notice", "title": "最初の案内",
             "body": "有効", "published_on": "2026-04-01"},
            {"id": "dup-1", "kind": "office_notice", "title": "重複の案内",
             "body": "無視される", "published_on": "2026-04-01"},
        ])
        found = local_chat_news.items(self.data, now=now, modules=())["items"]
        self.assertEqual([(item["notice_id"], item["title"]) for item in found], [("dup-1", "最初の案内")])

        # Corrupt JSON fails closed without breaking release notices.
        update_journal.save_state(str(self.data / "update_state.json"), {
            **update_journal.default_state(),
            "applied": [{"tag": "v1.5.2", "at": now - 60}],
        })
        notices_path = self.root / local_chat_news.NOTICES_RELPATH
        notices_path.write_text("{not valid json", encoding="utf-8")
        local_chat_news._read_bundled_notices.cache_clear()
        found = local_chat_news.items(self.data, now=now, modules=())["items"]
        self.assertEqual([item["kind"] for item in found], ["updated"])

        # Symlink is never followed.
        target = self.root / "outside.json"
        target.write_text(json.dumps({"format": 1, "notices": [
            {"id": "via-link", "kind": "office_notice", "title": "リンク経由",
             "body": "読まない", "published_on": "2026-04-01"},
        ]}), encoding="utf-8")
        notices_path.unlink()
        notices_path.symlink_to(target)
        local_chat_news._read_bundled_notices.cache_clear()
        found = local_chat_news.items(self.data, now=now, modules=())["items"]
        self.assertEqual([item["kind"] for item in found], ["updated"])

    def test_sync_writes_nothing_when_the_module_configuration_is_unresolved(self):
        now = _jst(2026, 4, 2, 10, 0)
        update_journal.save_state(str(self.data / "update_state.json"), {
            **update_journal.default_state(),
            "applied": [{"tag": "v1.5.2", "at": now - 120}],
        })
        db, _admin, _member = _make_db(self.data / "homecare.db")
        with closing(db):
            server = _server(self.data)
            for cfg, state in (({"homecare": {"modules": ["unknown"]}}, "read"), ({}, "unreadable")):
                with patch.object(mcs_util, "config_read_state", lambda *_a, **_k: (cfg, state)):
                    self.assertEqual(local_chat_news.sync(db, server, now=now), 0)
                rows = homecare_notifications.listing(db, actor=_admin, category="system_notice")["items"]
                self.assertEqual(rows, [])

    def test_sync_and_read_keep_existing_bell_and_read_state_compatible(self):
        now = _jst(2026, 4, 2, 10, 0)
        update_journal.save_state(str(self.data / "update_state.json"), {
            **update_journal.default_state(),
            "applied": [{"tag": "v1.5.2", "at": now - 120}],
        })
        _write_notices(self.root, [
            {"id": "rx-policy", "kind": "policy_change", "title": "薬局向け制度変更",
             "body": "確認事項を共有します。", "published_on": "2026-04-01",
             "effective_on": "2026-04-10", "modules": ["pharmacy"]},
            {"id": "nurse-policy", "kind": "policy_change", "title": "看護向け制度変更",
             "body": "薬局のみの導入先には届きません。", "published_on": "2026-04-01",
             "modules": ["nursing"]},
            {"id": "mgr-only", "kind": "office_notice", "title": "管理者向け連絡",
             "body": "管理者のみに表示します。", "published_on": "2026-04-01", "everyone": False},
        ])
        db, admin, member = _make_db(self.data / "homecare.db")
        with closing(db):
            server = _server(self.data, modules=("pharmacy",))
            emitted = local_chat_news.sync(db, server, now=now)
            self.assertGreater(emitted, 0)
            self.assertEqual(local_chat_news.sync(db, server, now=now + 60), 0)

            member_rows = homecare_notifications.listing(db, actor=member, category="system_notice")["items"]
            admin_rows = homecare_notifications.listing(db, actor=admin, category="system_notice")["items"]
            self.assertEqual(sorted(r["title"] for r in member_rows), ["v1.5.2 に更新しました", "薬局向け制度変更"])
            self.assertEqual(
                sorted(r["title"] for r in admin_rows),
                ["v1.5.2 に更新しました", "管理者向け連絡", "薬局向け制度変更"],
            )

            # Marking read through the existing mechanism is preserved on subsequent syncs.
            homecare_notifications.mark_read(db, [member_rows[0]["notification_id"]], actor=member)
            self.assertEqual(local_chat_news.sync(db, server, now=now + 120), 0)
            unread = homecare_notifications.listing(db, actor=member, category="system_notice", unread_only=True)["items"]
            self.assertEqual(len(unread), 1)

            # Corrected notice rings once under its corrected key without touching read history of active notice.
            _write_notices(self.root, [
                {"id": "rx-policy", "kind": "policy_change", "title": "薬局向け制度変更",
                 "body": "適用日を訂正しました。", "published_on": "2026-04-01",
                 "updated_on": "2026-04-02", "effective_on": "2026-04-12",
                 "status": "corrected", "status_note": "適用日を訂正", "modules": ["pharmacy"]},
            ])
            local_chat_news._read_bundled_notices.cache_clear()
            self.assertGreater(local_chat_news.sync(db, server, now=now + 180), 0)
            self.assertEqual(local_chat_news.sync(db, server, now=now + 240), 0)

            # Restricted launch sends no bell and returns 403 on read().
            restricted = _server(self.data, modules=("pharmacy",), allowed={101})
            self.assertEqual(local_chat_news.sync(db, restricted, now=now + 300), 0)
            self.assertEqual(_read(self.data, {"staff_id": member, "admin": 0}, allowed={101})[0], 403)


if __name__ == "__main__":
    unittest.main()
