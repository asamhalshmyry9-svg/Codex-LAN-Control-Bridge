from __future__ import annotations

import asyncio
import getpass
import socket
import uuid
from typing import Any, Callable

from aiohttp import ClientSession, ClientWebSocketResponse, WSMsgType, web

from . import __version__
from .auth import build_challenge_response
from .config import load_or_create_client_id
from .constants import (
    BRIDGE_CAPABILITIES,
    DEFAULT_API_BIND_HOST,
    DEFAULT_API_PORT,
    DEFAULT_SLAVE_PORT,
    HEARTBEAT_INTERVAL_SEC,
    PROTOCOL_VERSION,
)
from .desktop import execute_desktop_operation_async, get_availability_guard
from .fs_ops import execute_fs_operation, pack_path, unpack_package
from .protocol import (
    BridgeProtocolError,
    BridgeRemoteError,
    Envelope,
    error_response,
    event,
    parse_message,
    remote_error_http_status,
    request,
    success_response,
)
from .shell import ShellExecutionManager

LogCallback = Callable[[str], None]
ConnectedCallback = Callable[[], None]


def _raise_remote_http(exc: BridgeRemoteError) -> None:
    status = remote_error_http_status(exc.code)
    exception = {
        400: web.HTTPBadRequest,
        403: web.HTTPForbidden,
        404: web.HTTPNotFound,
        502: web.HTTPBadGateway,
        504: web.HTTPGatewayTimeout,
    }.get(status, web.HTTPUnprocessableEntity)
    raise exception(text=str(exc)) from exc


