from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest

from codex_lan_bridge import __version__
from codex_lan_bridge.auth import make_password_record
from codex_lan_bridge import desktop
from codex_lan_bridge.desktop import (
    AvailabilityGuard,
    DesktopOperationError,
    activate,
    batch,
    capabilities,
    list_windows,
    screenshot,
)
from codex_lan_bridge.host import HostBridge
from codex_lan_bridge.slave import SlaveClient


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows desktop API only")
GUGU_CLIENT = Path(__file__).resolve().parents[1] / "skills" / "gugu-computer-use" / "scripts" / "gugu_computer.py"


def test_capabilities_reports_desktop_and_availability_operation() -> None:
    result = capabilities()
    assert result["platform"] == "windows"
    assert result["bridge_version"] == __version__
    assert result["virtual_screen"]["width"] > 0
    assert "screenshot" in result["operations"]
    assert "availability" in result["operations"]


def test_availability_guard_temporary_and_persistent_modes() -> None:
    guard = AvailabilityGuard()
    acquired = guard.acquire("pytest", 60)
    assert acquired["temporary"] is True
    assert acquired["requested"] is True
    assert acquired["active"] is True
    assert "pytest" in acquired["leases"]
    persistent = guard.set_persistent(True)
    assert persistent["persistent"] is True
    assert persistent["manual_lock_and_sleep_allowed"] is True
    released = guard.release("pytest")
    assert released["temporary"] is False
    guard.set_persistent(False)


def test_visible_desktop_screenshot_encodes_image() -> None:
    if not capabilities()["interactive_desktop"]:
        pytest.skip("interactive Windows desktop is not available")
    result = screenshot({"format": "jpeg", "quality": 55, "max_width": 640})
    assert result["mime_type"] == "image/jpeg"
    assert result["width"] <= 640
    assert result["coordinate_mapping"]["image_to_source_scale_x"] >= 1
    assert result["coordinate_mapping"]["mouse_space"] == "virtual-screen"
    assert len(base64.b64decode(result["image_b64"])) == result["bytes"]


def test_window_capture_temporarily_sets_and_restores_topmost(monkeypatch) -> None:
    topmost = False
    events = []

    def fake_is_topmost(_hwnd):
        return topmost

    def fake_set_topmost(_hwnd, enabled):
        nonlocal topmost
        topmost = enabled
        events.append(enabled)

    def fake_capture(*_args):
        assert topmost is True
        events.append("capture")
        return b"pixels"

    monkeypatch.setattr(desktop, "_window_is_topmost", fake_is_topmost)
    monkeypatch.setattr(desktop, "_set_window_topmost", fake_set_topmost)
    monkeypatch.setattr(desktop, "_capture_bgra", fake_capture)
    raw, state = desktop._capture_with_temporary_topmost(
        0, 0, 10, 10, 123, False, enabled=True, settle_ms=0
    )
    assert raw == b"pixels"
    assert events == [True, "capture", False]
    assert state == {
        "requested": True,
        "was_topmost": False,
        "applied": True,
        "restored": True,
        "settle_ms": 0,
    }


