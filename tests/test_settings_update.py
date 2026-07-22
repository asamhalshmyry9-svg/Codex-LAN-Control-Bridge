from __future__ import annotations

from codex_lan_bridge.config import (
    load_settings,
    save_successful_host,
    save_successful_slave,
    set_skipped_version,
)
from codex_lan_bridge.updater import is_newer, version_tuple


def test_successful_connections_are_saved() -> None:
    save_successful_host(port=8875, api_port=8876)
    assert load_settings()["last_mode"] == "host"
    assert load_settings()["host"] == {"port": 8875, "api_port": 8876}

    save_successful_slave(
        host="192.168.1.10",
        port=8875,
        api_port=8876,
        password="group-password",
        display_name="workstation",
    )
    settings = load_settings()
    assert settings["last_mode"] == "slave"
    assert settings["slave"]["host"] == "192.168.1.10"
    assert settings["slave"]["password"] == "group-password"


def test_skipped_release_and_version_comparison() -> None:
    set_skipped_version("1.1.0")
    assert load_settings()["skipped_version"] == "1.1.0"
    assert version_tuple("v1.10.2") == (1, 10, 2)
    assert is_newer("1.0.0", "1.0.1")
    assert not is_newer("1.0.0", "1.0.0")
