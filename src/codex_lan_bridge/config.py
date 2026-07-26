from __future__ import annotations

import json
import os
from pathlib import Path

from .auth import PasswordRecord, make_password_record, new_secret_b64
from .constants import APP_NAME, DEFAULT_API_BIND_HOST, DEFAULT_API_PORT


def config_dir() -> Path:
    override = os.environ.get("CODEX_LAN_BRIDGE_CONFIG_DIR")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / "AppData" / "Roaming" / APP_NAME


def _read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def host_config_path() -> Path:
    return config_dir() / "host_config.json"


def skill_config_path() -> Path:
    return config_dir() / "skill_config.json"


def client_config_path() -> Path:
    return config_dir() / "client_config.json"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def load_settings() -> dict:
    return _read_json(
        settings_path(),
        {
            "last_mode": None,
            "host": {},
            "slave": {},
            "autostart": False,
            "keep_remote_available": False,
            "skipped_version": None,
        },
    )


def save_settings(data: dict) -> None:
    _write_json(settings_path(), data)


def update_settings(**changes: object) -> dict:
    data = load_settings()
    data.update(changes)
    save_settings(data)
    return data


def save_successful_host(*, port: int, api_port: int) -> None:
    data = load_settings()
    data["last_mode"] = "host"
    data["host"] = {"port": int(port), "api_port": int(api_port)}
    save_settings(data)


def save_successful_slave(
    *, host: str, port: int, api_port: int, password: str, display_name: str
) -> None:
    data = load_settings()
    data["last_mode"] = "slave"
    data["slave"] = {
        "host": host,
        "port": int(port),
        "api_port": int(api_port),
        "password": password,
        "display_name": display_name,
    }
    save_settings(data)


def set_skipped_version(version: str | None) -> None:
    update_settings(skipped_version=version)


def load_host_password_record() -> PasswordRecord | None:
    data = _read_json(host_config_path(), {})
    record = data.get("password_record")
    if not isinstance(record, dict):
        return None
    return PasswordRecord.from_dict(record)


def save_host_password(password: str) -> PasswordRecord:
    record = make_password_record(password)
    data = _read_json(host_config_path(), {})
    data["password_record"] = record.to_dict()
    _write_json(host_config_path(), data)
    return record


def load_or_create_client_id() -> str:
    data = _read_json(client_config_path(), {})
    client_id = data.get("client_id")
    if isinstance(client_id, str) and client_id:
        return client_id
    client_id = new_secret_b64(18).rstrip("=")
    data["client_id"] = client_id
    _write_json(client_config_path(), data)
    return client_id


def ensure_skill_config(api_port: int = DEFAULT_API_PORT) -> dict[str, str]:
    data = _read_json(skill_config_path(), {})
    token = data.get("token")
    if not isinstance(token, str) or not token:
        token = new_secret_b64(32)
    api_url = f"http://{DEFAULT_API_BIND_HOST}:{api_port}"
    config = {"api_url": api_url, "token": token}
    _write_json(skill_config_path(), config)
    return config


def load_skill_config() -> dict[str, str]:
    data = _read_json(skill_config_path(), {})
    api_url = data.get("api_url")
    token = data.get("token")
    if not isinstance(api_url, str) or not isinstance(token, str):
        raise FileNotFoundError(f"Skill config is missing or incomplete: {skill_config_path()}")
    return {"api_url": api_url, "token": token}
