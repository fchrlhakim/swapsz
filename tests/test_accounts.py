"""Account capture/switch for Claude Code (file + keychain) and Codex."""

from __future__ import annotations

from swapsz.claudecode import auth as claudecode
from swapsz.codex import auth as codex
from swapsz import keychain

import base64
import json
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest
from textual.widgets import DataTable, Input, Select

from swapsz import accounts
from swapsz.accounts import (
    activate_account,
    activation_warnings,
    capture_account,
    find_account,
    list_accounts,
    login_capture,
    remove_account,
)
from swapsz.identity import AccountError, UnsavedCurrentLogin, accounts_root
from swapsz.cli import main


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def _auth_payload(email: str, account_id: str, access_token: str) -> str:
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
                "access_token": access_token,
                "refresh_token": "refresh-" + access_token,
                "account_id": account_id,
            },
            "last_refresh": "2026-01-01T00:00:00Z",
        }
    )


_real_stop = codex._stop_codex_daemon


@pytest.fixture(autouse=True)
def daemon_stops(monkeypatch):
    calls = []
    monkeypatch.setattr(codex, "_stop_codex_daemon", lambda: calls.append("stop"))
    return calls


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    claude_dir = tmp_path / "claude"
    claude_dir.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("SWAPSZ_CLAUDE_DIR", str(claude_dir))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(claudecode, "_use_keychain", lambda: False)
    return {"codex": codex_home, "claude": claude_dir, "tmp": tmp_path}


def _write_codex_auth(codex_home: Path, email: str, account_id: str, token: str) -> Path:
    path = codex_home / "auth.json"
    path.write_text(_auth_payload(email, account_id, token), encoding="utf-8")
    path.chmod(0o600)
    return path


# ---------------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------------


def test_codex_capture_switch_and_list(env: dict[str, Path]) -> None:
    codex_home = env["codex"]
    work = _write_codex_auth(codex_home, "work@example.com", "acc-work", "token-work")
    record = capture_account("codex", "work")
    assert record.email == "work@example.com"
    assert record.plan == "plus"

    personal_payload = _auth_payload("me@example.com", "acc-personal", "token-personal")
    work.write_text(personal_payload, encoding="utf-8")
    capture_account("codex", "personal")

    listed = list_accounts("codex")
    assert [r.account_id for r in listed] == ["personal", "work"]
    assert [r.active for r in listed] == [True, False]

    activate_account("codex", "work")
    assert json.loads(work.read_text(encoding="utf-8"))["tokens"]["access_token"] == "token-work"

    listed = list_accounts("codex")
    assert next(r for r in listed if r.account_id == "work").active
    assert not next(r for r in listed if r.account_id == "personal").active

    stored = accounts._credentials_path("codex", "work")
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert stored.stat().st_mode & stat.S_IWGRP == 0


def test_codex_refuses_unsaved_current_login(env: dict[str, Path]) -> None:
    codex_home = env["codex"]
    auth = _write_codex_auth(codex_home, "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")

    # A different, uncaptured login is active now.
    auth.write_text(
        _auth_payload("stranger@example.com", "acc-stranger", "token-stranger"),
        encoding="utf-8",
    )
    with pytest.raises(AccountError, match="not saved"):
        activate_account("codex", "work")

    activate_account("codex", "work", allow_unsaved_current=True)
    assert json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"] == "token-work"


def test_codex_syncs_refreshed_tokens_before_switching(env: dict[str, Path]) -> None:
    codex_home = env["codex"]
    auth = _write_codex_auth(codex_home, "work@example.com", "acc-work", "old-token")
    capture_account("codex", "work")
    _write_codex_auth(codex_home, "me@example.com", "acc-personal", "personal-token")
    capture_account("codex", "personal")

    # Use work again, and let Codex refresh its tokens in place.
    activate_account("codex", "work")
    auth.write_text(
        _auth_payload("work@example.com", "acc-work", "refreshed-token"),
        encoding="utf-8",
    )

    # Switching away must persist the refreshed work token first.
    activate_account("codex", "personal")
    activate_account("codex", "work")
    assert json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"] == "refreshed-token"


