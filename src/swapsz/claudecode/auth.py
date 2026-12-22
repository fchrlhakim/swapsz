from __future__ import annotations

import json
import os
import re
import subprocess

from pathlib import Path
from swapsz.config import get_claude_dir
from swapsz.identity import AccountError, _Payload, _resolve_binary, _sha256, _write_private
from swapsz.keychain import _keychain_read, _keychain_write, _use_keychain
from typing import Any


OVERRIDE_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
)


def _claude_secure_dir() -> Path:
    override = os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return get_claude_dir()


def _claude_credentials_file() -> Path:
    return _claude_secure_dir() / ".credentials.json"


def _claude_global_config_path() -> Path:
    cdir = get_claude_dir()
    candidates = [cdir / ".claude.json", cdir.parent / ".claude.json"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


def _claude_credentials_read() -> str:
    if _use_keychain():
        if os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get(
            "CLAUDE_SECURESTORAGE_CONFIG_DIR"
        ):
            raise AccountError(
                "Account switching only supports Claude Code's default profile. "
                "Unset CLAUDE_CONFIG_DIR / CLAUDE_SECURESTORAGE_CONFIG_DIR and retry."
            )
        return _keychain_read()
    path = _claude_credentials_file()
    if not path.is_file():
        raise AccountError(f"Claude Code is not logged in ({path} not found).")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AccountError(f"Could not read {path}: {exc}") from exc


def _claude_credentials_write(value: str) -> None:
    if _use_keychain():
        _keychain_write(value)
        return
    _write_private(_claude_credentials_file(), value)


def _read_claude_oauth_account() -> dict[str, Any] | None:
    path = _claude_global_config_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    oauth = data.get("oauthAccount") if isinstance(data, dict) else None
    return oauth if isinstance(oauth, dict) else None


def _write_claude_oauth_account(oauth: dict[str, Any] | None) -> None:
    if not oauth:
        return
    path = _claude_global_config_path()
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}
    data["oauthAccount"] = oauth
    _write_private(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _claude_identity(oauth: dict[str, Any] | None, raw: str) -> str:
    if oauth:
        parts = [str(oauth.get(key) or "") for key in ("accountUuid", "organizationUuid")]
        email = str(oauth.get("emailAddress") or "")
        joined = "|".join(parts)
        if joined.strip("|") or email:
            return f"{joined}|{email}"
    return f"sha256:{_sha256(raw)}"


def _error_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for text in lines:
        if text.lower().startswith("error:"):
            return re.sub(r"https?://\S+", "", text).strip()[:300]
    for text in reversed(lines):
        if text.startswith("Paste code") or "http" in text:
            continue
        return re.sub(r"https?://\S+", "", text).strip()[:300]
    return ""


def login(*, device_auth: bool = False) -> _Payload:
    """Sign in with the official browser flow (no interactive TUI/wizard)."""
    binary = _resolve_binary("claude")
    env = dict(os.environ)
    for name in OVERRIDE_ENV:
        env.pop(name, None)
    try:
        result = subprocess.run(
            [binary, "auth", "login"],
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AccountError(
            "Timed out waiting for the Claude sign-in. Run the login again, or "
            "run `claude auth login` in a terminal if the browser did not open."
        ) from exc
    except OSError as exc:
        raise AccountError(f"Could not run '{binary}': {exc}") from exc
    if result.returncode != 0:
        detail = _error_line((result.stdout or "") + "\n" + (result.stderr or ""))
        message = "Claude sign-in did not finish."
        if detail:
            message = f"{message} {detail}"
        else:
            message = (
                f"{message} If the browser did not open, run "
                "`claude auth login` in a terminal."
            )
        raise AccountError(message)
    return capture()


def capture() -> _Payload:
    raw = _claude_credentials_read()
    oauth = _read_claude_oauth_account()
    email = str(oauth.get("emailAddress")) if oauth and oauth.get("emailAddress") else None
    return _Payload(
        credentials=raw,
        identity=_claude_identity(oauth, raw),
        email=email,
        plan=None,
        meta={"oauth_account": oauth} if oauth else {},
    )


def current_identity() -> str | None:
    oauth = _read_claude_oauth_account()
    return _claude_identity(oauth, "") if oauth else None


def apply(credentials: str, meta: dict[str, Any]) -> None:
    _claude_credentials_write(credentials)
    _write_claude_oauth_account(meta.get("oauth_account"))