def test_window_capture_restores_topmost_after_capture_failure(monkeypatch) -> None:
    topmost = False

    def fake_is_topmost(_hwnd):
        return topmost

    def fake_set_topmost(_hwnd, enabled):
        nonlocal topmost
        topmost = enabled

    monkeypatch.setattr(desktop, "_window_is_topmost", fake_is_topmost)
    monkeypatch.setattr(desktop, "_set_window_topmost", fake_set_topmost)
    monkeypatch.setattr(desktop, "_capture_bgra", lambda *_args: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        desktop._capture_with_temporary_topmost(
            0, 0, 10, 10, 123, False, enabled=True, settle_ms=0
        )
    assert topmost is False


def test_window_listing_includes_process_identity() -> None:
    result = list_windows({"limit": 256})
    assert result["windows"]
    assert all("process_name" in item and "process_path" in item for item in result["windows"])
    candidate = next((item for item in result["windows"] if item["process_name"]), None)
    if candidate is None:
        pytest.skip("no queryable window process is available")
    filtered = list_windows({"process": f"^{re.escape(candidate['process_name'])}$", "limit": 256})
    assert filtered["windows"]
    assert all(item["process_name"].lower() == candidate["process_name"].lower() for item in filtered["windows"])


def test_activate_accepts_current_foreground_window() -> None:
    foreground = list_windows({"limit": 256})["foreground_hwnd"]
    if not foreground:
        pytest.skip("no foreground window is available")
    result = activate({"hwnd": foreground})
    assert result["hwnd"] == foreground
    assert "activated" in result


def test_failed_activation_blocks_mouse_input(monkeypatch) -> None:
    class FakeUser32:
        def IsWindow(self, _hwnd):
            return True

        def ShowWindow(self, _hwnd, _mode):
            return True

        def ShowWindowAsync(self, _hwnd, _mode):
            return True

        def IsIconic(self, _hwnd):
            return False

        def GetForegroundWindow(self):
            return 111

        def GetWindowThreadProcessId(self, _hwnd, _pid):
            return 7

        def AttachThreadInput(self, *_args):
            return True

        def BringWindowToTop(self, _hwnd):
            return True

        def SetForegroundWindow(self, _hwnd):
            return False

        def SetActiveWindow(self, _hwnd):
            return 0

        def SetFocus(self, _hwnd):
            return 0

    class FakeKernel32:
        def GetCurrentThreadId(self):
            return 3

    sent = []
    monkeypatch.setattr(desktop, "user32", FakeUser32())
    monkeypatch.setattr(desktop, "kernel32", FakeKernel32())
    monkeypatch.setattr(desktop, "_send_inputs", lambda items: sent.extend(items))
    with pytest.raises(DesktopOperationError, match="Input was not sent"):
        desktop.mouse({"action": "click", "button": "left", "hwnd": 222, "activate": True, "x": 10, "y": 10})
    assert len(sent) == 2
    assert all(item.type == desktop.INPUT_KEYBOARD for item in sent)


def test_batch_releases_held_inputs_on_error(monkeypatch) -> None:
    key_events = []
    mouse_events = []

    class Guard:
        def acquire(self, *_args, **_kwargs):
            return {}

    def fake_key(payload):
        result = {"keys": payload["keys"] if isinstance(payload["keys"], list) else [payload["keys"]], "action": payload["action"]}
        key_events.append(result)
        return result

    def fake_mouse(payload):
        result = {"button": payload.get("button", "left"), "action": payload["action"]}
        mouse_events.append(result)
        return result

    monkeypatch.setattr(desktop, "get_availability_guard", lambda: Guard())
    monkeypatch.setattr(desktop, "key", fake_key)
    monkeypatch.setattr(desktop, "mouse", fake_mouse)
    with pytest.raises(DesktopOperationError, match="does not allow"):
        batch(
            {
                "actions": [
                    {"op": "key", "keys": ["ctrl"], "action": "down"},
                    {"op": "mouse", "button": "left", "action": "down"},
                    {"op": "screenshot"},
                ]
            }
        )
    assert key_events[-1] == {"keys": ["ctrl"], "action": "up"}
    assert mouse_events[-1] == {"button": "left", "action": "up"}


def test_batch_auto_releases_unbalanced_success(monkeypatch) -> None:
    events = []

    class Guard:
        def acquire(self, *_args, **_kwargs):
            return {}

    def fake_key(payload):
        result = {"keys": payload["keys"] if isinstance(payload["keys"], list) else [payload["keys"]], "action": payload["action"]}
        events.append(result)
        return result

    monkeypatch.setattr(desktop, "get_availability_guard", lambda: Guard())
    monkeypatch.setattr(desktop, "key", fake_key)
    result = batch({"actions": [{"op": "key", "keys": ["shift"], "action": "down"}]})
    assert result["auto_released"] == [{"keys": ["shift"], "action": "up"}]
    assert events[-1]["action"] == "up"


async def _wait_for(predicate, timeout: float = 8.0) -> None:
    import asyncio

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("condition was not met")


@pytest.mark.asyncio
async def test_desktop_api_routes_to_another_peer() -> None:
    import asyncio

    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="host-token",
        slave_bind_host="127.0.0.1",
        slave_port=0,
        api_bind_host="127.0.0.1",
        api_port=0,
    )
    await host.start()
    slave = SlaveClient(
        host="127.0.0.1",
        port=host.slave_port,
        password="pw",
        api_token="slave-token",
        api_port=0,
        client_id="desktop-peer",
        display_name="desktop-peer",
        auto_reconnect=False,
    )
    task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        async with aiohttp.ClientSession(headers={"X-Bridge-Token": "host-token"}) as session:
            async with session.post(
                f"{host.api_url}/api/v1/targets/desktop-peer/desktop/capabilities",
                json={},
            ) as response:
                assert response.status == 200, await response.text()
                result = await response.json()
                assert result["platform"] == "windows"
                assert "mouse" in result["operations"]
    finally:
        await slave.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await host.stop()


@pytest.mark.asyncio
async def test_gugu_cli_captures_host_desktop(tmp_path) -> None:
    import asyncio

    if not capabilities()["interactive_desktop"]:
        pytest.skip("interactive Windows desktop is not available")
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="host-token",
        slave_bind_host="127.0.0.1",
        slave_port=0,
        api_bind_host="127.0.0.1",
        api_port=0,
    )
    await host.start()
    output = tmp_path / "desktop.jpg"
    env = os.environ.copy()
    env["CODEX_LAN_BRIDGE_URL"] = host.api_url
    env["CODEX_LAN_BRIDGE_TOKEN"] = "host-token"
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                str(GUGU_CLIENT),
                "screenshot",
                "--target",
                "host",
                "--out",
                str(output),
                "--max-width",
                "320",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        metadata = json.loads(result.stdout)
        assert metadata["local_path"] == str(output.resolve())
        assert output.read_bytes().startswith(b"\xff\xd8")
    finally:
        await host.stop()
