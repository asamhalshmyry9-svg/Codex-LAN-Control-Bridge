from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .constants import GITHUB_RELEASES_API, PACKAGE_NAME


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    page_url: str
    download_url: str
    name: str
    sha256: str | None = None
    sha256_url: str | None = None


@dataclass(frozen=True)
class UpdateProgress:
    stage: str
    message: str
    current: int = 0
    total: int = 0
    bytes_per_second: float = 0.0

    @property
    def percent(self) -> int | None:
        if self.total <= 0:
            return None
        return max(0, min(100, round(self.current * 100 / self.total)))


class UpdateCancelled(RuntimeError):
    pass


class UpdateStageError(RuntimeError):
    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage


ProgressCallback = Callable[[UpdateProgress], None]
CancelCheck = Callable[[], bool]


def version_tuple(value: str) -> tuple[int, ...]:
    value = value.strip().lstrip("vV")
    return tuple(int(part) for part in value.split(".") if part.isdigit())


def fetch_latest_release(timeout: float = 10) -> ReleaseInfo:
    request = urllib.request.Request(
        GITHUB_RELEASES_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "CodexLanBridge"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    assets = data.get("assets") or []
    asset = next(
        (item for item in assets if item.get("name") == PACKAGE_NAME),
        None,
    )
    if not asset:
        raise RuntimeError("最新版本缺少 Windows 更新包")
    checksum_asset = next((item for item in assets if item.get("name") == "SHA256SUMS.txt"), None)
    digest = str(asset.get("digest") or "")
    sha256 = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None
    return ReleaseInfo(
        version=str(data.get("tag_name") or "").lstrip("vV"),
        page_url=str(data.get("html_url") or ""),
        download_url=str(asset["browser_download_url"]),
        name=str(data.get("name") or data.get("tag_name") or ""),
        sha256=sha256,
        sha256_url=str(checksum_asset.get("browser_download_url") or "") if checksum_asset else None,
    )


def is_newer(current: str, latest: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def _emit(callback: ProgressCallback | None, progress: UpdateProgress) -> None:
    if callback:
        callback(progress)


def _check_cancelled(cancelled: CancelCheck | None) -> None:
    if cancelled and cancelled():
        raise UpdateCancelled("更新已取消")


def _expected_sha256(release: ReleaseInfo, timeout: float) -> str:
    if release.sha256:
        return release.sha256.lower()
    if not release.sha256_url:
        raise UpdateStageError("verifying", "Release 缺少 SHA-256 校验信息")
    request = urllib.request.Request(release.sha256_url, headers={"User-Agent": "CodexLanBridge"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8-sig")
    except Exception as exc:
        raise UpdateStageError("verifying", f"读取 SHA-256 校验信息失败：{exc}") from exc
    match = re.search(
        rf"(?im)^([0-9a-f]{{64}})\s+\*?{re.escape(PACKAGE_NAME)}\s*$",
        text,
    )
    if not match:
        raise UpdateStageError("verifying", "SHA256SUMS.txt 中缺少 Windows 更新包校验值")
    return match.group(1).lower()


def _safe_extract(package: zipfile.ZipFile, destination: Path, progress: ProgressCallback | None) -> None:
    members = package.infolist()
    root = destination.resolve()
    for index, member in enumerate(members, start=1):
        target = (destination / member.filename).resolve()
        if target != root and root not in target.parents:
            raise UpdateStageError("extracting", f"更新包包含越界路径：{member.filename}")
        package.extract(member, destination)
        _emit(progress, UpdateProgress("extracting", "正在解压更新包", index, len(members)))


def download_release(
    release: ReleaseInfo,
    *,
    progress: ProgressCallback | None = None,
    cancelled: CancelCheck | None = None,
    timeout: float = 120,
) -> Path:
    work = Path(tempfile.mkdtemp(prefix="CodexLanBridgeUpdate-"))
    work.mkdir(parents=True, exist_ok=True)
    archive = work / "update.zip"
    succeeded = False
    try:
        _emit(progress, UpdateProgress("preparing", "正在读取校验信息"))
        expected_sha256 = _expected_sha256(release, min(timeout, 30))
        _check_cancelled(cancelled)

        request = urllib.request.Request(release.download_url, headers={"User-Agent": "CodexLanBridge"})
        digest = hashlib.sha256()
        downloaded = 0
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=timeout) as response, archive.open("wb") as handle:
            total = int(response.headers.get("Content-Length") or 0)
            _emit(progress, UpdateProgress("downloading", "正在下载更新包", 0, total))
            while True:
                _check_cancelled(cancelled)
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                elapsed = max(time.monotonic() - started, 0.001)
                _emit(
                    progress,
                    UpdateProgress(
                        "downloading",
                        "正在下载更新包",
                        downloaded,
                        total,
                        downloaded / elapsed,
                    ),
                )

        _emit(progress, UpdateProgress("verifying", "正在校验 SHA-256"))
        actual_sha256 = digest.hexdigest().lower()
        if actual_sha256 != expected_sha256:
            raise UpdateStageError(
                "verifying",
                f"SHA-256 不匹配：期望 {expected_sha256}，实际 {actual_sha256}",
            )
        _check_cancelled(cancelled)

        extract_dir = work / "new"
        extract_dir.mkdir()
        try:
            with zipfile.ZipFile(archive) as package:
                _safe_extract(package, extract_dir, progress)
        except UpdateStageError:
            raise
        except Exception as exc:
            raise UpdateStageError("extracting", f"解压更新包失败：{exc}") from exc
        executable_name = PACKAGE_NAME.removesuffix("-windows-x64.zip") + ".exe"
        candidates = list(extract_dir.rglob(executable_name))
        if not candidates:
            raise UpdateStageError("extracting", f"更新包中没有 {executable_name}")
        _emit(progress, UpdateProgress("ready", "下载和校验完成，准备安装", 1, 1))
        succeeded = True
        return candidates[0].parent
    except (UpdateCancelled, UpdateStageError):
        raise
    except Exception as exc:
        raise UpdateStageError("downloading", f"下载更新失败：{exc}") from exc
    finally:
        if not succeeded:
            shutil.rmtree(work, ignore_errors=True)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_replacement_script(new_app_dir: Path, install_dir: Path, log_path: Path, pid: int) -> str:
    source = _ps_quote(str(new_app_dir))
    target = _ps_quote(str(install_dir))
    log = _ps_quote(str(log_path))
    return f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$pidToWait = {int(pid)}
$source = {source}
$target = {target}
$log = {log}
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path (Split-Path -Parent $target) ('CodexLanBridge.backup-' + $stamp)

$form = New-Object Windows.Forms.Form
$form.Text = 'Codex 内网控制桥更新'
$form.StartPosition = 'CenterScreen'
$form.ClientSize = New-Object Drawing.Size(520, 150)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$label = New-Object Windows.Forms.Label
$label.AutoSize = $false
$label.Location = New-Object Drawing.Point(24, 24)
$label.Size = New-Object Drawing.Size(472, 44)
$label.Font = New-Object Drawing.Font('Microsoft YaHei UI', 10)
$bar = New-Object Windows.Forms.ProgressBar
$bar.Location = New-Object Drawing.Point(24, 82)
$bar.Size = New-Object Drawing.Size(472, 24)
$bar.Style = 'Marquee'
$bar.MarqueeAnimationSpeed = 24
$form.Controls.AddRange(@($label, $bar))
$form.Add_FormClosing({{ param($sender, $eventArgs) if (-not $script:finished) {{ $eventArgs.Cancel = $true }} }})

function Set-Stage([string]$text, [int]$percent = -1) {{
  $label.Text = $text
  if ($percent -ge 0) {{
    $bar.Style = 'Continuous'
    $bar.Value = [Math]::Max(0, [Math]::Min(100, $percent))
  }} else {{
    $bar.Style = 'Marquee'
  }}
  [Windows.Forms.Application]::DoEvents()
}}

function Copy-Tree([string]$from, [string]$to, [string]$stage) {{
  $files = @(Get-ChildItem -LiteralPath $from -Recurse -File -Force)
  $count = [Math]::Max(1, $files.Count)
  for ($index = 0; $index -lt $files.Count; $index++) {{
    $file = $files[$index]
    $relative = $file.FullName.Substring($from.Length).TrimStart('\')
    $destination = Join-Path $to $relative
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
    Copy-Item -LiteralPath $file.FullName -Destination $destination -Force
    Set-Stage $stage ([Math]::Floor((($index + 1) * 100) / $count))
  }}
}}

$script:finished = $false
$form.Show()
try {{
  Set-Stage '等待旧版本退出'
  Wait-Process -Id $pidToWait -ErrorAction SilentlyContinue
  Set-Stage '正在备份当前版本'
  New-Item -ItemType Directory -Force -Path $backup | Out-Null
  Copy-Tree $target $backup '正在备份当前版本'

  Set-Stage '正在安装新版本'
  Get-ChildItem -LiteralPath $target -Force | Remove-Item -Recurse -Force
  Copy-Tree $source $target '正在安装新版本'

  Set-Stage '等待重启' 100
  $exe = Join-Path $target 'CodexLanBridge.exe'
  if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {{ throw '安装后缺少 CodexLanBridge.exe' }}
  Start-Process -FilePath $exe -WorkingDirectory $target
  Add-Content -LiteralPath $log -Encoding UTF8 -Value ('Updated at ' + (Get-Date -Format o) + ' backup=' + $backup)
  $script:finished = $true
  Start-Sleep -Milliseconds 600
  $form.Close()
  Remove-Item -LiteralPath (Split-Path -Parent $source) -Recurse -Force -ErrorAction SilentlyContinue
}} catch {{
  $message = $_.Exception.Message
  Set-Stage '安装失败，正在恢复旧版本'
  try {{
    if (Test-Path -LiteralPath $backup -PathType Container) {{
      New-Item -ItemType Directory -Force -Path $target | Out-Null
      Copy-Tree $backup $target '正在恢复旧版本'
    }}
    $oldExe = Join-Path $target 'CodexLanBridge.exe'
    if (Test-Path -LiteralPath $oldExe -PathType Leaf) {{ Start-Process -FilePath $oldExe -WorkingDirectory $target }}
  }} catch {{
    $message += "`n回滚失败：" + $_.Exception.Message
  }}
  Add-Content -LiteralPath $log -Encoding UTF8 -Value ('Update failed at ' + (Get-Date -Format o) + ': ' + $message)
  $script:finished = $true
  $bar.Style = 'Continuous'
  $bar.Value = 0
  [Windows.Forms.MessageBox]::Show($message, '更新失败，已尝试恢复旧版本', 'OK', 'Error') | Out-Null
  $form.Close()
}}
""".strip()


def launch_replacement(new_app_dir: Path) -> None:
    if not getattr(sys, "frozen", False):
        raise RuntimeError("开发模式不能原地更新，请从 GitHub Release 安装")
    install_dir = Path(sys.executable).resolve().parent
    script = new_app_dir.parent / "apply-update.ps1"
    log_path = Path(os.environ.get("APPDATA", str(Path.home()))) / "CodexLanBridge" / "update.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        build_replacement_script(new_app_dir, install_dir, log_path, os.getpid()),
        encoding="utf-8-sig",
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-STA",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
