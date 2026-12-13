"""Codex session index and the TUI resume flow."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
from textual.widgets import DataTable

from szswap import accounts, sessions
from szswap.accounts import capture_account
from szswap.cli import main
from szswap.sessions import SessionError, list_codex_sessions, resume_codex_session
from szswap.sessions_tui import SessionsScreen
from szswap.tui import SzSwapApp


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def _codex_auth(email: str, account_id: str) -> str:
    return json.dumps(
        {
            "tokens": {
                "id_token": _jwt(
                    {
                        "email": email,
                        "https://api.openai.com/auth": {
                            "chatgpt_account_id": account_id,
                            "chatgpt_plan_type": "plus",
                        },
                    }
                ),
                "access_token": "token-" + account_id,
                "account_id": account_id,
            }
        }
    )


def _write_session(home: Path, uuid: str, cwd: str, creator: str | None, mtime: float) -> Path:
    path = home / "sessions" / "2026" / "12" / "13" / f"rollout-2026-12-13T20-00-53-{uuid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "timestamp": "2026-12-13T13:00:53.399Z",
        "type": "session_meta",
        "payload": {
            "id": uuid,
            "cwd": cwd,
            "originator": "codex-tui",
            "account_scoped": True,
            "creator_account_id": creator,
        },
    }
    path.write_text(json.dumps(meta) + "\n" + json.dumps({"type": "response_item"}) + "\n")
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    return {"home": home, "tmp": tmp_path}


UUID_WORK = "01a26f7d-ecc2-79b3-b2b7-cf0a120a3e73"
UUID_WORK1 = "01a26f9f-c39b-7873-bc30-b702716f2294"
PROJECT = "/Users/hakimfchrl/Documents/Project/seeizsolvers"


def test_lists_sessions_with_owner_and_folder_filter(env: dict[str, Path]) -> None:
    home = env["home"]
    _write_session(home, UUID_WORK, PROJECT, "acc-work", 1000.0)
    _write_session(home, UUID_WORK1, PROJECT, "acc-work1", 2000.0)
    _write_session(home, "01a26e35-50ac-7952-9a02-8b9b25fb9732", "/tmp/other", "acc-work", 1500.0)

    (home / "auth.json").write_text(_codex_auth("me@work1.dev", "acc-work1"), encoding="utf-8")
    capture_account("codex", "work1")

    here = list_codex_sessions(cwd=PROJECT, limit=10)
    assert [s.uuid for s in here] == [UUID_WORK1, UUID_WORK]

    everywhere = list_codex_sessions(limit=10)
    assert len(everywhere) == 3
    assert everywhere[0].uuid == UUID_WORK1  # newest first

    work1 = here[0]
    assert work1.owner_label == "work1"
    assert work1.owner_active is True
    assert work1.project == "seeizsolvers"

    work = here[1]
    assert work.owner_label is None  # not saved yet
    assert work.owner_active is False


def test_unknown_owner_and_limit(env: dict[str, Path]) -> None:
    home = env["home"]
    for index in range(3):
        _write_session(
            home,
            f"01a26f{index:02d}-aaaa-bbbb-cccc-dddddddddddd",
            PROJECT,
            None,
            1000.0 + index,
        )
    listed = list_codex_sessions(limit=2)
    assert len(listed) == 2
    assert all(s.owner_label is None for s in listed)


def test_resume_uses_uuid_no_daemon_and_clean_env(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = env["home"]
    _write_session(home, UUID_WORK, PROJECT, "acc-work", 1000.0)
    session = list_codex_sessions(limit=1)[0]

    seen: dict[str, object] = {}

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        seen["cmd"] = list(cmd)
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sessions.shutil, "which", lambda name: "/usr/bin/codex")
    monkeypatch.setattr(sessions.subprocess, "run", fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")

    assert resume_codex_session(session) == 0
    assert seen["cmd"] == ["/usr/bin/codex", "--no-daemon", "resume", UUID_WORK]
    kwargs = seen["kwargs"]
    assert kwargs["cwd"] == PROJECT
    assert "OPENAI_API_KEY" not in kwargs["env"]


def test_resume_without_codex_is_an_error(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_session(env["home"], UUID_WORK, PROJECT, "acc-work", 1000.0)
    session = list_codex_sessions(limit=1)[0]
    monkeypatch.setattr(sessions.shutil, "which", lambda name: None)
    with pytest.raises(SessionError, match="not found"):
        resume_codex_session(session)


def test_cli_sessions_lists_uuids(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _write_session(env["home"], UUID_WORK, str(Path.cwd()), "acc-work", 1000.0)
    assert main(["sessions"]) == 0
    output = capsys.readouterr().out
    assert UUID_WORK in output
    assert "seeizsolvers" in output or Path.cwd().name in output


async def test_sessions_screen_resumes_selected_row(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_session(env["home"], UUID_WORK, str(Path.cwd()), "acc-work", 1000.0)
    (env["home"] / "auth.json").write_text(_codex_auth("me@work.dev", "acc-work"), encoding="utf-8")
    capture_account("codex", "work")

    resumed: list[str] = []

    def fake_resume(session, **kwargs):  # type: ignore[no-untyped-def]
        resumed.append(session.uuid)
        return 0

    monkeypatch.setattr("szswap.sessions_tui.resume_codex_session", fake_resume)

    app = SzSwapApp(initial_mode="sessions")
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, SessionsScreen)
        table = app.screen.query_one("#ses-table", DataTable)
        assert table.row_count == 1

        await pilot.press("r")
        await pilot.pause()

    assert resumed == [UUID_WORK]
