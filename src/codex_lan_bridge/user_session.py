from __future__ import annotations

import base64
import ctypes
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


if os.name == "nt":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    _userenv = ctypes.WinDLL("userenv", use_last_error=True)

    _TOKEN_QUERY = 0x0008
    _TOKEN_DUPLICATE = 0x0002
    _TOKEN_ASSIGN_PRIMARY = 0x0001
    _MAXIMUM_ALLOWED = 0x02000000
    _SECURITY_IMPERSONATION = 2
    _TOKEN_PRIMARY = 1
    _CREATE_NEW_PROCESS_GROUP = 0x00000200
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _CREATE_NO_WINDOW = 0x08000000
    _STARTF_USESHOWWINDOW = 0x00000001
    _SW_HIDE = 0

    class _StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", wintypes.LPBYTE),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    # WTSGetActiveConsoleSessionId is exported by kernel32; only the token
    # query API lives in wtsapi32.dll.
    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    _wtsapi32.WTSQueryUserToken.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetLastError.restype = wintypes.DWORD

    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_StartupInfo),
        ctypes.POINTER(_ProcessInformation),
    ]
    _advapi32.CreateProcessAsUserW.restype = wintypes.BOOL

    _userenv.CreateEnvironmentBlock.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.BOOL,
    ]
    _userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
    _userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    _userenv.DestroyEnvironmentBlock.restype = wintypes.BOOL


def _powershell_source(command: str | None, script_b64: str | None) -> str:
    if script_b64:
        try:
            return base64.b64decode(script_b64, validate=True).decode("utf-16le")
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("script_b64 must be valid UTF-16LE base64.") from exc
    if command and str(command).strip():
        return str(command)
    raise ValueError("PowerShell command or script_b64 must not be empty.")


def _active_session_id() -> int:
    if os.name != "nt":
        raise OSError("User-session process launch is only available on Windows.")
    session_id = int(_kernel32.WTSGetActiveConsoleSessionId())
    if session_id == 0xFFFFFFFF:
        raise RuntimeError("No active interactive Windows session is available.")
    return session_id


def _duplicate_token_for_session(session_id: int) -> wintypes.HANDLE:
    token = wintypes.HANDLE()
    if _wtsapi32.WTSQueryUserToken(session_id, ctypes.byref(token)):
        source_token = token
        close_source = True
    else:
        # A user-launched bridge may not have WTSQueryUserToken privileges. In
        # that case duplicate the bridge's own token when it belongs to the
        # active session; a service-hosted bridge normally takes the WTS path.
        current = wintypes.HANDLE()
        access = _TOKEN_QUERY | _TOKEN_DUPLICATE | _TOKEN_ASSIGN_PRIMARY
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), access, ctypes.byref(current)):
            raise ctypes.WinError(ctypes.get_last_error())
        source_token = current
        close_source = True

    primary = wintypes.HANDLE()
    try:
        if not _advapi32.DuplicateTokenEx(
            source_token,
            _MAXIMUM_ALLOWED,
            None,
            _SECURITY_IMPERSONATION,
            _TOKEN_PRIMARY,
            ctypes.byref(primary),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return primary
    finally:
        if close_source and source_token:
            _kernel32.CloseHandle(source_token)


def start_user_powershell(
    *,
    command: str | None = None,
    script_b64: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Start a detached PowerShell command in the active user's desktop session."""

    source = _powershell_source(command, script_b64)
    if os.name != "nt":
        raise OSError("User-session process launch is only available on Windows.")
    executable = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not executable:
        raise FileNotFoundError("powershell.exe or pwsh.exe is not available.")
    session_id = _active_session_id()
    token = _duplicate_token_for_session(session_id)
    environment = ctypes.c_void_p()
    process_info = _ProcessInformation()
    startup = _StartupInfo()
    startup.cb = ctypes.sizeof(_StartupInfo)
    startup.lpDesktop = "winsta0\\default"
    startup.dwFlags = _STARTF_USESHOWWINDOW
    startup.wShowWindow = _SW_HIDE
    encoded = base64.b64encode(source.encode("utf-16le")).decode("ascii")
    argv = [
        executable,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
        encoded,
    ]
    command_line = subprocess.list2cmdline(argv)
    mutable_command_line = ctypes.create_unicode_buffer(command_line)
    flags = _CREATE_UNICODE_ENVIRONMENT | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    try:
        if not _userenv.CreateEnvironmentBlock(ctypes.byref(environment), token, False):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _advapi32.CreateProcessAsUserW(
            token,
            executable,
            mutable_command_line,
            None,
            None,
            False,
            flags,
            environment,
            cwd or str(Path(os.environ.get("SystemRoot", "C:\\Windows"))),
            ctypes.byref(startup),
            ctypes.byref(process_info),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return {
            "launcher_pid": int(process_info.dwProcessId),
            "session_id": session_id,
            "detached": True,
            "interactive_desktop": True,
        }
    finally:
        if process_info.hThread:
            _kernel32.CloseHandle(process_info.hThread)
        if process_info.hProcess:
            _kernel32.CloseHandle(process_info.hProcess)
        if environment:
            _userenv.DestroyEnvironmentBlock(environment)
        if token:
            _kernel32.CloseHandle(token)