def test_codex_requires_file_credential_store(env: dict[str, Path]) -> None:
    codex_home = env["codex"]
    _write_codex_auth(codex_home, "work@example.com", "acc-work", "token-work")
    (codex_home / "config.toml").write_text(
        'cli_auth_credentials_store = "keyring"\n', encoding="utf-8"
    )
    with pytest.raises(AccountError, match="file"):
        capture_account("codex", "work")


def test_codex_remove_account(env: dict[str, Path]) -> None:
    _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")
    assert remove_account("codex", "work") is True
    assert list_accounts("codex") == []


def test_capture_updates_existing_identity_instead_of_duplicating(env: dict[str, Path]) -> None:
    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-1")
    capture_account("codex", "work")
    auth.write_text(
        _auth_payload("work@example.com", "acc-work", "token-2"), encoding="utf-8"
    )
    record = capture_account("codex", "work-laptop")
    assert record.account_id == "work"
    assert len(list_accounts("codex")) == 1


def test_in_progress_login_dir_does_not_break_listing_or_capture(
    env: dict[str, Path],
) -> None:
    _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")

    # A login in another terminal is mid-flight: its temp home exists.
    temp = accounts_root() / "codex" / ".login-abcdef"
    temp.mkdir(parents=True)
    (temp / "config.toml").write_text('cli_auth_credentials_store = "file"\n')

    # Listing and further captures must ignore it, not fail on the name.
    assert [r.account_id for r in list_accounts("codex")] == ["work"]
    _write_codex_auth(env["codex"], "me@example.com", "acc-personal", "token-personal")
    assert capture_account("codex", "personal").account_id == "personal"
    assert temp.is_dir()  # never touched while a sign-in may be using it


