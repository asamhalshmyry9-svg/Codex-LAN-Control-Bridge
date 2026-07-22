from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass


PBKDF2_ITERATIONS = 200_000


@dataclass(frozen=True)
class PasswordRecord:
    salt_b64: str
    key_b64: str
    iterations: int = PBKDF2_ITERATIONS

    def to_dict(self) -> dict[str, object]:
        return {
            "salt_b64": self.salt_b64,
            "key_b64": self.key_b64,
            "iterations": self.iterations,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "PasswordRecord":
        return cls(
            salt_b64=str(data["salt_b64"]),
            key_b64=str(data["key_b64"]),
            iterations=int(data.get("iterations", PBKDF2_ITERATIONS)),
        )


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value.encode("ascii"))


def new_secret_b64(byte_count: int = 32) -> str:
    return _b64encode(os.urandom(byte_count))


def derive_key(password: str, salt_b64: str, iterations: int = PBKDF2_ITERATIONS) -> bytes:
    if not password:
        raise ValueError("Password must not be empty.")
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        _b64decode(salt_b64),
        iterations,
        dklen=32,
    )


def make_password_record(password: str) -> PasswordRecord:
    salt_b64 = new_secret_b64(16)
    key = derive_key(password, salt_b64)
    return PasswordRecord(salt_b64=salt_b64, key_b64=_b64encode(key))


def challenge_response_from_key(key_b64: str, challenge_b64: str) -> str:
    digest = hmac.new(_b64decode(key_b64), _b64decode(challenge_b64), hashlib.sha256).digest()
    return _b64encode(digest)


def build_challenge_response(
    password: str,
    salt_b64: str,
    challenge_b64: str,
    iterations: int = PBKDF2_ITERATIONS,
) -> str:
    key = derive_key(password, salt_b64, iterations)
    digest = hmac.new(key, _b64decode(challenge_b64), hashlib.sha256).digest()
    return _b64encode(digest)


def verify_challenge_response(record: PasswordRecord, challenge_b64: str, response_b64: str) -> bool:
    expected = challenge_response_from_key(record.key_b64, challenge_b64)
    return hmac.compare_digest(expected, response_b64)
