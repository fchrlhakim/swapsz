"""Account capture/switch for Claude Code and Codex.

Two different things are called "switching" in szswap:

- **providers** (``szswap use`` / ``szswap run``) point Claude Code at an
  Anthropic-compatible gateway and map model names;
- **accounts** (this module) swap the *login* Claude Code or Codex uses, e.g.
  a personal vs a work subscription.

Account credentials are copied to ``~/.szswap/accounts/<target>/<id>/`` with
mode 0600. Nothing is printed or written to ``config.toml``. Before activating
a stored account the current live login is synced back into its slot (when it
matches one), so refreshed OAuth tokens are not lost.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tomli_w

from szswap.config import get_claude_dir, get_szswap_dir

TARGET_CLAUDE = "claude"
TARGET_CODEX = "codex"
TARGET_ANTIGRAVITY = "antigravity"
TARGETS: tuple[str, ...] = (TARGET_CLAUDE, TARGET_CODEX, TARGET_ANTIGRAVITY)

TARGET_LABELS: dict[str, str] = {
    TARGET_CLAUDE: "Claude Code",
    TARGET_CODEX: "Codex",
    TARGET_ANTIGRAVITY: "Antigravity",
}

_ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_LOGIN_TMP_PREFIX = ".login-"
# Mirrors Claude Code's macOS keychain storage (see its
# utils/secureStorage/macOsKeychainStorage.ts).
CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"
ANTIGRAVITY_KEYCHAIN_SERVICE = "gemini"
ANTIGRAVITY_KEYCHAIN_ACCOUNT = "antigravity"
_SECURITY = "/usr/bin/security"
_SECURITY_TIMEOUT = 10.0
_SECURITY_STDIN_LIMIT = 4096 - 64

# Shell variables that take precedence over the swapped login.
_CODEX_OVERRIDE_ENV: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "OPENAI_ACCESS_TOKEN",
)
_CLAUDE_OVERRIDE_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
)
_ANTIGRAVITY_OVERRIDE_ENV: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
)


class AccountError(RuntimeError):
    """Raised when an account cannot be captured, activated, or removed."""


@dataclass
class AccountRecord:
    """A stored login for one target."""

    target: str
    account_id: str
    label: str
    email: str | None
    plan: str | None
    identity: str
    captured_at: str
    active: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Paths & small helpers
# ---------------------------------------------------------------------------


def accounts_root() -> Path:
    return get_szswap_dir() / "accounts"


def get_codex_home() -> Path:
    override = os.environ.get("CODEX_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".codex"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_private(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def _slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")
    return slug[:48]


def validate_account_id(account_id: str) -> str:
    cleaned = (account_id or "").strip()
    if not _ACCOUNT_ID_RE.fullmatch(cleaned):
        raise AccountError(
            "Account id must match ^[a-z0-9][a-z0-9_-]{0,47}$ "
            "(lowercase letters, digits, '-' and '_')."
        )
    return cleaned


def validate_target(target: str) -> str:
    if target not in TARGETS:
        raise AccountError(f"Target must be one of: {', '.join(TARGETS)}.")
    return target


def _account_dir(target: str, account_id: str) -> Path:
    return accounts_root() / validate_target(target) / validate_account_id(account_id)


def _record_path(target: str, account_id: str) -> Path:
    return _account_dir(target, account_id) / "account.json"


def _credentials_path(target: str, account_id: str) -> Path:
    return _account_dir(target, account_id) / "credentials"


# ---------------------------------------------------------------------------
# Claude Code credential backend (macOS Keychain or plain file)
# ---------------------------------------------------------------------------


def _use_keychain() -> bool:
    """Claude Code uses the macOS Keychain for its default profile."""
    return sys.platform == "darwin"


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


def _keychain_account_name() -> str:
    user = os.environ.get("USER", "").strip()
    if user:
        return user
    try:
        import getpass

        return getpass.getuser()
    except Exception:  # pragma: no cover - exotic environments
        return "claude-code-user"


def _keychain_read(
    service: str = CLAUDE_KEYCHAIN_SERVICE, account: str | None = None
) -> str:
    resolved_account = account or _keychain_account_name()
    try:
        result = subprocess.run(
            [
                _SECURITY,
                "find-generic-password",
                "-a",
                resolved_account,
                "-w",
                "-s",
                service,
            ],
            capture_output=True,
            text=True,
            timeout=_SECURITY_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccountError(f"Could not read the macOS Keychain: {exc}") from exc
    if result.returncode == 0:
        return result.stdout.removesuffix("\n")
    if result.returncode == 44:
        raise AccountError(
            f"No saved login: Keychain item '{service}/{resolved_account}' "
            "was not found (not logged in)."
        )
    raise AccountError(
        f"Could not read the Keychain item '{service}/{resolved_account}' "
        f"(rc={result.returncode}): {result.stderr.strip()}"
    )


def _keychain_write(
    value: str, service: str = CLAUDE_KEYCHAIN_SERVICE, account: str | None = None
) -> None:
    """Create or replace a Keychain generic-password item."""
    hex_value = value.encode("utf-8").hex()
    account_name = account or _keychain_account_name()
    command = (
        f'add-generic-password -U -a "{account_name}" '
        f'-s "{service}" -X {hex_value}\n'
    )
    try:
        if len(command.encode("utf-8")) <= _SECURITY_STDIN_LIMIT:
            result = subprocess.run(
                [_SECURITY, "-i"],
                input=command,
                capture_output=True,
                text=True,
                timeout=_SECURITY_TIMEOUT,
                check=False,
            )
        else:  # pragma: no cover - credentials are far below the limit
            result = subprocess.run(
                [
                    _SECURITY,
                    "add-generic-password",
                    "-U",
                    "-a",
                    account_name,
                    "-s",
                    service,
                    "-X",
                    hex_value,
                ],
                capture_output=True,
                text=True,
                timeout=_SECURITY_TIMEOUT,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccountError(f"Could not write the macOS Keychain: {exc}") from exc
    if result.returncode != 0:
        raise AccountError(
            f"Could not update the Keychain item '{service}/{account_name}' "
            f"(rc={result.returncode}): {result.stderr.strip()}"
        )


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


# ---------------------------------------------------------------------------
# Codex credential backend (CODEX_HOME/auth.json)
# ---------------------------------------------------------------------------


def _codex_auth_file() -> Path:
    return get_codex_home() / "auth.json"


def _codex_store_mode() -> str:
    """Read ``cli_auth_credentials_store`` from CODEX_HOME/config.toml."""
    cfg = get_codex_home() / "config.toml"
    if not cfg.is_file():
        return "file"
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return "file"
    value = str(data.get("cli_auth_credentials_store") or "file").strip().lower()
    return value or "file"


def _codex_require_file_store() -> None:
    mode = _codex_store_mode()
    if mode in ("keyring", "ephemeral"):
        raise AccountError(
            f"Codex stores credentials with cli_auth_credentials_store = '{mode}'. "
            "Account switching needs the file store: set "
            'cli_auth_credentials_store = "file" in '
            f"{get_codex_home() / 'config.toml'} and run `codex login` again."
        )
    if mode == "auto" and not _codex_auth_file().is_file():
        raise AccountError(
            "Codex uses cli_auth_credentials_store = 'auto' and has no auth.json to "
            'switch. Set cli_auth_credentials_store = "file" and log in again.'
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
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    tokens = data.get("tokens")
    tokens = tokens if isinstance(tokens, dict) else {}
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
    if meta.get("email"):
        return f"email:{meta['email']}"
    return f"sha256:{_sha256(raw)}"


# ---------------------------------------------------------------------------
# Capture payloads
# ---------------------------------------------------------------------------


@dataclass
class _Payload:
    credentials: str
    identity: str
    email: str | None
    plan: str | None
    meta: dict[str, Any]


def _capture_current(target: str) -> _Payload:
    validate_target(target)
    if target == TARGET_CLAUDE:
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

    if target == TARGET_ANTIGRAVITY:
        raw = _antigravity_credentials_read()
        return _Payload(
            credentials=raw,
            identity=_antigravity_identity(raw),
            email=_antigravity_email_hint(),
            plan=None,
            meta={},
        )

    raw = _codex_read()
    meta = _codex_metadata(raw)
    return _Payload(
        credentials=raw,
        identity=_codex_identity(raw),
        email=meta.get("email"),
        plan=meta.get("plan"),
        meta={},
    )


def _apply_payload(target: str, credentials: str, meta: dict[str, Any]) -> None:
    if target == TARGET_CLAUDE:
        _claude_credentials_write(credentials)
        _write_claude_oauth_account(meta.get("oauth_account"))
        return
    if target == TARGET_ANTIGRAVITY:
        _antigravity_credentials_write(credentials)
        return
    _codex_write(credentials)


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


def _read_record(target: str, account_id: str) -> AccountRecord | None:
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        return None
    path = _record_path(target, account_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return AccountRecord(
            target=target,
            account_id=str(data.get("id") or account_id),
            label=str(data.get("label") or account_id),
            email=data.get("email") if isinstance(data.get("email"), str) else None,
            plan=data.get("plan") if isinstance(data.get("plan"), str) else None,
            identity=str(data.get("identity") or ""),
            captured_at=str(data.get("captured_at") or ""),
            meta=data.get("meta") if isinstance(data.get("meta"), dict) else {},
        )
    except (TypeError, ValueError):
        return None


def _write_record(record: AccountRecord, credentials: str) -> None:
    directory = _account_dir(record.target, record.account_id)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)
    except OSError:
        pass
    payload = {
        "schema": 1,
        "target": record.target,
        "id": record.account_id,
        "label": record.label,
        "email": record.email,
        "plan": record.plan,
        "identity": record.identity,
        "captured_at": record.captured_at,
        "meta": record.meta,
    }
    _write_private(_record_path(record.target, record.account_id), json.dumps(payload, indent=2) + "\n")
    _write_private(_credentials_path(record.target, record.account_id), credentials)


def _current_identity(target: str) -> str | None:
    # For Claude Code use only the non-secret ``oauthAccount`` metadata, so listing
    # accounts never decrypts the Keychain item (and never triggers a prompt).
    if target == TARGET_CLAUDE:
        oauth = _read_claude_oauth_account()
        return _claude_identity(oauth, "") if oauth else None
    if target == TARGET_ANTIGRAVITY:
        try:
            return _antigravity_identity(_antigravity_credentials_read())
        except AccountError:
            return None
    try:
        return _capture_current(target).identity
    except AccountError:
        return None


def _stored_credentials(target: str, account_id: str) -> str | None:
    path = _credentials_path(target, account_id)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def list_accounts(target: str | None = None, *, mark_active: bool = True) -> list[AccountRecord]:
    """List stored accounts, marking the one currently logged in."""
    targets = (validate_target(target),) if target else TARGETS
    records: list[AccountRecord] = []
    for item_target in targets:
        root = accounts_root() / item_target
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            # In-progress sign-ins live in ".login-*" temp homes; skip anything
            # that is not a valid account directory.
            if not child.is_dir() or not _ACCOUNT_ID_RE.fullmatch(child.name):
                continue
            record = _read_record(item_target, child.name)
            if record is not None:
                records.append(record)

    if not mark_active:
        return records

    for item_target in targets:
        identity = _current_identity(item_target)
        if not identity:
            continue
        for record in records:
            if record.target == item_target and record.identity == identity:
                record.active = True
    return records


def find_account(target: str, query: str) -> AccountRecord:
    """Resolve an account by id, label (case-insensitive), or email.

    Ambiguous names are rejected: with several workspaces on one email (or an
    alias shared by accident) the user must pick the account id.
    """
    wanted = query.strip()
    if not wanted:
        raise AccountError("Account name is required.")
    lowered = wanted.lower()
    records = list_accounts(target, mark_active=False)

    for record in records:
        if record.account_id == wanted:
            return record

    matches = [
        record
        for record in records
        if record.label.lower() == lowered
        or (record.email is not None and record.email.lower() == lowered)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(sorted(record.account_id for record in matches))
        raise AccountError(
            f"'{wanted}' matches several {TARGET_LABELS[target]} accounts ({ids}). "
            "Use the account id instead."
        )
    raise AccountError(
        f"No '{wanted}' account for {TARGET_LABELS[target]}. "
        "Run `szswap account list` to see the saved ones."
    )


def _codex_daemon_running() -> bool:
    """Whether Codex's shared app-server daemon (which caches the login) is up."""
    if os.name != "posix":
        return False
    try:
        result = subprocess.run(
            ["pgrep", "-f", "codex app-server"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def activation_warnings(target: str) -> list[str]:
    """Shell variables and background processes that could override the account."""
    validate_target(target)
    if target == TARGET_CODEX:
        names = _CODEX_OVERRIDE_ENV
    elif target == TARGET_ANTIGRAVITY:
        names = _ANTIGRAVITY_OVERRIDE_ENV
    else:
        names = _CLAUDE_OVERRIDE_ENV
    found = [name for name in names if os.environ.get(name)]

    warnings: list[str] = []
    if found:
        joined = ", ".join(found)
        if target == TARGET_CODEX:
            warnings.append(
                f"{joined} is set in this shell and can override the Codex login. "
                "Unset it (or start Codex from a clean shell) to use the switched account."
            )
        elif target == TARGET_ANTIGRAVITY:
            warnings.append(
                f"{joined} is set, so agy runs in Gemini API-key mode and ignores the "
                "Google account login. Unset it to use the switched account."
            )
        else:
            warnings.append(
                f"{joined} is set and may take precedence over the Claude Code login "
                "(a provider hot-swap or shell export wins over the account)."
            )

    if target == TARGET_CODEX and _codex_daemon_running():
        warnings.append(
            "Codex's background app-server daemon is running and keeps the previous "
            "login. Stop it (`codex app-server daemon stop`) or run "
            "`codex --no-daemon`, then start Codex again."
        )
    if target == TARGET_ANTIGRAVITY and antigravity_running():
        warnings.append(
            "Antigravity.app / its language server is running and caches the old "
            "login. Quit the app completely (Cmd-Q) and any agy session, then "
            "reopen it."
        )
    return warnings


def capture_account(
    target: str,
    label: str,
    account_id: str | None = None,
    *,
    overwrite: bool = False,
) -> AccountRecord:
    """Save the login that is active right now under a name."""
    payload = _capture_current(target)
    return _store_payload(target, payload, label, account_id, overwrite=overwrite)


def _store_payload(
    target: str,
    payload: _Payload,
    label: str,
    account_id: str | None,
    *,
    overwrite: bool = False,
) -> AccountRecord:
    validate_target(target)
    name = label.strip()
    if not name:
        raise AccountError("Account name is required.")
    slug = validate_account_id(account_id) if account_id else _slugify(name)
    if not slug:
        raise AccountError("Account name must contain letters or digits.")

    existing = _read_record(target, slug)
    if existing is not None and not overwrite:
        raise AccountError(
            f"Account '{slug}' already exists. Use another name or pass --overwrite."
        )

    # If the same login is already stored under another name, refresh that slot
    # instead of creating a duplicate.
    if not overwrite:
        for record in list_accounts(target, mark_active=False):
            if record.identity == payload.identity and record.account_id != slug:
                updated = AccountRecord(
                    target=target,
                    account_id=record.account_id,
                    label=record.label,
                    email=payload.email,
                    plan=payload.plan,
                    identity=payload.identity,
                    captured_at=_now(),
                    meta=payload.meta,
                )
                _write_record(updated, payload.credentials)
                return updated

    record = AccountRecord(
        target=target,
        account_id=slug,
        label=name,
        email=payload.email,
        plan=payload.plan,
        identity=payload.identity,
        captured_at=_now(),
        meta=payload.meta,
    )
    _write_record(record, payload.credentials)
    return record


# ---------------------------------------------------------------------------
# Sign in to a new account without leaving the current one behind
# ---------------------------------------------------------------------------


def _codex_temp_config() -> str:
    """Copy the main Codex config but force the file credential store."""
    main = get_codex_home() / "config.toml"
    data: dict[str, Any] = {}
    if main.is_file():
        try:
            loaded = tomllib.loads(main.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
    data["cli_auth_credentials_store"] = "file"
    try:
        return tomli_w.dumps(data)
    except (TypeError, ValueError):  # pragma: no cover - exotic config values
        return 'cli_auth_credentials_store = "file"\n'


def _resolve_binary(*names: str) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    raise AccountError(f"'{names[0]}' was not found on PATH.")


def codex_clean_env() -> dict[str, str]:
    """Environment for Codex with credentials-overriding variables removed."""
    env = dict(os.environ)
    for name in _CODEX_OVERRIDE_ENV:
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


def _codex_login_payload(*, device_auth: bool = False) -> _Payload:
    binary = _resolve_binary("codex", "codex.cmd", "codex.exe")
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


def _login_error_line(output: str) -> str:
    """The first ``Error:`` line with URLs stripped (never echo tokens/links)."""
    for line in output.splitlines():
        text = line.strip()
        if text.lower().startswith("error:"):
            text = re.sub(r"https?://\S+", "", text).strip()
            return text[:300]
    return ""


def _antigravity_login_payload() -> _Payload:
    binary = _resolve_binary("agy", "agy.exe")
    env = dict(os.environ)
    for name in _ANTIGRAVITY_OVERRIDE_ENV:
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
    return _capture_current(TARGET_ANTIGRAVITY)


def _claude_login_payload() -> _Payload:
    binary = _resolve_binary("claude", "claude.cmd", "claude.exe")
    env = dict(os.environ)
    for name in _CLAUDE_OVERRIDE_ENV:
        env.pop(name, None)
    try:
        subprocess.run([binary], env=env, check=False)
    except OSError as exc:
        raise AccountError(f"Could not run '{binary}': {exc}") from exc
    payload = _capture_current(TARGET_CLAUDE)
    return payload


def login_capture(
    target: str,
    label: str,
    account_id: str | None = None,
    *,
    device_auth: bool = False,
    overwrite: bool = False,
) -> AccountRecord:
    """Sign in to another account and save it, leaving the current login alone.

    Codex runs `codex login` in a throwaway ``CODEX_HOME`` (file store), so the
    active login is never signed out. Claude Code opens the CLI; sign in with
    ``/login`` there and exit, then the new login is captured.
    """
    validate_target(target)
    if target == TARGET_CODEX:
        payload = _codex_login_payload(device_auth=device_auth)
    elif target == TARGET_ANTIGRAVITY:
        payload = _antigravity_login_payload()
    else:
        payload = _claude_login_payload()
    return _store_payload(target, payload, label, account_id, overwrite=overwrite)


def sync_current(target: str) -> AccountRecord | None:
    """Persist refreshed credentials from the live login back into its slot."""
    validate_target(target)
    try:
        payload = _capture_current(target)
    except AccountError:
        return None
    for record in list_accounts(target, mark_active=False):
        if record.identity != payload.identity:
            continue
        stored = _stored_credentials(target, record.account_id)
        if stored == payload.credentials:
            return record
        updated = AccountRecord(
            target=target,
            account_id=record.account_id,
            label=record.label,
            email=payload.email,
            plan=payload.plan,
            identity=payload.identity,
            captured_at=_now(),
            meta=payload.meta,
        )
        _write_record(updated, payload.credentials)
        return updated
    return None


def activate_account(
    target: str,
    account_id: str,
    *,
    allow_unsaved_current: bool = False,
) -> AccountRecord:
    """Make a stored login the active one for Claude Code or Codex."""
    record = find_account(target, account_id)
    credentials = _stored_credentials(target, record.account_id)
    if credentials is None:
        raise AccountError(
            f"Account '{record.account_id}' has no stored credential file. Re-capture it."
        )

    # Keep the outgoing login fresh before replacing it.
    current = _current_identity(target)
    synced = sync_current(target) if current else None
    if current and synced is None and not allow_unsaved_current:
        raise AccountError(
            "The current login is not saved as an account. Capture it first "
            f"(`szswap account capture {target} <name>`) so switching back is possible."
        )

    _apply_payload(target, credentials, record.meta)
    return record


def remove_account(target: str, account_id: str) -> bool:
    record = find_account(target, account_id)
    directory = _account_dir(target, record.account_id)
    if not directory.is_dir():
        return False
    for child in directory.iterdir():
        try:
            child.unlink()
        except OSError as exc:
            raise AccountError(f"Could not remove {child}: {exc}") from exc
    try:
        directory.rmdir()
    except OSError as exc:
        raise AccountError(f"Could not remove {directory}: {exc}") from exc
    return True


def active_account(target: str) -> AccountRecord | None:
    for record in list_accounts(target):
        if record.active:
            return record
    return None


__all__ = [
    "TARGETS",
    "TARGET_CLAUDE",
    "TARGET_CODEX",
    "TARGET_LABELS",
    "AccountError",
    "AccountRecord",
    "accounts_root",
    "activate_account",
    "activation_warnings",
    "antigravity_running",
    "active_account",
    "capture_account",
    "find_account",
    "get_codex_home",
    "list_accounts",
    "login_capture",
    "remove_account",
    "sync_current",
    "validate_account_id",
    "validate_target",
]