def test_stale_login_dir_is_cleaned_up_on_the_next_login(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = accounts_root() / "codex" / ".login-stale"
    stale.mkdir(parents=True)
    old = time.time() - 7 * 3600
    os.utime(stale, (old, old))

    def fake_run(cmd, env=None, check=False, **kwargs):  # type: ignore[no-untyped-def]
        home = Path(dict(env or {})["CODEX_HOME"])
        (home / "auth.json").write_text(
            _auth_payload("new@example.com", "acc-new", "tok-new"), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0)

    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(subprocess, "run", fake_run)
    login_capture("codex", "work")

    assert not stale.exists()


def test_ambiguous_email_requires_the_account_id(env: dict[str, Path]) -> None:
    auth = _write_codex_auth(env["codex"], "me@example.com", "acc-ws-1", "token-1")
    capture_account("codex", "personal")
    auth.write_text(
        _auth_payload("me@example.com", "acc-ws-2", "token-2"), encoding="utf-8"
    )
    capture_account("codex", "business")

    with pytest.raises(AccountError, match="several"):
        find_account("codex", "me@example.com")
    assert find_account("codex", "business").account_id == "business"


def test_activation_warns_about_shell_overrides(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert activation_warnings("codex") == []
    assert activation_warnings("claude") == []

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    codex_warnings = activation_warnings("codex")
    assert codex_warnings and "OPENAI_API_KEY" in codex_warnings[0]

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.com")
    claude_warnings = activation_warnings("claude")
    assert claude_warnings and "ANTHROPIC_BASE_URL" in claude_warnings[0]


def test_switch_stops_daemon_before_replacing_auth(env, monkeypatch):
    home = env["codex"]
    auth = _write_codex_auth(home, "work@example.com", "work", "first")
    capture_account("codex", "work")
    _write_codex_auth(home, "me@example.com", "me", "second")
    capture_account("codex", "me")
    calls = []

    def stop(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["env"]["CODEX_HOME"] == str(home.resolve())
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert kwargs["check"] and kwargs["timeout"] > 0
        assert json.loads(auth.read_text())["tokens"]["account_id"] == "me"
        _write_codex_auth(home, "me@example.com", "me", "refreshed")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setattr(codex, "_stop_codex_daemon", _real_stop)
    monkeypatch.setattr(codex, "_resolve_binary", lambda name: "/bin/codex")
    monkeypatch.setattr(subprocess, "run", stop)
    activate_account("codex", "work")
    assert calls == [["/bin/codex", "app-server", "daemon", "stop"]]
    assert json.loads(auth.read_text())["tokens"]["account_id"] == "work"
    saved = accounts._credentials_path("codex", "me")
    assert json.loads(saved.read_text())["tokens"]["access_token"] == "refreshed"


@pytest.mark.parametrize("failure", [
    subprocess.CalledProcessError(1, "codex"), subprocess.TimeoutExpired("codex", 60), OSError()
])
def test_stop_failure_preserves_codex_login(env, monkeypatch, failure):
    home = env["codex"]
    auth = _write_codex_auth(home, "work@example.com", "work", "first")
    capture_account("codex", "work")
    _write_codex_auth(home, "me@example.com", "me", "second")
    capture_account("codex", "me")
    before = auth.read_bytes()

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(codex, "_stop_codex_daemon", _real_stop)
    monkeypatch.setattr(codex, "_resolve_binary", lambda name: "/bin/codex")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(AccountError, match="Login unchanged"):
        activate_account("codex", "work")
    assert auth.read_bytes() == before


# ---------------------------------------------------------------------------
# Claude Code (file mode)
# ---------------------------------------------------------------------------


def _write_claude_state(claude_dir: Path, email: str, token: str, account_uuid: str) -> None:
    (claude_dir / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": token, "refreshToken": "r-" + token}}),
        encoding="utf-8",
    )
    (claude_dir.parent / ".claude.json").write_text(
        json.dumps(
            {
                "oauthAccount": {
                    "accountUuid": account_uuid,
                    "emailAddress": email,
                    "organizationUuid": "org-1",
                },
                "projects": {"/tmp/x": {"history": []}},
            }
        ),
        encoding="utf-8",
    )


def test_claude_capture_switch_file_mode(env: dict[str, Path]) -> None:
    claude_dir = env["claude"]
    _write_claude_state(claude_dir, "personal@example.com", "token-personal", "uuid-1")
    capture_account("claude", "personal")

    _write_claude_state(claude_dir, "work@example.com", "token-work", "uuid-2")
    capture_account("claude", "work")

    activate_account("claude", "personal")
    creds = json.loads((claude_dir / ".credentials.json").read_text(encoding="utf-8"))
    assert creds["claudeAiOauth"]["accessToken"] == "token-personal"

    global_cfg = json.loads((claude_dir.parent / ".claude.json").read_text(encoding="utf-8"))
    assert global_cfg["oauthAccount"]["emailAddress"] == "personal@example.com"
    assert global_cfg["projects"] == {"/tmp/x": {"history": []}}

    listed = list_accounts("claude")
    assert next(r for r in listed if r.account_id == "personal").active


def test_claude_refuses_when_not_logged_in(env: dict[str, Path]) -> None:
    with pytest.raises(AccountError, match="not logged in"):
        capture_account("claude", "personal")


# ---------------------------------------------------------------------------
# macOS Keychain backend (simulated)
# ---------------------------------------------------------------------------


def test_keychain_read_write_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    writes: list[str] = []

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        if "-i" in cmd:
            writes.append(kwargs.get("input", ""))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok":true}\n', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert keychain._keychain_read() == '{"ok":true}'

    keychain._keychain_write('{"secret":"value"}')

    assert calls[0][:2] == ["/usr/bin/security", "find-generic-password"]
    assert "Claude Code-credentials" in calls[0]
    assert calls[1] == ["/usr/bin/security", "-i"]
    # The secret must travel over stdin as hex, never in argv.
    assert '"secret":"value"' not in " ".join(calls[1])
    assert writes and writes[0].startswith("add-generic-password")
    assert '{"secret":"value"}'.encode().hex() in writes[0]


def test_keychain_not_found_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 44, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AccountError, match="not logged in"):
        keychain._keychain_read()


# ---------------------------------------------------------------------------
# Sign-in flow (add a new login without leaving the TUI)
# ---------------------------------------------------------------------------


def _fake_codex_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        __import__("shutil"),
        "which",
        lambda name: "/usr/bin/codex" if name.startswith("codex") else None,
    )


def test_codex_login_uses_a_throwaway_home(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _write_codex_auth(env["codex"], "current@example.com", "acc-current", "tok-current")
    seen: dict[str, object] = {}

    def fake_run(cmd, env=None, check=False, **kwargs):  # type: ignore[no-untyped-def]
        command_env = dict(env or {})
        home = Path(command_env["CODEX_HOME"])
        seen["cmd"] = list(cmd)
        seen["env"] = command_env
        seen["config"] = (home / "config.toml").read_text(encoding="utf-8")
        (home / "auth.json").write_text(
            _auth_payload("new@example.com", "acc-new", "tok-new"), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0)

    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")

    record = login_capture("codex", "work")

    assert record.email == "new@example.com"
    assert seen["cmd"] == ["/usr/bin/codex", "login"]
    assert seen["env"]["CODEX_HOME"] != str(env["codex"])  # type: ignore[index]
    assert "OPENAI_API_KEY" not in seen["env"]  # type: ignore[operator]
    assert 'cli_auth_credentials_store = "file"' in seen["config"]  # type: ignore[operator]

    # The live login is untouched; the new one is only a saved snapshot.
    assert json.loads(current.read_text(encoding="utf-8"))["tokens"]["access_token"] == "tok-current"
    assert [r.account_id for r in list_accounts("codex")] == ["work"]

    leftovers = [p for p in (accounts_root() / "codex").iterdir() if p.name.startswith(".login-")]
    assert leftovers == []


def test_codex_login_failure_saves_nothing(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1),
    )
    with pytest.raises(AccountError, match="exited with code 1"):
        login_capture("codex", "work")
    assert list_accounts("codex") == []


def test_codex_login_without_auth_file_is_an_error(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0),
    )
    with pytest.raises(AccountError, match="without saving"):
        login_capture("codex", "work")