class SlaveClient:
    def __init__(
        self,
        *,
        host: str,
        port: int = DEFAULT_SLAVE_PORT,
        password: str,
        api_token: str,
        api_bind_host: str = DEFAULT_API_BIND_HOST,
        api_port: int = DEFAULT_API_PORT,
        display_name: str | None = None,
        client_id: str | None = None,
        auto_reconnect: bool = True,
        log_callback: LogCallback | None = None,
        connected_callback: ConnectedCallback | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.password = password
        self.api_token = api_token
        self.api_bind_host = api_bind_host
        self.api_port = api_port
        self.display_name = display_name or socket.gethostname()
        self.client_id = client_id or load_or_create_client_id()
        self.auto_reconnect = auto_reconnect
        self.log_callback = log_callback
        self.connected_callback = connected_callback
        self._stop_event: asyncio.Event | None = None
        self._ws: ClientWebSocketResponse | None = None
        self._api_runner: web.AppRunner | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._shell = ShellExecutionManager()

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}/slave"

    @property
    def api_url(self) -> str:
        return f"http://{self.api_bind_host}:{self.api_port}"

    async def run(self) -> None:
        get_availability_guard()
        self._stop_event = asyncio.Event()
        await self._start_api()
        try:
            while not self._stop_event.is_set():
                try:
                    await self._run_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._log(f"连接失败或中断：{exc}")
                if not self.auto_reconnect or self._stop_event.is_set():
                    break
                self._log("3 秒后自动重连")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self._shell.stop()
            await self._stop_api()
            self._fail_pending("connection stopped")
            self._log("从机服务已停止")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(message)

    async def _start_api(self) -> None:
        app = web.Application()
        app.router.add_get("/api/v1/targets", self._api_targets)
        app.router.add_post("/api/v1/targets/{target_id}/shell/start", self._api_shell_start)
        app.router.add_get("/api/v1/targets/{target_id}/shell/{execution_id}", self._api_shell_status)
        app.router.add_post(
            "/api/v1/targets/{target_id}/shell/{execution_id}/cancel", self._api_shell_cancel
        )
        app.router.add_post("/api/v1/targets/{target_id}/shell", self._api_shell)
        app.router.add_post("/api/v1/targets/{target_id}/fs/{operation}", self._api_fs)
        app.router.add_post("/api/v1/targets/{target_id}/desktop/{operation}", self._api_desktop)
        self._api_runner = web.AppRunner(app, handler_cancellation=True)
        await self._api_runner.setup()
        site = web.TCPSite(self._api_runner, self.api_bind_host, self.api_port)
        await site.start()
        server = getattr(site, "_server", None)
        sockets = getattr(server, "sockets", None)
        if sockets:
            self.api_port = int(sockets[0].getsockname()[1])
        self._log(f"本地 Skill API 已启动：{self.api_url}")

    async def _stop_api(self) -> None:
        if self._api_runner is not None:
            await self._api_runner.cleanup()
            self._api_runner = None

    async def _run_once(self) -> None:
        async with ClientSession() as session:
            self._log(f"正在连接主机：{self.url}")
            async with session.ws_connect(self.url, heartbeat=20) as ws:
                self._ws = ws
                await self._authenticate(ws)
                self._log("已加入内网控制组")
                if self.connected_callback:
                    self.connected_callback()
                heartbeat_task = asyncio.create_task(self._heartbeat_loop(ws))
                try:
                    async for msg in ws:
                        if self._stop_event and self._stop_event.is_set():
                            break
                        if msg.type != WSMsgType.TEXT:
                            continue
                        try:
                            envelope = parse_message(msg.data)
                        except BridgeProtocolError as exc:
                            self._log(f"无法解析主机消息：{exc}")
                            continue
                        if envelope.type == "request":
                            asyncio.create_task(self._handle_execution_request(ws, envelope))
                        elif envelope.type == "response":
                            self._resolve_response(envelope)
                        elif envelope.type == "event" and envelope.op == "heartbeat_ack":
                            continue
                finally:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass
                    self._ws = None
                    self._fail_pending("host disconnected")
                    await self._shell.stop()

    async def _authenticate(self, ws: ClientWebSocketResponse) -> None:
        first = await asyncio.wait_for(ws.receive(), timeout=15)
        if first.type != WSMsgType.TEXT:
            raise RuntimeError("主机没有发送认证挑战")
        challenge = parse_message(first.data)
        if challenge.type != "event" or challenge.op != "auth_challenge":
            raise RuntimeError("主机认证挑战格式无效")
        payload = challenge.payload or {}
        protocol_version = int(payload.get("protocol_version", 0))
        if protocol_version != PROTOCOL_VERSION:
            raise RuntimeError(f"协议版本不兼容：{protocol_version}")
        response_b64 = build_challenge_response(
            self.password,
            str(payload["salt_b64"]),
            str(payload["challenge_b64"]),
            int(payload.get("iterations", 200_000)),
        )
        await ws.send_str(
            event(
                "auth_response",
                {
                    "response_b64": response_b64,
                    "client_id": self.client_id,
                    "display_name": self.display_name,
                    "hostname": socket.gethostname(),
                    "user": getpass.getuser(),
                    "bridge_version": __version__,
                    "capabilities": list(BRIDGE_CAPABILITIES),
                },
            ).to_json()
        )
        reply = await asyncio.wait_for(ws.receive(), timeout=15)
        if reply.type != WSMsgType.TEXT:
            raise RuntimeError("主机认证响应无效")
        envelope = parse_message(reply.data)
        if envelope.type == "event" and envelope.op == "auth_ok":
            return
        message = (envelope.payload or {}).get("message") or envelope.message or "认证失败"
        raise RuntimeError(str(message))

    async def _heartbeat_loop(self, ws: ClientWebSocketResponse) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
            if ws.closed:
                return
            await ws.send_str(event("heartbeat", {}).to_json())

    async def _handle_execution_request(self, ws: ClientWebSocketResponse, envelope: Envelope) -> None:
        if envelope.id is None:
            return
        try:
            payload = envelope.payload or {}
            if envelope.op == "shell":
                started = await self._shell.start(payload)
                result = await self._shell.wait(str(started["execution_id"]))
            elif envelope.op == "shell.start":
                result = await self._shell.start(payload)
            elif envelope.op == "shell.status":
                result = self._shell.status(str(payload.get("execution_id") or ""))
            elif envelope.op == "shell.cancel":
                result = await self._shell.cancel(str(payload.get("execution_id") or ""))
            elif envelope.op and envelope.op.startswith("fs."):
                result = execute_fs_operation(envelope.op, payload)
            elif envelope.op and envelope.op.startswith("desktop."):
                result = await execute_desktop_operation_async(envelope.op, payload)
            else:
                raise RuntimeError(f"不支持的操作：{envelope.op}")
            await ws.send_str(success_response(envelope.id, result).to_json())
        except Exception as exc:
            await ws.send_str(error_response(envelope.id, exc.__class__.__name__, str(exc)).to_json())

    async def request_host(
        self, op: str, payload: dict[str, Any] | None = None, timeout_sec: int | float = 120
    ) -> dict[str, Any]:
        ws = self._ws
        if ws is None or ws.closed:
            raise BridgeRemoteError("host_offline", "尚未连接主机")
        envelope = request(op, payload or {})
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[envelope.id or ""] = future
        try:
            await ws.send_str(envelope.to_json())
            return await asyncio.wait_for(future, timeout=float(timeout_sec))
        except asyncio.TimeoutError as exc:
            raise BridgeRemoteError("timeout", f"操作超时：{op}") from exc
        finally:
            self._pending.pop(envelope.id or "", None)

    def _resolve_response(self, envelope: Envelope) -> None:
        future = self._pending.get(envelope.id or "")
        if future is None or future.done():
            return
        if envelope.ok:
            future.set_result(envelope.payload or {})
        else:
            future.set_exception(
                BridgeRemoteError(envelope.error_code or "remote_error", envelope.message or "远程操作失败")
            )

    def _fail_pending(self, message: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(BridgeRemoteError("host_offline", message))
        self._pending.clear()

    def _check_api_auth(self, request_obj: web.Request) -> None:
        if request_obj.headers.get("X-Bridge-Token") != self.api_token:
            raise web.HTTPUnauthorized(text="Invalid or missing X-Bridge-Token")

    async def _api_targets(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        try:
            result = await self.request_host("targets", {}, 30)
            # Older hosts return only the targets list. Preserve rolling compatibility
            # while still making the local API caller's identity explicit.
            targets = [
                item | {"is_current_machine": item.get("client_id") == self.client_id}
                for item in result.get("targets", [])
            ]
            result["targets"] = targets
            result["request_origin"] = {
                "client_id": self.client_id,
                "display_name": self.display_name,
                "is_bridge_host": False,
                "bridge_version": __version__,
            }
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        body = await _json_body(request_obj)
        body.setdefault("execution_id", request_obj.headers.get("X-Execution-Id") or uuid.uuid4().hex)
        timeout_sec = body.get("timeout_sec", 120)
        target = request_obj.match_info["target_id"]
        try:
            return await self._route_response(target, "shell", body, timeout_sec)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(
                    self._route(
                        target,
                        "shell.cancel",
                        {"execution_id": body["execution_id"]},
                        10,
                    )
                )
            except Exception:
                pass
            raise

    async def _api_shell_start(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        body = await _json_body(request_obj)
        try:
            result = await self._route(
                request_obj.match_info["target_id"], "shell.start", body, 15
            )
            return web.json_response(result, status=202)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell_status(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        try:
            result = await self._route(
                request_obj.match_info["target_id"],
                "shell.status",
                {"execution_id": request_obj.match_info["execution_id"]},
                15,
            )
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell_cancel(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        try:
            result = await self._route(
                request_obj.match_info["target_id"],
                "shell.cancel",
                {"execution_id": request_obj.match_info["execution_id"]},
                15,
            )
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_fs(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        body = await _json_body(request_obj)
        target = request_obj.match_info["target_id"]
        operation = request_obj.match_info["operation"]
        op_map = {
            "stat": "fs.stat",
            "list": "fs.list",
            "read": "fs.read",
            "write": "fs.write",
            "delete": "fs.delete",
            "mkdir": "fs.mkdir",
            "move": "fs.move",
            "copy": "fs.copy",
        }
        if operation in op_map:
            return await self._route_response(target, op_map[operation], body, body.get("timeout_sec", 120))
        if operation == "push":
            remote = body.get("remote") or body.get("path")
            package = body.get("package")
            if package is None:
                local = body.get("local")
                if not local:
                    raise web.HTTPBadRequest(text="push requires local or package")
                package = pack_path(str(local))
            payload = {"path": str(remote), "package": package, "overwrite": body.get("overwrite", True)}
            return await self._route_response(target, "fs.push", payload, body.get("timeout_sec", 300))
        if operation == "pull":
            remote = body.get("remote") or body.get("path")
            result = await self._route(target, "fs.pull", {"path": str(remote)}, body.get("timeout_sec", 300))
            package = result.get("package")
            local = body.get("local")
            if local and isinstance(package, dict):
                unpacked = unpack_package(package, str(local), overwrite=body.get("overwrite", True))
                result = {"remote": str(remote), "local": unpacked}
            return web.json_response(result)
        raise web.HTTPBadRequest(text=f"Unsupported fs operation: {operation}")

    async def _api_desktop(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        body = await _json_body(request_obj)
        target = request_obj.match_info["target_id"]
        operation = request_obj.match_info["operation"]
        return await self._route_response(
            target,
            f"desktop.{operation}",
            body,
            body.get("timeout_sec", 120),
        )

    async def _route(self, target: str, op: str, payload: dict[str, Any], timeout_sec: int | float) -> dict[str, Any]:
        return await self.request_host(
            "route",
            {"target": target, "operation": op, "payload": payload, "timeout_sec": timeout_sec},
            timeout_sec=float(timeout_sec) + 10,
        )

    async def _route_response(
        self, target: str, op: str, payload: dict[str, Any], timeout_sec: int | float
    ) -> web.Response:
        try:
            return web.json_response(await self._route(target, op, payload, timeout_sec))
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)


async def _json_body(request_obj: web.Request) -> dict[str, Any]:
    if not request_obj.can_read_body:
        return {}
    data = await request_obj.json()
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="JSON body must be an object")
    return data
