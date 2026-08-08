from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


DEFAULT_TIMEOUT = 120.0


def _config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "CodexLanBridge" / "skill_config.json"
    return Path.home() / "AppData" / "Roaming" / "CodexLanBridge" / "skill_config.json"


def _state_dir() -> Path:
    return _config_path().parent


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _local_identity() -> dict[str, str | None]:
    state_dir = _state_dir()
    client = _read_json(state_dir / "client_config.json")
    settings = _read_json(state_dir / "settings.json")
    mode = str(settings.get("last_mode") or "")
    mode_settings = settings.get(mode) if isinstance(settings.get(mode), dict) else {}
    return {
        "client_id": str(client.get("client_id") or "") or None,
        "display_name": str(mode_settings.get("display_name") or "") or None,
        "hostname": socket.gethostname(),
        "mode": mode or None,
    }


def _load_config() -> dict[str, str]:
    api_url = os.environ.get("CODEX_LAN_BRIDGE_URL")
    token = os.environ.get("CODEX_LAN_BRIDGE_TOKEN")
    if api_url and token:
        return {"api_url": api_url, "token": token}
    path = _config_path()
    if not path.exists():
        raise FileNotFoundError(f"Codex LAN Bridge skill config is missing: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("api_url") or not data.get("token"):
        raise ValueError(f"Codex LAN Bridge skill config is incomplete: {path}")
    return {"api_url": str(data["api_url"]), "token": str(data["token"])}


def _request(method: str, path: str, payload: dict | None, timeout: float) -> dict:
    config = _load_config()
    url = urljoin(config["api_url"].rstrip("/") + "/", path.lstrip("/"))
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"X-Bridge-Token": config["token"]}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"bridge HTTP {exc.code}: {detail}") from exc


def _post(args: argparse.Namespace, operation: str, payload: dict) -> dict:
    payload.setdefault("timeout_sec", args.timeout)
    return _request("POST", f"/api/v1/targets/{args.target}/desktop/{operation}", payload, args.timeout + 10)


def _print(data: dict) -> None:
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _window_payload(args: argparse.Namespace) -> dict:
    payload: dict = {}
    if getattr(args, "hwnd", None) is not None:
        payload["hwnd"] = args.hwnd
    return payload


def _annotate_targets(result: dict) -> dict:
    identity = _local_identity()
    request_origin = result.get("request_origin") or identity
    local_id = request_origin.get("client_id")
    targets = result.get("targets") if isinstance(result.get("targets"), list) else []
    result["targets"] = [
        item | {"is_current_machine": item.get("client_id") == local_id}
        for item in targets
        if isinstance(item, dict)
    ]
    result["request_origin"] = request_origin
    result["identity_note"] = (
        "peer/role describe bridge topology; use is_current_machine or request_origin to identify this Codex PC"
    )
    return result


def _image_format(destination: Path, requested: str | None) -> str:
    suffix = destination.suffix.lower()
    inferred = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png"}.get(suffix)
    if requested and requested != "auto":
        normalized = "jpeg" if requested == "jpg" else requested
        if inferred and inferred != normalized:
            raise ValueError(f"Screenshot extension {suffix} conflicts with --format {requested}")
        return normalized
    if inferred:
        return inferred
    raise ValueError("Screenshot output must end in .jpg, .jpeg, or .png, or specify --format")