def test_login_requires_the_cli_on_path(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(__import__("shutil"), "which", lambda name: None)
    with pytest.raises(AccountError, match="not found on PATH"):
        login_capture("codex", "work")


def test_claude_login_runs_the_cli_then_captures(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}
    claude_dir = env["claude"]

    def fake_run(cmd, env=None, check=False, **kwargs):  # type: ignore[no-untyped-def]
        seen["env"] = dict(env or {})
        _write_claude_state(claude_dir, "second@example.com", "tok-second", "uuid-2")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(
        __import__("shutil"),
        "which",
        lambda name: "/usr/bin/claude" if name.startswith("claude") else None,
    )
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-leak")

    record = login_capture("claude", "second")

    assert record.email == "second@example.com"
    assert "ANTHROPIC_AUTH_TOKEN" not in seen["env"]  # type: ignore[operator]


def test_claude_login_uses_the_browser_flow(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        _write_claude_state(env["claude"], "other@example.com", "tok", "uuid-9")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(
        __import__("shutil"),
        "which",
        lambda name: "/usr/bin/claude" if name.startswith("claude") else None,
    )
    monkeypatch.setattr(subprocess, "run", fake_run)

    login_capture("claude", "other")

    assert calls == [["/usr/bin/claude", "auth", "login"]]


def test_claude_login_reports_a_failed_browser_flow(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 1, "", "error: sign-in cancelled\n")

    monkeypatch.setattr(
        __import__("shutil"),
        "which",
        lambda name: "/usr/bin/claude" if name.startswith("claude") else None,
    )
    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(AccountError, match="sign-in cancelled"):
        login_capture("claude", "other")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_account_flow(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    assert main(["account", "capture", "codex", "work"]) == 0
    assert "Saved Codex account 'work'" in capsys.readouterr().out

    auth.write_text(
        _auth_payload("me@example.com", "acc-personal", "token-personal"), encoding="utf-8"
    )
    assert main(["account", "capture", "codex", "personal"]) == 0

    assert main(["account", "list", "codex"]) == 0
    listing = capsys.readouterr().out
    assert "work" in listing and "personal" in listing
    assert "*" in listing

    assert main(["account", "use", "codex", "work"]) == 0
    assert "Switched Codex to 'work'" in capsys.readouterr().out
    assert json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"] == "token-work"

    assert main(["account", "remove", "codex", "personal"]) == 0
    assert "Removed saved account 'personal'" in capsys.readouterr().out


def test_cli_account_use_refuses_unsaved_login(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    main(["account", "capture", "codex", "work"])
    auth.write_text(
        _auth_payload("stranger@example.com", "acc-stranger", "token-x"), encoding="utf-8"
    )

    assert main(["account", "use", "codex", "work"]) == 1
    assert "not saved" in capsys.readouterr().err


def test_cli_account_keyring_guidance(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    (env["codex"] / "config.toml").write_text(
        'cli_auth_credentials_store = "keyring"\n', encoding="utf-8"
    )
    assert main(["account", "capture", "codex", "work"]) == 1
    assert "cli_auth_credentials_store" in capsys.readouterr().err


def test_cli_account_login(
    env: dict[str, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(cmd, env=None, check=False, **kwargs):  # type: ignore[no-untyped-def]
        home = Path(dict(env or {})["CODEX_HOME"])
        (home / "auth.json").write_text(
            _auth_payload("new@example.com", "acc-new", "tok-new"), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0)

    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert main(["account", "login", "codex", "work"]) == 0
    output = capsys.readouterr().out
    assert "Saved Codex account 'work'" in output
    assert "new@example.com" in output


# ---------------------------------------------------------------------------
# TUI
# ---------------------------------------------------------------------------


async def test_accounts_screen_add_via_login(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from swapsz.ui.accounts import AccountsScreen
    from swapsz.ui.app import SwapSZApp

    def fake_run(cmd, env=None, check=False, **kwargs):  # type: ignore[no-untyped-def]
        home = Path(dict(env or {})["CODEX_HOME"])
        (home / "auth.json").write_text(
            _auth_payload("new@example.com", "acc-new", "tok-new"), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0)

    _fake_codex_binary(monkeypatch)
    monkeypatch.setattr(subprocess, "run", fake_run)

    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        app.screen.query_one("#sel-account-target", Select).value = "codex"
        await pilot.pause()

        await pilot.click("#btn-account-login")
        await pilot.pause()
        app.screen.query_one("#inp-account-name", Input).value = "work"
        await pilot.pause()
        await pilot.click("#btn-account-name-ok")
        await pilot.pause()

        table = app.screen.query_one("#acc-table", DataTable)
        assert table.row_count == 1

    assert [r.account_id for r in list_accounts("codex")] == ["work"]


async def test_accounts_screen_captures_current_login(env: dict[str, Path]) -> None:
    from swapsz.ui.accounts import AccountsScreen
    from swapsz.ui.app import SwapSZApp

    _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")

    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        app.screen.query_one("#sel-account-target", Select).value = "codex"
        await pilot.pause()
        await pilot.click("#btn-account-capture")
        await pilot.pause()
        app.screen.query_one("#inp-account-name", Input).value = "work"
        await pilot.pause()
        await pilot.click("#btn-account-name-ok")
        await pilot.pause()

        table = app.screen.query_one("#acc-table", DataTable)
        assert table.row_count == 1

        await pilot.press("escape")
        await pilot.pause()

    records = list_accounts("codex")
    assert [r.account_id for r in records] == ["work"]
    assert records[0].active


async def test_accounts_screen_switches_login(env: dict[str, Path]) -> None:
    from swapsz.ui.accounts import AccountsScreen
    from swapsz.ui.app import SwapSZApp

    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")
    auth.write_text(
        _auth_payload("me@example.com", "acc-personal", "token-personal"), encoding="utf-8"
    )
    capture_account("codex", "personal")

    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        app.screen.query_one("#sel-account-target", Select).value = "codex"
        await pilot.pause()
        table = app.screen.query_one("#acc-table", DataTable)
        assert table.row_count == 2

        # Rows are sorted by id: personal, work.
        table.move_cursor(row=1)
        await pilot.pause()
        await pilot.click("#btn-account-activate")
        await pilot.pause()

    assert json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"] == "token-work"


async def test_accounts_screen_opens_codex_sessions(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import swapsz.ui.sessions as acc_tui
    from swapsz.claudecode.sessions import ClaudeSession
    from swapsz.codex.sessions import CodexSession
    from swapsz.ui.app import SwapSZApp

    claude_session = ClaudeSession(
        uuid="e161f5ca-4eb7-484f-9a8b-6e629a162ba9",
        path=env["claude"] / "projects" / "repo" / "session.jsonl",
        cwd=str(Path.cwd()),
        updated_at=1000.0,
        size=4096,
        owner_account_id="work",
        owner_label="work",
        owner_active=True,
        title="Fix the tests",
    )
    session = CodexSession(
        uuid="01a26f7d-ecc2-79b3-b2b7-cf0a120a3e73",
        path=env["codex"] / "sessions" / "rollout.jsonl",
        cwd=str(Path.cwd()),
        created_at=None,
        updated_at=1000.0,
        size=4096,
        creator_account_id="acc-work",
        owner_account_id="work",
        owner_label="work",
        owner_active=True,
    )
    monkeypatch.setattr(acc_tui, "list_claude_sessions", lambda **kwargs: [claude_session])
    monkeypatch.setattr(acc_tui, "list_codex_sessions", lambda **kwargs: [session])
    resumed: list[str] = []
    monkeypatch.setattr(
        acc_tui,
        "resume_claude_session",
        lambda item, **kwargs: resumed.append(item.uuid) or 0,
    )
    monkeypatch.setattr(
        acc_tui, "resume_codex_session", lambda item, **kwargs: resumed.append(item.uuid) or 0
    )

    app = SwapSZApp(initial_mode="accounts")
    async with app.run_test(size=(150, 50)) as pilot:
        await pilot.pause()
        screen = app.screen

        assert screen.query_one("#btn-sessions").display
        await pilot.click("#btn-sessions")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, acc_tui.SessionsScreen)
        assert screen.query_one("#acc-sessions-table", DataTable).row_count == 1
        await pilot.click("#btn-acc-session-resume")
        await pilot.pause()
        app.pop_screen()
        await pilot.pause()
        screen = app.screen
        assert not isinstance(screen, acc_tui.SessionsScreen)

        await pilot.press("2")
        await pilot.pause()
        assert screen.query_one("#sel-account-target", Select).value == "codex"
        await pilot.click("#btn-sessions")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, acc_tui.SessionsScreen)
        table = screen.query_one("#acc-sessions-table", DataTable)
        assert table.row_count == 1
        await pilot.click("#btn-acc-session-resume")
        await pilot.pause()

    assert resumed == [
        "e161f5ca-4eb7-484f-9a8b-6e629a162ba9",
        "01a26f7d-ecc2-79b3-b2b7-cf0a120a3e73",
    ]


def test_reselecting_active_account_preserves_refreshed_credentials(env, daemon_stops):
    home = env["codex"]
    auth = _write_codex_auth(home, "local@example.com", "work", "old")
    capture_account("codex", "work")
    _write_codex_auth(home, "local@example.com", "work", "new")
    activate_account("codex", "work")
    assert daemon_stops == []
    assert json.loads(auth.read_text())["tokens"]["access_token"] == "new"


@pytest.mark.parametrize("config", ["[broken", 'cli_auth_credentials_store="auto"'])
def test_invalid_store_never_overwrites_live_auth(env, config, daemon_stops):
    home = env["codex"]
    auth = _write_codex_auth(home, "local@example.com", "work", "old")
    capture_account("codex", "work")
    _write_codex_auth(home, "local@example.com", "work", "new")
    (home / "config.toml").write_text(config)
    with pytest.raises(AccountError):
        activate_account("codex", "work")
    assert daemon_stops == []
    assert json.loads(auth.read_text())["tokens"]["access_token"] == "new"


def test_codex_switch_lock_blocks_other_process(env, daemon_stops):
    import sys

    path = _write_codex_auth(env["codex"], "a@example.com", "a", "one")
    capture_account("codex", "first")
    original = path.read_text()
    code = """
from swapsz.codex.switch import switch_lock
with switch_lock():
    print('locked', flush=True)
    input()
"""
    with subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().strip() == "locked"
            with pytest.raises(AccountError, match="Another switch"):
                activate_account("codex", "first")
            assert path.read_text() == original
            assert daemon_stops == []
        finally:
            child.kill()
            child.wait(timeout=5)
    assert activate_account("codex", "first").account_id == "first"


@pytest.mark.parametrize("failure", ["before", "after", "external", "logged_out"])
def test_codex_switch_recovery(env, monkeypatch, failure):
    path = _write_codex_auth(env["codex"], "a@example.com", "a", "one")
    capture_account("codex", "first")
    refreshed = _auth_payload("b@example.com", "b", "fresh")
    external = _auth_payload("c@example.com", "c", "other")
    if failure == "logged_out":
        path.unlink()
    else:
        _write_codex_auth(env["codex"], "b@example.com", "b", "old")
        capture_account("codex", "second")
        monkeypatch.setattr(codex, "_stop_codex_daemon", lambda: path.write_text(refreshed))

    write = codex._codex_write

    def fail(value):
        if failure != "before":
            write(value)
        if failure == "external":
            path.write_text(external)
            return
        raise OSError("simulated write failure")

    monkeypatch.setattr(codex, "_codex_write", fail)
    with pytest.raises(AccountError, match="unchanged|restored|untouched"):
        activate_account("codex", "first")
    if failure == "logged_out":
        assert not path.exists()
    else:
        assert path.read_text() == (external if failure == "external" else refreshed)
    monkeypatch.setattr(codex, "_codex_write", write)
    if failure != "external":
        assert activate_account("codex", "first").account_id == "first"


def test_unsaved_current_login_has_a_dedicated_error(env: dict[str, Path]) -> None:
    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")
    auth.write_text(
        _auth_payload("revoked@example.com", "acc-revoked", "token-dead"), encoding="utf-8"
    )
    with pytest.raises(UnsavedCurrentLogin, match="allow-unsaved"):
        activate_account("codex", "work")


async def test_accounts_screen_switch_anyway_when_current_is_revoked(
    env: dict[str, Path],
) -> None:
    from swapsz.ui.accounts import AccountsScreen
    from swapsz.ui.app import SwapSZApp
    from swapsz.ui.confirm import ConfirmUnsavedLoginModal

    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")
    auth.write_text(
        _auth_payload("revoked@example.com", "acc-revoked", "token-dead"), encoding="utf-8"
    )

    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        app.screen.query_one("#sel-account-target", Select).value = "codex"
        await pilot.pause()
        table = app.screen.query_one("#acc-table", DataTable)
        table.move_cursor(row=0)
        await pilot.pause()

        await pilot.click("#btn-account-activate")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmUnsavedLoginModal)
        assert app.screen.query_one("#btn-unsaved-capture") is not None

        await pilot.click("#btn-unsaved-switch")
        await pilot.pause()

    assert json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"] == "token-work"


async def test_accounts_screen_browser_login_runs_in_the_background(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import swapsz.ui.accounts as acc_tui
    from swapsz.ui.accounts import AccountsScreen
    from swapsz.ui.app import SwapSZApp
    from textual.widgets import Button

    _write_claude_state(env["claude"], "browser@example.com", "tok-browser", "uuid-77")
    monkeypatch.setattr(
        acc_tui,
        "login_capture",
        lambda target, name, **kwargs: capture_account(target, name),
    )

    app = SwapSZApp(initial_mode="accounts")
    async with app.run_test(size=(150, 50)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, AccountsScreen)

        screen._run_login("claude", "browser")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert not screen.query_one("#btn-account-login", Button).disabled
        assert [record.account_id for record in list_accounts("claude")] == ["browser"]
