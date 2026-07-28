from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
import aiohttp

from codex_lan_bridge.auth import make_password_record
from codex_lan_bridge.desktop import capabilities
from codex_lan_bridge.host import HostBridge


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows desktop API only")
ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "skills" / "gugu-computer-use" / "scripts" / "gugu_computer.py"
TEST_APP = ROOT / "tests" / "desktop_test_app.py"


async def _wait_for_state(path: Path, predicate, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                state = {}
            if predicate(state):
                return state
        await asyncio.sleep(0.05)
    raise TimeoutError(f"state condition not met: {path}")


async def _run_cli(env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(CLIENT), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=30,
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result


def _image_point(metadata: dict, rect: dict) -> tuple[int, int]:
    source = metadata["source_rect"]
    center_x = rect["x"] + rect["width"] / 2
    center_y = rect["y"] + rect["height"] / 2
    return (
        round(center_x * metadata["width"] / source["width"]),
        round(center_y * metadata["height"] / source["height"]),
    )


@pytest.mark.asyncio
async def test_gugu_cli_real_window_input_and_stale_guard(tmp_path) -> None:
    if not capabilities()["interactive_desktop"]:
        pytest.skip("interactive Windows desktop is not available")
    token = uuid.uuid4().hex[:10]
    state_path = tmp_path / "state.json"
    command_path = tmp_path / "command.json"
    app_env = os.environ.copy()
    app_env.pop("QT_QPA_PLATFORM", None)
    app_process = subprocess.Popen(
        [sys.executable, str(TEST_APP), str(state_path), str(command_path), token],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=app_env,
    )
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="e2e-token",
        slave_bind_host="127.0.0.1",
        slave_port=0,
        api_bind_host="127.0.0.1",
        api_port=0,
        host_id="e2e-host",
        display_name="e2e-host",
    )
    await host.start()
    env = os.environ.copy()
    env["CODEX_LAN_BRIDGE_URL"] = host.api_url
    env["CODEX_LAN_BRIDGE_TOKEN"] = "e2e-token"
    image_path = tmp_path / "window.png"
    try:
        state = await _wait_for_state(state_path, lambda value: value.get("hwnd"))
        hwnd = str(state["hwnd"])
        windows = json.loads(
            (await _run_cli(env, "windows", "--target", "e2e-host", "--process", "python.*\\.exe$", "--title", token)).stdout
        )
        matches = [item for item in windows["windows"] if item["hwnd"] == state["hwnd"]]
        assert len(matches) == 1
        assert matches[0]["process_name"]

        await _run_cli(env, "activate", "--target", "e2e-host", "--hwnd", hwnd)
        await _run_cli(
            env,
            "screenshot",
            "--target",
            "e2e-host",
            "--hwnd",
            hwnd,
            "--client",
            "--out",
            str(image_path),
            "--max-width",
            "320",
        )
        metadata = json.loads(Path(f"{image_path}.json").read_text(encoding="utf-8"))
        assert metadata["client"] is True
        assert metadata["window"]["pid"] == state["pid"]
        assert metadata["capture_method"] == "screen-copy"
        assert metadata["image_sha256"]

        button_x, button_y = _image_point(metadata, state["button"])
        await _run_cli(
            env,
            "mouse",
            "--target",
            "e2e-host",
            "--action",
            "click",
            "--from-screenshot",
            str(image_path),
            "--x",
            str(button_x),
            "--y",
            str(button_y),
        )
        await _wait_for_state(state_path, lambda value: value.get("clicked") == 1)

        entry_x, entry_y = _image_point(metadata, state["entry"])
        await _run_cli(
            env,
            "mouse",
            "--target",
            "e2e-host",
            "--action",
            "click",
            "--from-screenshot",
            str(image_path),
            "--x",
            str(entry_x),
            "--y",
            str(entry_y),
        )
        await _run_cli(env, "type", "--target", "e2e-host", "--hwnd", hwnd, "--activate", "--text", "GuGu可靠")
        await _wait_for_state(state_path, lambda value: value.get("text") == "GuGu可靠")

        await _run_cli(env, "key", "--target", "e2e-host", "--hwnd", hwnd, "--activate", "--keys", "ctrl+a")
        await _run_cli(env, "type", "--target", "e2e-host", "--hwnd", hwnd, "--activate", "--text", "reset")
        await _wait_for_state(state_path, lambda value: value.get("text") == "reset")

        scroll_x = round(500 * metadata["width"] / metadata["source_rect"]["width"])
        scroll_y = round(340 * metadata["height"] / metadata["source_rect"]["height"])
        await _run_cli(
            env,
            "mouse",
            "--target",
            "e2e-host",
            "--action",
            "scroll",
            "--delta",
            "-120",
            "--from-screenshot",
            str(image_path),
            "--x",
            str(scroll_x),
            "--y",
            str(scroll_y),
        )
        await _wait_for_state(state_path, lambda value: value.get("wheel_delta") == -120)

        command_path.write_text(json.dumps({"minimize": True}), encoding="utf-8")
        await _wait_for_state(state_path, lambda value: value.get("minimized") is True)
        await _run_cli(env, "activate", "--target", "e2e-host", "--hwnd", hwnd)
        await _wait_for_state(state_path, lambda value: value.get("minimized") is False)

        command_path.write_text(json.dumps({"move": [420, 260]}), encoding="utf-8")
        await _wait_for_state(state_path, lambda value: value.get("geometry", {}).get("x") == 420)
        moved = await _run_cli(
            env,
            "mouse",
            "--target",
            "e2e-host",
            "--action",
            "click",
            "--from-screenshot",
            str(image_path),
            "--x",
            str(button_x),
            "--y",
            str(button_y),
            check=False,
        )
        assert moved.returncode != 0
        assert "geometry changed" in moved.stderr.lower()

        async with aiohttp.ClientSession(headers={"X-Bridge-Token": "e2e-token"}) as session:
            async with session.post(
                f"{host.api_url}/api/v1/targets/e2e-host/desktop/mouse",
                json={
                    "action": "click",
                    "button": "left",
                    "x": state["button"]["x"] + state["button"]["width"] // 2,
                    "y": state["button"]["y"] + state["button"]["height"] // 2,
                    "hwnd": int(hwnd),
                    "screenshot_guard": {
                        "captured_at": metadata["captured_at"],
                        "source_rect": metadata["source_rect"],
                        "client": True,
                        "hwnd": int(hwnd),
                        "window": metadata["window"],
                    },
                },
            ) as response:
                assert response.status == 400
                assert "geometry changed" in (await response.text()).lower()

        metadata["captured_at"] = time.time() - 300
        Path(f"{image_path}.json").write_text(json.dumps(metadata), encoding="utf-8")
        stale = await _run_cli(
            env,
            "mouse",
            "--target",
            "e2e-host",
            "--action",
            "click",
            "--from-screenshot",
            str(image_path),
            "--x",
            str(button_x),
            "--y",
            str(button_y),
            check=False,
        )
        assert stale.returncode != 0
        assert "stale" in stale.stderr.lower()
    finally:
        await host.stop()
        app_process.terminate()
        try:
            app_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            app_process.kill()
            app_process.wait(timeout=5)