def _validate_image(data: bytes, image_format: str) -> None:
    valid = data.startswith(b"\xff\xd8") if image_format == "jpeg" else data.startswith(b"\x89PNG\r\n\x1a\n")
    if not valid:
        raise ValueError(f"Bridge returned bytes that do not match {image_format}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_image_binding(image_path: Path, metadata: dict) -> None:
    expected = str(metadata.get("image_sha256") or "")
    if not expected:
        raise ValueError("Screenshot metadata is missing image_sha256; capture again")
    if not image_path.exists():
        raise ValueError(f"Screenshot file no longer exists: {image_path}")
    actual = _sha256(image_path.read_bytes())
    if actual != expected:
        raise ValueError("Screenshot file does not match its metadata; capture again")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_capture_consistency(result: dict, client: bool) -> None:
    window = result.get("window")
    if not isinstance(window, dict):
        raise ValueError("Screenshot window disappeared before identity could be verified")
    source = result.get("source_rect")
    if client and window.get("client_rect"):
        if not _rect_equal(source, window["client_rect"]):
            raise ValueError("Screenshot client geometry does not match the captured window")
    elif client:
        outer = window.get("rect") or {}
        if not source or not outer:
            raise ValueError("Screenshot geometry is incomplete")
        source_right = int(source.get("x", 0)) + int(source.get("width", 0))
        source_bottom = int(source.get("y", 0)) + int(source.get("height", 0))
        outer_right = int(outer.get("x", 0)) + int(outer.get("width", 0))
        outer_bottom = int(outer.get("y", 0)) + int(outer.get("height", 0))
        if not (
            int(outer.get("x", 0)) <= int(source.get("x", 0)) <= source_right <= outer_right
            and int(outer.get("y", 0)) <= int(source.get("y", 0)) <= source_bottom <= outer_bottom
        ):
            raise ValueError("Screenshot client geometry is outside the captured window")
    elif not _rect_equal(source, window.get("rect")):
        raise ValueError("Screenshot geometry does not match the captured window")


def _metadata_path(image_path: Path, override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    return image_path.with_suffix(image_path.suffix + ".json")


def _map_image_point(metadata: dict, x: int, y: int) -> dict:
    width = int(metadata.get("width") or 0)
    height = int(metadata.get("height") or 0)
    source = metadata.get("source_rect") or {}
    source_width = int(source.get("width") or 0)
    source_height = int(source.get("height") or 0)
    if min(width, height, source_width, source_height) <= 0:
        raise ValueError("Screenshot metadata is missing image or source dimensions")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"Image point ({x}, {y}) is outside {width}x{height}")
    mapped_x = min(source_width - 1, round(x * source_width / width))
    mapped_y = min(source_height - 1, round(y * source_height / height))
    if metadata.get("client") and metadata.get("hwnd"):
        return {"x": mapped_x, "y": mapped_y, "hwnd": int(metadata["hwnd"]), "space": "window-client"}
    return {
        "x": int(source.get("x") or 0) + mapped_x,
        "y": int(source.get("y") or 0) + mapped_y,
        "space": "virtual-screen",
    }


def _validate_screenshot_age(metadata: dict, max_age: float, allow_stale: bool) -> None:
    captured_at = float(metadata.get("captured_at") or 0)
    if captured_at <= 0:
        raise ValueError("Screenshot metadata is missing captured_at")
    age = max(0.0, time.time() - captured_at)
    if not allow_stale and max_age > 0 and age > max_age:
        raise ValueError(f"Screenshot is stale ({age:.1f}s > {max_age:.1f}s); capture again")


def _rect_equal(left: dict | None, right: dict | None) -> bool:
    keys = ("x", "y", "width", "height")
    return bool(left and right) and all(int(left.get(key, 0)) == int(right.get(key, 0)) for key in keys)


def _validate_live_screenshot_context(args: argparse.Namespace, metadata: dict) -> None:
    hwnd = metadata.get("hwnd")
    if hwnd:
        windows = _post(args, "windows", {"include_hidden": True, "limit": 1024}).get("windows", [])
        current = next((item for item in windows if int(item.get("hwnd") or 0) == int(hwnd)), None)
        if current is None:
            raise ValueError(f"Screenshot window no longer exists: {hwnd}")
        expected = metadata.get("window") or {}
        if expected.get("pid") and int(expected["pid"]) != int(current.get("pid") or 0):
            raise ValueError("Screenshot window identity changed; capture again")
        if expected.get("process_path") and expected["process_path"] != current.get("process_path"):
            raise ValueError("Screenshot window process changed; capture again")
        if expected.get("rect") and not _rect_equal(expected["rect"], current.get("rect")):
            raise ValueError("Screenshot window geometry changed; capture again")
        return
    virtual_screen = _post(args, "capabilities", {}).get("virtual_screen")
    if not _rect_equal(metadata.get("source_rect"), virtual_screen):
        raise ValueError("Virtual screen geometry changed; capture again")


def _screenshot_guard(metadata: dict) -> dict:
    return {
        "captured_at": metadata.get("captured_at"),
        "source_rect": metadata.get("source_rect"),
        "client": bool(metadata.get("client")),
        "hwnd": metadata.get("hwnd"),
        "window": metadata.get("window"),
    }


def cmd_targets(args: argparse.Namespace) -> None:
    _print(_annotate_targets(_request("GET", "/api/v1/targets", None, args.timeout)))


def cmd_identify(args: argparse.Namespace) -> None:
    result = _annotate_targets(_request("GET", "/api/v1/targets", None, args.timeout))
    matches = [item for item in result["targets"] if item.get("client_id") == args.target]
    if len(matches) != 1:
        raise ValueError(f"Target is not uniquely present: {args.target}")
    _print({"request_origin": result["request_origin"], "selected_target": matches[0]})


def cmd_capabilities(args: argparse.Namespace) -> None:
    _print(_post(args, "capabilities", {}))


def cmd_windows(args: argparse.Namespace) -> None:
    payload = {"include_hidden": args.include_hidden, "limit": args.limit}
    if args.title:
        payload["title"] = args.title
    if args.process:
        payload["process"] = args.process
    _print(_post(args, "windows", payload))


def cmd_screenshot(args: argparse.Namespace) -> None:
    destination = Path(args.out).expanduser().resolve()
    image_format = _image_format(destination, args.format)
    payload = _window_payload(args) | {
        "client": args.client,
        "print_window": not args.screen_copy,
        "topmost": not args.no_topmost,
        "topmost_settle_ms": args.topmost_settle_ms,
        "format": image_format,
        "quality": args.quality,
        "max_width": args.max_width,
    }
    result = _post(args, "screenshot", payload)
    encoded = result.pop("image_b64", None)
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("Bridge screenshot response is missing image_b64")
    data = base64.b64decode(encoded)
    _validate_image(data, image_format)
    if args.hwnd and not result.get("window"):
        windows = _post(args, "windows", {"include_hidden": True, "limit": 1024}).get("windows", [])
        result["window"] = next(
            (item for item in windows if int(item.get("hwnd") or 0) == int(args.hwnd)),
            None,
        )
    if args.hwnd:
        if not args.no_topmost and not result.get("temporary_topmost"):
            raise ValueError("Target bridge does not support temporary-topmost window screenshots")
        _validate_capture_consistency(result, args.client)
    metadata = result | {
        "target": args.target,
        "client": args.client,
        "format": image_format,
        "image_sha256": _sha256(data),
        "local_path": str(destination),
    }
    _atomic_write(destination, data)
    if not args.no_metadata:
        metadata_path = _metadata_path(destination, args.metadata_out)
        _atomic_write(
            metadata_path,
            (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        result["metadata_path"] = str(metadata_path)
    result["local_path"] = str(destination)
    _print(result)


def cmd_map_point(args: argparse.Namespace) -> None:
    metadata = _read_json(_metadata_path(Path(args.screenshot).expanduser().resolve(), args.metadata))
    _print(_map_image_point(metadata, args.x, args.y))


def cmd_activate(args: argparse.Namespace) -> None:
    _print(_post(args, "activate", {"hwnd": args.hwnd}))


def cmd_mouse(args: argparse.Namespace) -> None:
    if not args.from_screenshot and args.hwnd is None and not args.allow_absolute:
        raise ValueError("Raw virtual-screen mouse input requires --allow-absolute or --from-screenshot")
    payload = _window_payload(args) | {"action": args.action, "button": args.button}
    if args.from_screenshot:
        payload.pop("hwnd", None)
        metadata = _read_json(_metadata_path(Path(args.from_screenshot).expanduser().resolve(), args.metadata))
        if metadata.get("target") and metadata["target"] != args.target:
            raise ValueError("Screenshot metadata target does not match --target")
        if args.x is None or args.y is None:
            raise ValueError("--from-screenshot requires --x and --y in image pixels")
        _validate_image_binding(Path(args.from_screenshot).expanduser().resolve(), metadata)
        _validate_screenshot_age(metadata, args.max_screenshot_age, args.allow_stale_screenshot)
        _validate_live_screenshot_context(args, metadata)
        mapped = _map_image_point(metadata, args.x, args.y)
        payload.update({key: value for key, value in mapped.items() if key in {"x", "y", "hwnd"}})
        payload["screenshot_guard"] = _screenshot_guard(metadata)
    for name in ("x", "y", "delta", "count"):
        value = getattr(args, name)
        if value is not None and not (args.from_screenshot and name in {"x", "y"}):
            payload[name] = value
    if args.activate:
        payload["activate"] = True
    _print(_post(args, "mouse", payload))


def cmd_key(args: argparse.Namespace) -> None:
    if args.hwnd is None and not args.allow_foreground:
        raise ValueError("Untargeted key input requires --allow-foreground")
    payload = _window_payload(args) | {"keys": args.keys, "action": args.action, "repeat": args.repeat}
    if args.activate:
        payload["activate"] = True
    _print(_post(args, "key", payload))


def cmd_type(args: argparse.Namespace) -> None:
    if args.hwnd is None and not args.allow_foreground:
        raise ValueError("Untargeted text input requires --allow-foreground")
    text = Path(args.text_file).read_text(encoding="utf-8") if args.text_file else args.text
    payload = _window_payload(args) | {"text": text or "", "interval_ms": args.interval_ms}
    if args.activate:
        payload["activate"] = True
    _print(_post(args, "type", payload))


def cmd_batch(args: argparse.Namespace) -> None:
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    _print(_post(args, "batch", {"actions": data.get("actions") if isinstance(data, dict) else data}))


def cmd_availability(args: argparse.Namespace) -> None:
    action = args.availability_action
    payload: dict = {"action": action, "owner": args.owner}
    if action == "acquire":
        payload["ttl_sec"] = args.ttl
    elif action == "persistent-on":
        payload = {"action": "set_persistent", "enabled": True}
    elif action == "persistent-off":
        payload = {"action": "set_persistent", "enabled": False}
    _print(_post(args, "availability", payload))


def _target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", required=True)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gugu_computer.py")
    sub = parser.add_subparsers(dest="command", required=True)
    targets = sub.add_parser("targets"); targets.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT); targets.set_defaults(handler=cmd_targets)
    identify = sub.add_parser("identify"); _target(identify); identify.set_defaults(handler=cmd_identify)
    capabilities = sub.add_parser("capabilities"); _target(capabilities); capabilities.set_defaults(handler=cmd_capabilities)
    windows = sub.add_parser("windows"); _target(windows); windows.add_argument("--title"); windows.add_argument("--process"); windows.add_argument("--include-hidden", action="store_true"); windows.add_argument("--limit", type=int, default=256); windows.set_defaults(handler=cmd_windows)
    screenshot = sub.add_parser("screenshot"); _target(screenshot); screenshot.add_argument("--out", required=True); screenshot.add_argument("--hwnd", type=int); screenshot.add_argument("--client", action="store_true"); screenshot.add_argument("--screen-copy", action="store_true"); screenshot.add_argument("--no-topmost", action="store_true"); screenshot.add_argument("--topmost-settle-ms", type=int, default=100); screenshot.add_argument("--format", choices=["auto", "jpeg", "jpg", "png"], default="auto"); screenshot.add_argument("--quality", type=int, default=78); screenshot.add_argument("--max-width", type=int, default=1920); screenshot.add_argument("--metadata-out"); screenshot.add_argument("--no-metadata", action="store_true"); screenshot.set_defaults(handler=cmd_screenshot)
    map_point = sub.add_parser("map-point"); map_point.add_argument("--screenshot", required=True); map_point.add_argument("--metadata"); map_point.add_argument("--x", type=int, required=True); map_point.add_argument("--y", type=int, required=True); map_point.set_defaults(handler=cmd_map_point)
    activate = sub.add_parser("activate"); _target(activate); activate.add_argument("--hwnd", type=int, required=True); activate.set_defaults(handler=cmd_activate)
    mouse = sub.add_parser("mouse"); _target(mouse); mouse.add_argument("--action", choices=["move", "click", "double_click", "down", "up", "scroll", "hscroll"], required=True); mouse.add_argument("--button", choices=["left", "right", "middle"], default="left"); mouse.add_argument("--x", type=int); mouse.add_argument("--y", type=int); mouse.add_argument("--hwnd", type=int); mouse.add_argument("--delta", type=int); mouse.add_argument("--count", type=int); mouse.add_argument("--activate", action="store_true"); mouse.add_argument("--from-screenshot"); mouse.add_argument("--metadata"); mouse.add_argument("--max-screenshot-age", type=float, default=30.0); mouse.add_argument("--allow-stale-screenshot", action="store_true"); mouse.add_argument("--allow-absolute", action="store_true"); mouse.set_defaults(handler=cmd_mouse)
    key = sub.add_parser("key"); _target(key); key.add_argument("--keys", required=True); key.add_argument("--action", choices=["press", "down", "up"], default="press"); key.add_argument("--repeat", type=int, default=1); key.add_argument("--hwnd", type=int); key.add_argument("--activate", action="store_true"); key.add_argument("--allow-foreground", action="store_true"); key.set_defaults(handler=cmd_key)
    text = sub.add_parser("type"); _target(text); source = text.add_mutually_exclusive_group(required=True); source.add_argument("--text"); source.add_argument("--text-file"); text.add_argument("--interval-ms", type=int, default=0); text.add_argument("--hwnd", type=int); text.add_argument("--activate", action="store_true"); text.add_argument("--allow-foreground", action="store_true"); text.set_defaults(handler=cmd_type)
    batch = sub.add_parser("batch"); _target(batch); batch.add_argument("--file", required=True); batch.set_defaults(handler=cmd_batch)
    availability = sub.add_parser("availability"); _target(availability); availability.add_argument("availability_action", choices=["status", "acquire", "release", "persistent-on", "persistent-off"]); availability.add_argument("--owner", default="codex"); availability.add_argument("--ttl", type=int, default=1800); availability.set_defaults(handler=cmd_availability)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.handler(args)
        return 0
    except (HTTPError, URLError, FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
