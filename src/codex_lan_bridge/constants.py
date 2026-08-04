from __future__ import annotations

import os
import sys
from pathlib import Path


def _bridge_variant() -> str:
    configured = str(os.environ.get("CODEX_LAN_BRIDGE_VARIANT") or "").strip().lower()
    if configured in {"main", "shadow"}:
        return configured
    executable = Path(sys.executable or sys.argv[0]).stem.lower()
    return "shadow" if executable == "codexshadowbridge" else "main"


BRIDGE_VARIANT = _bridge_variant()
IS_SHADOW = BRIDGE_VARIANT == "shadow"
APP_NAME = "CodexShadowBridge" if IS_SHADOW else "CodexLanBridge"
DISPLAY_NAME = "Codex影子桥" if IS_SHADOW else "Codex内网控制桥"
DEFAULT_SLAVE_BIND_HOST = "0.0.0.0"
DEFAULT_SLAVE_PORT = 8975 if IS_SHADOW else 8875
DEFAULT_API_BIND_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8976 if IS_SHADOW else 8876
# Desktop control adds optional routed operations but does not change the
# authentication/envelope format. Keep the released v1 protocol baseline so
# 1.0 and 1.1 nodes can coexist during GUI-driven rolling updates.
PROTOCOL_VERSION = 2
DEFAULT_COMMAND_TIMEOUT_SEC = 60
BRIDGE_CAPABILITIES = ("shell_jobs_v1", "user_session_start_v1")
HEARTBEAT_INTERVAL_SEC = 10
HEARTBEAT_TIMEOUT_SEC = 30
GITHUB_REPOSITORY = "asamhalshmyry9-svg/Codex-LAN-Control-Bridge"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
PACKAGE_NAME = "CodexShadowBridge-windows-x64.zip" if IS_SHADOW else "CodexLanBridge-windows-x64.zip"
