"""Signed browser sessions shared by the backend and Next.js frontend."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

SESSION_COOKIE_NAME = "commitsense_session"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60


def create_session_token(
    username: str,
    secret: str,
    *,
    now: int | None = None,
) -> str:
    payload = json.dumps(
        {
            "username": username,
            "expiresAt": (now if now is not None else int(time.time()))
            + SESSION_MAX_AGE_SECONDS,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    encoded_payload = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signature = hmac.new(
        secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256
    ).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
    return f"{encoded_payload}.{encoded_signature}"


def verify_session_token(
    token: str | None,
    secret: str,
    *,
    now: int | None = None,
) -> str | None:
    if not token or not secret or len(token) > 2048:
        return None
    try:
        encoded_payload, encoded_signature = token.split(".", 1)
        signature = base64.urlsafe_b64decode(
            encoded_signature + "=" * (-len(encoded_signature) % 4)
        )
        expected = hmac.new(
            secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload_bytes = base64.urlsafe_b64decode(
            encoded_payload + "=" * (-len(encoded_payload) % 4)
        )
        payload = json.loads(payload_bytes)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None

    username = payload.get("username") if isinstance(payload, dict) else None
    expires_at = payload.get("expiresAt") if isinstance(payload, dict) else None
    if (
        not isinstance(username, str)
        or not username
        or len(username) > 64
        or username != username.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in username)
        or not isinstance(expires_at, int)
        or expires_at <= (now if now is not None else int(time.time()))
    ):
        return None
    return username
