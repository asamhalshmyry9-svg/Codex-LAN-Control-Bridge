from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .constants import GITHUB_RELEASES_API


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    page_url: str
    download_url: str
    name: str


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
        (item for item in assets if item.get("name") == "CodexLanBridge-windows-x64.zip"),
        None,
    )
    if not asset:
        raise RuntimeError("最新版本缺少 Windows 更新包")
    return ReleaseInfo(
        version=str(data.get("tag_name") or "").lstrip("vV"),
        page_url=str(data.get("html_url") or ""),
        download_url=str(asset["browser_download_url"]),
        name=str(data.get("name") or data.get("tag_name") or ""),
    )


def is_newer(current: str, latest: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def download_release(release: ReleaseInfo) -> Path:
    work = Path(tempfile.mkdtemp(prefix="CodexLanBridgeUpdate-"))
    archive = work / "update.zip"
    request = urllib.request.Request(release.download_url, headers={"User-Agent": "CodexLanBridge"})
    with urllib.request.urlopen(request, timeout=120) as response, archive.open("wb") as handle:
        while chunk := response.read(1024 * 1024):
            handle.write(chunk)
    extract_dir = work / "new"
    with zipfile.ZipFile(archive) as package:
        package.extractall(extract_dir)
    candidates = list(extract_dir.rglob("CodexLanBridge.exe"))
    if not candidates:
        raise RuntimeError("更新包中没有 CodexLanBridge.exe")
    return candidates[0].parent


def launch_replacement(new_app_dir: Path) -> None:
    if not getattr(sys, "frozen", False):
        raise RuntimeError("开发模式不能原地更新，请从 GitHub Release 安装")
    install_dir = Path(sys.executable).resolve().parent
    script = new_app_dir.parent / "apply-update.ps1"
    log_path = Path(os.environ.get("APPDATA", str(Path.home()))) / "CodexLanBridge" / "update.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                f"$pidToWait = {os.getpid()}",
                f"$source = '{str(new_app_dir).replace(chr(39), chr(39) * 2)}'",
                f"$target = '{str(install_dir).replace(chr(39), chr(39) * 2)}'",
                f"$log = '{str(log_path).replace(chr(39), chr(39) * 2)}'",
                "Wait-Process -Id $pidToWait -ErrorAction SilentlyContinue",
                "Get-ChildItem -LiteralPath $source -Force | ForEach-Object {",
                "  Copy-Item -LiteralPath $_.FullName -Destination $target -Recurse -Force",
                "}",
                "$exe = Join-Path $target 'CodexLanBridge.exe'",
                "Start-Process -FilePath $exe",
                "Add-Content -LiteralPath $log -Encoding UTF8 -Value ('Updated at ' + (Get-Date -Format o))",
                "Remove-Item -LiteralPath (Split-Path -Parent $source) -Recurse -Force -ErrorAction SilentlyContinue",
            ]
        ),
        encoding="utf-8",
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
