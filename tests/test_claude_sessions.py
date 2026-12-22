"""Claude Code session index and resume command."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from swapsz.accounts import capture_account, list_accounts
from swapsz.claudecode import auth as claudecode
from swapsz.claudecode.sessions import (
    SessionError,
    list_claude_sessions,
    project_sessions,
    resume_claude_session,
)

UUID_WORK = "e161f5ca-4eb7-484f-9a8b-6e629a162ba9"
UUID_OTHER = "8c9120ce-e592-4c54-825d-89f16cd99fb5"
PROJECT = "/Users/hakimfchrl/Documents/Project/seeizsolvers"
ACCOUNT_UUID = "4ffb524c-0218-4b8d-afb6-1392ac0b25f2"
ORG_UUID = "da1a29e6-cd2d-8018-8000-08e12703ce64"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    claude_dir = tmp_path / "claude"
    claude_dir.mkdir()
    monkeypatch.setenv("SWAPSZ_CLAUDE_DIR", str(claude_dir))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(claudecode, "_use_keychain", lambda: False)
    return {"claude": claude_dir, "tmp": tmp_path}


def _write_login(claude_dir: Path, email: str, account_uuid: str) -> None:
    (claude_dir / ".credentials.json").write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": "token-" + email,
                    "refreshToken": "refresh-" + email,
                }
            }
        ),
        encoding="utf-8",
    )
    (claude_dir / ".claude.json").write_text(
        json.dumps(
            {
                "oauthAccount": {
                    "accountUuid": account_uuid,
                    "emailAddress": email,
                    "organizationUuid": ORG_UUID,
                }
            }
        ),
        encoding="utf-8",
    )


def _write_session(
    claude_dir: Path,
    uuid: str,
    cwd: str,
    account_uuid: str | None,
    mtime: float,
    title: str = "Explain the bug",
) -> Path:
    path = claude_dir / "projects" / cwd.replace("/", "-") / f"{uuid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {
            "type": "user",
            "sessionId": uuid,
            "cwd": cwd,
            "message": {"role": "user", "content": title},
        }
    ]
    if account_uuid is not None:
        lines.append(
            {
                "type": "session-owner",
                "sessionId": uuid,
                "accountUuid": account_uuid,
                "organizationUuid": ORG_UUID,
            }
        )
    lines.append({"type": "assistant", "sessionId": uuid, "cwd": cwd})
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    os.utime(path, (mtime, mtime))
    return path


def test_lists_sessions_with_owner_and_title(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_login(claude_dir, "work@example.com", ACCOUNT_UUID)
    capture_account("claude", "work")
    _write_session(claude_dir, UUID_WORK, PROJECT, ACCOUNT_UUID, 2000.0)

    [session] = list_claude_sessions(limit=None)

    assert session.uuid == UUID_WORK
    assert session.cwd == PROJECT
    assert session.title == "Explain the bug"
    assert session.owner_account_id == "work"
    assert session.owner_label == "work"
    assert session.owner_active
    assert session.project == "seeizsolvers"


def test_unknown_owner_is_kept_without_a_label(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_session(claude_dir, UUID_OTHER, PROJECT, "unknown-account", 1000.0)

    [session] = list_claude_sessions()

    assert session.owner_account_id is None
    assert session.owner_label is None
    assert not session.owner_active


def test_duplicate_transcript_for_one_session_keeps_newest(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_session(claude_dir, UUID_WORK, PROJECT, ACCOUNT_UUID, 1000.0)
    newer = claude_dir / "projects" / "copy" / f"{UUID_WORK}.jsonl"
    newer.parent.mkdir(parents=True)
    newer.write_text(
        json.dumps(
            {
                "type": "session-owner",
                "sessionId": UUID_WORK,
                "accountUuid": ACCOUNT_UUID,
                "organizationUuid": ORG_UUID,
            }
        )
        + "\n"
    )
    os.utime(newer, (3000.0, 3000.0))

    listed = list_claude_sessions(limit=None)

    assert [item.uuid for item in listed] == [UUID_WORK]
    assert listed[0].updated_at == 3000.0


def test_project_filter_matches_nearest_folder(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    project = env["tmp"] / "repo"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()
    _write_session(claude_dir, UUID_WORK, str(project), ACCOUNT_UUID, 1000.0)
    _write_session(claude_dir, UUID_OTHER, "/tmp/elsewhere", ACCOUNT_UUID, 2000.0)

    listed = list_claude_sessions(limit=None)
    scoped = project_sessions(listed, nested)

    assert [item.uuid for item in scoped] == [UUID_WORK]


def test_resume_runs_claude_in_the_session_folder(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_dir = env["claude"]
    project = env["tmp"] / "repo"
    project.mkdir()
    path = _write_session(claude_dir, UUID_WORK, str(project), ACCOUNT_UUID, 1000.0)
    seen: dict[str, object] = {}

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        seen["cmd"] = cmd
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(
        "shutil.which",
        lambda name: "/usr/bin/claude" if name == "claude" else None,
    )
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-leak")

    session = next(item for item in list_claude_sessions() if item.path == path)
    assert resume_claude_session(session) == 0

    assert seen["cmd"] == ["/usr/bin/claude", "--resume", UUID_WORK]
    assert seen["cwd"] == str(project)
    assert "ANTHROPIC_AUTH_TOKEN" not in seen["env"]  # type: ignore[operator]


def test_resume_refuses_when_the_folder_is_gone(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_dir = env["claude"]
    missing = env["tmp"] / "gone"
    path = _write_session(claude_dir, UUID_WORK, str(missing), ACCOUNT_UUID, 1000.0)
    session = next(item for item in list_claude_sessions() if item.path == path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/claude")

    with pytest.raises(SessionError, match="unavailable"):
        resume_claude_session(session)


def test_accounts_still_listed_after_capture(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_login(claude_dir, "work@example.com", ACCOUNT_UUID)
    capture_account("claude", "work")
    assert [record.account_id for record in list_accounts("claude")] == ["work"]


def test_legacy_owner_record_matches_by_account_uuid(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_login(claude_dir, "work@example.com", ACCOUNT_UUID)
    capture_account("claude", "work")
    path = claude_dir / "projects" / "legacy" / f"{UUID_WORK}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "type": "session-owner",
                "sessionId": UUID_WORK,
                "accountUuid": ACCOUNT_UUID,
            }
        )
        + "\n"
    )

    [session] = list_claude_sessions(limit=None)

    assert session.owner_account_id == "work"
    assert session.owner_label == "work"
