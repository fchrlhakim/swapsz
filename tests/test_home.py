"""Landing screen flow: choose providers or accounts before doing anything."""

from __future__ import annotations

from swapsz.claudecode import auth as claudecode

import base64
import json
from pathlib import Path

import pytest

from swapsz import accounts
from swapsz.accounts import capture_account
from swapsz.ui.accounts import AccountsScreen
from swapsz.cli import build_parser
from swapsz.ui.home import HomeScreen
from swapsz.ui.app import SwapSZApp


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def _write_codex_auth(codex_home: Path, email: str, account_id: str) -> None:
    path = codex_home / "auth.json"
    path.write_text(
        json.dumps(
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
        ),
        encoding="utf-8",
    )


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


async def test_landing_screen_offers_both_modes(env: dict[str, Path]) -> None:
    app = SwapSZApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)
        assert "0 providers" in app.screen._providers_line
        assert "Claude Code" in app.screen._accounts_line
        assert "Codex" in app.screen._accounts_line

        # Enter on the first card opens the provider dashboard.
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, HomeScreen)
        assert app.focused is not None
        assert app.focused.id == "provider-list"


async def test_landing_accounts_returns_to_menu(env: dict[str, Path]) -> None:
    app = SwapSZApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, HomeScreen)


async def test_dashboard_escape_opens_the_menu(env: dict[str, Path]) -> None:
    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert not isinstance(app.screen, HomeScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_menu_keys_do_not_trigger_provider_actions(env: dict[str, Path]) -> None:
    app = SwapSZApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)

        # `a` means Accounts on the menu, not "add provider".
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountsScreen)

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)

        # `e` (edit provider) must not open the provider editor over the menu.
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)


async def test_landing_summary_shows_active_accounts(env: dict[str, Path]) -> None:
    _write_codex_auth(env["codex"], "work@example.com", "acc-work")
    capture_account("codex", "work")

    app = SwapSZApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, HomeScreen)
        assert "Codex: work" in app.screen._accounts_line
        assert "Claude Code: —" in app.screen._accounts_line


def test_cli_ui_accepts_mode() -> None:
    parser = build_parser()
    assert parser.parse_args(["ui", "--mode", "sessions"]).mode == "sessions"
    assert parser.parse_args(["ui"]).mode == "home"
    assert parser.parse_args(["ui", "--mode", "accounts"]).mode == "accounts"
    assert parser.parse_args(["ui", "--mode", "providers"]).mode == "providers"


async def test_sessions_shortcut_and_search(env, monkeypatch):
    from textual.widgets import Button, DataTable, Input
    from swapsz.codex.sessions import CodexSession
    import swapsz.ui.sessions as view

    item = CodexSession("11111111-2222-3333-4444-555555555555", env["tmp"] / "a.jsonl",
                        str(Path.cwd()), None, 1000, 1024, None, None, "office", False, "Refactor")
    monkeypatch.setattr(view, "list_codex_sessions", lambda **kw: [item])
    app = SwapSZApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("s")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, view.SessionsScreen)
        # Sessions open on Claude Code by default; "t" switches the target.
        assert str(screen.query_one("#btn-acc-session-target", Button).label) == "Codex"
        await pilot.press("t")
        await pilot.pause()
        assert screen._target == "codex"
        search = screen.query_one("#acc-session-search", Input)
        table = screen.query_one("#acc-sessions-table", DataTable)
        await pilot.press("slash", "s", "a", "q")
        assert search.value == "saq"
        await pilot.pause()
        assert table.row_count == 0
        search.value = "OFFICE refact"
        await pilot.pause()
        assert table.row_count == 1
        assert screen._selected_session() == item
        await pilot.press("escape")
        assert table.has_focus and not search.value
        await pilot.press("ctrl+f")
        assert not screen._all_session_folders
        await pilot.press("escape")
        assert isinstance(app.screen, HomeScreen)
