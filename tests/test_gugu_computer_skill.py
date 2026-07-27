from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "gugu-computer-use" / "scripts" / "gugu_computer.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("gugu_computer", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_help_lists_desktop_and_availability_commands() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "screenshot" in result.stdout
    assert "availability" in result.stdout
    assert "batch" in result.stdout
    assert "identify" in result.stdout
    assert "map-point" in result.stdout


def test_env_config_uses_lan_bridge(monkeypatch) -> None:
    module = _load_module()
    monkeypatch.setenv("CODEX_LAN_BRIDGE_URL", "http://127.0.0.1:8876")
    monkeypatch.setenv("CODEX_LAN_BRIDGE_TOKEN", "token")
    assert module._load_config() == {"api_url": "http://127.0.0.1:8876", "token": "token"}


def test_targets_annotate_current_machine(monkeypatch, tmp_path) -> None:
    module = _load_module()
    state = tmp_path / "CodexLanBridge"
    state.mkdir()
    (state / "client_config.json").write_text('{"client_id":"peer-one"}', encoding="utf-8")
    (state / "settings.json").write_text(
        '{"last_mode":"slave","slave":{"display_name":"This PC"}}', encoding="utf-8"
    )
    monkeypatch.setattr(module, "_state_dir", lambda: state)
    result = module._annotate_targets(
        {"targets": [{"client_id": "host", "peer": "本机"}, {"client_id": "peer-one"}]}
    )
    assert result["request_origin"]["client_id"] == "peer-one"
    assert [item["is_current_machine"] for item in result["targets"]] == [False, True]


def test_targets_preserve_server_request_origin(monkeypatch, tmp_path) -> None:
    module = _load_module()
    monkeypatch.setattr(
        module,
        "_local_identity",
        lambda: {"client_id": "stale-local", "display_name": None, "hostname": "pc", "mode": "slave"},
    )
    result = module._annotate_targets(
        {
            "request_origin": {"client_id": "server-truth", "display_name": "Current PC"},
            "targets": [{"client_id": "server-truth"}, {"client_id": "stale-local"}],
        }
    )
    assert [item["is_current_machine"] for item in result["targets"]] == [True, False]


def test_screenshot_format_and_coordinate_mapping(tmp_path) -> None:
    module = _load_module()
    assert module._image_format(tmp_path / "capture.png", "auto") == "png"
    with pytest.raises(ValueError):
        module._image_format(tmp_path / "capture.png", "jpeg")
    metadata = {
        "width": 1920,
        "height": 1080,
        "source_rect": {"x": 100, "y": 200, "width": 3840, "height": 2160},
        "client": False,
        "hwnd": None,
    }
    assert module._map_image_point(metadata, 960, 540) == {
        "x": 2020,
        "y": 1280,
        "space": "virtual-screen",
    }
    metadata |= {"client": True, "hwnd": 123}
    assert module._map_image_point(metadata, 960, 540) == {
        "x": 1920,
        "y": 1080,
        "hwnd": 123,
        "space": "window-client",
    }
    assert module._map_image_point(metadata, 1919, 1079)["x"] == 3838
