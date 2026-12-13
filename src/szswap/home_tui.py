"""Landing screen: choose between provider mapping and account swapping."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import ListItem, ListView, Static

from szswap.accounts import TARGET_CLAUDE, TARGET_CODEX, TARGET_LABELS, active_account
from szswap.accounts_tui import AccountsScreen
from szswap.config import AppConfig
from szswap.engine import get_status
from szswap.sessions import SessionError, list_codex_sessions
from szswap.sessions_tui import SessionsScreen


@dataclass(frozen=True)
class ModeSummary:
    """One-line status lines shown on the landing screen."""

    providers: str
    accounts: str
    sessions: str = ""


class _ModeItem(ListItem):
    DEFAULT_CSS = """
    _ModeItem {
        height: auto;
        padding: 1 2;
        margin: 0 0 1 0;
        background: $surface;
        border: round #2A3245;
    }
    _ModeItem:hover { border: round #3E4A66; }
    _ModeItem.--highlight {
        border: round $primary;
        background: #16202F;
    }
    """

    def __init__(self, mode: str, title: str, detail: str) -> None:
        self.mode = mode
        super().__init__(
            Static(
                f"[bold #F8FAFC]{title}[/]\n[#94A3B8]{detail}[/]",
                markup=True,
            )
        )


class HomeScreen(Screen[None]):
    """First screen: pick the mode you want to work in."""

    BINDINGS = [
        Binding("p", "providers", "Providers"),
        Binding("a", "accounts", "Accounts"),
        Binding("s", "sessions", "Sessions"),
        Binding("escape", "back", "Back"),
    ]

    DEFAULT_CSS = """
    HomeScreen {
        background: $background;
        color: $foreground;
    }
    #home-header {
        height: 3;
        padding: 0 2;
        align: left middle;
        background: #121620;
        border-bottom: solid #222838;
    }
    #home-brand { width: auto; margin-right: 2; }
    #home-sub { width: 1fr; color: #64748B; }
    #home-body {
        height: 1fr;
        padding: 2 4;
    }
    #home-list { height: auto; background: transparent; border: none; padding: 0; }
    #home-list:focus { background-tint: transparent; }
    #home-hint {
        margin-top: 1;
        padding: 0 2;
        color: #64748B;
        height: auto;
    }
    """

    def __init__(
        self,
        config: AppConfig,
        claude_dir=None,
        summary_fn: Callable[[], ModeSummary] | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._claude_dir = claude_dir
        self._summary_fn = summary_fn
        self._providers_line = ""
        self._accounts_line = ""
        self._sessions_line = ""

    # -- status ----------------------------------------------------------

    def _compute_summary(self) -> ModeSummary:
        if self._summary_fn is not None:
            return self._summary_fn()

        status = get_status(self._config, claude_dir=self._claude_dir)
        if status.mode == "anthropic":
            hotswap = "Hot-Swap OFF (Anthropic Direct)"
        else:
            hotswap = f"Hot-Swap ON ({status.matched_provider_id or 'custom'})"
        providers = f"{len(self._config.providers)} provider(s) · {hotswap}"

        parts: list[str] = []
        for target in (TARGET_CLAUDE, TARGET_CODEX):
            record = active_account(target)
            parts.append(
                f"{TARGET_LABELS[target]}: {record.label}"
                if record is not None
                else f"{TARGET_LABELS[target]}: —"
            )

        try:
            sessions = list_codex_sessions(limit=500)
        except SessionError:
            sessions = []
        here = sum(1 for item in sessions if item.cwd == str(Path.cwd()))
        sessions_line = (
            f"{here} in this folder · {len(sessions)} recent"
            if sessions
            else "no Codex sessions found"
        )
        return ModeSummary(
            providers=providers,
            accounts=" · ".join(parts),
            sessions=sessions_line,
        )

    def _apply_summary(self, summary: ModeSummary) -> None:
        self._providers_line = summary.providers
        self._accounts_line = summary.accounts
        self._sessions_line = summary.sessions

    def _rebuild(self) -> None:
        summary = self._compute_summary()
        self._apply_summary(summary)
        list_view = self.query_one("#home-list", ListView)
        highlighted = list_view.index
        list_view.clear()
        list_view.append(
            _ModeItem("providers", "Providers & Mapping", summary.providers)
        )
        list_view.append(
            _ModeItem("accounts", "Accounts", summary.accounts)
        )
        list_view.append(
            _ModeItem("sessions", "Codex sessions", summary.sessions)
        )
        list_view.index = highlighted if highlighted is not None else 0

    # -- lifecycle -------------------------------------------------------

    def compose(self) -> ComposeResult:
        summary = self._compute_summary()
        self._apply_summary(summary)
        with Horizontal(id="home-header"):
            yield Static("[bold #60A5FA]szSwap[/]", id="home-brand", markup=True)
            yield Static(
                "Providers for Claude Code · accounts & sessions for Claude Code and Codex",
                id="home-sub",
                markup=False,
            )
        with Vertical(id="home-body"):
            yield ListView(id="home-list")
            yield Static(
                "↑/↓ choose · Enter open · p providers · a accounts · s sessions · q quit",
                id="home-hint",
                markup=False,
            )

    def on_mount(self) -> None:
        self._rebuild()
        self.query_one("#home-list", ListView).focus()

    _PROVIDER_ONLY_KEYS = frozenset({"e", "f", "r", "u", "x"})

    def on_key(self, event: events.Key) -> None:
        """Keep provider-only shortcuts from firing while the menu is open."""
        if event.key in self._PROVIDER_ONLY_KEYS:
            event.stop()
            event.prevent_default()
            self.notify("Open Providers first (p) for that action.", severity="information")

    # -- selection -------------------------------------------------------

    def _open_accounts(self) -> None:
        self.app.push_screen(AccountsScreen(), self._after_accounts)

    def _after_accounts(self, _result: object) -> None:
        self._rebuild()

    def _open_sessions(self) -> None:
        self.app.push_screen(SessionsScreen(Path.cwd()), self._after_sessions)

    def _after_sessions(self, _result: object) -> None:
        self._rebuild()

    def _choose(self, mode: str | None) -> None:
        if mode == "accounts":
            self._open_accounts()
        elif mode == "sessions":
            self._open_sessions()
        elif mode == "providers":
            self.dismiss(None)

    @on(ListView.Selected, "#home-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _ModeItem):
            self._choose(item.mode)

    def action_providers(self) -> None:
        self.dismiss(None)

    def action_accounts(self) -> None:
        self._open_accounts()

    def action_sessions(self) -> None:
        self._open_sessions()

    def action_back(self) -> None:
        self.dismiss(None)
