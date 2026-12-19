"""Supervised worker lifecycle — one Supervisor per live Bot instance.

Registration happens per ``register_platform_handler`` call (i.e. per
connect / fresh Bot). The supervisor owns the scope lock, the reconcile
pass, and the ~2s poll loop; ``ctx.spawn_task`` supervises the task so
plugin unload cancels it — the delivery lock is only released after the
task actually finishes, never on the unload signal itself.

Adapter rebuilds (fatal transport error → host discards the adapter and
connects a fresh one) re-run the factory on a NEW Bot while the old
supervisor may still be alive. Two guards keep the interaction surface
recoverable: the running loop exits once ``bot.is_closed()`` (releasing
the scope lock), and a successor waits ``LOCK_WAIT_S`` for that release
— and past it while that closed predecessor is still settling (a start-up
backoff or a long tick) — before declaring the scope unavailable, so a
rebuilt adapter regains its listener without a process restart. A
closed client also stops new sends at once: they would fail before
HTTP yet be journaled as unknown.
"""
from __future__ import annotations

import weakref
from typing import Any

from adapters.common import paths, registry
from adapters.common.worker import POLL_S, DeliverySupervisor, hook_unload
from . import actions, delivery
from contextlib import suppress

# Takeover window for the scope lock after a bot rebuild: the host
# disconnects a fatally-failed adapter (client.close()) BEFORE the
# replacement adapter connects, so the previous supervisor releases the
# lock within one poll of close; this bound covers that handoff without
# letting a foreign owner be raced.
LOCK_WAIT_S = POLL_S * 5

# scope key -> newest supervisor in this process
_LIVE: dict = {}
# host -> scope keys whose unload hook it already holds. Hosts keep their
# unload callbacks until they close, so one hook per host and scope stops the
# newest supervisor instead of pinning every superseded one; weak keys let a
# closed, dropped host go.
_HOOKED = weakref.WeakKeyDictionary()


def _hook_unload(ctx, key) -> None:
    # module globals are read at call time so a test may swap _HOOKED
    hook_unload(ctx, key, _LIVE, _HOOKED)


def _bot_closed(bot: Any) -> bool:
    """True when the bound discord.py client was closed — the adapter is
    gone for good (fatal rebuild), so this supervisor must yield the
    scope lock to the successor wired on the new client."""
    is_closed = getattr(bot, "is_closed", None)
    try:
        return bool(is_closed()) if callable(is_closed) else False
    except Exception:
        return False


class Supervisor(DeliverySupervisor):
    def __init__(self, *, ctx: Any, bot: Any,
                 settings: dict, log) -> None:
        super().__init__(ctx=ctx, settings=settings, log=log, ensure_dirs=paths.ensure_dirs)
        self._bot = bot
        self._worker = delivery.DeliveryWorker(
            bot=bot, settings=settings,
            root=self._root, reg=self._reg,
            worker_id=self._worker_id, log=log)
        self._worker.send_admitted = lambda: not _bot_closed(bot) and self._send_allowed()
        self._actions = actions.Actions(
            bot=bot, settings=settings, root=self._root,
            reg=self._reg, log=log,
            native_admission=getattr(ctx, "native_admission", None))

    def start(self) -> bool:
        """Register the interaction listener on THIS Bot and spawn the
        supervised poll loop. Returns False when startup deterministically
        failed (visible stopped state, no silent retry)."""
        key = registry.scope_key(self._settings)
        previous = _LIVE.get(key)
        if previous is not None and previous is not self:
            # weak: a superseded supervisor must not outlive its own task
            self._previous = weakref.ref(previous)
        self._task = self._ctx.spawn_task(
            self._run(), name=f"mcs-discord:{self._worker_id}")
        # spawn_task returns the asyncio.Task; task is None or done()
        # means it never started — is_running() is not the contract
        if self._task is None or self._task.done():
            self._stop_listener()
            self._log("worker_start_failed")
            return False
        _LIVE[key] = self
        _hook_unload(self._ctx, key)
        return True

    def _stop_listener(self) -> None:
        with suppress(Exception):
            self._bot.remove_listener(
                self._actions.on_interaction, "on_interaction")

    def _start_listener(self) -> None:
        self._bot.add_listener(self._actions.on_interaction, "on_interaction")

    def _disconnect_reason(self) -> str | None:
        return "bot_closed" if _bot_closed(self._bot) else None

    def _predecessor_leaving(self) -> bool:
        """An in-process predecessor whose bot closed (or that was unloaded)
        and whose task still runs — it is about to release the lock."""
        previous = self._previous() if self._previous is not None else None
        task = getattr(previous, "_task", None)
        return (previous is not None and task is not None and not task.done()
                and (previous._stopping or _bot_closed(previous._bot)))

    async def _run(self) -> None:
        await self._serve(_LIVE, LOCK_WAIT_S, POLL_S)
