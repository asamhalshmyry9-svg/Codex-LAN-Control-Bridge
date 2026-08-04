from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError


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
    assert (tmp_path / "config" / "profiles.json").exists()


def test_help_lists_log_and_sync_commands() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)

    assert result.returncode == 0
    assert "ps-file" in result.stdout
    assert "grep" in result.stdout
    assert "sync-dir" in result.stdout
    assert "ps-status" in result.stdout
    assert "ps-cancel" in result.stdout
    user_session_help = subprocess.run(
        [sys.executable, str(SCRIPT), "ps", "--help"], capture_output=True, text=True, check=False
    )
    assert "--user-session" in user_session_help.stdout
    assert "self-update" not in result.stdout


def test_old_target_falls_back_only_for_unsupported_managed_shell(monkeypatch, capsys) -> None:
    module = _load_module()
    calls: list[tuple[str, dict]] = []

    def fake_post(_config, _target, suffix, payload, **_kwargs):
        calls.append((suffix, payload))
        if suffix == "shell/start":
            body = "RuntimeError: 不支持的操作：shell.start".encode("utf-8")
            raise HTTPError("http://bridge", 422, "unsupported", {}, io.BytesIO(body))
        return {"exit_code": 0, "stdout": "legacy", "timed_out": False}

    monkeypatch.setattr(module, "_api_post", fake_post)
    result = module._run_managed_shell(
        {"api_url": "http://bridge", "token": "token"},
        "old-target",
        {"script_b64": module._utf16_b64("Write-Output legacy")},
        timeout=10,
        legacy_command=module._encoded_powershell_invocation("Write-Output legacy"),
    )

    assert result["stdout"] == "legacy"
    assert [suffix for suffix, _payload in calls] == ["shell/start", "shell"]
    assert "script_b64" not in calls[-1][1]
    assert "cannot report status or cancel safely" in capsys.readouterr().err


def test_user_session_requires_capability_and_never_uses_legacy_fallback(monkeypatch) -> None:
    module = _load_module()
    monkeypatch.setattr(
        module,
        "_request_json",
        lambda *_args, **_kwargs: {
            "targets": [{"client_id": "target-1", "capabilities": ["shell_jobs_v1"]}]
        },
    )
    try:
        module._run_managed_shell(
            {"api_url": "http://bridge", "token": "token"},
            "target-1",
            {"command": "Start-Process CodexLanBridge.exe", "user_session": True},
            timeout=10,
        )
    except RuntimeError as exc:
        assert "user_session_start_v1" in str(exc)
    else:
        raise AssertionError("unsupported user-session target must be rejected")
