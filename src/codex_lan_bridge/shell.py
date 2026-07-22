from __future__ import annotations

import asyncio
import locale
import os
import shutil
import subprocess
import time
from typing import Any

from .constants import DEFAULT_COMMAND_TIMEOUT_SEC


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", locale.getpreferredencoding(False), "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


async def run_powershell(
    command: str,
    *,
    cwd: str | None = None,
    timeout_sec: int | float = DEFAULT_COMMAND_TIMEOUT_SEC,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not command:
        raise ValueError("PowerShell command must not be empty.")
    executable = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or "powershell.exe"
    merged_env = os.environ.copy()
    if env:
        merged_env.update({str(key): str(value) for key, value in env.items()})
    started = time.perf_counter()
    creationflags = 0
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW
    process_kwargs: dict[str, Any] = {}
    if creationflags:
        process_kwargs["creationflags"] = creationflags
    process = await asyncio.create_subprocess_exec(
        executable,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        command,
        cwd=cwd,
        env=merged_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **process_kwargs,
    )
    timed_out = False
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=float(timeout_sec))
    except asyncio.TimeoutError:
        timed_out = True
        process.kill()
        stdout, stderr = await process.communicate()
    duration_ms = int((time.perf_counter() - started) * 1000)
    return {
        "exit_code": -1 if timed_out else process.returncode,
        "timed_out": timed_out,
        "stdout": _decode(stdout),
        "stderr": _decode(stderr),
        "duration_ms": duration_ms,
    }
