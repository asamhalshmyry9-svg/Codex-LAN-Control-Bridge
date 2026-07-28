from __future__ import annotations

import pytest

from codex_lan_bridge.auth import build_challenge_response, make_password_record, new_secret_b64, verify_challenge_response
from codex_lan_bridge.constants import PROTOCOL_VERSION
from codex_lan_bridge.protocol import (
    BridgeProtocolError,
    parse_message,
    remote_error_http_status,
    request,
    success_response,
)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("host_offline", 502),
        ("slave_disconnected", 502),
        ("timeout", 504),
        ("target_not_found", 404),
        ("FileNotFoundError", 404),
        ("PermissionError", 403),
        ("ValueError", 400),
        ("DesktopOperationError", 422),
        ("AttributeError", 422),
    ],
)
def test_remote_error_http_status_distinguishes_routing_and_operation_errors(code, status) -> None:
    assert remote_error_http_status(code) == status


def test_challenge_response_accepts_correct_password() -> None:
    record = make_password_record("bridge-password")
    challenge = new_secret_b64(32)
    response = build_challenge_response("bridge-password", record.salt_b64, challenge, record.iterations)

    assert verify_challenge_response(record, challenge, response)


def test_challenge_response_rejects_wrong_password() -> None:
    record = make_password_record("bridge-password")
    challenge = new_secret_b64(32)
    response = build_challenge_response("wrong-password", record.salt_b64, challenge, record.iterations)

    assert not verify_challenge_response(record, challenge, response)


def test_request_envelope_round_trip() -> None:
    envelope = request("fs.stat", {"path": "C:\\Temp"}, request_id="abc")
    parsed = parse_message(envelope.to_json())

    assert parsed.id == "abc"
    assert parsed.type == "request"
    assert parsed.op == "fs.stat"
    assert parsed.payload == {"path": "C:\\Temp"}


def test_response_envelope_round_trip() -> None:
    envelope = success_response("abc", {"ok": True})
    parsed = parse_message(envelope.to_json())

    assert parsed.id == "abc"
    assert parsed.type == "response"
    assert parsed.ok is True
    assert parsed.payload == {"ok": True}


def test_invalid_envelope_shape_raises() -> None:
    with pytest.raises(BridgeProtocolError):
        parse_message('{"type":"banana"}')


def test_additive_desktop_release_keeps_rolling_protocol_compatibility() -> None:
    # v1.0 nodes advertise protocol 2. Desktop routing is additive, so v1.1
    # must accept that challenge during GUI-driven rolling updates.
    assert PROTOCOL_VERSION == 2
