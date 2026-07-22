from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from argparse import Namespace
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "codex-lan-bridge" / "scripts" / "bridge_client.py"


def test_skill_client_help_runs() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert "targets" in result.stdout


def test_skill_client_loads_env_config(monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("bridge_client", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.setenv("CODEX_LAN_BRIDGE_URL", "http://127.0.0.1:8766")
    monkeypatch.setenv("CODEX_LAN_BRIDGE_TOKEN", "token")

    assert module._load_config() == {"api_url": "http://127.0.0.1:8766", "token": "token"}


def _load_module():
    spec = importlib.util.spec_from_file_location("bridge_client", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_encoded_powershell_invocation_hides_raw_script() -> None:
    module = _load_module()
    script = "$x = 'hello' | ForEach-Object { $_ }"
    command = module._encoded_powershell_invocation(script)

    assert "-EncodedCommand" in command
    assert "-WindowStyle Hidden" in command
    assert script not in command


def test_text_truncation_reports_metadata() -> None:
    module = _load_module()
    text, meta = module._truncate_text("a\nb\nc\nd\n", max_bytes=100, max_lines=2)

    assert text == "c\nd\n"
    assert meta["truncated"] is True
    assert meta["original_lines"] == 4


def test_profile_set_works_without_bridge_config(tmp_path, monkeypatch, capsys) -> None:
    module = _load_module()
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.delenv("CODEX_LAN_BRIDGE_URL", raising=False)
    monkeypatch.delenv("CODEX_LAN_BRIDGE_TOKEN", raising=False)

    code = module.main(
        [
            "profile",
            "set",
            "starsector-client",
            "--target",
            "target-1",
            "--root",
            "D:\\Starsector",
            "--log",
            "starsector-core\\starsector.log",
            "--mod",
            "mods\\CampaignCoopCombat",
        ]
    )

    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["profile"]["target"] == "target-1"
    assert (tmp_path / "CodexLanBridge" / "profiles.json").exists()


def test_help_lists_log_and_sync_commands() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert "ps-file" in result.stdout
    assert "grep" in result.stdout
    assert "sync-dir" in result.stdout
    assert "self-update" in result.stdout


def test_self_update_launcher_runs_hidden() -> None:
    module = _load_module()
    script = module._remote_launcher_script(
        Namespace(
            url="http://192.168.1.2:8769/CodexLanBridge.zip",
            install_dir="D:\\Codex控制桥\\CodexLanBridge",
            sha256="abc123",
            backup_dir="",
            keep_backup=False,
            no_start=False,
            delay_seconds=3,
        )
    )

    assert "Start-Process -FilePath 'powershell.exe'" in script
    assert "-WindowStyle Hidden" in script
    assert "-RedirectStandardError" in script
    assert "CodexLanBridge.exe" in script
    assert "abc123" in script
    assert "-InstallDirB64" in script
    assert "D:\\Codex控制桥\\CodexLanBridge" not in script
