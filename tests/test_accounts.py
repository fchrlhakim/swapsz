"""Account capture/switch for Claude Code (file + keychain) and Codex."""

from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from textual.widgets import DataTable, Input, Select

from szswap import accounts
from szswap.accounts import (
    AccountError,
    activate_account,
    activation_warnings,
    capture_account,
    find_account,
    list_accounts,
    remove_account,
)
from szswap.cli import main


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


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    claude_dir = tmp_path / "claude"
    claude_dir.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("SZSWAP_CLAUDE_DIR", str(claude_dir))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(accounts, "_use_keychain", lambda: False)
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

    monkeypatch.setattr(accounts.subprocess, "run", fake_run)
    assert accounts._keychain_read() == '{"ok":true}'

    accounts._keychain_write('{"secret":"value"}')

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

    monkeypatch.setattr(accounts.subprocess, "run", fake_run)
    with pytest.raises(AccountError, match="not logged in"):
        accounts._keychain_read()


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


# ---------------------------------------------------------------------------
# TUI
# ---------------------------------------------------------------------------


async def test_accounts_screen_captures_current_login(env: dict[str, Path]) -> None:
    from szswap.accounts_tui import AccountsScreen
    from szswap.tui import SzSwapApp

    _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")

    app = SzSwapApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("s")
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
    from szswap.accounts_tui import AccountsScreen
    from szswap.tui import SzSwapApp

    auth = _write_codex_auth(env["codex"], "work@example.com", "acc-work", "token-work")
    capture_account("codex", "work")
    auth.write_text(
        _auth_payload("me@example.com", "acc-personal", "token-personal"), encoding="utf-8"
    )
    capture_account("codex", "personal")

    app = SzSwapApp(initial_mode="providers")
    async with app.run_test(size=(140, 46)) as pilot:
        await pilot.pause()
        await pilot.press("s")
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
