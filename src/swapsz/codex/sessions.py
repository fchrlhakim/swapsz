"""Browse active local Codex rollouts. Codex checks access at resume time."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from swapsz.config import get_swapsz_dir
from swapsz.accounts import active_account, list_accounts
from swapsz.codex.auth import codex_clean_env, get_codex_home
from swapsz.identity import TARGET_CODEX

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
    title: str = ""

    def matches(self, query: str) -> bool:
        fields = (self.title, self.cwd, self.uuid, self.owner_label)
        text = " ".join(value for value in fields if value).casefold()
        return all(word in text for word in query.casefold().split())

    @property
    def project(self) -> str:
        if not self.cwd:
            return "—"
        return Path(self.cwd).name or self.cwd


def _account_index() -> dict[str, tuple[str, str]]:
    """creator_account_id -> (swapsz account id, label)."""
    index: dict[str, tuple[str, str]] = {}
    for record in list_accounts(TARGET_CODEX, mark_active=False):
        prefix, _, account_id = record.identity.partition(":")
        if prefix == "account" and account_id:
            index[account_id] = (record.account_id, record.label)
    return index


def _rollout_metadata(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            first = handle.readline()
            # Opening an empty Codex tab writes just the metadata header.
            if not handle.read(1):
                return None
    except OSError:
        return None
    if not first:
        return None
    try:
        record = json.loads(first)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict) or record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else None


def session_labels() -> dict[str, str]:
    """Read Codex names and optional local labels without opening conversations."""
    labels = {}
    try:
        with (get_codex_home() / "session_index.jsonl").open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("id"), str):
                    if isinstance(row.get("thread_name"), str):
                        labels[row["id"]] = row["thread_name"]
    except OSError:
        pass
    try:
        overrides = json.loads((get_swapsz_dir() / "session-labels.json").read_text(encoding="utf-8"))
        if isinstance(overrides, dict):
            labels.update({k: v for k, v in overrides.items() if isinstance(v, str)})
        else:
            raise SessionError("session-labels.json must be a JSON object.")
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        raise SessionError("Cannot read session-labels.json.") from exc
    return labels


def list_codex_sessions(
    *,
    cwd: str | Path | None = None,
    limit: int | None = 300,
    project: str | None = None,
) -> list[CodexSession]:
    """List recent Codex rollouts, newest first, optionally for one directory."""
    root = get_codex_home() / "sessions"
    if not root.is_dir():
        return []

    wanted = str(Path(cwd).expanduser().resolve()) if cwd is not None else None
    labels = session_labels()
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
    seen_uuids: set[str] = set()
    for path in files:
        meta = _rollout_metadata(path)
        if meta is None:
            # Abandoned sessions can contain just a lock; skip anything unreadable.
            continue
        session_cwd = meta.get("cwd") if isinstance(meta.get("cwd"), str) else None
        if wanted is not None and session_cwd != wanted:
            continue
        if project and (not session_cwd or Path(session_cwd).name.casefold() != project.casefold()):
            continue
        uuid = meta.get("id") if isinstance(meta.get("id"), str) else ""
        if not _UUID_RE.fullmatch(uuid) or uuid in seen_uuids:
            # Reverts/forked rollouts can leave several files for one thread.
            # Files are newest-first, so the first hit is the current one.
            continue
        seen_uuids.add(uuid)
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
                title=labels.get(uuid, ""),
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
        if limit is not None and len(sessions) >= limit:
            break
    return sessions


def project_sessions(items: list[CodexSession], cwd: Path) -> list[CodexSession]:
    """Find the nearest session directory within the current project."""
    here = cwd.resolve()
    for path in (here, *here.parents):
        if path != here and path in (Path.home(), Path(path.anchor)):
            break
        matches = [item for item in items if item.cwd == str(path)]
        if matches or (path / ".git").exists():
            return matches
    return []


def resume_codex_session(session: CodexSession) -> int:
    """Launch only in the recorded folder with the current login."""
    binary = shutil.which("codex")
    if not binary:
        raise SessionError("'codex' was not found on PATH.")
    if not session.cwd or not Path(session.cwd).is_absolute() or not Path(session.cwd).is_dir():
        raise SessionError("Original project folder is unavailable.")
    if not _UUID_RE.fullmatch(session.uuid) or not session.path.is_file():
        raise SessionError("Session is no longer available. Refresh the list.")
    command = [binary, "--no-daemon", "resume", session.uuid]
    try:
        result = subprocess.run(
            command,
            cwd=session.cwd,
            env=codex_clean_env(),
            check=False,
        )
    except OSError as exc:
        raise SessionError(f"Could not run '{binary}': {exc}") from exc
    return result.returncode


__all__ = [
    "CodexSession",
    "SessionError",
    "project_sessions",
    "list_codex_sessions",
    "resume_codex_session",
]
