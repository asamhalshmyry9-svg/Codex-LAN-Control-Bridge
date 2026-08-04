from __future__ import annotations

import asyncio
import ctypes
import os
from pathlib import Path

import pytest

from codex_lan_bridge import shell


class _FakeStream:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, _size: int) -> bytes:
        data, self.data = self.data, b""
        return data


class _FakeProcess:
    pid = 123
    returncode = 0
    stdout = _FakeStream(b"ok")
    stderr = _FakeStream(b"")

    async def wait(self) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = -1


class _FakeJob:
    def __init__(self, **_kwargs) -> None:
        self.handle = 1

    def assign(self, _pid: int) -> None:
        return None

    def active_processes(self) -> int:
        return 0

    def terminate(self) -> None:
        return None

    def close(self) -> None:
        self.handle = None


def _process_is_alive(pid: int) -> bool:
    if os.name != "nt":
        return False
    synchronize = 0x00100000
    handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, int(pid))
    if not handle:
        return False
    try:
        result = ctypes.windll.kernel32.WaitForSingleObject(handle, 0)
        return result == 0x00000102
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


async def _wait_for_file(path: Path, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not path.exists():
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(path)
        await asyncio.sleep(0.02)


async def _wait_for_process_exit(pid: int, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while _process_is_alive(pid):
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"Process still alive: {pid}")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_run_powershell_uses_managed_hidden_process(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProcess()

    monkeypatch.setattr(shell.os, "name", "nt")
    monkeypatch.setattr(shell.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(shell.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(shell.shutil, "which", lambda name: "powershell.exe")
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(shell, "_WindowsJob", _FakeJob)
    monkeypatch.setattr(shell.tempfile, "gettempdir", lambda: str(tmp_path))

    result = await shell.run_powershell("Write-Output ok")

    assert result["stdout"] == "ok"
    assert result["cleanup"]["verified"] is True
    assert captured["kwargs"]["creationflags"] == 0x08000200
    assert "-EncodedCommand" in captured["args"]


@pytest.mark.asyncio
async def test_user_session_launch_is_detached_and_not_job_managed(monkeypatch) -> None:
    monkeypatch.setattr(
        shell,
        "start_user_powershell",
        lambda **kwargs: {
            "launcher_pid": 456,
            "session_id": 3,
            "detached": True,
            "interactive_desktop": True,
        },
    )

    manager = shell.ShellExecutionManager()
    started = await manager.start(
        {"command": "Start-Process CodexLanBridge.exe", "user_session": True, "timeout_sec": 10}
    )
    assert started["state"] in {"running", "completed"}
    result = await manager.wait(started["execution_id"])

    assert result["exit_code"] == 0
    assert result["detached"] is True
    assert result["interactive_desktop"] is True
    assert result["launcher_pid"] == 456
    assert result["cleanup"]["method"] == "CreateProcessAsUserW"


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_timeout_kills_child_process_tree(tmp_path) -> None:
    child_pid_path = tmp_path / "child.pid"
    script = f"""
$child = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-NonInteractive','-Command','Start-Sleep -Seconds 60') -WindowStyle Hidden -PassThru
Set-Content -LiteralPath '{child_pid_path}' -Value $child.Id
Start-Sleep -Seconds 60
"""

    result = await shell.run_powershell(script, timeout_sec=2, memory_limit_mb=256)

    await _wait_for_file(child_pid_path)
    child_pid = int(child_pid_path.read_text(encoding="ascii").strip())
    assert result["timed_out"] is True
    assert result["cleanup"]["verified"] is True
    assert result["cleanup"]["active_processes"] == 0
    await _wait_for_process_exit(child_pid)
    assert not _process_is_alive(child_pid)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_parent_exit_kills_lingering_child(tmp_path) -> None:
    child_pid_path = tmp_path / "lingering.pid"
    script = f"""
$child = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-NonInteractive','-Command','Start-Sleep -Seconds 60') -WindowStyle Hidden -PassThru
Set-Content -LiteralPath '{child_pid_path}' -Value $child.Id
"""

    result = await shell.run_powershell(script, timeout_sec=10, memory_limit_mb=256)

    await _wait_for_file(child_pid_path)
    child_pid = int(child_pid_path.read_text(encoding="ascii").strip())
    assert result["timed_out"] is False
    assert result["cleanup"]["verified"] is True
    assert result["cleanup"]["reason"] == "parent_exit"
    await _wait_for_process_exit(child_pid)
    assert not _process_is_alive(child_pid)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_execution_manager_cancel_kills_job() -> None:
    manager = shell.ShellExecutionManager()
    started = await manager.start({"command": "Start-Sleep -Seconds 60", "timeout_sec": 60})
    execution_id = started["execution_id"]

    for _ in range(100):
        status = manager.status(execution_id)
        if status["root_pid"]:
            break
        await asyncio.sleep(0.02)

    cancelled = await manager.cancel(execution_id)

    assert cancelled["state"] == "cancelled"
    assert cancelled["result"]["cancelled"] is True
    assert cancelled["result"]["cleanup"]["verified"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_immediate_cancel_cannot_escape_job_assignment() -> None:
    manager = shell.ShellExecutionManager()
    started = await manager.start({"command": "Start-Sleep -Seconds 60", "timeout_sec": 60})

    cancelled = await manager.cancel(started["execution_id"])

    assert cancelled["state"] == "cancelled"
    assert cancelled["root_pid"]
    assert cancelled["result"]["cleanup"]["verified"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_output_is_bounded_and_drained() -> None:
    result = await shell.run_powershell(
        "[Console]::Out.Write('x' * 65536)",
        timeout_sec=10,
        output_limit_bytes=1024,
    )

    assert len(result["stdout"].encode()) == 1024
    assert result["stdout_truncated"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object integration test")
@pytest.mark.asyncio
async def test_job_memory_limit_rejects_large_allocation() -> None:
    result = await shell.run_powershell(
        "$buffer = [byte[]]::new(268435456); Write-Output 'allocation-succeeded'",
        timeout_sec=15,
        memory_limit_mb=128,
    )

    assert "allocation-succeeded" not in result["stdout"]
    assert result["exit_code"] != 0
    assert result["cleanup"]["verified"] is True
