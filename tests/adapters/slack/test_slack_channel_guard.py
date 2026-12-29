"""Synthetic races between Slack delivery and channel classification."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from adapters.common import journal, registry
from adapters.slack import channel_kind, channel_kind_store, delivery, delivery_files, paths, standalone, wire
from adapters.slack.channel_kind import classify_channels
from adapters.slack.channel_kind_store import known_holds, write_channel_kinds
from slack_card_testkit import _spec


MAIN = "C_SYNTHETIC"
OTHER = "C_ZZZ"
HELD = {"result": "not_sent", "error_code": "channel_external_shared"}
STAMP = "1790000000.000001"


class TestSlackChannelGuard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        logger = patch.object(delivery, "_log", lambda *_args, **_kwargs: None)
        logger.start()
        self.addCleanup(logger.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.spec = _spec()
        scope = self.spec["delivery"]
        settings = {**scope, "runtime_mode": "standalone", "data_root": self.root,
                    "diagnostic_channel_ids": {MAIN, OTHER}}
        self.client = SimpleNamespace(
            retry_handlers=[],
            auth_test=AsyncMock(return_value={"ok": True, "team_id": scope["team_id"]}),
            conversations_info=AsyncMock(side_effect=TimeoutError),
            chat_postMessage=AsyncMock(return_value={"ok": True, "channel": MAIN, "ts": STAMP}),
            chat_delete=AsyncMock(return_value={"ok": True}),
            files_upload_v2=AsyncMock(return_value={"ok": True, "files": [{"id": "F_SYN"}]}))
        self.adapter = delivery.SlackCardAdapter(
            SimpleNamespace(client=self.client), root=self.root, settings=settings,
            team_id=scope["team_id"], application_id=scope["application_id"],
            channel_id=MAIN, profile=scope["profile"])
        self.assertTrue(await self.adapter.bind())
        self.dirs = paths.notify_dirs(self.root)
        for path in self.dirs.values():
            Path(path).mkdir(exist_ok=True)
        self.worker = self.new_worker()

    def new_worker(self):
        settings = self.adapter._settings
        return delivery.DeliveryWorker(
            sender=self.adapter, settings=settings, root=self.root,
            reg=registry.Registry(self.dirs["state"], scope=settings),
            worker_id=registry.new_worker_id(), log=lambda *_args, **_kwargs: None)

    def hold(self):
        write_channel_kinds(self.root, {MAIN: "external_shared"})

    def test_full_snapshot_keeps_saved_and_incoming_holds(self):
        store = channel_kind_store
        self.hold()
        path = Path(store._state_path(self.root))
        previous = path.read_bytes()
        # Exceed 64 KiB even for a one-digit timestamp with no fraction.
        channels = {f"C{i:010d}": "private" for i in range(1600)}
        channels[OTHER] = "external_shared"
        with patch.object(store, "time", SimpleNamespace(time=lambda: 1)), self.assertRaisesRegex(
                OSError, "channel_kinds_too_large"):
            write_channel_kinds(self.root, channels)
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {MAIN, OTHER})
        self.assertFalse(write_channel_kinds(self.root, {OTHER: "private"}))
        self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {MAIN})

    async def test_lookup_across_clock_rollback_cannot_release_a_newer_hold(self):
        for finish in (900, 1005):
            with self.subTest(finish=finish):
                await self._check_rollback(finish)

    async def test_new_marker_is_not_masked_by_a_future_memory_hold(self):
        store = channel_kind_store
        path = store._state_path(self.root)
        clock = SimpleNamespace(time=lambda: 1010)
        private = {"ok": True, "channel": {"is_private": True}}

        async def old_lookup(channel):
            # A second observer manages to record just the file.
            store._mark_shared(path, [channel])
            store.os.utime(store._marker(path, channel), (1003, 1003))
            clock.time = lambda: 1005
            return private

        with patch.object(channel_kind, "time", clock), patch.object(store, "time", clock):
            with patch.object(store, "_mark_shared", side_effect=OSError), patch.object(
                    store.os, "open", side_effect=OSError):
                store._publish_shared(self.root, [MAIN])
            clock.time = lambda: 1000
            self.client.conversations_info.side_effect = old_lookup
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
            self.assertTrue(store.send_held(self.root, MAIN))
            self.client.conversations_info.side_effect = [private]
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "private"})

    async def test_new_memory_hold_is_not_masked_by_a_future_marker(self):
        store = channel_kind_store
        path = store._state_path(self.root)
        store._mark_shared(path, [MAIN])
        store.os.utime(store._marker(path, MAIN), (1010, 1010))
        clock = SimpleNamespace(time=lambda: 1000)

        async def old_lookup(channel):
            clock.time = lambda: 1003
            with patch.object(store, "_mark_shared", side_effect=OSError):
                store._publish_shared(self.root, [channel])
            clock.time = lambda: 1005
            return {"ok": True, "channel": {"is_private": True}}

        with patch.object(channel_kind, "time", clock), patch.object(store, "time", clock):
            self.client.conversations_info.side_effect = old_lookup
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
            self.assertTrue(store.send_held(self.root, MAIN))

    async def test_repeated_share_at_the_same_clock_reading_is_a_new_hold(self):
        clock = SimpleNamespace(time=lambda: 1000)

        async def old_lookup(channel):
            self.hold()
            return {"ok": True, "channel": {"is_private": True}}

        with patch.object(channel_kind, "time", clock), patch.object(channel_kind_store, "time", clock):
            self.hold()
            self.client.conversations_info.side_effect = old_lookup
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
            self.assertTrue(channel_kind_store.send_held(self.root, MAIN))

    async def _check_rollback(self, finish):
        clock = SimpleNamespace(time=lambda: 1000)
        private = {"ok": True, "channel": {"is_private": True}}
        self.client.chat_postMessage.reset_mock()

        async def old_lookup(channel):
            clock.time = lambda: 1010
            write_channel_kinds(self.root, {channel: "external_shared", "C_NEW": "external_shared"})
            clock.time = lambda: finish
            return private

        with patch.object(channel_kind, "time", clock), patch.object(channel_kind_store, "time", clock):
            self.client.conversations_info.side_effect = old_lookup
            self.assertTrue(await self.adapter.bind())
            self.assertEqual(known_holds(self.root, [MAIN, "C_NEW"]), {MAIN, "C_NEW"})
            self.assertEqual(await self.adapter.perform(self.spec), HELD)
            self.client.chat_postMessage.assert_not_awaited()
            self.client.conversations_info.side_effect = [private]
            self.assertTrue(await self.adapter.bind())
            self.assertFalse(self.adapter.channel_hold(MAIN))
            self.assertEqual((await self.adapter.perform(self.spec))["result"], "delivered")

    async def test_marker_staging_and_snapshot_failure_block_other_card_and_text_senders(self):
        self.client.conversations_info.side_effect = [
            {"ok": True, "channel": {"is_private": True}},
            {"ok": True, "channel": {"is_shared": True}}, TimeoutError()]
        self.assertTrue(await self.adapter.bind())
        state = Path(self.root) / "slack_state"
        with (patch.object(channel_kind_store, "_mark_shared", side_effect=OSError),
              patch.object(channel_kind_store, "atomic_write", side_effect=OSError)):
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
            record = json.loads((state / "channel_kinds.json").read_bytes())
            self.assertEqual(record["channels"][MAIN]["kind"], "private")
            self.assertEqual([p.stat().st_size for p in state.glob("*.hold")], [0])
            # Other processes see only the filesystem.
            with patch.object(channel_kind_store, "_UNPUBLISHED", {}):
                self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {MAIN})
                self.assertEqual(await self.adapter.perform(self.spec), HELD)
                self.assertEqual(await self._send_text(MAIN), HELD)
        self.client.chat_postMessage.assert_not_awaited()
        self.assertEqual(self.client.conversations_info.await_count, 4)

    async def test_unwritable_store_cannot_authorize_cached_sends_or_lose_local_hold(self):
        store = channel_kind_store
        private = {"ok": True, "channel": {"is_private": True}}
        self.client.conversations_info.side_effect = [
            private, {"ok": True, "channel": {"is_ext_shared": True}}, TimeoutError(), private]
        self.assertTrue(await self.adapter.bind())
        original = store.os.open

        def deny_marker(path, flags, *args, **kwargs):
            if str(path).endswith(".hold"):
                raise PermissionError
            return original(path, flags, *args, **kwargs)

        with (patch.object(store, "_mark_shared", side_effect=PermissionError),
              patch.object(store, "atomic_write", side_effect=PermissionError),
              patch.object(store.os, "open", deny_marker),
              patch.object(store.os, "access", return_value=False)):
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
            self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {MAIN})
            with patch.object(store, "_UNPUBLISHED", {}):
                self.assertFalse(known_holds(self.root, [MAIN]))
                self.assertEqual(await self.adapter.perform(self.spec), HELD)
                self.assertEqual(await self._send_text(MAIN), HELD)
                self.client.chat_postMessage.assert_not_awaited()
                self.assertEqual((await self._send_text(MAIN))["result"], "delivered")
        # Saving works again. A failed lookup must publish the remembered share.
        self.assertEqual(await classify_channels(None, self.root, [MAIN]), {MAIN: "external_shared"})
        with patch.object(store, "_UNPUBLISHED", {}):
            self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})
        self.client.conversations_info.side_effect = [private, TimeoutError()]
        self.assertTrue(await self.adapter.bind())
        self.assertFalse(self.adapter.channel_hold(MAIN))
        self.assertEqual((await self._send_text(MAIN))["result"], "delivered")

    async def test_first_hold_survives_cancellation_of_slow_second_probe(self):
        # The first lookup is eligible for recovery after losing its record.
        (Path(self.root) / "slack_state" / "channel_kinds.json").unlink()
        waiting = asyncio.Event()

        async def info(channel):
            if channel == MAIN:
                return {"ok": True, "channel": {"is_shared": True}}
            waiting.set()
            await asyncio.Event().wait()

        self.client.conversations_info.side_effect = info
        recovery = asyncio.create_task(self.adapter.recover_channel_kinds(lambda: True))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            self.assertTrue(self.adapter.channel_hold(MAIN))
            self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})
            self.assertEqual(await self.adapter.perform(self.spec), HELD)
        finally:
            recovery.cancel()
            await asyncio.gather(recovery, return_exceptions=True)
        self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})
        self.client.chat_postMessage.assert_not_awaited()

    async def test_save_failure_does_not_lose_hold_before_next_probe_or_on_failed_rebind(self):
        (Path(self.root) / "slack_state" / "channel_kinds.json").unlink()
        self.client.conversations_info.side_effect = [
            {"ok": True, "channel": {"is_shared": True}},
            {"ok": True, "channel": {"is_private": True}},
            TimeoutError()]
        with patch.object(channel_kind_store, "atomic_write", side_effect=OSError):
            await asyncio.wait_for(self.adapter.recover_channel_kinds(lambda: True), 2)
        state = Path(self.root) / "slack_state"
        self.assertFalse((state / "channel_kinds.json").exists())
        self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {MAIN})
        self.assertEqual([f.stat().st_size for f in state.glob("*.hold")], [0])
        self.assertTrue(self.adapter.channel_hold(MAIN))
        self.assertTrue(await self.adapter.bind())
        self.assertFalse(list(state.glob("*.hold")))
        self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})
        self.assertEqual(await self.adapter.perform(self.spec), HELD)
        self.client.chat_postMessage.assert_not_awaited()

    async def test_background_probe_cannot_relax_an_intervening_hold(self):
        self.hold()
        self.client.conversations_info.side_effect = None
        self.client.conversations_info.return_value = {"ok": True, "channel": {"is_private": True}}
        observed = await classify_channels(self.client, self.root, [MAIN], recovering=True)
        self.assertEqual(observed, {MAIN: "external_shared"})
        self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})

    async def test_pending_hold_requires_a_fresh_confirmed_release(self):
        import setup_check_warnings

        home = Path(self.root)
        root = str(home / "data")
        cfg = {"notify": {"interactive": "slack", "slack": {"channel_id": MAIN}}}
        write_channel_kinds(root, {MAIN: "private"})
        with (patch.object(channel_kind_store, "atomic_write", side_effect=OSError),
              self.assertRaises(OSError)):
            write_channel_kinds(root, {MAIN: "external_shared"})
        self.assertEqual(known_holds(root, [MAIN, OTHER]), {MAIN})
        warnings = setup_check_warnings._slack_channel_warnings(cfg, home=home)
        self.assertTrue(any(MAIN in w and "外部共有" in w for w in warnings))
        # A stale sender and an optional background probe may repair the
        # snapshot, but neither confirms a release for this destination.
        self.assertEqual(write_channel_kinds(root, {MAIN: "private"}, started=1), {MAIN})
        self.assertEqual(write_channel_kinds(root, {MAIN: "private"}, only_missing=True), {MAIN})
        self.assertEqual(known_holds(root, [MAIN]), {MAIN})
        self.assertFalse(write_channel_kinds(root, {MAIN: "private"}))
        self.assertFalse(known_holds(root, [MAIN]))
        self.assertFalse(setup_check_warnings._slack_channel_warnings(cfg, home=home))

    async def test_unreadable_initial_snapshot_cannot_authorize_releasing_an_existing_hold(self):
        self.hold()
        private = {"ok": True, "channel": {"is_private": True}}
        self.client.conversations_info.side_effect = [private, private]
        with patch.object(channel_kind, "hold_versions", side_effect=OSError):
            self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "external_shared"})
        self.assertEqual(known_holds(self.root, [MAIN]), {MAIN})
        self.assertEqual(await classify_channels(self.client, self.root, [MAIN]), {MAIN: "private"})
        self.assertFalse(known_holds(self.root, [MAIN]))

    async def test_summary_hold_precedes_writer_lock_and_snapshot_read(self):
        self.client.chat_postMessage.return_value = {"ok": True, "channel": OTHER, "ts": STAMP}
        for stage in ("_locked", "_read"):
            with self.subTest(stage=stage):
                write_channel_kinds(self.root, {OTHER: "private"})
                self.client.conversations_info.side_effect = [
                    {"ok": True, "channel": {"is_shared": True}}, TimeoutError()]
                original = getattr(channel_kind_store, stage)
                before_lookup = self.client.conversations_info.await_count
                failed = False

                def fail_once(*args, **kwargs):
                    nonlocal failed
                    if not failed and self.client.conversations_info.await_count > before_lookup:
                        failed = True
                        raise OSError
                    return original(*args, **kwargs)

                with patch.object(channel_kind_store, stage, fail_once):
                    kinds = await classify_channels(self.client, self.root, [OTHER])
                self.assertTrue(failed)
                self.assertEqual(kinds, {OTHER: "external_shared"})
                await self._assert_text_held()

    async def test_release_cannot_erase_a_new_share_when_the_next_writer_fails(self):
        self.client.chat_postMessage.return_value = {"ok": True, "channel": OTHER, "ts": STAMP}
        self.client.conversations_info.side_effect = TimeoutError
        with (patch.object(channel_kind_store, "atomic_write", side_effect=OSError),
              self.assertRaises(OSError)):
            write_channel_kinds(self.root, {OTHER: "external_shared"})
        save = channel_kind_store.atomic_write

        def while_releasing(path, raw, **kwargs):
            with (patch.object(channel_kind_store, "_locked", side_effect=OSError),
                  self.assertRaises(OSError)):
                write_channel_kinds(self.root, {OTHER: "external_shared"})
            return save(path, raw, **kwargs)

        with patch.object(channel_kind_store, "atomic_write", while_releasing):
            write_channel_kinds(self.root, {OTHER: "private"})
        await self._assert_text_held()
        self.assertFalse(write_channel_kinds(self.root, {OTHER: "private"}))
        self.assertFalse(known_holds(self.root, [OTHER]))

    async def test_new_hold_remains_visible_while_its_writer_is_waiting(self):
        with (patch.object(channel_kind_store, "atomic_write", side_effect=OSError),
              self.assertRaises(OSError)):
            write_channel_kinds(self.root, {OTHER: "external_shared"})
        waiting, proceed = Event(), Event()
        lock = channel_kind_store._locked
        save = channel_kind_store.atomic_write

        def wait_for_writer(*args, **kwargs):
            waiting.set()
            self.assertTrue(proceed.wait(5))
            return lock(*args, **kwargs)

        def during_release(path, raw, **kwargs):
            with patch.object(channel_kind_store, "_locked", wait_for_writer):
                pending.append(pool.submit(write_channel_kinds, self.root, {OTHER: "external_shared"}))
                self.assertTrue(waiting.wait(5))
            return save(path, raw, **kwargs)

        pending = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with patch.object(channel_kind_store, "atomic_write", during_release):
                    write_channel_kinds(self.root, {OTHER: "private"})
                self.assertEqual(known_holds(self.root, [MAIN, OTHER]), {OTHER})
                await self._assert_text_held()
            finally:
                proceed.set()
            pending[0].result(timeout=5)
        self.assertEqual(known_holds(self.root, [OTHER]), {OTHER})
        self.assertFalse(list((Path(self.root) / "slack_state").glob("*.hold")))

    async def test_reader_cannot_miss_both_markers_during_handoff(self):
        store = channel_kind_store
        with patch.object(store, "atomic_write", side_effect=OSError), self.assertRaises(OSError):
            write_channel_kinds(self.root, {OTHER: "external_shared"})
        snapshot_saved, finish = Event(), Event()
        save, stat, flock = store.atomic_write, store.os.lstat, store.fcntl.flock
        path = store._state_path(self.root)
        incoming = store._marker(path, OTHER)

        def release(path, raw, **kwargs):
            save(path, raw, **kwargs)
            snapshot_saved.set()
            self.assertTrue(finish.wait(5))

        def publish_again():
            # A new observation is visible before the old writer retires
            # its marker. The new writer has not acquired the lock.
            store._mark_shared(path, {OTHER})
            finish.set()
            writer.result(timeout=5)

        def interleave(name, *args, **kwargs):
            try:
                return stat(name, *args, **kwargs)
            except FileNotFoundError:
                if name == incoming and not finish.is_set():
                    publish_again()
                raise

        def read_lock(fd, flags):
            if flags & store.fcntl.LOCK_SH:
                publish_again()
            return flock(fd, flags)

        with patch.object(store, "atomic_write", release), ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(write_channel_kinds, self.root, {OTHER: "private"})
            try:
                self.assertTrue(snapshot_saved.wait(5))
                with patch.object(store.os, "lstat", interleave), patch.object(store.fcntl, "flock", read_lock):
                    during = known_holds(self.root, [MAIN, OTHER])
                if not finish.is_set():
                    publish_again()
            finally:
                finish.set()
        self.assertEqual(during, {OTHER})
        await self._assert_text_held()

    async def test_first_lock_creation_rechecks_only_the_observed_channels(self):
        store = channel_kind_store
        root = str(Path(self.root) / "first")
        with patch.object(store, "_locked", side_effect=OSError), self.assertRaises(OSError):
            write_channel_kinds(root, {MAIN: "external_shared"})
        read = store._read
        first = True

        def create_lock(path):
            nonlocal first
            result = read(path)
            if first:
                first = False
                write_channel_kinds(root, {OTHER: "private", "C_NEXT": "external_shared"})
            return result

        with patch.object(store, "_read", create_lock):
            self.assertEqual(known_holds(root, [MAIN, OTHER, "C_NEXT"]), {MAIN, "C_NEXT"})
        self.assertFalse(first)

    async def test_summary_hold_survives_failed_save_and_text_lookup(self):
        write_channel_kinds(self.root, {MAIN: "private"})
        self.client.conversations_info.side_effect = [
            {"ok": True, "channel": {"is_shared": True}}, TimeoutError()]
        save = channel_kind_store.atomic_write
        saves = []

        def fail_once(path, raw, **kwargs):
            saves.append(path)
            if len(saves) == 1:
                raise OSError
            save(path, raw, **kwargs)

        with patch.object(channel_kind_store, "atomic_write", fail_once):
            await asyncio.wait_for(self.adapter.recover_channel_kinds(lambda: True), 2)
        self.assertEqual(len(saves), 2)
        self.assertFalse(list((Path(self.root) / "slack_state").glob("*.hold")))
        await self._assert_text_held()
        self.assertEqual(self.client.conversations_info.await_count, 3)  # bind, probe, send

    async def _send_text(self, channel):
        from mcs_standalone import config

        settings = {**self.adapter._settings, "channel_id": channel, "patient_bearing": True}
        session = SimpleNamespace(close=AsyncMock())
        with (patch.object(config, "connector_settings", return_value=settings),
              patch.object(config, "load_credentials", return_value={}),
              patch.object(standalone, "_files", return_value=[]),
              patch.object(standalone, "_client", return_value=(self.client, session)),
              patch.object(standalone, "_identity", AsyncMock(return_value=None))):
            return await standalone.send(self.root, "slack:" + channel, {"text": "synthetic"})

    async def _assert_text_held(self):
        self.assertEqual(await self._send_text(OTHER), HELD)
        self.client.chat_postMessage.assert_not_awaited()
        self.assertEqual(known_holds(self.root, [OTHER]), {OTHER})

    async def test_text_observation_during_preparation_sticks_until_safe_rebind(self):
        self.spec["parts"]["footer"] = [{"type": "text", "text": "<@U0OP>"}]
        self.spec["parts"]["mentions"] = "silent"

        async def name(user):
            text = SimpleNamespace(conversations_info=AsyncMock(
                return_value={"ok": True, "channel": {"is_ext_shared": True}}))
            await classify_channels(text, self.root, [MAIN])
            return {}

        self.client.users_info = name
        self.assertEqual(await self.adapter.perform(self.spec), HELD)
        self.client.chat_postMessage.assert_not_awaited()
        write_channel_kinds(self.root, {MAIN: "private"})
        self.assertTrue(self.adapter.channel_hold(MAIN))
        self.assertFalse(self.adapter.channel_hold(OTHER))
        revoke = {**self.spec, "op": "revoke",
                  "delivery": {**self.spec["delivery"], "message_id": STAMP}}
        self.assertEqual((await self.adapter.perform(revoke))["result"], "delivered")
        self.client.conversations_info.side_effect = None
        self.client.conversations_info.return_value = {"ok": True, "channel": {"is_private": True}}
        self.assertTrue(await self.adapter.bind())
        self.assertEqual((await self.adapter.perform(self.spec))["result"], "delivered")
        self.client.chat_postMessage.assert_awaited_once()

    async def test_hold_during_rate_wait_blocks_retry(self):
        limited = RuntimeError()
        limited.response = SimpleNamespace(status_code=429, data={"ok": False, "error": "ratelimited"})
        self.client.chat_postMessage.side_effect = limited

        async def wait(_seconds):
            self.hold()

        with patch.object(wire.asyncio, "sleep", wait):
            self.assertEqual(await self.adapter.perform(self.spec), HELD)
        self.client.chat_postMessage.assert_awaited_once()

    async def test_hold_while_reading_file_prevents_first_upload(self):
        def read(*_args):
            self.hold()
            return b"synthetic"

        part = {"kind": "attachment_part", "name": "sample.txt"}
        with patch.object(delivery_files, "read_verified_attachment", read):
            result = await self.worker._perform_part({"spec": self.spec}, part, {"thread_id": STAMP})
        self.assertEqual(result, HELD)
        self.client.files_upload_v2.assert_not_awaited()

    async def test_hold_after_first_upload_request_keeps_ambiguous_outcome(self):
        calls = []
        hold = self.hold

        class Upload:
            retry_handlers = []

            async def api_call(self, method):
                calls.append(method)
                hold()

            async def _upload_file(self, file):
                calls.append("binary")

            async def files_upload_v2(self, file, **kwargs):
                await self.api_call("files.getUploadURLExternal")
                await self._upload_file(file)
                await self.api_call("files.completeUploadExternal")

        self.adapter._client = Upload()
        part = {"kind": "attachment_part", "name": "sample.txt"}
        with patch.object(delivery_files, "read_verified_attachment", return_value=b"synthetic"):
            result = await self.worker._perform_part({"spec": self.spec}, part, {"thread_id": STAMP})
        self.assertEqual(calls, ["files.getUploadURLExternal"])
        self.assertEqual(result["result"], "unknown")
        self.assertNotEqual(result.get("error_code"), "channel_external_shared")
        self.assertFalse(self.worker._part_result_resumable(self.spec, part, result))

    async def test_text_already_posted_is_not_retried_when_attachment_is_blocked(self):
        from mcs_standalone import config

        async def posted(**kwargs):
            self.hold()
            return {"ok": True, "channel": MAIN, "ts": STAMP}

        self.client.chat_postMessage.side_effect = posted
        self.client.conversations_info.side_effect = None
        self.client.conversations_info.return_value = {"ok": True, "channel": {"is_private": True}}
        session = SimpleNamespace(close=AsyncMock())
        with (patch.object(config, "connector_settings", return_value=self.adapter._settings),
              patch.object(config, "load_credentials", return_value={}),
              patch.object(standalone, "_files", return_value=[("sample.txt", b"synthetic")]),
              patch.object(standalone, "_client", return_value=(self.client, session)),
              patch.object(standalone, "_identity", AsyncMock(return_value=None))):
            result = await standalone.send(self.root, "slack:" + MAIN, {"text": "synthetic"})
        self.assertEqual(result, {"result": "unknown", "message_id": STAMP,
                                  "error_code": "slack_attachment_incomplete"})
        self.client.chat_postMessage.assert_awaited_once()
        self.client.files_upload_v2.assert_not_awaited()
        session.close.assert_awaited_once()

    async def test_retry_checks_hold_after_async_authority_but_permits_deletion(self):
        async def check(_spec):
            self.hold()
            return True

        path = Path(self.dirs["render"]) / (self.spec["delivery_id"] + ".json")
        with patch.object(self.worker, "_send_allowed", check):
            for op in ("create", "update", "revoke"):
                spec = {**self.spec, "op": op}
                path.write_text(json.dumps(spec))
                self.assertEqual(await self.worker._retry_gate(spec)(), op == "revoke")

    async def test_only_the_deletion_is_exempt_from_a_hold(self):
        self.hold()
        revoke = {**self.spec, "op": "revoke",
                  "delivery": {**self.spec["delivery"], "message_id": STAMP}}
        self.assertIsNone(await self.worker._pre_send({"spec": revoke}))
        self.assertEqual((await self.adapter.perform(revoke))["result"], "delivered")
        part = {"kind": "attachment_part", "name": "sample.txt"}
        with patch.object(delivery_files, "read_verified_attachment", return_value=b"synthetic"):
            outcome = await self.worker._perform_part({"spec": revoke}, part, {"thread_id": STAMP})
        self.assertEqual(outcome, HELD)
        self.client.files_upload_v2.assert_not_awaited()

    async def grant(self, worker, *, retry_receipt=False):
        did = self.spec["delivery_id"]
        path = Path(self.dirs["render"]) / (did + ".json")
        path.write_text(json.dumps(self.spec))
        claim = await worker._fresh_claim(str(path), self.spec, 1)
        self.assertIsNotNone(claim)
        grant = {**claim["begin_env"], "granted": True}
        with (patch.object(worker, "_read_begin_result", return_value=grant),
              patch.object(worker, "_send_allowed", AsyncMock(return_value=True))):
            if retry_receipt:
                with (patch.object(delivery.envelopes, "publish_command", side_effect=OSError),
                      self.assertRaises(OSError)):
                    await worker._step_claim(claim)
                self.assertEqual(claim["outcome"], HELD)
                self.assertEqual(claim["phase"], "result")
            await worker._step_claim(claim)
        return claim

    async def held_attempt(self, *, retry_receipt=False):
        async def name(user):
            self.hold()
            return {}

        self.spec["parts"]["footer"] = [{"type": "text", "text": "<@U0OP>"}]
        self.spec["parts"]["mentions"] = "silent"
        self.client.users_info = name
        claim = await self.grant(self.worker, retry_receipt=retry_receipt)
        self.assertEqual(claim["outcome"], HELD)
        self.client.chat_postMessage.assert_not_awaited()
        return journal.scan(self.dirs["state"])[claim["attempt_id"]]

    async def test_held_after_start_resumes_only_after_safe_rebind(self):
        rows = await self.held_attempt()
        self.assertEqual([r["phase"] for r in rows][-3:], ["started", "result", "receipt"])
        await self.check_safe_resume()

    async def test_held_after_receipt_retry_resumes_only_after_safe_rebind(self):
        rows = await self.held_attempt(retry_receipt=True)
        self.assertEqual([r["phase"] for r in rows][-4:], ["started", "result", "result", "receipt"])
        await self.check_safe_resume()

    async def check_safe_resume(self):
        did = self.spec["delivery_id"]
        self.assertNotIn(did, self.worker._spent_deliveries())
        self.worker._scan_specs()
        self.assertIsNone(await self.worker._fresh_claim("unused", self.spec, 1))
        replacement = self.new_worker()
        await replacement.reload_reconcile()
        self.assertFalse(replacement._reg.is_dead(did))
        self.client.conversations_info.side_effect = None
        self.client.conversations_info.return_value = {"ok": True, "channel": {"is_private": True}}
        self.assertTrue(await self.adapter.bind())
        self.assertEqual((await self.grant(replacement))["outcome"]["result"], "delivered")
        self.assertIn(did, replacement._spent_deliveries())
        self.client.chat_postMessage.assert_awaited_once()

    async def test_only_an_unambiguous_matching_slack_attempt_can_resume(self):
        from adapters.discord.delivery import DeliveryWorker as Discord
        from adapters.lineworks.delivery import DeliveryWorker as LineWorks

        rows = await self.held_attempt()
        claimed, begin, granted, started, result, receipt = rows
        did = self.spec["delivery_id"]
        self.assertTrue(self.worker._resumable_attempt(rows[:-1]))  # receipt publication pending
        repeated = {**begin, "receipt_envelope": {**begin["receipt_envelope"], "command_id": "fresh"}}
        self.assertTrue(self.worker._resumable_attempt([claimed, begin, repeated, granted, started, result]))
        self.assertTrue(self.worker._resumable_attempt([claimed, begin, granted, result, receipt]))
        self.assertTrue(self.worker._resumable_attempt([*rows[:-1], dict(result), receipt]))
        for cls in (Discord, LineWorks):
            other = object.__new__(cls)
            other._jview = self.worker._jview
            self.assertIn(did, other._spent_deliveries())
        foreign = {**begin, "begin_envelope": {**begin["begin_envelope"], "transport": "lineworks"}}
        for name, bad in {
            "no_begin": rows[2:],
            "no_grant": [begin, started, result],
            "no_result": rows[:-2],
            "foreign": [foreign, granted, started, result],
            "later_start": [*rows, started],
            "ambiguous": [*rows[:-2], {**result, "result": "unknown"}],
            "conflict": [*rows, {**result, "result": "delivered"}],
            "different_refusal": [*rows[:-1], {**result, "error_code": "other"}, receipt],
            "unknown_first": [*rows[:-2], {**result, "result": "unknown"}, result, receipt],
            "later_start_then_held": [*rows[:-1], dict(started), result, receipt],
            "later_id": [*rows[:-1], {**result, "message_id": STAMP}, receipt],
            "unknown_receipt": [*rows[:-1], {**receipt, "result": "unknown"}],
            "other_worker": [*rows[:-2], {**result, "worker_id": "other"}],
            "other_delivery": [*rows[:-2], {**result, "delivery_id": "other"}],
            "other_attempt": [*rows[:-2], {**result, "attempt_id": "other"}],
            "bad_order": [*rows[:-2], {**result, "ts": started["ts"] - 1}],
            "invalid_time": [*rows[:-2], {**result, "ts": float("nan")}],
            "other_part": [*rows[:-2], {**result, "part_id": "thread"}],
            "message_id": [*rows[:-2], {**result, "message_id": STAMP}],
        }.items():
            with self.subTest(name=name):
                self.assertFalse(self.worker._resumable_attempt(bad))
                with patch.object(self.worker._jview, "refresh", return_value={"attempt": bad}):
                    self.assertIn(did, self.worker._spent_deliveries())
