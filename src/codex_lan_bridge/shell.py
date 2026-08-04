from __future__ import annotations

import asyncio
import base64
import ctypes
import locale
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .constants import DEFAULT_COMMAND_TIMEOUT_SEC
from .user_session import start_user_powershell


DEFAULT_JOB_MEMORY_LIMIT_MB = 2048
DEFAULT_JOB_PROCESS_LIMIT = 64
DEFAULT_OUTPUT_LIMIT_BYTES = 16 * 1024 * 1024
JOB_CLEANUP_TIMEOUT_SEC = 5.0
EXECUTION_RETENTION_SEC = 3600.0
MAX_EXECUTION_RECORDS = 256


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", locale.getpreferredencoding(False), "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _decode_script_b64(value: str) -> str:
    try:
        return base64.b64decode(value, validate=True).decode("utf-16le")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("script_b64 must be valid UTF-16LE base64.") from exc


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _gated_wrapper(source: str, gate_path: str) -> str:
    encoded = base64.b64encode(source.encode("utf-16le")).decode("ascii")
    return f"""
$ErrorActionPreference = 'Stop'
$gate = {_ps_quote(gate_path)}
$deadline = [DateTime]::UtcNow.AddSeconds(60)
while (-not [IO.File]::Exists($gate)) {{
  if ([DateTime]::UtcNow -ge $deadline) {{ throw 'Bridge execution gate timed out.' }}
  Start-Sleep -Milliseconds 10
}}
$source = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{encoded}'))
& ([ScriptBlock]::Create($source))
"""


