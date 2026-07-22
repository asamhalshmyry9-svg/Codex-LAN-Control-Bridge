from __future__ import annotations

import pytest

from codex_lan_bridge import shell


class _FakeProcess:
    returncode = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        return b"ok", b""

    def kill(self) -> None:
        return None


@pytest.mark.asyncio
async def test_run_powershell_uses_create_no_window_on_windows(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProcess()

    monkeypatch.setattr(shell.os, "name", "nt")
    monkeypatch.setattr(shell.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(shell.shutil, "which", lambda name: "powershell.exe")
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    result = await shell.run_powershell("Write-Output ok")

    assert result["stdout"] == "ok"
    assert captured["kwargs"]["creationflags"] == 0x08000000
