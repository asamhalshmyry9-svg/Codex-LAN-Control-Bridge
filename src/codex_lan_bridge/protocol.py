from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any


class BridgeProtocolError(ValueError):
    pass


class BridgeRemoteError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def remote_error_http_status(code: str) -> int:
    if code in {"host_offline", "slave_disconnected"}:
        return 502
    if code == "timeout":
        return 504
    if code in {"target_not_found", "FileNotFoundError", "KeyError"}:
        return 404
    if code in {"PermissionError"}:
        return 403
    if code in {"ambiguous_target", "unsupported_operation", "ValueError", "BridgeProtocolError"}:
        return 400
    return 422


@dataclass(frozen=True)
class Envelope:
    id: str | None
    type: str
    op: str | None = None
    payload: dict[str, Any] | None = None
    ok: bool | None = None
    error_code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.id is not None:
            data["id"] = self.id
        if self.op is not None:
            data["op"] = self.op
        if self.payload is not None:
            data["payload"] = self.payload
        if self.ok is not None:
            data["ok"] = self.ok
        if self.error_code is not None:
            data["error_code"] = self.error_code
        if self.message is not None:
            data["message"] = self.message
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


def new_id() -> str:
    return uuid.uuid4().hex


def request(op: str, payload: dict[str, Any] | None = None, request_id: str | None = None) -> Envelope:
    return Envelope(id=request_id or new_id(), type="request", op=op, payload=payload or {})


def event(op: str, payload: dict[str, Any] | None = None) -> Envelope:
    return Envelope(id=None, type="event", op=op, payload=payload or {})


def success_response(request_id: str, payload: dict[str, Any] | None = None) -> Envelope:
    return Envelope(id=request_id, type="response", ok=True, payload=payload or {})


def error_response(request_id: str | None, code: str, message: str) -> Envelope:
    return Envelope(id=request_id, type="response", ok=False, error_code=code, message=message)


def parse_message(raw: str | bytes | dict[str, Any]) -> Envelope:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BridgeProtocolError(f"Invalid JSON: {exc}") from exc
    else:
        data = raw
    if not isinstance(data, dict):
        raise BridgeProtocolError("Envelope must be a JSON object.")
    message_type = data.get("type")
    if message_type not in {"request", "response", "event"}:
        raise BridgeProtocolError("Envelope type must be request, response, or event.")
    payload = data.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise BridgeProtocolError("Envelope payload must be an object.")
    return Envelope(
        id=data.get("id"),
        type=message_type,
        op=data.get("op"),
        payload=payload,
        ok=data.get("ok"),
        error_code=data.get("error_code"),
        message=data.get("message"),
    )