if os.name == "nt":
    from ctypes import wintypes

    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS = 1
    PROCESS_TERMINATE = 0x0001
    PROCESS_SET_QUOTA = 0x0100

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _BasicAccountingInformation(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


class _WindowsJob:
    def __init__(self, *, memory_limit_mb: int, process_limit: int) -> None:
        if os.name != "nt":
            raise OSError("Windows Job Objects are only available on Windows.")
        handle = _kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle
        info = _ExtendedLimitInformation()
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        if memory_limit_mb > 0:
            flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
            info.JobMemoryLimit = int(memory_limit_mb) * 1024 * 1024
        if process_limit > 0:
            flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            info.BasicLimitInformation.ActiveProcessLimit = int(process_limit)
        info.BasicLimitInformation.LimitFlags = flags
        if not _kernel32.SetInformationJobObject(
            self.handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, pid: int) -> None:
        process_handle = _kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, int(pid))
        if not process_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not _kernel32.AssignProcessToJobObject(self.handle, process_handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _kernel32.CloseHandle(process_handle)

    def active_processes(self) -> int:
        if not self.handle:
            return 0
        info = _BasicAccountingInformation()
        if not _kernel32.QueryInformationJobObject(
            self.handle,
            JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(info.ActiveProcesses)

    def terminate(self) -> None:
        if self.handle and not _kernel32.TerminateJobObject(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = None


async def _read_limited(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    captured = 0
    truncated = False
    while True:
        chunk = await stream.read(64 * 1024)
        if not chunk:
            break
        remaining = max(0, limit - captured)
        if remaining:
            keep = chunk[:remaining]
            chunks.append(keep)
            captured += len(keep)
        if len(chunk) > remaining:
            truncated = True
    return b"".join(chunks), truncated


async def _taskkill_tree(pid: int) -> str | None:
    if os.name != "nt":
        return None
    try:
        process = await asyncio.create_subprocess_exec(
            "taskkill.exe",
            "/PID",
            str(pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=JOB_CLEANUP_TIMEOUT_SEC)
        if process.returncode not in (0, 128):
            return _decode(stderr).strip() or f"taskkill exited with {process.returncode}"
    except Exception as exc:  # pragma: no cover - final Windows fallback
        return str(exc)
    return None


async def _terminate_tree(
    process: asyncio.subprocess.Process,
    job: _WindowsJob | None,
    *,
    reason: str,
) -> dict[str, Any]:
    errors: list[str] = []
    method = "process"
    if job is not None:
        method = "job"
        try:
            job.terminate()
        except Exception as exc:
            errors.append(f"TerminateJobObject: {exc}")
            fallback = await _taskkill_tree(process.pid)
            if fallback:
                errors.append(f"taskkill: {fallback}")
            else:
                method = "job+taskkill"
    else:
        fallback = await _taskkill_tree(process.pid)
        if fallback:
            errors.append(f"taskkill: {fallback}")
        else:
            method = "taskkill"
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + JOB_CLEANUP_TIMEOUT_SEC
    active = 0
    while time.monotonic() < deadline:
        if job is not None:
            try:
                active = job.active_processes()
            except Exception as exc:
                errors.append(f"QueryInformationJobObject: {exc}")
                active = -1
                break
        elif process.returncode is None:
            active = 1
        else:
            active = 0
        if active == 0:
            break
        await asyncio.sleep(0.02)
    return {
        "reason": reason,
        "method": method,
        "verified": active == 0,
        "active_processes": active,
        "errors": errors,
    }


async def run_powershell(
    command: str | None = None,
    *,
    script_b64: str | None = None,
    cwd: str | None = None,
    timeout_sec: int | float = DEFAULT_COMMAND_TIMEOUT_SEC,
    env: dict[str, str] | None = None,
    memory_limit_mb: int = DEFAULT_JOB_MEMORY_LIMIT_MB,
    process_limit: int = DEFAULT_JOB_PROCESS_LIMIT,
    output_limit_bytes: int = DEFAULT_OUTPUT_LIMIT_BYTES,
    started_callback: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    if script_b64:
        source = _decode_script_b64(script_b64)
    elif command:
        source = str(command)
    else:
        raise ValueError("PowerShell command or script_b64 must not be empty.")
    if not 0 < float(timeout_sec) <= 86_400:
        raise ValueError("timeout_sec must be between 0 and 86400 seconds.")
    if not 64 <= int(memory_limit_mb) <= 32_768:
        raise ValueError("memory_limit_mb must be between 64 and 32768.")
    if not 1 <= int(process_limit) <= 256:
        raise ValueError("process_limit must be between 1 and 256.")
    if not 1024 <= int(output_limit_bytes) <= 64 * 1024 * 1024:
        raise ValueError("output_limit_bytes must be between 1024 and 67108864.")

    executable = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or "powershell.exe"
    merged_env = os.environ.copy()
    if env:
        merged_env.update({str(key): str(value) for key, value in env.items()})
    started = time.perf_counter()
    gate_path = str(Path(tempfile.gettempdir()) / f"codex-lan-bridge-gate-{uuid.uuid4().hex}")
    wrapper = _gated_wrapper(source, gate_path)
    encoded_wrapper = base64.b64encode(wrapper.encode("utf-16le")).decode("ascii")
    creationflags = 0
    if os.name == "nt":
        creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process_kwargs: dict[str, Any] = {}
    if creationflags:
        process_kwargs["creationflags"] = creationflags

    spawn_task = asyncio.create_task(
        asyncio.create_subprocess_exec(
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded_wrapper,
            cwd=cwd,
            env=merged_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **process_kwargs,
        )
    )
    cancelled_before_assignment = False
    try:
        process = await asyncio.shield(spawn_task)
    except asyncio.CancelledError:
        # A process created during cancellation must still enter the Job before
        # cancellation is honored, otherwise it can escape bridge ownership.
        cancelled_before_assignment = True
        process = await spawn_task
    job: _WindowsJob | None = None
    cleanup: dict[str, Any] | None = None
    timed_out = False
    cancelled = False
    stdout_task = asyncio.create_task(_read_limited(process.stdout, int(output_limit_bytes)))
    stderr_task = asyncio.create_task(_read_limited(process.stderr, int(output_limit_bytes)))
    wait_task = asyncio.create_task(process.wait())
    stdout_result: tuple[bytes, bool] = (b"", False)
    stderr_result: tuple[bytes, bool] = (b"", False)
    try:
        if os.name == "nt":
            try:
                job = _WindowsJob(memory_limit_mb=int(memory_limit_mb), process_limit=int(process_limit))
                job.assign(process.pid)
            except Exception:
                cleanup = await _terminate_tree(process, job, reason="job_assignment_failed")
                raise
        if started_callback:
            started_callback(int(process.pid))
        if cancelled_before_assignment:
            cancelled = True
            cleanup = await _terminate_tree(process, job, reason="cancelled")
        else:
            Path(gate_path).touch(exist_ok=False)
            try:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=float(timeout_sec))
            except asyncio.TimeoutError:
                timed_out = True
                cleanup = await _terminate_tree(process, job, reason="timeout")
        if cleanup is None and job is not None:
            active = job.active_processes()
            if active > 0:
                cleanup = await _terminate_tree(process, job, reason="parent_exit")
            else:
                cleanup = {
                    "reason": "completed",
                    "method": "job",
                    "verified": True,
                    "active_processes": 0,
                    "errors": [],
                }
    except asyncio.CancelledError:
        cancelled = True
        cleanup = await _terminate_tree(process, job, reason="cancelled")
    finally:
        Path(gate_path).unlink(missing_ok=True)
        if process.returncode is None:
            if cleanup is None:
                cleanup = await _terminate_tree(process, job, reason="exception")
            try:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=JOB_CLEANUP_TIMEOUT_SEC)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        if job is not None:
            job.close()
        stdout_result, stderr_result = await asyncio.gather(stdout_task, stderr_task)

    stdout, stdout_truncated = stdout_result
    stderr, stderr_truncated = stderr_result
    duration_ms = int((time.perf_counter() - started) * 1000)
    return {
        "exit_code": -1 if timed_out or cancelled else process.returncode,
        "timed_out": timed_out,
        "cancelled": cancelled,
        "root_pid": int(process.pid),
        "stdout": _decode(stdout),
        "stderr": _decode(stderr),
        "stdout_truncated": stdout_truncated,
        "stderr_truncated": stderr_truncated,
        "duration_ms": duration_ms,
        "cleanup": cleanup,
        "limits": {
            "memory_mb": int(memory_limit_mb),
            "processes": int(process_limit),
            "output_bytes": int(output_limit_bytes),
        },
    }


async def run_user_session_powershell(
    command: str | None = None,
    *,
    script_b64: str | None = None,
    cwd: str | None = None,
    timeout_sec: int | float = DEFAULT_COMMAND_TIMEOUT_SEC,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Launch PowerShell in the active user's desktop session and detach it."""
    if script_b64:
        source = _decode_script_b64(script_b64)
    elif command:
        source = str(command)
    else:
        raise ValueError("PowerShell command or script_b64 must not be empty.")
    if not 0 < float(timeout_sec) <= 86_400:
        raise ValueError("timeout_sec must be between 0 and 86400 seconds.")
    if env:
        raise ValueError("user_session does not accept env overrides; set environment in the command.")
    launch = await asyncio.to_thread(start_user_powershell, command=source, cwd=cwd)
    launcher_pid = int(launch["launcher_pid"])
    return {
        "exit_code": 0,
        "timed_out": False,
        "cancelled": False,
        "root_pid": launcher_pid,
        "stdout": "",
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "duration_ms": 0,
        "cleanup": {
            "reason": "detached_user_session",
            "method": "CreateProcessAsUserW",
            "verified": True,
            "active_processes": 0,
            "errors": [],
        },
        "detached": True,
        "interactive_desktop": bool(launch.get("interactive_desktop")),
        "session_id": int(launch.get("session_id", 0)),
        "launcher_pid": launcher_pid,
        "limits": None,
    }


@dataclass
class _Execution:
    execution_id: str
    state: str = "starting"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    root_pid: int | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "root_pid": self.root_pid,
            "result": self.result,
            "error": self.error,
        }


class ShellExecutionManager:
    def __init__(self) -> None:
        self._executions: dict[str, _Execution] = {}

    def _prune(self) -> None:
        now = time.time()
        removable = [
            execution_id
            for execution_id, execution in self._executions.items()
            if execution.finished_at and now - execution.finished_at > EXECUTION_RETENTION_SEC
        ]
        for execution_id in removable:
            self._executions.pop(execution_id, None)
        if len(self._executions) <= MAX_EXECUTION_RECORDS:
            return
        finished = sorted(
            (item for item in self._executions.values() if item.finished_at),
            key=lambda item: item.finished_at or 0,
        )
        for execution in finished[: len(self._executions) - MAX_EXECUTION_RECORDS]:
            self._executions.pop(execution.execution_id, None)

    async def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._prune()
        execution_id = str(payload.get("execution_id") or uuid.uuid4().hex).strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", execution_id):
            raise ValueError("execution_id must contain 1 to 128 letters, digits, dots, underscores, or hyphens.")
        existing = self._executions.get(execution_id)
        if existing is not None:
            return existing.public()
        execution = _Execution(execution_id=execution_id)
        self._executions[execution_id] = execution
        execution.task = asyncio.create_task(self._run(execution, dict(payload)))
        await asyncio.sleep(0)
        return execution.public()

    async def _run(self, execution: _Execution, payload: dict[str, Any]) -> None:
        execution.state = "running"
        execution.started_at = time.time()

        def started(pid: int) -> None:
            execution.root_pid = pid

        try:
            if bool(payload.get("user_session")):
                result = await run_user_session_powershell(
                    str(payload.get("command") or "") or None,
                    script_b64=str(payload.get("script_b64") or "") or None,
                    cwd=payload.get("cwd"),
                    timeout_sec=payload.get("timeout_sec") or DEFAULT_COMMAND_TIMEOUT_SEC,
                    env=payload.get("env"),
                )
                started(int(result["root_pid"]))
            else:
                result = await run_powershell(
                    str(payload.get("command") or "") or None,
                    script_b64=str(payload.get("script_b64") or "") or None,
                    cwd=payload.get("cwd"),
                    timeout_sec=payload.get("timeout_sec") or DEFAULT_COMMAND_TIMEOUT_SEC,
                    env=payload.get("env"),
                    memory_limit_mb=int(payload.get("memory_limit_mb") or DEFAULT_JOB_MEMORY_LIMIT_MB),
                    process_limit=int(payload.get("process_limit") or DEFAULT_JOB_PROCESS_LIMIT),
                    output_limit_bytes=int(payload.get("output_limit_bytes") or DEFAULT_OUTPUT_LIMIT_BYTES),
                    started_callback=started,
                )
            execution.result = result
            execution.root_pid = result.get("root_pid")
            if result.get("cleanup") and not result["cleanup"].get("verified"):
                execution.state = "cleanup_failed"
            elif result.get("timed_out"):
                execution.state = "timed_out"
            elif result.get("cancelled"):
                execution.state = "cancelled"
            else:
                execution.state = "completed"
        except asyncio.CancelledError:
            execution.state = "cancelled"
            execution.result = {
                "exit_code": -1,
                "timed_out": False,
                "cancelled": True,
                "root_pid": execution.root_pid,
            }
        except Exception as exc:
            execution.state = "failed"
            execution.error = f"{exc.__class__.__name__}: {exc}"
        finally:
            execution.finished_at = time.time()

    def status(self, execution_id: str) -> dict[str, Any]:
        self._prune()
        execution = self._executions.get(str(execution_id))
        if execution is None:
            raise KeyError(f"Unknown shell execution: {execution_id}")
        return execution.public()

    async def cancel(self, execution_id: str) -> dict[str, Any]:
        execution = self._executions.get(str(execution_id))
        if execution is None:
            raise KeyError(f"Unknown shell execution: {execution_id}")
        if execution.task is not None and not execution.task.done():
            execution.task.cancel()
            try:
                await execution.task
            except asyncio.CancelledError:
                pass
        return execution.public()

    async def wait(self, execution_id: str) -> dict[str, Any]:
        execution = self._executions.get(str(execution_id))
        if execution is None:
            raise KeyError(f"Unknown shell execution: {execution_id}")
        if execution.task is not None:
            await execution.task
        if execution.state == "failed":
            raise RuntimeError(execution.error or "Shell execution failed.")
        return execution.result or {
            "exit_code": -1,
            "timed_out": False,
            "cancelled": execution.state == "cancelled",
            "root_pid": execution.root_pid,
        }

    async def stop(self) -> None:
        running = [item for item in self._executions.values() if item.task and not item.task.done()]
        for execution in running:
            execution.task.cancel()
        if running:
            await asyncio.gather(*(item.task for item in running if item.task), return_exceptions=True)
