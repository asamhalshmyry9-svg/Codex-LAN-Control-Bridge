from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_LAN_BRIDGE_CONFIG_DIR", str(tmp_path / "config"))
    yield
