"""Supervise the Slack sender with the existing durable card worker.

The Hermes Slack adapter rebuilds its native ``AsyncApp`` on an
in-process reconnect and re-runs the handler factory on the new app,
while the previous supervisor is still alive and holds the scope lock.
The newest supervisor for a scope therefore asks its in-process
predecessor to stop and waits for the lock: ``LOCK_WAIT_S`` for any
owner, and past it while that stopped predecessor is still settling (a
start-up backoff or a long tick), so the rebuilt app regains its MCS
handlers without a process restart (the Discord supervisor does the same
via ``bot.is_closed()``).
"""
from __future__ import annotations

import weakref

from adapters.common import registry
from adapters.common.worker import POLL_S, DeliverySupervisor, hook_unload

from . import paths
from .actions import Actions
from .delivery import DeliveryWorker, SlackCardAdapter

# Handoff window: the predecessor stops between sends (every send
# re-checks the stop flag), then releases the lock when its tick ends.
LOCK_WAIT_S = POLL_S * 15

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


class Supervisor(DeliverySupervisor):
    def __init__(self, *, ctx, app, adapter, settings, log):
        super().__init__(ctx=ctx, settings=settings, log=log, ensure_dirs=paths.ensure_dirs)
        self._sender = SlackCardAdapter(
            app, native_adapter=adapter, team_id=settings["team_id"],
            application_id=settings["application_id"],
            channel_id=settings["channel_id"], profile=settings["profile"],
            root=self._root, settings=settings)
        self._worker = DeliveryWorker(
            sender=self._sender, settings=settings, root=self._root,
            reg=self._reg, worker_id=self._worker_id, log=log)
        if self._delivery is not None:
            self._worker.send_admitted = self._send_allowed
        self._actions = Actions(
            app=app, settings=settings, dirs=self._dirs,
            reg=self._reg, sender=self._sender, log=log,
            native_admission=getattr(ctx, "native_admission", None))

    def start(self):
        key = registry.scope_key(self._settings)
        previous = _LIVE.get(key)
        _LIVE[key] = self
        if previous is not None and previous is not self:
            previous.unload()          # superseded by a rebuilt app
            # weak: a superseded supervisor must not outlive its own task
            self._previous = weakref.ref(previous)
        self._task = self._ctx.spawn_task(
            self._run(), name=f"mcs-slack:{self._worker_id}")
        if self._task is None or self._task.done():
            if _LIVE.get(key) is self:
                del _LIVE[key]
            self._log("worker_start_failed")
            return False
        _hook_unload(self._ctx, key)
        return True

    async def _bind(self) -> bool:
        if await self._sender.bind():
            return True
        self._log("workspace_bind_failed")
        return False

    def _start_listener(self) -> None:
        self._actions.register()

    def _stop_listener(self) -> None:
        self._actions.unload()

    def _predecessor_leaving(self) -> bool:
        previous = self._previous() if self._previous is not None else None
        task = getattr(previous, "_task", None)
        return (previous is not None and previous._stopping
                and task is not None and not task.done())

    async def _run(self) -> None:
        await self._serve(_LIVE, LOCK_WAIT_S, POLL_S)
