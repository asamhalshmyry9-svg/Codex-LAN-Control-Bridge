from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future
from typing import Any, Callable

from .auth import PasswordRecord
from .host import HostBridge
from .slave import SlaveClient


class _AsyncServiceThread:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_future: asyncio.Future[None] | None = None
        self._ready = threading.Event()
        self._failure: BaseException | None = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._failure is None

    def wait_ready(self, timeout: float | None = None) -> None:
        if not self._ready.wait(timeout):
            raise TimeoutError("Service did not start in time.")
        if self._failure is not None:
            raise self._failure

    def stop(self) -> None:
        if self._loop is None or self._stop_future is None:
            return
        if self._stop_future.done():
            return
        self._loop.call_soon_threadsafe(self._stop_future.set_result, None)
        if self._thread is not None:
            self._thread.join(timeout=5)


class HostRuntime(_AsyncServiceThread):
    def __init__(self) -> None:
        super().__init__()
        self.bridge: HostBridge | None = None

    def start(
        self,
        *,
        password_record: PasswordRecord,
        api_token: str,
        slave_bind_host: str,
        slave_port: int,
        api_bind_host: str,
        api_port: int,
        host_id: str,
        display_name: str | None = None,
        log_callback: Callable[[str], None] | None = None,
        targets_callback: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        if self.is_running():
            return
        self._ready.clear()
        self._failure = None

        def runner() -> None:
            try:
                asyncio.run(
                    self._async_main(
                        password_record=password_record,
                        api_token=api_token,
                        slave_bind_host=slave_bind_host,
                        slave_port=slave_port,
                        api_bind_host=api_bind_host,
                        api_port=api_port,
                        host_id=host_id,
                        display_name=display_name,
                        log_callback=log_callback,
                        targets_callback=targets_callback,
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaces through wait_ready
                self._failure = exc
                self._ready.set()

        self._thread = threading.Thread(target=runner, name="CodexLanBridgeHost", daemon=True)
        self._thread.start()
        self.wait_ready(timeout=10)

    async def _async_main(
        self,
        *,
        password_record: PasswordRecord,
        api_token: str,
        slave_bind_host: str,
        slave_port: int,
        api_bind_host: str,
        api_port: int,
        host_id: str,
        display_name: str | None,
        log_callback: Callable[[str], None] | None,
        targets_callback: Callable[[list[dict[str, Any]]], None] | None,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_future = self._loop.create_future()
        self.bridge = HostBridge(
            password_record=password_record,
            api_token=api_token,
            slave_bind_host=slave_bind_host,
            slave_port=slave_port,
            api_bind_host=api_bind_host,
            api_port=api_port,
            host_id=host_id,
            display_name=display_name,
            log_callback=log_callback,
            targets_callback=targets_callback,
        )
        await self.bridge.start()
        self._ready.set()
        try:
            await self._stop_future
        finally:
            await self.bridge.stop()

    def update_password(self, password_record: PasswordRecord) -> Future[Any]:
        if self._loop is None or self.bridge is None:
            raise RuntimeError("Host bridge is not running.")
        return asyncio.run_coroutine_threadsafe(self.bridge.update_password_record(password_record), self._loop)

    def send_request(self, target_id: str, op: str, payload: dict[str, Any] | None = None, timeout_sec: int | float = 120) -> Future[Any]:
        if self._loop is None or self.bridge is None:
            raise RuntimeError("Host bridge is not running.")
        return asyncio.run_coroutine_threadsafe(
            self.bridge.send_to_target(target_id, op, payload or {}, timeout_sec=timeout_sec),
            self._loop,
        )

    def disconnect_target(self, target_id: str) -> Future[Any]:
        if self._loop is None or self.bridge is None:
            raise RuntimeError("Host bridge is not running.")
        return asyncio.run_coroutine_threadsafe(self.bridge.disconnect_target(target_id), self._loop)

    def list_targets(self) -> list[dict[str, Any]]:
        if self.bridge is None:
            return []
        return self.bridge.targets()


class SlaveRuntime(_AsyncServiceThread):
    def __init__(self) -> None:
        super().__init__()
        self.client: SlaveClient | None = None

    def start(
        self,
        *,
        host: str,
        port: int,
        password: str,
        api_token: str,
        api_bind_host: str,
        api_port: int,
        display_name: str | None = None,
        client_id: str | None = None,
        auto_reconnect: bool = True,
        log_callback: Callable[[str], None] | None = None,
        connected_callback: Callable[[], None] | None = None,
    ) -> None:
        if self.is_running():
            return
        self._ready.clear()
        self._failure = None

        def runner() -> None:
            try:
                asyncio.run(
                    self._async_main(
                        host=host,
                        port=port,
                        password=password,
                        api_token=api_token,
                        api_bind_host=api_bind_host,
                        api_port=api_port,
                        display_name=display_name,
                        client_id=client_id,
                        auto_reconnect=auto_reconnect,
                        log_callback=log_callback,
                        connected_callback=connected_callback,
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaces through wait_ready
                self._failure = exc
                self._ready.set()

        self._thread = threading.Thread(target=runner, name="CodexLanBridgeSlave", daemon=True)
        self._thread.start()
        self.wait_ready(timeout=10)

    async def _async_main(
        self,
        *,
        host: str,
        port: int,
        password: str,
        api_token: str,
        api_bind_host: str,
        api_port: int,
        display_name: str | None,
        client_id: str | None,
        auto_reconnect: bool,
        log_callback: Callable[[str], None] | None,
        connected_callback: Callable[[], None] | None,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_future = self._loop.create_future()
        self.client = SlaveClient(
            host=host,
            port=port,
            password=password,
            api_token=api_token,
            api_bind_host=api_bind_host,
            api_port=api_port,
            display_name=display_name,
            client_id=client_id,
            auto_reconnect=auto_reconnect,
            log_callback=log_callback,
            connected_callback=connected_callback,
        )
        self._ready.set()
        runner_task = asyncio.create_task(self.client.run())
        try:
            await self._stop_future
        finally:
            await self.client.stop()
            runner_task.cancel()
            try:
                await runner_task
            except asyncio.CancelledError:
                pass
