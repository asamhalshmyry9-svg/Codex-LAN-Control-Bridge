from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "gugu-computer-use" / "scripts" / "gugu_computer.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("gugu_computer", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_help_lists_desktop_and_availability_commands() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "screenshot" in result.stdout
    assert "availability" in result.stdout
    assert "batch" in result.stdout


def test_env_config_uses_lan_bridge(monkeypatch) -> None:
    module = _load_module()
    monkeypatch.setenv("CODEX_LAN_BRIDGE_URL", "http://127.0.0.1:8876")
    monkeypatch.setenv("CODEX_LAN_BRIDGE_TOKEN", "token")
    assert module._load_config() == {"api_url": "http://127.0.0.1:8876", "token": "token"}
