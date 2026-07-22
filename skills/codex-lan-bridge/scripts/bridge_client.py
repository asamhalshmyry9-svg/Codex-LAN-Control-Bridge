from __future__ import annotations

import argparse
import base64
import hashlib
import json
import ntpath
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


DEFAULT_TIMEOUT = 300.0
DEFAULT_CHUNK_SIZE = 1024 * 1024
DEFAULT_MAX_BYTES = 256 * 1024
DEFAULT_MAX_LINES = 1000


class BridgeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(f"argument error: {message}", file=sys.stderr)
        argv = " ".join(sys.argv[1:])
        if any(token in argv for token in ("$", "$_", "|", "{", "}")):
            print(
                "hint: the local shell may have split or expanded a PowerShell script. "
                "Use ps-file, ps-stdin, or ps64 instead of ps --command for complex scripts.",
                file=sys.stderr,
            )
        self.exit(2)


def _default_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "CodexLanBridge" / "skill_config.json"
    return Path.home() / "AppData" / "Roaming" / "CodexLanBridge" / "skill_config.json"


def _profiles_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "CodexLanBridge" / "profiles.json"
    return Path.home() / "AppData" / "Roaming" / "CodexLanBridge" / "profiles.json"


def _load_config() -> dict[str, str]:
    if os.environ.get("CODEX_LAN_BRIDGE_URL") and os.environ.get("CODEX_LAN_BRIDGE_TOKEN"):
        return {
            "api_url": os.environ["CODEX_LAN_BRIDGE_URL"],
            "token": os.environ["CODEX_LAN_BRIDGE_TOKEN"],
        }
    path = _default_config_path()
    if not path.exists():
        raise FileNotFoundError(f"Skill config not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    api_url = data.get("api_url")
    token = data.get("token")
    if not isinstance(api_url, str) or not isinstance(token, str):
        raise ValueError(f"Skill config is incomplete: {path}")
    return {"api_url": api_url, "token": token}


def _load_profiles() -> dict[str, dict[str, str]]:
    path = _profiles_path()
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Profiles config must be an object: {path}")
    return {str(key): value for key, value in data.items() if isinstance(value, dict)}


def _save_profiles(profiles: dict[str, dict[str, str]]) -> None:
    path = _profiles_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(profiles, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def _profile(args: argparse.Namespace) -> dict[str, str] | None:
    name = getattr(args, "profile", None)
    if not name:
        return None
    profiles = _load_profiles()
    if name not in profiles:
        raise ValueError(f"Unknown profile: {name}. Use `profile list` or `profile set` first.")
    return profiles[name]


def _profile_path(profile: dict[str, str], key: str) -> str:
    value = profile.get(key)
    if not value:
        raise ValueError(f"Profile is missing {key}")
    if ntpath.isabs(value):
        return value
    root = profile.get("root")
    if not root:
        raise ValueError(f"Profile path {key} is relative but root is missing")
    return ntpath.normpath(ntpath.join(root, value))


def _resolve_target(args: argparse.Namespace) -> str:
    if getattr(args, "target", None):
        return args.target
    profile = _profile(args)
    if profile and profile.get("target"):
        return profile["target"]
    return "default"


def _request_json(
    method: str,
    api_url: str,
    token: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    url = urljoin(api_url.rstrip("/") + "/", path.lstrip("/"))
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"X-Bridge-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    with urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
        return json.loads(body) if body else {}


def _api_post(
    config: dict[str, str],
    target: str,
    suffix: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    return _request_json(
        "POST",
        config["api_url"],
        config["token"],
        f"/api/v1/targets/{target}/{suffix.lstrip('/')}",
        payload,
        timeout=timeout,
    )


def _print_json(data: dict[str, Any]) -> None:
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _utf16_b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-16le")).decode("ascii")


def _encoded_powershell_invocation(script: str) -> str:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    return f"powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -EncodedCommand {encoded}"


def _run_script(
    config: dict[str, str],
    target: str,
    script: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    cwd: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "command": _encoded_powershell_invocation(script),
        "timeout_sec": timeout,
    }
    if cwd:
        payload["cwd"] = cwd
    return _api_post(config, target, "shell", payload, timeout=timeout + 10)


def _require_shell_success(result: dict[str, Any]) -> None:
    if result.get("timed_out"):
        raise TimeoutError("Remote PowerShell command timed out on the slave")
    if int(result.get("exit_code", 1)) != 0:
        stderr = str(result.get("stderr") or "").strip()
        stdout = str(result.get("stdout") or "").strip()
        detail = stderr or stdout or "no remote error details"
        raise RuntimeError(f"Remote PowerShell failed with exit code {result.get('exit_code')}: {detail}")


def _run_json_script(
    config: dict[str, str],
    target: str,
    script: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    result = _run_script(config, target, script, timeout=timeout)
    _require_shell_success(result)
    stdout = str(result.get("stdout") or "").strip()
    if not stdout:
        raise ValueError("Remote script returned empty JSON")
    return json.loads(stdout)


def _parse_size(value: str | int | None, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, int):
        return value
    text = value.strip().lower()
    match = re.fullmatch(r"(\d+)([kmgt]?b?|)", text)
    if not match:
        raise ValueError(f"Invalid size: {value}")
    number = int(match.group(1))
    unit = match.group(2).rstrip("b")
    scale = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}[unit]
    return number * scale


def _truncate_text(text: str, *, max_bytes: int, max_lines: int) -> tuple[str, dict[str, Any]]:
    original_bytes = len(text.encode("utf-8"))
    original_lines = len(text.splitlines())
    lines = text.splitlines()
    truncated = False
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:]
        text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        truncated = True
    raw = text.encode("utf-8")
    if max_bytes > 0 and len(raw) > max_bytes:
        raw = raw[-max_bytes:]
        text = raw.decode("utf-8", errors="replace")
        truncated = True
    return text, {
        "truncated": truncated,
        "original_bytes": original_bytes,
        "returned_bytes": len(text.encode("utf-8")),
        "original_lines": original_lines,
        "returned_lines": len(text.splitlines()),
    }


def _emit_text_result(args: argparse.Namespace, text: str, extra: dict[str, Any] | None = None) -> int:
    max_bytes = _parse_size(getattr(args, "max_bytes", None), DEFAULT_MAX_BYTES)
    max_lines = int(getattr(args, "max_lines", DEFAULT_MAX_LINES))
    rendered, meta = _truncate_text(text, max_bytes=max_bytes, max_lines=max_lines)
    data: dict[str, Any] = dict(extra or {})
    data.update(meta)
    local_out = getattr(args, "local_out", None)
    if local_out:
        path = Path(local_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        data["local_out"] = str(path)
        data["text_preview"] = rendered
    else:
        data["text"] = rendered
    _print_json(data)
    return 0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cmd_targets(args: argparse.Namespace, config: dict[str, str]) -> int:
    result = _request_json("GET", config["api_url"], config["token"], "/api/v1/targets", timeout=args.timeout)
    _print_json(result)
    return 0


def cmd_ps(args: argparse.Namespace, config: dict[str, str]) -> int:
    payload = {"command": args.command}
    if args.cwd:
        payload["cwd"] = args.cwd
    if args.timeout is not None:
        payload["timeout_sec"] = args.timeout
    if args.env:
        payload["env"] = dict(item.split("=", 1) for item in args.env)
    result = _api_post(config, _resolve_target(args), "shell", payload, timeout=args.timeout)
    _print_json(result)
    return 0


def cmd_ps64(args: argparse.Namespace, config: dict[str, str]) -> int:
    result = _run_script(config, _resolve_target(args), args.command, timeout=args.timeout, cwd=args.cwd)
    _print_json(result)
    return 0


def cmd_ps_file(args: argparse.Namespace, config: dict[str, str]) -> int:
    script = Path(args.script).read_text(encoding=args.encoding)
    result = _run_script(config, _resolve_target(args), script, timeout=args.timeout, cwd=args.cwd)
    _print_json(result)
    return 0


def cmd_ps_stdin(args: argparse.Namespace, config: dict[str, str]) -> int:
    script = sys.stdin.read()
    if not script.strip():
        raise ValueError("ps-stdin requires script content on stdin")
    result = _run_script(config, _resolve_target(args), script, timeout=args.timeout, cwd=args.cwd)
    _print_json(result)
    return 0


def cmd_ls(args: argparse.Namespace, config: dict[str, str]) -> int:
    result = _api_post(config, _resolve_target(args), "fs/list", {"path": args.path}, timeout=args.timeout)
    _print_json(result)
    return 0


def cmd_read(args: argparse.Namespace, config: dict[str, str]) -> int:
    result = _api_post(config, _resolve_target(args), "fs/read", {"path": args.path}, timeout=args.timeout)
    _print_json(result)
    return 0


def cmd_write(args: argparse.Namespace, config: dict[str, str]) -> int:
    payload: dict[str, Any] = {"path": args.path, "overwrite": args.overwrite}
    if args.text is not None:
        payload["text"] = args.text
    elif args.file is not None:
        raw = Path(args.file).read_bytes()
        payload["content_b64"] = base64.b64encode(raw).decode("ascii")
    result = _api_post(config, _resolve_target(args), "fs/write", payload, timeout=args.timeout)
    _print_json(result)
    return 0


def cmd_delete(args: argparse.Namespace, config: dict[str, str]) -> int:
    result = _api_post(
        config,
        _resolve_target(args),
        "fs/delete",
        {"path": args.path, "recursive": args.recursive},
        timeout=args.timeout,
    )
    _print_json(result)
    return 0


def cmd_push(args: argparse.Namespace, config: dict[str, str]) -> int:
    payload = {"local": args.local, "remote": args.remote, "overwrite": args.overwrite}
    result = _api_post(config, _resolve_target(args), "fs/push", payload, timeout=args.timeout)
    _print_json(result)
    return 0


def _remote_file_hash(config: dict[str, str], target: str, path: str, timeout: float) -> str:
    script = (
        "$ErrorActionPreference='Stop'\n"
        f"(Get-FileHash -Algorithm SHA256 -LiteralPath {_ps_quote(path)}).Hash.ToLowerInvariant()\n"
    )
    result = _run_script(config, target, script, timeout=timeout)
    _require_shell_success(result)
    return str(result.get("stdout") or "").strip().lower()


def _pull_file_chunked(args: argparse.Namespace, config: dict[str, str], target: str, stat: dict[str, Any]) -> dict[str, Any]:
    remote = args.remote
    local = Path(args.local)
    if local.exists() and local.is_dir():
        local = local / ntpath.basename(remote)
    size = int(stat.get("size") or 0)
    chunk_size = _parse_size(args.chunk_size, DEFAULT_CHUNK_SIZE)
    if local.exists() and not args.resume and not args.overwrite:
        raise FileExistsError(f"Local destination exists: {local}")
    local.parent.mkdir(parents=True, exist_ok=True)
    offset = local.stat().st_size if args.resume and local.exists() else 0
    mode = "ab" if offset else "wb"
    chunks = 0
    with local.open(mode) as handle:
        while offset < size:
            length = min(chunk_size, size - offset)
            script = f"""
$ErrorActionPreference='Stop'
$path = {_ps_quote(remote)}
$offset = {offset}
$length = {length}
$fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
try {{
  [void]$fs.Seek($offset, [System.IO.SeekOrigin]::Begin)
  $buffer = New-Object byte[] $length
  $read = $fs.Read($buffer, 0, $length)
  if ($read -lt $length) {{
    $tmp = New-Object byte[] $read
    [Array]::Copy($buffer, $tmp, $read)
    $buffer = $tmp
  }}
  [Convert]::ToBase64String($buffer)
}} finally {{
  $fs.Dispose()
}}
"""
            result = _run_script(config, target, script, timeout=args.timeout)
            _require_shell_success(result)
            encoded = str(result.get("stdout") or "").strip()
            raw = base64.b64decode(encoded.encode("ascii"))
            handle.write(raw)
            offset += len(raw)
            chunks += 1
            if args.progress:
                print(f"pulled {offset}/{size} bytes", file=sys.stderr)
            if not raw:
                raise IOError("Remote returned an empty chunk before EOF")
    local_hash = _sha256_file(local)
    remote_hash = _remote_file_hash(config, target, remote, args.timeout)
    return {
        "remote": remote,
        "local": str(local),
        "size": size,
        "chunks": chunks,
        "chunk_size": chunk_size,
        "resumed": bool(args.resume),
        "sha256": local_hash,
        "remote_sha256": remote_hash,
        "hash_match": local_hash == remote_hash,
    }


def cmd_pull(args: argparse.Namespace, config: dict[str, str]) -> int:
    target = _resolve_target(args)
    stat = _api_post(config, target, "fs/stat", {"path": args.remote}, timeout=args.timeout)
    if stat.get("is_file"):
        result = _pull_file_chunked(args, config, target, stat)
    else:
        payload = {"remote": args.remote, "local": args.local, "overwrite": args.overwrite}
        result = _api_post(config, target, "fs/pull", payload, timeout=args.timeout)
    _print_json(result)
    return 0


def _remote_grep_text(args: argparse.Namespace, config: dict[str, str], path: str) -> str:
    line_expr = "('{0}:{1}' -f $_.LineNumber, $_.Line)" if args.line_number else "$_.Line"
    script = f"""
$ErrorActionPreference='Stop'
$matches = @(Select-String -LiteralPath {_ps_quote(path)} -Pattern {_ps_quote(args.pattern)})
if ({int(args.last)} -gt 0) {{ $matches = @($matches | Select-Object -Last {int(args.last)}) }}
$matches | ForEach-Object {{ {line_expr} }}
"""
    result = _run_script(config, _resolve_target(args), script, timeout=args.timeout)
    _require_shell_success(result)
    return str(result.get("stdout") or "")


def cmd_grep(args: argparse.Namespace, config: dict[str, str]) -> int:
    text = _remote_grep_text(args, config, args.path)
    return _emit_text_result(args, text, {"path": args.path, "pattern": args.pattern, "last": args.last})


def cmd_tail(args: argparse.Namespace, config: dict[str, str]) -> int:
    if args.line_number:
        script = f"""
$ErrorActionPreference='Stop'
$lines = @(Get-Content -LiteralPath {_ps_quote(args.path)})
$start = [Math]::Max(0, $lines.Count - {int(args.lines)})
for ($i = $start; $i -lt $lines.Count; $i++) {{ ('{{0}}:{{1}}' -f ($i + 1), $lines[$i]) }}
"""
    else:
        script = f"""
$ErrorActionPreference='Stop'
Get-Content -LiteralPath {_ps_quote(args.path)} -Tail {int(args.lines)}
"""
    result = _run_script(config, _resolve_target(args), script, timeout=args.timeout)
    _require_shell_success(result)
    return _emit_text_result(args, str(result.get("stdout") or ""), {"path": args.path, "lines": args.lines})


def cmd_log_slice(args: argparse.Namespace, config: dict[str, str]) -> int:
    line_expr = "('{0}:{1}' -f ($_.Index + 1), $_.Line)" if args.line_number else "$_.Line"
    pattern_filter = f"| Where-Object {{ $_.Line -match {_ps_quote(args.pattern)} }}" if args.pattern else ""
    script = f"""
$ErrorActionPreference='Stop'
$raw = @(Get-Content -LiteralPath {_ps_quote(args.path)})
$start = 0
if ({_ps_quote(args.since_pattern)} -ne '') {{
  for ($i = 0; $i -lt $raw.Count; $i++) {{ if ($raw[$i] -match {_ps_quote(args.since_pattern)}) {{ $start = $i }} }}
}}
$items = for ($i = $start; $i -lt $raw.Count; $i++) {{ [pscustomobject]@{{ Index=$i; Line=$raw[$i] }} }}
$items = @($items {pattern_filter} | Select-Object -Last {int(args.last)})
$items | ForEach-Object {{ {line_expr} }}
"""
    result = _run_script(config, _resolve_target(args), script, timeout=args.timeout)
    _require_shell_success(result)
    return _emit_text_result(args, str(result.get("stdout") or ""), {"path": args.path, "last": args.last})


def cmd_logs(args: argparse.Namespace, config: dict[str, str]) -> int:
    profile = _profile(args)
    if not profile:
        raise ValueError("logs requires --profile")
    args.path = _profile_path(profile, "log")
    if args.pattern:
        return cmd_grep(args, config)
    return cmd_tail(args, config)


def _local_mod_summary(root: Path) -> dict[str, Any]:
    files = [path for path in root.rglob("*") if path.is_file()]
    mod_info = root / "mod_info.json"
    version = None
    has_bom = False
    if mod_info.exists():
        raw = mod_info.read_bytes()
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        version = json.loads(raw.decode("utf-8-sig")).get("version")
    jar_hashes = {str(path.relative_to(root)).replace("/", "\\"): _sha256_file(path) for path in root.rglob("*.jar")}
    return {
        "exists": root.exists(),
        "root": str(root),
        "file_count": len(files),
        "total_bytes": sum(path.stat().st_size for path in files),
        "version": version,
        "mod_info_has_bom": has_bom,
        "jar_hashes": jar_hashes,
    }


def _remote_mod_summary(config: dict[str, str], target: str, root: str, timeout: float) -> dict[str, Any]:
    script = f"""
$ErrorActionPreference='Stop'
$root = {_ps_quote(root)}
if (-not (Test-Path -LiteralPath $root -PathType Container)) {{
  [pscustomobject]@{{ exists=$false; root=$root }} | ConvertTo-Json -Compress
  exit 0
}}
$files = @(Get-ChildItem -LiteralPath $root -Recurse -File)
$modPath = Join-Path $root 'mod_info.json'
$version = $null
$hasBom = $false
if (Test-Path -LiteralPath $modPath) {{
  $bytes = [System.IO.File]::ReadAllBytes($modPath)
  $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
  try {{ $version = (Get-Content -Raw -LiteralPath $modPath | ConvertFrom-Json).version }} catch {{ $version = $null }}
}}
$jarHashes = @{{}}
Get-ChildItem -LiteralPath $root -Recurse -File -Filter '*.jar' | ForEach-Object {{
  $rel = $_.FullName.Substring($root.Length).TrimStart('\\')
  $jarHashes[$rel] = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
}}
[pscustomobject]@{{
  exists=$true
  root=$root
  file_count=$files.Count
  total_bytes=($files | Measure-Object -Property Length -Sum).Sum
  version=$version
  mod_info_has_bom=$hasBom
  jar_hashes=$jarHashes
}} | ConvertTo-Json -Depth 6 -Compress
"""
    return _run_json_script(config, target, script, timeout=timeout)


def _verify_sync(config: dict[str, str], target: str, local: str, remote: str, timeout: float) -> dict[str, Any]:
    local_summary = _local_mod_summary(Path(local))
    remote_summary = _remote_mod_summary(config, target, remote, timeout)
    local_jars = {key.lower(): value.lower() for key, value in local_summary.get("jar_hashes", {}).items()}
    remote_jars = {key.lower(): value.lower() for key, value in remote_summary.get("jar_hashes", {}).items()}
    return {
        "local": local_summary,
        "remote": remote_summary,
        "version_match": local_summary.get("version") == remote_summary.get("version"),
        "file_count_match": local_summary.get("file_count") == remote_summary.get("file_count"),
        "total_bytes_match": local_summary.get("total_bytes") == remote_summary.get("total_bytes"),
        "jar_hashes_match": local_jars == remote_jars,
        "mod_info_no_bom": not bool(remote_summary.get("mod_info_has_bom")),
    }


REMOTE_SELF_UPDATE_SCRIPT = r"""
param(
  [Parameter(Mandatory=$true)][string]$Url,
  [string]$InstallDir = '',
  [string]$InstallDirB64 = '',
  [string]$Sha256 = '',
  [string]$BackupDir = '',
  [string]$BackupDirB64 = '',
  [bool]$KeepBackup = $false,
  [bool]$StartAfter = $true,
  [int]$DelaySeconds = 3
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($InstallDir) -and -not [string]::IsNullOrWhiteSpace($InstallDirB64)) {
  $InstallDir = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($InstallDirB64))
}
if ([string]::IsNullOrWhiteSpace($BackupDir) -and -not [string]::IsNullOrWhiteSpace($BackupDirB64)) {
  $BackupDir = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($BackupDirB64))
}
if ([string]::IsNullOrWhiteSpace($InstallDir)) {
  throw "InstallDir is required"
}
$installDirFull = [System.IO.Path]::GetFullPath($InstallDir)
$installRoot = Split-Path -Parent $installDirFull
if ([string]::IsNullOrWhiteSpace($installRoot)) {
  throw "Invalid install dir: $installDir"
}
if ([string]::IsNullOrWhiteSpace($BackupDir)) {
  $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
  $BackupDir = Join-Path $installRoot "CodexLanBridge.backup-$stamp"
}
$backupDirFull = [System.IO.Path]::GetFullPath($BackupDir)
if (-not $backupDirFull.StartsWith($installRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
  throw "Backup dir must stay under install root: $backupDirFull"
}

Start-Sleep -Seconds $DelaySeconds
New-Item -ItemType Directory -Force -Path $installRoot | Out-Null
$work = Join-Path $env:TEMP ("CodexLanBridgeUpdate-" + [guid]::NewGuid().ToString('N'))
$extract = Join-Path $work 'extract'
$zipPath = Join-Path $work 'CodexLanBridge.zip'
$logPath = Join-Path $installRoot 'CodexLanBridge-update.log'
New-Item -ItemType Directory -Force -Path $extract | Out-Null

try {
  "[$(Get-Date -Format o)] downloading $Url" | Add-Content -LiteralPath $logPath -Encoding UTF8
  Invoke-WebRequest -Uri $Url -OutFile $zipPath -UseBasicParsing
  if (-not [string]::IsNullOrWhiteSpace($Sha256)) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
    if ($actual -ne $Sha256.ToLowerInvariant()) {
      throw "SHA256 mismatch: expected $Sha256 actual $actual"
    }
  }
  Expand-Archive -LiteralPath $zipPath -DestinationPath $extract -Force
  $newApp = Join-Path $extract 'CodexLanBridge'
  if (-not (Test-Path -LiteralPath (Join-Path $newApp 'CodexLanBridge.exe') -PathType Leaf)) {
    $candidate = Get-ChildItem -LiteralPath $extract -Directory | Where-Object {
      Test-Path -LiteralPath (Join-Path $_.FullName 'CodexLanBridge.exe') -PathType Leaf
    } | Select-Object -First 1
    if ($null -eq $candidate) {
      throw "Extracted archive does not contain CodexLanBridge.exe"
    }
    $newApp = $candidate.FullName
  }

  Get-Process CodexLanBridge -ErrorAction SilentlyContinue | Where-Object {
    $_.Path -and $_.Path.StartsWith($installDirFull, [System.StringComparison]::OrdinalIgnoreCase)
  } | Stop-Process -Force
  Start-Sleep -Milliseconds 700

  if (Test-Path -LiteralPath $backupDirFull) {
    Remove-Item -LiteralPath $backupDirFull -Recurse -Force
  }
  if (Test-Path -LiteralPath $installDirFull) {
    Move-Item -LiteralPath $installDirFull -Destination $backupDirFull -Force
  }
  Move-Item -LiteralPath $newApp -Destination $installDirFull -Force

  $exe = Join-Path $installDirFull 'CodexLanBridge.exe'
  if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw "Installed executable missing: $exe"
  }
  if ($StartAfter) {
    Start-Process -FilePath $exe -WorkingDirectory $installDirFull
  }
  if (-not $KeepBackup -and (Test-Path -LiteralPath $backupDirFull)) {
    Remove-Item -LiteralPath $backupDirFull -Recurse -Force
  }
  "[$(Get-Date -Format o)] updated install=$installDirFull backup=$backupDirFull keepBackup=$KeepBackup" |
    Add-Content -LiteralPath $logPath -Encoding UTF8
} catch {
  "[$(Get-Date -Format o)] update failed: $($_.Exception.Message)" | Add-Content -LiteralPath $logPath -Encoding UTF8
  throw
} finally {
  Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
"""


def _remote_launcher_script(args: argparse.Namespace) -> str:
    updater = REMOTE_SELF_UPDATE_SCRIPT.replace("'", "''")
    backup_dir = args.backup_dir or ""
    install_dir_b64 = _utf16_b64(args.install_dir)
    backup_dir_b64 = _utf16_b64(backup_dir) if backup_dir else ""
    backup_arg = f" -BackupDirB64 {_ps_quote(backup_dir_b64)}" if backup_dir_b64 else ""
    keep_backup = "$true" if args.keep_backup else "$false"
    start_after = "$false" if args.no_start else "$true"
    keep_backup_literal = "`$true" if args.keep_backup else "`$false"
    start_after_literal = "`$false" if args.no_start else "`$true"
    sha256 = (args.sha256 or "").lower()
    return f"""
$ErrorActionPreference='Stop'
$scriptPath = Join-Path $env:TEMP ('codex-lan-bridge-self-update-' + [guid]::NewGuid().ToString('N') + '.ps1')
Set-Content -LiteralPath $scriptPath -Encoding UTF8 -Value '{updater}'
$stdoutPath = Join-Path $env:TEMP ('codex-lan-bridge-self-update-' + [guid]::NewGuid().ToString('N') + '.out.txt')
$stderrPath = Join-Path $env:TEMP ('codex-lan-bridge-self-update-' + [guid]::NewGuid().ToString('N') + '.err.txt')
$invoke = @"
`$ErrorActionPreference='Stop'
& '$scriptPath' -Url {_ps_quote(args.url)} -InstallDirB64 {_ps_quote(install_dir_b64)} -Sha256 {_ps_quote(sha256)} -KeepBackup:{keep_backup_literal} -StartAfter:{start_after_literal} -DelaySeconds {int(args.delay_seconds)}{backup_arg}
"@
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($invoke))
Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand',$encoded) -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
[pscustomobject]@{{
  started = $true
  script = $scriptPath
  stdout = $stdoutPath
  stderr = $stderrPath
  install_dir_b64 = {_ps_quote(install_dir_b64)}
  backup_dir_b64 = {_ps_quote(backup_dir_b64)}
  keep_backup = {keep_backup}
  start_after = {start_after}
}} | ConvertTo-Json -Compress
"""


def cmd_self_update(args: argparse.Namespace, config: dict[str, str]) -> int:
    target = _resolve_target(args)
    result = _run_json_script(config, target, _remote_launcher_script(args), timeout=args.timeout)
    _print_json({"target": target, "self_update": result})
    return 0


def cmd_sync_dir(args: argparse.Namespace, config: dict[str, str]) -> int:
    target = _resolve_target(args)
    result = _api_post(
        config,
        target,
        "fs/push",
        {"local": args.local, "remote": args.remote, "overwrite": True},
        timeout=args.timeout,
    )
    output: dict[str, Any] = {"sync": result, "local": args.local, "remote": args.remote}
    if args.verify:
        verification = _verify_sync(config, target, args.local, args.remote, args.timeout)
        output["verify"] = verification
        output["verified"] = all(
            bool(verification.get(key))
            for key in ("version_match", "file_count_match", "total_bytes_match", "jar_hashes_match", "mod_info_no_bom")
        )
    _print_json(output)
    return 0


def cmd_sync_mod(args: argparse.Namespace, config: dict[str, str]) -> int:
    profile = _profile(args)
    if not profile:
        raise ValueError("sync-mod requires --profile")
    args.remote = _profile_path(profile, "mod")
    return cmd_sync_dir(args, config)


def cmd_profile(args: argparse.Namespace, config: dict[str, str]) -> int:
    profiles = _load_profiles()
    if args.profile_action == "list":
        _print_json({"profiles": profiles})
        return 0
    if args.profile_action == "show":
        if args.name not in profiles:
            raise ValueError(f"Unknown profile: {args.name}")
        _print_json({args.name: profiles[args.name]})
        return 0
    if args.profile_action == "set":
        profiles[args.name] = {
            "target": args.target,
            "root": args.root,
            "log": args.log,
            "mod": args.mod,
        }
        _save_profiles(profiles)
        _print_json({"saved": args.name, "profile": profiles[args.name], "path": str(_profiles_path())})
        return 0
    raise ValueError(f"Unsupported profile action: {args.profile_action}")


def _add_target_profile_timeout(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target")
    parser.add_argument("--profile")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)


def _add_text_limits(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--local-out")
    parser.add_argument("--max-bytes", default=str(DEFAULT_MAX_BYTES))
    parser.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)


def build_parser() -> argparse.ArgumentParser:
    parser = BridgeArgumentParser(prog="bridge_client.py")
    sub = parser.add_subparsers(dest="command_name", required=True)

    targets = sub.add_parser("targets")
    targets.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)

    ps = sub.add_parser("ps")
    _add_target_profile_timeout(ps)
    ps.add_argument("--command", required=True)
    ps.add_argument("--cwd")
    ps.add_argument("--env", action="append")

    ps64 = sub.add_parser("ps64")
    _add_target_profile_timeout(ps64)
    ps64.add_argument("--command", required=True)
    ps64.add_argument("--cwd")

    ps_file = sub.add_parser("ps-file")
    _add_target_profile_timeout(ps_file)
    ps_file.add_argument("--script", required=True)
    ps_file.add_argument("--encoding", default="utf-8")
    ps_file.add_argument("--cwd")

    ps_stdin = sub.add_parser("ps-stdin")
    _add_target_profile_timeout(ps_stdin)
    ps_stdin.add_argument("--cwd")

    ls = sub.add_parser("ls")
    _add_target_profile_timeout(ls)
    ls.add_argument("--path", required=True)

    read = sub.add_parser("read")
    _add_target_profile_timeout(read)
    read.add_argument("--path", required=True)

    write = sub.add_parser("write")
    _add_target_profile_timeout(write)
    write.add_argument("--path", required=True)
    write_source = write.add_mutually_exclusive_group(required=True)
    write_source.add_argument("--text")
    write_source.add_argument("--file")
    write.add_argument("--overwrite", dest="overwrite", action="store_true", default=True)
    write.add_argument("--no-overwrite", dest="overwrite", action="store_false")

    delete = sub.add_parser("delete")
    _add_target_profile_timeout(delete)
    delete.add_argument("--path", required=True)
    delete.add_argument("--recursive", action="store_true")

    push = sub.add_parser("push")
    _add_target_profile_timeout(push)
    push.add_argument("--local", required=True)
    push.add_argument("--remote", required=True)
    push.add_argument("--overwrite", dest="overwrite", action="store_true", default=True)
    push.add_argument("--no-overwrite", dest="overwrite", action="store_false")

    pull = sub.add_parser("pull")
    _add_target_profile_timeout(pull)
    pull.add_argument("--remote", required=True)
    pull.add_argument("--local", required=True)
    pull.add_argument("--overwrite", dest="overwrite", action="store_true", default=True)
    pull.add_argument("--no-overwrite", dest="overwrite", action="store_false")
    pull.add_argument("--chunk-size", default=str(DEFAULT_CHUNK_SIZE))
    pull.add_argument("--resume", action="store_true")
    pull.add_argument("--progress", action="store_true")

    grep = sub.add_parser("grep")
    _add_target_profile_timeout(grep)
    grep.add_argument("--path", required=True)
    grep.add_argument("--pattern", required=True)
    grep.add_argument("--last", type=int, default=300)
    grep.add_argument("--line-number", action="store_true")
    _add_text_limits(grep)

    tail = sub.add_parser("tail")
    _add_target_profile_timeout(tail)
    tail.add_argument("--path", required=True)
    tail.add_argument("--lines", type=int, default=500)
    tail.add_argument("--line-number", action="store_true")
    _add_text_limits(tail)

    log_slice = sub.add_parser("log-slice")
    _add_target_profile_timeout(log_slice)
    log_slice.add_argument("--path", required=True)
    log_slice.add_argument("--since-pattern", default="")
    log_slice.add_argument("--pattern")
    log_slice.add_argument("--last", type=int, default=500)
    log_slice.add_argument("--line-number", action="store_true")
    _add_text_limits(log_slice)

    logs = sub.add_parser("logs")
    logs.add_argument("--profile", required=True)
    logs.add_argument("--target")
    logs.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    logs.add_argument("--pattern")
    logs.add_argument("--last", type=int, default=300)
    logs.add_argument("--lines", type=int, default=500)
    logs.add_argument("--line-number", action="store_true")
    _add_text_limits(logs)

    sync_dir = sub.add_parser("sync-dir")
    _add_target_profile_timeout(sync_dir)
    sync_dir.add_argument("--local", required=True)
    sync_dir.add_argument("--remote", required=True)
    sync_dir.add_argument("--verify", action="store_true")

    sync_mod = sub.add_parser("sync-mod")
    sync_mod.add_argument("--profile", required=True)
    sync_mod.add_argument("--target")
    sync_mod.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    sync_mod.add_argument("--local", required=True)
    sync_mod.add_argument("--verify", action="store_true")

    self_update = sub.add_parser("self-update")
    _add_target_profile_timeout(self_update)
    self_update.add_argument("--url", required=True)
    self_update.add_argument("--install-dir", required=True)
    self_update.add_argument("--sha256")
    self_update.add_argument("--backup-dir")
    self_update.add_argument("--keep-backup", action="store_true")
    self_update.add_argument("--no-start", action="store_true")
    self_update.add_argument("--delay-seconds", type=int, default=3)

    profile = sub.add_parser("profile")
    profile_sub = profile.add_subparsers(dest="profile_action", required=True)
    profile_set = profile_sub.add_parser("set")
    profile_set.add_argument("name")
    profile_set.add_argument("--target", required=True)
    profile_set.add_argument("--root", required=True)
    profile_set.add_argument("--log", required=True)
    profile_set.add_argument("--mod", required=True)
    profile_show = profile_sub.add_parser("show")
    profile_show.add_argument("name")
    profile_sub.add_parser("list")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = {} if args.command_name == "profile" else _load_config()

    handlers = {
        "targets": cmd_targets,
        "ps": cmd_ps,
        "ps64": cmd_ps64,
        "ps-file": cmd_ps_file,
        "ps-stdin": cmd_ps_stdin,
        "ls": cmd_ls,
        "read": cmd_read,
        "write": cmd_write,
        "delete": cmd_delete,
        "push": cmd_push,
        "pull": cmd_pull,
        "grep": cmd_grep,
        "tail": cmd_tail,
        "log-slice": cmd_log_slice,
        "logs": cmd_logs,
        "sync-dir": cmd_sync_dir,
        "sync-mod": cmd_sync_mod,
        "self-update": cmd_self_update,
        "profile": cmd_profile,
    }
    try:
        return handlers[args.command_name](args, config)
    except (HTTPError, URLError) as exc:
        print(f"bridge api error: {exc}", file=sys.stderr)
        print("hint: confirm the host bridge GUI is running and the Skill API token is current.", file=sys.stderr)
        return 1
    except TimeoutError as exc:
        print(f"timeout: {exc}", file=sys.stderr)
        print("hint: retry with --timeout, lower --chunk-size, or use grep/tail/logs to avoid full-file transfer.", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
