from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest

from codex_lan_bridge.auth import make_password_record
from codex_lan_bridge.host import HostBridge
from codex_lan_bridge.slave import SlaveClient


SKILL_CLIENT = Path(__file__).resolve().parents[1] / "skills" / "codex-lan-bridge" / "scripts" / "bridge_client.py"


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("condition was not met")


async def _stop_slave_task(slave: SlaveClient, task: asyncio.Task) -> None:
    await slave.stop()
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.mark.asyncio
async def test_host_slave_file_api_round_trip(tmp_path) -> None:
    token = "test-token"
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token=token,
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
        api_token="token",
        api_port=0,
        display_name="pytest-slave",
        client_id="pytest-client",
        auto_reconnect=False,
    )
    slave_task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        headers = {"X-Bridge-Token": token}
        remote_file = tmp_path / "remote" / "hello.txt"
        local_file = tmp_path / "local.txt"
        local_file.write_text("from-host", encoding="utf-8")
        pulled_file = tmp_path / "pulled.txt"

        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(f"{host.api_url}/api/v1/targets") as response:
                assert response.status == 200
                targets = await response.json()
                assert {item["client_id"] for item in targets["targets"]} == {"host", "pytest-client"}

            async with session.post(
                f"{host.api_url}/api/v1/targets/default/fs/push",
                json={"local": str(local_file), "remote": str(remote_file)},
            ) as response:
                assert response.status == 200

            async with session.post(
                f"{host.api_url}/api/v1/targets/default/fs/read",
                json={"path": str(remote_file)},
            ) as response:
                assert response.status == 200
                body = await response.json()
                assert body["size"] == len("from-host")

            async with session.post(
                f"{host.api_url}/api/v1/targets/default/fs/pull",
                json={"remote": str(remote_file), "local": str(pulled_file)},
            ) as response:
                assert response.status == 200
                assert pulled_file.read_text(encoding="utf-8") == "from-host"
    finally:
        await _stop_slave_task(slave, slave_task)
        await host.stop()


@pytest.mark.asyncio
async def test_shell_command_over_bridge(tmp_path) -> None:
    if shutil.which("powershell.exe") is None and shutil.which("pwsh.exe") is None:
        pytest.skip("PowerShell is not available")
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="token",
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
        api_token="token",
        api_port=0,
        display_name="pytest-slave",
        client_id="pytest-client",
        auto_reconnect=False,
    )
    slave_task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        result = await host.send_to_target("default", "shell", {"command": "Write-Output bridge-ok", "timeout_sec": 10})
        assert result["exit_code"] == 0
        assert "bridge-ok" in result["stdout"]
    finally:
        await _stop_slave_task(slave, slave_task)
        await host.stop()


@pytest.mark.asyncio
async def test_password_change_disconnects_slave() -> None:
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="token",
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
        api_token="token",
        api_port=0,
        display_name="pytest-slave",
        client_id="pytest-client",
        auto_reconnect=False,
    )
    slave_task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        await host.update_password_record(make_password_record("new-pw"))
        await _wait_for(lambda: len(host.targets()) == 1)
    finally:
        await _stop_slave_task(slave, slave_task)
        await host.stop()


@pytest.mark.asyncio
async def test_skill_client_calls_local_api() -> None:
    token = "token"
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token=token,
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
        api_token="token",
        api_port=0,
        display_name="pytest-slave",
        client_id="pytest-client",
        auto_reconnect=False,
    )
    slave_task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        env = os.environ.copy()
        env["CODEX_LAN_BRIDGE_URL"] = host.api_url
        env["CODEX_LAN_BRIDGE_TOKEN"] = token
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, str(SKILL_CLIENT), "targets"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

        assert result.returncode == 0, result.stderr
        assert {item["client_id"] for item in json.loads(result.stdout)["targets"]} == {"host", "pytest-client"}
    finally:
        await _stop_slave_task(slave, slave_task)
        await host.stop()


@pytest.mark.asyncio
async def test_skill_client_ps_file_grep_and_chunked_pull(tmp_path) -> None:
    if shutil.which("powershell.exe") is None and shutil.which("pwsh.exe") is None:
        pytest.skip("PowerShell is not available")
    token = "token"
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token=token,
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
        api_token="token",
        api_port=0,
        display_name="pytest-slave",
        client_id="pytest-client",
        auto_reconnect=False,
    )
    slave_task = asyncio.create_task(slave.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 2)
        env = os.environ.copy()
        env["CODEX_LAN_BRIDGE_URL"] = host.api_url
        env["CODEX_LAN_BRIDGE_TOKEN"] = token

        ps1 = tmp_path / "script.ps1"
        ps1.write_text("$x = 'ps-file-ok'\nWrite-Output $x\n", encoding="utf-8")
        ps_result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, str(SKILL_CLIENT), "ps-file", "--script", str(ps1), "--timeout", "20"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert ps_result.returncode == 0, ps_result.stderr
        ps_output = json.loads(ps_result.stdout)
        assert "ps-file-ok" in ps_output["stdout"]
        assert ps_output["execution_id"] in ps_result.stderr
        assert ps_output["cleanup"]["verified"] is True

        remote_log = tmp_path / "starsector.log"
        remote_log.write_text("noise\nCampaignCoopCombat ready\nERROR boom\n", encoding="utf-8")
        grep_result = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                str(SKILL_CLIENT),
                "grep",
                "--path",
                str(remote_log),
                "--pattern",
                "CampaignCoopCombat|ERROR",
                "--last",
                "10",
                "--line-number",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert grep_result.returncode == 0, grep_result.stderr
        grep_json = json.loads(grep_result.stdout)
        assert "2:CampaignCoopCombat ready" in grep_json["text"]
        assert "3:ERROR boom" in grep_json["text"]

        remote_file = tmp_path / "remote.bin"
        remote_file.write_bytes((b"abcdef0123456789" * 8192))
        local_file = tmp_path / "pulled.bin"
        pull_result = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                str(SKILL_CLIENT),
                "pull",
                "--remote",
                str(remote_file),
                "--local",
                str(local_file),
                "--chunk-size",
                "32k",
                "--timeout",
                "20",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert pull_result.returncode == 0, pull_result.stderr
        assert local_file.read_bytes() == remote_file.read_bytes()
        assert json.loads(pull_result.stdout)["hash_match"] is True

        push_source = tmp_path / "push-source.bin"
        push_source.write_bytes((b"managed-chunk" * 220_000))
        push_destination = tmp_path / "push-destination.bin"
        push_result = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                str(SKILL_CLIENT),
                "push",
                "--local",
                str(push_source),
                "--remote",
                str(push_destination),
                "--chunk-threshold",
                "1m",
                "--chunk-size",
                "1m",
                "--timeout",
                "30",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert push_result.returncode == 0, push_result.stderr
        push_json = json.loads(push_result.stdout)
        assert push_json["mode"] == "chunked"
        assert push_json["hash_match"] is True
        assert push_destination.read_bytes() == push_source.read_bytes()
    finally:
        await _stop_slave_task(slave, slave_task)
        await host.stop()
