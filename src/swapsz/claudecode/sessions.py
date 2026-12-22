"""Index and resume local Claude Code sessions.

Claude Code writes one JSONL per session under ``~/.claude/projects/<cwd>/``.
Sessions are account-scoped: the ``session-owner`` record carries the account
and organization UUIDs, which map back to saved swapsz accounts.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from swapsz.claudecode.auth import OVERRIDE_ENV
from swapsz.config import get_claude_dir
from swapsz.accounts import list_accounts
from swapsz.codex.sessions import SessionError, _UUID_RE
from swapsz.identity import TARGET_CLAUDE

_SCAN_LINES = 400


@dataclass
class ClaudeSession:
    """One Claude Code session file."""

    uuid: str
    path: Path
    cwd: str | None
    updated_at: float
    size: int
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


def _owner_key(account_uuid: object, organization_uuid: object) -> str:
    return f"{account_uuid or ''}|{organization_uuid or ''}"


def _owner_indexes() -> tuple[
    dict[str, tuple[str, str, bool]], dict[str, tuple[str, str, bool]]
]:
    """Map transcripts to saved accounts, exactly and by account UUID alone.

    Newer transcripts record the organization UUID alongside the account UUID,
    and that pair is the exact key. Older ones only carry the account UUID, so a
    fallback map is built only when that UUID is unambiguous.
    """
    exact: dict[str, tuple[str, str, bool]] = {}
    by_account: dict[str, list[tuple[str, str, bool]]] = {}
    for record in list_accounts(TARGET_CLAUDE):
        oauth = record.meta.get("oauth_account")
        if not isinstance(oauth, dict):
            continue
        entry = (record.account_id, record.label, record.active)
        account_uuid = str(oauth.get("accountUuid") or "")
        key = _owner_key(oauth.get("accountUuid"), oauth.get("organizationUuid"))
        if key != "|":
            exact[key] = entry
        if account_uuid:
            by_account.setdefault(account_uuid, []).append(entry)
    fallback = {
        account_uuid: entries[0]
        for account_uuid, entries in by_account.items()
        if len(entries) == 1
    }
    return exact, fallback


def _message_title(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    texts: list[str] = []
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
    for text in texts:
        first = text.strip().splitlines()[0].strip() if text.strip() else ""
        if not first or first.startswith("<") or "local-command" in first:
            continue
        return first[:80]
    return ""


def _read_session(path: Path) -> dict[str, object] | None:
    session_id = path.stem
    cwd: str | None = None
    title = ""
    owner: tuple[object, object] | None = None
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for index, line in enumerate(handle):
                if index > _SCAN_LINES:
                    break
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                raw_id = record.get("sessionId")
                if isinstance(raw_id, str) and raw_id:
                    session_id = raw_id
                if record.get("type") == "session-owner" and owner is None:
                    owner = (record.get("accountUuid"), record.get("organizationUuid"))
                if cwd is None and isinstance(record.get("cwd"), str):
                    cwd = record["cwd"]
                if not title and record.get("type") == "user" and not record.get("isMeta"):
                    title = _message_title(record.get("message"))
                if cwd and owner is not None and title:
                    break
    except OSError:
        return None
    if not _UUID_RE.fullmatch(session_id):
        return None
    return {"uuid": session_id, "cwd": cwd, "title": title, "owner": owner}


def list_claude_sessions(
    *,
    cwd: str | Path | None = None,
    limit: int | None = 300,
    project: str | None = None,
) -> list[ClaudeSession]:
    """List Claude Code sessions, newest first."""
    root = get_claude_dir() / "projects"
    if not root.is_dir():
        return []

    wanted = str(Path(cwd).expanduser().resolve()) if cwd is not None else None
    exact_owners, owners_by_account = _owner_indexes()

    try:
        files = list(root.glob("*/*.jsonl"))
    except OSError as exc:  # pragma: no cover - unreadable sessions dir
        raise SessionError(f"Could not read {root}: {exc}") from exc

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    files.sort(key=_mtime, reverse=True)
    sessions: list[ClaudeSession] = []
    seen: set[str] = set()
    for path in files:
        meta = _read_session(path)
        if meta is None:
            continue
        session_cwd = meta.get("cwd") if isinstance(meta.get("cwd"), str) else None
        if wanted is not None and session_cwd != wanted:
            continue
        if project and (not session_cwd or Path(session_cwd).name.casefold() != project.casefold()):
            continue
        uuid = str(meta["uuid"])
        if uuid in seen:
            continue
        seen.add(uuid)
        owner = meta.get("owner")
        entry = None
        if isinstance(owner, tuple):
            entry = exact_owners.get(_owner_key(owner[0], owner[1]))
            if entry is None and owner[0]:
                entry = owners_by_account.get(str(owner[0]))
        try:
            stat = path.stat()
        except OSError:
            continue
        sessions.append(
            ClaudeSession(
                uuid=uuid,
                path=path,
                cwd=session_cwd,
                updated_at=stat.st_mtime,
                size=stat.st_size,
                owner_account_id=entry[0] if entry else None,
                owner_label=entry[1] if entry else None,
                owner_active=bool(entry and entry[2]),
                title=str(meta.get("title") or ""),
            )
        )
        if limit is not None and len(sessions) >= limit:
            break
    return sessions


def project_sessions(items: list[ClaudeSession], cwd: Path) -> list[ClaudeSession]:
    """Find the nearest session directory within the current project."""
    here = cwd.resolve()
    for path in (here, *here.parents):
        if path != here and path in (Path.home(), Path(path.anchor)):
            break
        matches = [item for item in items if item.cwd == str(path)]
        if matches or (path / ".git").exists():
            return matches
    return []


def resume_claude_session(session: ClaudeSession) -> int:
    """Resume a session by id in its original folder."""
    binary = shutil.which("claude")
    if not binary:
        raise SessionError("'claude' was not found on PATH.")
    if not session.cwd or not Path(session.cwd).is_absolute() or not Path(session.cwd).is_dir():
        raise SessionError("Original project folder is unavailable.")
    if not _UUID_RE.fullmatch(session.uuid) or not session.path.is_file():
        raise SessionError("Session is no longer available. Refresh the list.")
    env = dict(os.environ)
    for name in OVERRIDE_ENV:
        env.pop(name, None)
    try:
        result = subprocess.run(
            [binary, "--resume", session.uuid],
            cwd=session.cwd,
            env=env,
            check=False,
        )
    except OSError as exc:
        raise SessionError(f"Could not run '{binary}': {exc}") from exc
    return result.returncode


__all__ = [
    "ClaudeSession",
    "SessionError",
    "list_claude_sessions",
    "project_sessions",
    "resume_claude_session",
]
