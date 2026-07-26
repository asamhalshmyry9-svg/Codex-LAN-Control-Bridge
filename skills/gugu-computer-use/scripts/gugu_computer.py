from __future__ import annotations

import argparse
import base64
import json
import os
import sys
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


def cmd_targets(args: argparse.Namespace) -> None:
    _print(_request("GET", "/api/v1/targets", None, args.timeout))


def cmd_capabilities(args: argparse.Namespace) -> None:
    _print(_post(args, "capabilities", {}))


def cmd_windows(args: argparse.Namespace) -> None:
    payload = {"include_hidden": args.include_hidden, "limit": args.limit}
    if args.title:
        payload["title"] = args.title
    _print(_post(args, "windows", payload))


def cmd_screenshot(args: argparse.Namespace) -> None:
    payload = _window_payload(args) | {"client": args.client, "print_window": not args.screen_copy, "format": args.format, "quality": args.quality, "max_width": args.max_width}
    result = _post(args, "screenshot", payload)
    encoded = result.pop("image_b64")
    destination = Path(args.out).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(base64.b64decode(encoded))
    result["local_path"] = str(destination)
    _print(result)


def cmd_activate(args: argparse.Namespace) -> None:
    _print(_post(args, "activate", {"hwnd": args.hwnd}))


def cmd_mouse(args: argparse.Namespace) -> None:
    payload = _window_payload(args) | {"action": args.action, "button": args.button}
    for name in ("x", "y", "delta", "count"):
        value = getattr(args, name)
        if value is not None:
            payload[name] = value
    if args.activate:
        payload["activate"] = True
    _print(_post(args, "mouse", payload))


def cmd_key(args: argparse.Namespace) -> None:
    payload = _window_payload(args) | {"keys": args.keys, "action": args.action, "repeat": args.repeat}
    if args.activate:
        payload["activate"] = True
    _print(_post(args, "key", payload))


def cmd_type(args: argparse.Namespace) -> None:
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
    capabilities = sub.add_parser("capabilities"); _target(capabilities); capabilities.set_defaults(handler=cmd_capabilities)
    windows = sub.add_parser("windows"); _target(windows); windows.add_argument("--title"); windows.add_argument("--include-hidden", action="store_true"); windows.add_argument("--limit", type=int, default=256); windows.set_defaults(handler=cmd_windows)
    screenshot = sub.add_parser("screenshot"); _target(screenshot); screenshot.add_argument("--out", required=True); screenshot.add_argument("--hwnd", type=int); screenshot.add_argument("--client", action="store_true"); screenshot.add_argument("--screen-copy", action="store_true"); screenshot.add_argument("--format", choices=["jpeg", "png"], default="jpeg"); screenshot.add_argument("--quality", type=int, default=78); screenshot.add_argument("--max-width", type=int, default=1920); screenshot.set_defaults(handler=cmd_screenshot)
    activate = sub.add_parser("activate"); _target(activate); activate.add_argument("--hwnd", type=int, required=True); activate.set_defaults(handler=cmd_activate)
    mouse = sub.add_parser("mouse"); _target(mouse); mouse.add_argument("--action", choices=["move", "click", "double_click", "down", "up", "scroll", "hscroll"], required=True); mouse.add_argument("--button", choices=["left", "right", "middle"], default="left"); mouse.add_argument("--x", type=int); mouse.add_argument("--y", type=int); mouse.add_argument("--hwnd", type=int); mouse.add_argument("--delta", type=int); mouse.add_argument("--count", type=int); mouse.add_argument("--activate", action="store_true"); mouse.set_defaults(handler=cmd_mouse)
    key = sub.add_parser("key"); _target(key); key.add_argument("--keys", required=True); key.add_argument("--action", choices=["press", "down", "up"], default="press"); key.add_argument("--repeat", type=int, default=1); key.add_argument("--hwnd", type=int); key.add_argument("--activate", action="store_true"); key.set_defaults(handler=cmd_key)
    text = sub.add_parser("type"); _target(text); source = text.add_mutually_exclusive_group(required=True); source.add_argument("--text"); source.add_argument("--text-file"); text.add_argument("--interval-ms", type=int, default=0); text.add_argument("--hwnd", type=int); text.add_argument("--activate", action="store_true"); text.set_defaults(handler=cmd_type)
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
