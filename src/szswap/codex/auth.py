from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import tomli_w
import tomllib

from pathlib import Path
from szswap.identity import (
    AccountError,
    TARGET_CODEX,
    _LOGIN_TMP_PREFIX,
    _Payload,
    _resolve_binary,
    _write_private,
    accounts_root,
)
from typing import Any


OVERRIDE_ENV: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "OPENAI_ACCESS_TOKEN",
)


def get_codex_home() -> Path:
    override = os.environ.get("CODEX_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".codex"


def _codex_auth_file() -> Path:
    return get_codex_home() / "auth.json"


def _codex_config() -> dict[str, Any]:
    cfg = get_codex_home() / "config.toml"
    if not cfg.exists():
        return {}
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AccountError(f"Cannot read Codex credential settings at {cfg}.") from exc
    return data


def _codex_require_file_store() -> None:
    mode = _codex_config().get("cli_auth_credentials_store", "file")
    if mode != "file":
        raise AccountError(
            f"Codex stores credentials with cli_auth_credentials_store = '{mode}'. "
            "Account switching needs the file store: set "
            'cli_auth_credentials_store = "file" in '
            f"{get_codex_home() / 'config.toml'} and run `codex login` again."
        )


def _codex_read() -> str:
    _codex_require_file_store()
    path = _codex_auth_file()
    if not path.is_file():
        raise AccountError(f"Codex is not logged in ({path} not found).")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AccountError(f"Could not read {path}: {exc}") from exc


def _codex_write(value: str) -> None:
    _codex_require_file_store()
    _write_private(_codex_auth_file(), value)


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode a JWT payload without verifying it (display metadata only)."""
    try:
        payload = token.split(".")[1]
    except IndexError:
        return {}
    padding = "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload + padding)
        data = json.loads(decoded)
    except (ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _codex_metadata(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AccountError("Invalid Codex credential JSON.") from exc
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        raise AccountError("Account switching requires a Codex subscription login.")
    claims = _jwt_claims(str(tokens.get("id_token") or ""))
    auth = claims.get("https://api.openai.com/auth")
    auth = auth if isinstance(auth, dict) else {}
    email = claims.get("email") if isinstance(claims.get("email"), str) else None
    account_id = tokens.get("account_id") or auth.get("chatgpt_account_id")
    plan = auth.get("chatgpt_plan_type")
    return {
        "email": email,
        "account_id": str(account_id) if account_id else None,
        "plan": str(plan) if plan else None,
    }


def _codex_identity(raw: str) -> str:
    meta = _codex_metadata(raw)
    if meta.get("account_id"):
        return f"account:{meta['account_id']}"
    raise AccountError("Missing account ID in Codex login. Sign in again.")


def _stop_codex_daemon() -> None:
    """Stop the shared server for this CODEX_HOME before replacing its login."""
    command = [_resolve_binary("codex"), "app-server", "daemon", "stop"]
    env = codex_clean_env()
    env["CODEX_HOME"] = str(get_codex_home().resolve())
    try:
        subprocess.run(
            command, env=env, check=True, timeout=60,
            stdin=subprocess.DEVNULL, capture_output=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AccountError(
            f"Could not stop the Codex daemon ({exc}). Login unchanged. "
            "Run `codex app-server daemon stop` and retry."
        ) from exc


def _codex_temp_config() -> str:
    """Copy the main Codex config but force the file credential store."""
    data = _codex_config()
    data["cli_auth_credentials_store"] = "file"
    return tomli_w.dumps(data)


def codex_clean_env() -> dict[str, str]:
    """Environment for Codex with credentials-overriding variables removed."""
    env = dict(os.environ)
    for name in OVERRIDE_ENV:
        env.pop(name, None)
    return env


def _cleanup_stale_login_dirs(max_age_seconds: float = 6 * 3600) -> None:
    """Remove abandoned temp login homes without touching a live sign-in."""
    root = accounts_root() / TARGET_CODEX
    if not root.is_dir():
        return
    now = time.time()
    for child in root.iterdir():
        if not child.is_dir() or not child.name.startswith(_LOGIN_TMP_PREFIX):
            continue
        try:
            age = now - child.stat().st_mtime
        except OSError:
            continue
        if age >= max_age_seconds:
            shutil.rmtree(child, ignore_errors=True)


def login(*, device_auth: bool = False) -> _Payload:
    binary = _resolve_binary("codex")
    _cleanup_stale_login_dirs()
    root = accounts_root() / TARGET_CODEX
    root.mkdir(parents=True, exist_ok=True)
    temp_home = Path(tempfile.mkdtemp(prefix=_LOGIN_TMP_PREFIX, dir=root))
    try:
        (temp_home / "config.toml").write_text(_codex_temp_config(), encoding="utf-8")
        (temp_home / "config.toml").chmod(0o600)

        env = codex_clean_env()
        env["CODEX_HOME"] = str(temp_home)

        command = [binary, "login"]
        if device_auth:
            command.append("--device-auth")
        try:
            result = subprocess.run(command, env=env, check=False)
        except OSError as exc:
            raise AccountError(f"Could not run '{binary}': {exc}") from exc
        if result.returncode != 0:
            raise AccountError(
                f"`codex login` exited with code {result.returncode}; nothing was saved."
            )

        auth_file = temp_home / "auth.json"
        if not auth_file.is_file():
            raise AccountError(
                "Codex finished without saving a login. Try again, or run "
                f"`CODEX_HOME={temp_home} codex login --device-auth` manually."
            )
        raw = auth_file.read_text(encoding="utf-8")
        meta = _codex_metadata(raw)
        return _Payload(
            credentials=raw,
            identity=_codex_identity(raw),
            email=meta.get("email"),
            plan=meta.get("plan"),
            meta={},
        )
    finally:
        shutil.rmtree(temp_home, ignore_errors=True)


def capture() -> _Payload:
    raw = _codex_read()
    meta = _codex_metadata(raw)
    return _Payload(
        credentials=raw,
        identity=_codex_identity(raw),
        email=meta.get("email"),
        plan=meta.get("plan"),
        meta={},
    )


def current_identity() -> str | None:
    return capture().identity


def apply(credentials: str, meta: dict[str, Any]) -> None:
    _codex_write(credentials)


def _file_identity() -> str | None:
    return _codex_identity(_codex_read()) if _codex_auth_file().exists() else None


def validate_switch(credentials: str, identity: str) -> str | None:
    """Validate the incoming snapshot and identify the outgoing login."""
    _codex_require_file_store()
    if _codex_identity(credentials) != identity:
        raise AccountError("Saved credentials do not match this Codex account.")
    return _file_identity()


def prepare_switch(current: str | None) -> None:
    # Shutdown can flush a refreshed token. Never overwrite a different login.
    _stop_codex_daemon()
    if _file_identity() != current:
        raise AccountError("Codex login changed during shutdown. Check the active account and retry.")
