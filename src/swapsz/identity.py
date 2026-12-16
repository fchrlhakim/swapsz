from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from swapsz.config import get_swapsz_dir
from typing import Any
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


class AccountError(RuntimeError):
    """Raised when an account cannot be captured, activated, or removed."""


class UnsavedCurrentLogin(AccountError):
    """The live login matches no saved slot, so switching discards it."""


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


def accounts_root() -> Path:
    return get_swapsz_dir() / "accounts"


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


def validate_target(target: str) -> str:
    if target not in TARGETS:
        raise AccountError(f"Target must be one of: {', '.join(TARGETS)}.")
    return target


@dataclass
class _Payload:
    credentials: str
    identity: str
    email: str | None
    plan: str | None
    meta: dict[str, Any]


def _resolve_binary(name: str) -> str:
    binary = shutil.which(name)
    if not binary:
        raise AccountError(f"'{name}' was not found on PATH.")
    return binary
