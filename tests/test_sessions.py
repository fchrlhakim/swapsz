"""Codex session index and the TUI resume flow."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
from swapsz.codex import sessions
from swapsz.accounts import capture_account
from swapsz.cli import main
from swapsz.codex.sessions import SessionError, list_codex_sessions, resume_codex_session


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


def test_resume_selects_from_nearest_project(env, monkeypatch, capsys):
    from swapsz import cli
    import sys

    project = env["tmp"] / "workspace"
    child = project / "src"
    child.mkdir(parents=True)
    monkeypatch.chdir(child)
    _write_session(env["home"], UUID_WORK, str(project), "other", 1000)
    _write_session(env["home"], UUID_WORK1, str(project), "active", 2000)
    (env["home"] / "session_index.jsonl").write_text(
        "invalid\n" + json.dumps({"id": UUID_WORK, "thread_name": "Original"})
    )
    labels = sessions.get_swapsz_dir() / "session-labels.json"
    labels.parent.mkdir(exist_ok=True)
    labels.write_text(json.dumps({UUID_WORK: "Local label"}))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    seen = []
    monkeypatch.setattr(cli, "resume_codex_session", lambda item: seen.append(item.uuid) or 7)
    monkeypatch.setattr("builtins.input", lambda _: "2")
    assert main(["resume"]) == 7
    assert "Local label" in capsys.readouterr().out
    assert main(["resume", "workspace", "-l"]) == 0
    assert main(["resume", "-al"]) == 0
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert main(["resume", str(project)]) == 0
    monkeypatch.setattr("builtins.input", lambda _: "0")
    assert main(["resume"]) == 1
    assert seen == [UUID_WORK]


def test_project_filter_before_limit(env, capsys):
    _write_session(env["home"], UUID_WORK, "/old/target", None, 100)
    for n in range(6):
        _write_session(env["home"], f"01a26f{n:02d}-aaaa-bbbb-cccc-dddddddddddd",
                       "/new/other", None, 200 + n)
    assert list_codex_sessions(cwd="/old/target", limit=1)[0].uuid == UUID_WORK
    assert main(["resume", "target", "-l"]) == 0
    output = capsys.readouterr().out
    assert "/old/target" in output and "/new/other" not in output
    assert main(["resume", "target", "--all"]) == 1


def test_never_resume_in_an_unrelated_folder(env, monkeypatch):
    _write_session(env["home"], UUID_WORK, str(env["tmp"] / "removed"), None, 100)
    monkeypatch.setattr(sessions.shutil, "which", lambda name: "/usr/bin/codex")
    monkeypatch.setattr(sessions.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected launch"))
    with pytest.raises(SessionError, match="folder"):
        resume_codex_session(list_codex_sessions()[0])


def test_cli_search_title_and_project(env, capsys):
    _write_session(env["home"], UUID_WORK, PROJECT, None, 100)
    _write_session(env["home"], UUID_WORK1, "/other", None, 101)
    (env["home"] / "session_index.jsonl").write_text(
        json.dumps({"id": UUID_WORK, "thread_name": "Database"})
    )
    assert main(["resume", "-al", "-s", "seeiz DATABASE"]) == 0
    out = capsys.readouterr().out
    assert "Database" in out and "/other" not in out


def test_hides_metadata_only_rollout_without_deleting(env):
    path = _write_session(env["home"], UUID_WORK, PROJECT, None, 100)
    header = path.read_text().splitlines()[0] + "\n"
    path.write_text(header)
    assert list_codex_sessions() == []
    assert path.read_text() == header


def test_duplicate_rollout_for_one_thread_is_deduped(env: dict[str, Path]) -> None:
    home = env["home"]
    _write_session(home, UUID_WORK, PROJECT, "acc-work", 1000.0)
    # A revert/fork leaves another rollout file with the same thread id.
    second = (
        home
        / "sessions"
        / "2026"
        / "12"
        / "13"
        / f"rollout-2026-12-13T21-00-00-{UUID_WORK}_revert.jsonl"
    )
    meta = {
        "timestamp": "2026-12-13T14:00:00.000Z",
        "type": "session_meta",
        "payload": {"id": UUID_WORK, "cwd": PROJECT, "creator_account_id": "acc-work"},
    }
    second.write_text(
        json.dumps(meta) + "\n" + json.dumps({"type": "response_item"}) + "\n"
    )
    os.utime(second, (3000.0, 3000.0))

    listed = list_codex_sessions(limit=None)
    assert len(listed) == 1
    assert listed[0].uuid == UUID_WORK
    assert listed[0].updated_at == 3000.0
