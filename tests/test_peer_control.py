from __future__ import annotations

import asyncio
import shutil

import aiohttp
import pytest

from codex_lan_bridge import __version__
from codex_lan_bridge.auth import make_password_record
from codex_lan_bridge.host import HostBridge
from codex_lan_bridge.slave import SlaveClient


async def _wait_for(predicate, timeout: float = 8.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("condition was not met")


async def _stop(client: SlaveClient, task: asyncio.Task) -> None:
    await client.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.mark.asyncio
async def test_slave_local_api_controls_host_self_and_other_slave() -> None:
    if shutil.which("powershell.exe") is None and shutil.which("pwsh.exe") is None:
        pytest.skip("PowerShell is not available")
    host = HostBridge(
        password_record=make_password_record("pw"),
        api_token="host-token",
        slave_bind_host="127.0.0.1",
        slave_port=0,
        api_bind_host="127.0.0.1",
        api_port=0,
        host_id="host-node",
        display_name="pytest-host",
    )
    await host.start()
    first = SlaveClient(
        host="127.0.0.1",
        port=host.slave_port,
        password="pw",
        api_token="first-token",
        api_port=0,
        client_id="peer-one",
        display_name="peer-one",
        auto_reconnect=False,
    )
    second = SlaveClient(
        host="127.0.0.1",
        port=host.slave_port,
        password="pw",
        api_token="second-token",
        api_port=0,
        client_id="peer-two",
        display_name="peer-two",
        auto_reconnect=False,
    )
    first_task = asyncio.create_task(first.run())
    second_task = asyncio.create_task(second.run())
    try:
        await _wait_for(lambda: len(host.targets()) == 3 and first.api_port != 0)
        headers = {"X-Bridge-Token": "first-token"}
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(f"{first.api_url}/api/v1/targets") as response:
                assert response.status == 200
                targets = await response.json()
                assert {item["client_id"] for item in targets["targets"]} == {
                    "host-node",
                    "peer-one",
                    "peer-two",
                }
                assert targets["request_origin"]["client_id"] == "peer-one"
                assert targets["request_origin"]["bridge_version"] == __version__
                current = [item for item in targets["targets"] if item["is_current_machine"]]
                assert [item["client_id"] for item in current] == ["peer-one"]
                host_target = next(item for item in targets["targets"] if item["client_id"] == "host-node")
                assert host_target["is_bridge_host"] is True
                assert host_target["bridge_version"] == __version__
                assert "shell_jobs_v1" in host_target["capabilities"]
                assert all("shell_jobs_v1" in item["capabilities"] for item in targets["targets"])
            for target, marker in (
                ("host-node", "from-host"),
                ("peer-one", "from-self"),
                ("peer-two", "from-other-peer"),
            ):
                async with session.post(
                    f"{first.api_url}/api/v1/targets/{target}/shell",
                    json={"command": f"Write-Output {marker}", "timeout_sec": 10},
                ) as response:
                    assert response.status == 200, await response.text()
                    result = await response.json()
                    assert marker in result["stdout"]
            execution_id = "peer-cancel-test"
            async with session.post(
                f"{first.api_url}/api/v1/targets/peer-two/shell/start",
                json={
                    "execution_id": execution_id,
                    "command": "Start-Sleep -Seconds 60",
                    "timeout_sec": 60,
                },
            ) as response:
                assert response.status == 202, await response.text()
            for _ in range(100):
                async with session.get(
                    f"{first.api_url}/api/v1/targets/peer-two/shell/{execution_id}"
                ) as response:
                    assert response.status == 200, await response.text()
                    status = await response.json()
                if status.get("root_pid"):
                    break
                await asyncio.sleep(0.02)
            assert status["state"] == "running"
            async with session.post(
                f"{first.api_url}/api/v1/targets/peer-two/shell/{execution_id}/cancel"
            ) as response:
                assert response.status == 200, await response.text()
                cancelled = await response.json()
            assert cancelled["state"] == "cancelled"
            assert cancelled["result"]["cleanup"]["verified"] is True
            async with session.post(
                f"{first.api_url}/api/v1/targets/host-node/desktop/activate",
                json={"hwnd": 0},
            ) as response:
                assert response.status == 422, await response.text()
                assert "Window does not exist" in await response.text()
    finally:
        await _stop(first, first_task)
        await _stop(second, second_task)
        await host.stop()
