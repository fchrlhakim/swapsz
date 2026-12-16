from __future__ import annotations

import json
import os
import re
import subprocess

from pathlib import Path
from swapsz.identity import AccountError, _Payload, _resolve_binary, _sha256
from swapsz.keychain import (
    ANTIGRAVITY_KEYCHAIN_ACCOUNT,
    ANTIGRAVITY_KEYCHAIN_SERVICE,
    _keychain_read,
    _keychain_write,
    _use_keychain,
)
from typing import Any


OVERRIDE_ENV: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
)


def _antigravity_credentials_read() -> str:
    if not _use_keychain():
        raise AccountError(
            "Antigravity account switching is currently macOS-only (Keychain)."
        )
    return _keychain_read(ANTIGRAVITY_KEYCHAIN_SERVICE, ANTIGRAVITY_KEYCHAIN_ACCOUNT)


def _antigravity_credentials_write(value: str) -> None:
    if not _use_keychain():
        raise AccountError(
            "Antigravity account switching is currently macOS-only (Keychain)."
        )
    _keychain_write(value, ANTIGRAVITY_KEYCHAIN_SERVICE, ANTIGRAVITY_KEYCHAIN_ACCOUNT)


def _antigravity_identity(raw: str) -> str:
    return f"blob:{_sha256(raw)[:16]}"


def _antigravity_app_storage_path() -> Path:
    return Path.home() / "Library" / "Application Support" / "Antigravity" / "app_storage.json"


def _antigravity_email_hint() -> str | None:
    """Email the desktop app last showed (display-only hint, never a secret)."""
    try:
        data = json.loads(_antigravity_app_storage_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    email = data.get("agy.onboarding.lastLoginUsername") if isinstance(data, dict) else None
    if isinstance(email, str) and "@" in email:
        return email.strip()
    return None


def antigravity_running() -> bool:
    """Whether the desktop app or its language server is running (login cache)."""
    if os.name != "posix":
        return False
    try:
        result = subprocess.run(
            ["pgrep", "-f", "Antigravity.app|language_server|agentapi"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def _login_error_line(output: str) -> str:
    """The first ``Error:`` line with URLs stripped (never echo tokens/links)."""
    for line in output.splitlines():
        text = line.strip()
        if text.lower().startswith("error:"):
            text = re.sub(r"https?://\S+", "", text).strip()
            return text[:300]
    return ""


def login(*, device_auth: bool = False) -> _Payload:
    binary = _resolve_binary("agy")
    env = dict(os.environ)
    for name in OVERRIDE_ENV:
        env.pop(name, None)
    try:
        result = subprocess.run(
            [binary, "login"],
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AccountError(
            "Timed out waiting for the browser sign-in. Run the login again."
        ) from exc
    except OSError as exc:
        raise AccountError(f"Could not run '{binary}': {exc}") from exc

    output = (result.stdout or "") + "\n" + (result.stderr or "")
    lowered = output.lower()
    if (
        "not eligible for antigravity" in lowered
        or "verify your account to continue" in lowered
        or "try signing in with another personal google account" in lowered
    ):
        raise AccountError(
            "This Google account is not eligible for Antigravity. Antigravity needs "
            "a paid Google AI plan (Plus, Pro or Ultra); free accounts are rejected "
            "by Google. Sign in with an eligible personal Google account."
        )
    if result.returncode != 0:
        detail = _login_error_line(output)
        message = "Antigravity sign-in did not finish."
        if detail:
            message = f"{message} {detail}"
        raise AccountError(message)
    return capture()


def capture() -> _Payload:
    raw = _antigravity_credentials_read()
    return _Payload(
        credentials=raw,
        identity=_antigravity_identity(raw),
        email=_antigravity_email_hint(),
        plan=None,
        meta={},
    )


def current_identity() -> str | None:
    return _antigravity_identity(_antigravity_credentials_read())


def apply(credentials: str, meta: dict[str, Any]) -> None:
    _antigravity_credentials_write(credentials)
