from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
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


def test_screenshot_help_enables_temporary_topmost_by_default() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "screenshot", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "--no-topmost" in result.stdout
    assert "--topmost-settle-ms" in result.stdout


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


def test_screenshot_age_and_file_binding(tmp_path) -> None:
    module = _load_module()
    image = tmp_path / "capture.png"
    image.write_bytes(b"image-data")
    metadata = {
        "captured_at": time.time(),
        "image_sha256": module._sha256(b"image-data"),
    }
    module._validate_screenshot_age(metadata, 120, False)
    module._validate_image_binding(image, metadata)
    image.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="does not match"):
        module._validate_image_binding(image, metadata)
    metadata["captured_at"] = time.time() - 121
    with pytest.raises(ValueError, match="stale"):
        module._validate_screenshot_age(metadata, 120, False)


def test_capture_consistency_for_client_and_window() -> None:
    module = _load_module()
    window = {
        "rect": {"x": 10, "y": 10, "width": 640, "height": 480},
        "client_rect": {"x": 18, "y": 42, "width": 624, "height": 440},
    }
    module._validate_capture_consistency(
        {"window": window, "source_rect": window["client_rect"]},
        True,
    )
    module._validate_capture_consistency(
        {"window": window, "source_rect": window["rect"]},
        False,
    )
    with pytest.raises(ValueError, match="does not match"):
        module._validate_capture_consistency(
            {"window": window, "source_rect": {"x": 0, "y": 0, "width": 1, "height": 1}},
            False,
        )


def test_point_mapping_stays_inside_source_for_varied_geometries() -> None:
    module = _load_module()
    for image_width, image_height, source_width, source_height in (
        (320, 180, 2560, 1440),
        (1920, 1080, 3840, 2160),
        (777, 555, 1365, 911),
        (640, 480, 640, 480),
    ):
        metadata = {
            "width": image_width,
            "height": image_height,
            "source_rect": {"x": -1920, "y": -200, "width": source_width, "height": source_height},
            "client": False,
            "hwnd": None,
        }
        for x, y in ((0, 0), (image_width - 1, image_height - 1), (image_width // 2, image_height // 2)):
            mapped = module._map_image_point(metadata, x, y)
            assert -1920 <= mapped["x"] < -1920 + source_width
            assert -200 <= mapped["y"] < -200 + source_height


def test_atomic_write_replaces_existing_file(tmp_path) -> None:
    module = _load_module()
    target = tmp_path / "output.bin"
    target.write_bytes(b"old")
    module._atomic_write(target, b"new")
    assert target.read_bytes() == b"new"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["key", "--target", "x", "--keys", "a"], "--allow-foreground"),
        (["type", "--target", "x", "--text", "hello"], "--allow-foreground"),
        (["mouse", "--target", "x", "--action", "click", "--x", "1", "--y", "1"], "--allow-absolute"),
    ],
)
def test_cli_rejects_untargeted_input(arguments, message) -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), *arguments], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert message in result.stderr
