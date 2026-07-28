from __future__ import annotations

import asyncio
import getpass
import socket
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Callable

from aiohttp import WSMsgType, web

from . import __version__
from .auth import PasswordRecord, new_secret_b64, verify_challenge_response
from .constants import (
    BRIDGE_CAPABILITIES,
    DEFAULT_API_BIND_HOST,
    DEFAULT_API_PORT,
    DEFAULT_SLAVE_BIND_HOST,
    DEFAULT_SLAVE_PORT,
    HEARTBEAT_TIMEOUT_SEC,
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
TargetsCallback = Callable[[list[dict[str, Any]]], None]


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


@dataclass
class SlaveInfo:
    client_id: str
    display_name: str
    hostname: str
    user: str
    peer: str
    connected_at: float
    last_seen: float
    bridge_version: str | None = None
    capabilities: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SlaveSession:
    def __init__(self, info: SlaveInfo, ws: web.WebSocketResponse) -> None:
        self.info = info
        self.ws = ws
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def track(self, task: asyncio.Task[None]) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def send_request(
        self,
        op: str,
        payload: dict[str, Any] | None = None,
        timeout_sec: int | float = 120,
    ) -> dict[str, Any]:
        if self.ws.closed:
            raise BridgeRemoteError("slave_disconnected", "Slave WebSocket is closed.")
        envelope = request(op, payload or {})
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[envelope.id or ""] = future
        try:
            await self.ws.send_str(envelope.to_json())
            return await asyncio.wait_for(future, timeout=float(timeout_sec))
        except asyncio.TimeoutError as exc:
            raise BridgeRemoteError("timeout", f"Timed out waiting for slave operation: {op}") from exc
        finally:
            if envelope.id is not None:
                self.pending.pop(envelope.id, None)

    def resolve_response(self, envelope: Envelope) -> None:
        if envelope.id is None:
            return
        future = self.pending.get(envelope.id)
        if future is None or future.done():
            return
        if envelope.ok:
            future.set_result(envelope.payload or {})
        else:
            future.set_exception(
                BridgeRemoteError(envelope.error_code or "remote_error", envelope.message or "Remote error")
            )

    async def close(self, reason: str = "closed") -> None:
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for future in list(self.pending.values()):
            if not future.done():
                future.set_exception(BridgeRemoteError("slave_disconnected", reason))
        self.pending.clear()
        if not self.ws.closed:
            await self.ws.close(message=reason.encode("utf-8", errors="ignore"))


class HostBridge:
    def __init__(
        self,
        *,
        password_record: PasswordRecord,
        api_token: str,
        slave_bind_host: str = DEFAULT_SLAVE_BIND_HOST,
        slave_port: int = DEFAULT_SLAVE_PORT,
        api_bind_host: str = DEFAULT_API_BIND_HOST,
        api_port: int = DEFAULT_API_PORT,
        host_id: str = "host",
        display_name: str | None = None,
        log_callback: LogCallback | None = None,
        targets_callback: TargetsCallback | None = None,
    ) -> None:
        self.password_record = password_record
        self.api_token = api_token
        self.slave_bind_host = slave_bind_host
        self.slave_port = slave_port
        self.api_bind_host = api_bind_host
        self.api_port = api_port
        self.host_id = host_id
        self.display_name = display_name or socket.gethostname()
        self.log_callback = log_callback
        self.targets_callback = targets_callback
        self._slave_runner: web.AppRunner | None = None
        self._api_runner: web.AppRunner | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._sessions: dict[str, SlaveSession] = {}
        self._shell = ShellExecutionManager()

    @property
    def slave_url(self) -> str:
        return f"ws://{self.slave_bind_host}:{self.slave_port}/slave"

    @property
    def api_url(self) -> str:
        return f"http://{self.api_bind_host}:{self.api_port}"

    async def start(self) -> None:
        get_availability_guard()
        slave_app = web.Application()
        slave_app.router.add_get("/slave", self._slave_handler)
        self._slave_runner = web.AppRunner(slave_app, handler_cancellation=True)
        await self._slave_runner.setup()
        slave_site = web.TCPSite(self._slave_runner, self.slave_bind_host, self.slave_port)
        await slave_site.start()
        self.slave_port = _site_port(slave_site, self.slave_port)

        api_app = web.Application()
        api_app.router.add_get("/api/v1/targets", self._api_targets)
        api_app.router.add_post("/api/v1/targets/{target_id}/shell/start", self._api_shell_start)
        api_app.router.add_get("/api/v1/targets/{target_id}/shell/{execution_id}", self._api_shell_status)
        api_app.router.add_post(
            "/api/v1/targets/{target_id}/shell/{execution_id}/cancel", self._api_shell_cancel
        )
        api_app.router.add_post("/api/v1/targets/{target_id}/shell", self._api_shell)
        api_app.router.add_post("/api/v1/targets/{target_id}/fs/{operation}", self._api_fs)
        api_app.router.add_post("/api/v1/targets/{target_id}/desktop/{operation}", self._api_desktop)
        self._api_runner = web.AppRunner(api_app, handler_cancellation=True)
        await self._api_runner.setup()
        api_site = web.TCPSite(self._api_runner, self.api_bind_host, self.api_port)
        await api_site.start()
        self.api_port = _site_port(api_site, self.api_port)

        self._heartbeat_task = asyncio.create_task(self._heartbeat_monitor())
        self._log(f"Host bridge started: slave_port={self.slave_port}, api_url={self.api_url}")

    async def stop(self) -> None:
        await self._shell.stop()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
            self._heartbeat_task = None
        for client_id in list(self._sessions):
            await self.disconnect_target(client_id, reason="host stopping")
        if self._api_runner is not None:
            await self._api_runner.cleanup()
            self._api_runner = None
        if self._slave_runner is not None:
            await self._slave_runner.cleanup()
            self._slave_runner = None
        self._log("Host bridge stopped")

    async def update_password_record(self, password_record: PasswordRecord) -> None:
        self.password_record = password_record
        for client_id in list(self._sessions):
            await self.disconnect_target(client_id, reason="password changed")
        self._log("Host password changed; all current slaves were disconnected")

    async def disconnect_target(self, client_id: str, reason: str = "host disconnected target") -> bool:
        session = self._sessions.pop(client_id, None)
        if session is None:
            return False
        await session.close(reason)
        self._notify_targets()
        self._log(f"Slave disconnected: {session.info.display_name} ({client_id})")
        return True

    async def send_to_target(
        self,
        target_id: str,
        op: str,
        payload: dict[str, Any] | None = None,
        timeout_sec: int | float = 120,
    ) -> dict[str, Any]:
        target_id = self._normalize_target(target_id)
        if target_id == self.host_id:
            return await self._execute_local(op, payload or {})
        session = self._resolve_target(target_id)
        try:
            return await session.send_request(op, payload or {}, timeout_sec)
        except (asyncio.CancelledError, BridgeRemoteError):
            execution_id = str((payload or {}).get("execution_id") or "")
            if op == "shell" and execution_id:
                try:
                    await asyncio.shield(
                        session.send_request("shell.cancel", {"execution_id": execution_id}, 10)
                    )
                except Exception:
                    pass
            raise

    def targets(self) -> list[dict[str, Any]]:
        local = {
            "client_id": self.host_id,
            "display_name": self.display_name,
            "hostname": socket.gethostname(),
            "user": getpass.getuser(),
            "peer": "本机",
            "role": "主机",
            "is_bridge_host": True,
            "bridge_version": __version__,
            "capabilities": list(BRIDGE_CAPABILITIES),
            "connected_at": 0,
            "last_seen": time.monotonic(),
        }
        remote = [
            session.info.to_dict() | {"role": "从机", "is_bridge_host": False}
            for session in self._sessions.values()
        ]
        return [local, *remote]

    def targets_for_requester(
        self, client_id: str, display_name: str, bridge_version: str | None = None
    ) -> dict[str, Any]:
        targets = [item | {"is_current_machine": item["client_id"] == client_id} for item in self.targets()]
        return {
            "targets": targets,
            "request_origin": {
                "client_id": client_id,
                "display_name": display_name,
                "is_bridge_host": client_id == self.host_id,
                "bridge_version": bridge_version or (__version__ if client_id == self.host_id else None),
            },
        }

    async def _execute_local(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        if op == "shell":
            started = await self._shell.start(payload)
            return await self._shell.wait(str(started["execution_id"]))
        if op == "shell.start":
            return await self._shell.start(payload)
        if op == "shell.status":
            return self._shell.status(str(payload.get("execution_id") or ""))
        if op == "shell.cancel":
            return await self._shell.cancel(str(payload.get("execution_id") or ""))
        if op.startswith("fs."):
            return execute_fs_operation(op, payload)
        if op.startswith("desktop."):
            return await execute_desktop_operation_async(op, payload)
        raise BridgeRemoteError("unsupported_operation", f"Unsupported operation: {op}")

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(message)

    def _notify_targets(self) -> None:
        if self.targets_callback:
            self.targets_callback(self.targets())

    async def _heartbeat_monitor(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.monotonic()
            for client_id, session in list(self._sessions.items()):
                if now - session.info.last_seen > HEARTBEAT_TIMEOUT_SEC:
                    self._log(f"Slave heartbeat timeout: {session.info.display_name} ({client_id})")
                    await self.disconnect_target(client_id, reason="heartbeat timeout")

    async def _slave_handler(self, request_obj: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request_obj)
        peer = request_obj.remote or "unknown"
        challenge_b64 = new_secret_b64(32)
        await ws.send_str(
            event(
                "auth_challenge",
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "salt_b64": self.password_record.salt_b64,
                    "iterations": self.password_record.iterations,
                    "challenge_b64": challenge_b64,
                },
            ).to_json()
        )

        try:
            first = await asyncio.wait_for(ws.receive(), timeout=15)
            if first.type != WSMsgType.TEXT:
                await ws.close(message=b"auth message required")
                return ws
            auth_envelope = parse_message(first.data)
            if auth_envelope.type != "event" or auth_envelope.op != "auth_response":
                await ws.close(message=b"auth response required")
                return ws
            payload = auth_envelope.payload or {}
            response_b64 = str(payload.get("response_b64") or "")
            if not verify_challenge_response(self.password_record, challenge_b64, response_b64):
                await ws.send_str(event("auth_failed", {"message": "Invalid password"}).to_json())
                await ws.close(message=b"invalid password")
                self._log(f"Slave auth failed: {peer}")
                return ws

            client_id = str(payload.get("client_id") or "").strip()
            if not client_id:
                await ws.close(message=b"client id required")
                return ws
            now = time.monotonic()
            info = SlaveInfo(
                client_id=client_id,
                display_name=str(payload.get("display_name") or client_id),
                hostname=str(payload.get("hostname") or ""),
                user=str(payload.get("user") or ""),
                peer=peer,
                connected_at=now,
                last_seen=now,
                bridge_version=str(payload.get("bridge_version") or "") or None,
                capabilities=[str(item) for item in payload.get("capabilities") or []],
            )
            old = self._sessions.get(client_id)
            if old is not None:
                await old.close("same client reconnected")
            session = SlaveSession(info, ws)
            self._sessions[client_id] = session
            await ws.send_str(event("auth_ok", {"client_id": client_id}).to_json())
            self._notify_targets()
            self._log(f"Slave joined: {info.display_name} ({client_id})")

            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    envelope = parse_message(msg.data)
                except BridgeProtocolError as exc:
                    self._log(f"Failed to parse slave message: {exc}")
                    continue
                if envelope.type == "response":
                    session.resolve_response(envelope)
                elif envelope.type == "request" and envelope.op in {"route", "targets"}:
                    session.track(asyncio.create_task(self._handle_peer_request(session, envelope)))
                elif envelope.type == "event" and envelope.op == "heartbeat":
                    session.info.last_seen = time.monotonic()
                    await ws.send_str(event("heartbeat_ack", {}).to_json())
                else:
                    self._log(f"Ignored slave message: {envelope.type}/{envelope.op}")
        except asyncio.TimeoutError:
            await ws.close(message=b"auth timeout")
        except Exception as exc:  # pragma: no cover - defensive connection cleanup
            self._log(f"Slave session error: {exc}")
        finally:
            for client_id, session in list(self._sessions.items()):
                if session.ws is ws:
                    self._sessions.pop(client_id, None)
                    self._notify_targets()
                    self._log(f"Slave offline: {session.info.display_name} ({client_id})")
                    break
        return ws

    async def _handle_peer_request(self, session: SlaveSession, envelope: Envelope) -> None:
        if envelope.id is None:
            return
        try:
            payload = envelope.payload or {}
            if envelope.op == "targets":
                result = self.targets_for_requester(
                    session.info.client_id,
                    session.info.display_name,
                    session.info.bridge_version,
                )
            else:
                target = str(payload.get("target") or "default")
                op = str(payload.get("operation") or "")
                operation_payload = payload.get("payload") or {}
                timeout_sec = payload.get("timeout_sec", 120)
                result = await self.send_to_target(target, op, operation_payload, timeout_sec)
            await session.ws.send_str(success_response(envelope.id, result).to_json())
        except Exception as exc:
            await session.ws.send_str(
                error_response(envelope.id, getattr(exc, "code", exc.__class__.__name__), str(exc)).to_json()
            )

    def _check_api_auth(self, request_obj: web.Request) -> None:
        if request_obj.headers.get("X-Bridge-Token") != self.api_token:
            raise web.HTTPUnauthorized(text="Invalid or missing X-Bridge-Token")

    async def _api_targets(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        return web.json_response(self.targets_for_requester(self.host_id, self.display_name, __version__))

    async def _api_shell(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        body = await _json_body(request_obj)
        timeout_sec = body.get("timeout_sec", 120)
        payload = dict(body)
        payload.setdefault("execution_id", request_obj.headers.get("X-Execution-Id") or uuid.uuid4().hex)
        try:
            result = await self.send_to_target(target, "shell", payload, timeout_sec=timeout_sec)
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell_start(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        body = await _json_body(request_obj)
        try:
            result = await self.send_to_target(target, "shell.start", body, timeout_sec=15)
            return web.json_response(result, status=202)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell_status(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        execution_id = request_obj.match_info["execution_id"]
        try:
            result = await self.send_to_target(
                target, "shell.status", {"execution_id": execution_id}, timeout_sec=15
            )
            return web.json_response(result)
        except KeyError as exc:
            raise web.HTTPNotFound(text=str(exc)) from exc
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_shell_cancel(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        execution_id = request_obj.match_info["execution_id"]
        try:
            result = await self.send_to_target(
                target, "shell.cancel", {"execution_id": execution_id}, timeout_sec=15
            )
            return web.json_response(result)
        except KeyError as exc:
            raise web.HTTPNotFound(text=str(exc)) from exc
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)

    async def _api_fs(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        operation = request_obj.match_info["operation"]
        body = await _json_body(request_obj)
        try:
            result = await self._dispatch_fs_api(target, operation, body)
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)
        except FileNotFoundError as exc:
            raise web.HTTPNotFound(text=str(exc)) from exc
        except Exception as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc

    async def _api_desktop(self, request_obj: web.Request) -> web.Response:
        self._check_api_auth(request_obj)
        target = request_obj.match_info["target_id"]
        operation = request_obj.match_info["operation"]
        body = await _json_body(request_obj)
        try:
            result = await self.send_to_target(
                target,
                f"desktop.{operation}",
                body,
                timeout_sec=body.get("timeout_sec", 120),
            )
            return web.json_response(result)
        except BridgeRemoteError as exc:
            _raise_remote_http(exc)
        except Exception as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc

    async def _dispatch_fs_api(self, target: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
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
            return await self.send_to_target(target, op_map[operation], body, timeout_sec=body.get("timeout_sec", 120))
        if operation == "push":
            remote = body.get("remote") or body.get("path")
            if not remote:
                raise ValueError("push requires remote or path")
            package = body.get("package")
            if package is None:
                local = body.get("local")
                if not local:
                    raise ValueError("push requires local or package")
                package = pack_path(str(local))
            return await self.send_to_target(
                target,
                "fs.push",
                {"path": str(remote), "package": package, "overwrite": body.get("overwrite", True)},
                timeout_sec=body.get("timeout_sec", 300),
            )
        if operation == "pull":
            remote = body.get("remote") or body.get("path")
            if not remote:
                raise ValueError("pull requires remote or path")
            result = await self.send_to_target(
                target,
                "fs.pull",
                {"path": str(remote)},
                timeout_sec=body.get("timeout_sec", 300),
            )
            package = result.get("package")
            local = body.get("local")
            if local and isinstance(package, dict):
                local_result = unpack_package(package, str(local), overwrite=body.get("overwrite", True))
                return {"remote": str(remote), "local": local_result, "package": _package_metadata(package)}
            return result
        raise ValueError(f"Unsupported fs operation: {operation}")

    def _normalize_target(self, target_id: str) -> str:
        target_id = str(target_id or "").strip()
        if target_id in {"host", "self", "_host", self.host_id, self.display_name}:
            return self.host_id
        if target_id in {"", "default", "_default"}:
            if len(self._sessions) == 1:
                return next(iter(self._sessions))
            raise BridgeRemoteError("ambiguous_target", "Multiple devices are online; specify target_id.")
        return target_id

    def _resolve_target(self, target_id: str) -> SlaveSession:
        if target_id in self._sessions:
            return self._sessions[target_id]
        matches = [session for session in self._sessions.values() if session.info.display_name == target_id]
        if len(matches) == 1:
            return matches[0]
        raise BridgeRemoteError("target_not_found", f"Target is not online: {target_id}")


def _site_port(site: web.TCPSite, fallback: int) -> int:
    server = getattr(site, "_server", None)
    sockets = getattr(server, "sockets", None)
    if sockets:
        return int(sockets[0].getsockname()[1])
    return fallback


async def _json_body(request_obj: web.Request) -> dict[str, Any]:
    if not request_obj.can_read_body:
        return {}
    data = await request_obj.json()
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="JSON body must be an object")
    return data


def _package_metadata(package: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in package.items() if key not in {"content_b64", "zip_b64"}}
