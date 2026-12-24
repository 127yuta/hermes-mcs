"""合成の在宅台帳。薬品辞書を使う試験だけが、合成した辞書の設定を明示する。"""
from contextlib import closing

import pytest

import homecare_testkit


@pytest.fixture(autouse=True)
def _synthetic_homecare_config(monkeypatch):
    import mcs_util
    # Prescription writes also look up the approved product and unit. Tests with a
    # specific catalog install their own stub after this default.
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})


@pytest.fixture
def db(tmp_path):
    """Give each test a separate, migrated core and pharmacy ledger."""
    with closing(homecare_testkit.connect(tmp_path / "homecare.db")) as connection:
        yield connection
