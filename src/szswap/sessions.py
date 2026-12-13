"""Codex session index: list local rollouts and resume them by UUID.

Codex's ``/resume`` picker only shows sessions created by the account that is
active now (``account_scoped: true`` + ``creator_account_id``). The rollout files
stay on disk, so szswap lists all of them and can resume any by UUID, which
Codex still allows (``cli_resume_account_check`` is off by default).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from szswap.accounts import (
    TARGET_CODEX,
    active_account,
    codex_clean_env,
    get_codex_home,
    list_accounts,
)

_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


class SessionError(RuntimeError):
    """Raised when sessions cannot be listed or resumed."""


@dataclass
class CodexSession:
    """One Codex rollout file."""

    uuid: str
    path: Path
    cwd: str | None
    created_at: str | None
    updated_at: float
    size: int
    creator_account_id: str | None
    owner_account_id: str | None
    owner_label: str | None
    owner_active: bool

    @property
    def project(self) -> str:
        if not self.cwd:
            return "—"
        return Path(self.cwd).name or self.cwd


def _account_index() -> dict[str, tuple[str, str]]:
    """creator_account_id -> (szswap account id, label)."""
    index: dict[str, tuple[str, str]] = {}
    for record in list_accounts(TARGET_CODEX, mark_active=False):
        prefix, _, account_id = record.identity.partition(":")
        if prefix == "account" and account_id:
            index[account_id] = (record.account_id, record.label)
    return index


def _parse_first_line(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            first = handle.readline()
    except OSError:
        return None
    if not first:
        return None
    try:
        record = json.loads(first)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict):
        return None
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else record


def list_codex_sessions(
    *,
    cwd: str | Path | None = None,
    limit: int = 300,
) -> list[CodexSession]:
    """List recent Codex rollouts, newest first, optionally for one directory."""
    root = get_codex_home() / "sessions"
    if not root.is_dir():
        return []

    wanted = str(Path(cwd).expanduser().resolve()) if cwd is not None else None
    index = _account_index()
    active = active_account(TARGET_CODEX)
    active_account_id = None
    if active is not None:
        prefix, _, value = active.identity.partition(":")
        active_account_id = value if prefix == "account" else None

    try:
        files = list(root.rglob("rollout-*.jsonl"))
    except OSError as exc:  # pragma: no cover - unreadable sessions dir
        raise SessionError(f"Could not read {root}: {exc}") from exc

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    files.sort(key=_mtime, reverse=True)
    sessions: list[CodexSession] = []
    for path in files[: max(limit * 4, limit)]:
        meta = _parse_first_line(path)
        if meta is None:
            # Abandoned sessions can contain just a lock; skip anything unreadable.
            continue
        session_cwd = meta.get("cwd") if isinstance(meta.get("cwd"), str) else None
        if wanted is not None and session_cwd != wanted:
            continue
        uuid = meta.get("id") if isinstance(meta.get("id"), str) else ""
        if not uuid:
            match = _UUID_RE.search(path.stem)
            uuid = match.group(0) if match else ""
        if not uuid:
            continue
        creator = meta.get("creator_account_id")
        creator = creator if isinstance(creator, str) and creator else None
        owner = index.get(creator) if creator else None
        try:
            stat = path.stat()
        except OSError:
            continue
        sessions.append(
            CodexSession(
                uuid=uuid,
                path=path,
                cwd=session_cwd,
                created_at=meta.get("timestamp") if isinstance(meta.get("timestamp"), str) else None,
                updated_at=stat.st_mtime,
                size=stat.st_size,
                creator_account_id=creator,
                owner_account_id=owner[0] if owner else None,
                owner_label=owner[1] if owner else None,
                owner_active=bool(creator and creator == active_account_id),
            )
        )
        if len(sessions) >= limit:
            break
    return sessions


def resume_codex_session(session: CodexSession, *, no_daemon: bool = True) -> int:
    """Resume a session by UUID with the current login.

    ``--no-daemon`` keeps Codex's shared background server (which caches the
    previous account) out of the way.
    """
    binary = shutil.which("codex") or shutil.which("codex.cmd") or shutil.which("codex.exe")
    if not binary:
        raise SessionError("'codex' was not found on PATH.")

    command = [binary]
    if no_daemon:
        command.append("--no-daemon")
    command.extend(["resume", session.uuid])

    cwd = Path(session.cwd).expanduser() if session.cwd else None
    if cwd is not None and not cwd.is_dir():
        cwd = None
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd) if cwd is not None else None,
            env=codex_clean_env(),
            check=False,
        )
    except OSError as exc:
        raise SessionError(f"Could not run '{binary}': {exc}") from exc
    return result.returncode


__all__ = [
    "CodexSession",
    "SessionError",
    "list_codex_sessions",
    "resume_codex_session",
]
