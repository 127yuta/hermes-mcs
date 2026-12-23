"""Shared setup for tests whose subject is not who may approve an update (see test_update_developers.py)."""
import pytest

import update_developers


@pytest.fixture(autouse=True)
def every_approver_registered(monkeypatch):
    """Treat each actor as a registered developer."""
    monkeypatch.setattr(update_developers, "registration", lambda _cfg, actor, **_kw: {"actor": actor})
