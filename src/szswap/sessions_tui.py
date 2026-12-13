"""Codex session list: inspect rollouts and resume any UUID from the TUI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Static

from szswap.accounts import TARGET_CODEX, AccountError, activate_account, active_account
from szswap.sessions import (
    CodexSession,
    SessionError,
    list_codex_sessions,
    resume_codex_session,
)

CSS = """
SessionsScreen {
    layout: vertical;
    background: $background;
    color: $foreground;
}
#ses-header {
    height: 2;
    padding: 0 2;
    background: #121620;
    border-bottom: solid #222838;
    align: left middle;
}
#ses-title { width: 1fr; text-style: bold; }
#ses-hint { width: auto; color: #64748B; }
#ses-body { height: 1fr; padding: 1 2; }
#ses-filter { height: auto; padding: 0 0 1 0; color: #94A3B8; }
#ses-table { height: 1fr; background: $surface; }
#ses-error { height: auto; padding: 0 2; color: $error; }
#ses-actions { height: 3; padding: 0 2; align: left middle; }
#ses-actions Button { margin-right: 1; }
"""


class _ResumeChoiceModal(ModalScreen[str | None]):
    """A session belongs to another saved account: resume here or switch first."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    _ResumeChoiceModal { align: center middle; background: rgba(8, 10, 16, 0.76); }
    #ses-choice-dialog {
        width: 68; height: auto; padding: 1 2;
        border: round $warning; border-title-color: $warning;
        border-title-style: bold; background: $surface;
    }
    #ses-choice-buttons { height: auto; align: right middle; margin-top: 1; }
    #ses-choice-buttons Button { margin-left: 1; }
    """

    def __init__(self, session: CodexSession, current_label: str) -> None:
        super().__init__()
        self._session = session
        self._current_label = current_label

    def compose(self) -> ComposeResult:
        owner = self._session.owner_label or "another account"
        with Vertical(id="ses-choice-dialog"):
            yield Static(
                (
                    f"This thread was created by [bold #F8FAFC]{owner}[/].\n"
                    f"Resume it as [bold #38BDF8]{self._current_label}[/] (by UUID), or "
                    f"switch to {owner} first?\n"
                    "[#64748B]Codex keeps one conversation per account; resuming across "
                    "accounts may drop account-bound state.[/]"
                ),
                markup=True,
            )
            with Horizontal(id="ses-choice-buttons"):
                yield Button("Resume here", id="btn-ses-here", variant="primary", classes="chip", compact=True)
                if self._session.owner_account_id:
                    yield Button(
                        f"Switch to {owner} & resume",
                        id="btn-ses-switch",
                        variant="warning",
                        classes="chip",
                        compact=True,
                    )
                yield Button("Cancel", id="btn-ses-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        self.query_one("#ses-choice-dialog", Vertical).border_title = "Resume Session"
        self.query_one("#btn-ses-cancel", Button).focus()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Button.Pressed, "#btn-ses-here")
    def _here(self) -> None:
        self.dismiss("here")

    @on(Button.Pressed, "#btn-ses-switch")
    def _switch(self) -> None:
        self.dismiss("switch")

    @on(Button.Pressed, "#btn-ses-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionsScreen(Screen[None]):
    """Browse Codex rollouts (all accounts) and resume by UUID."""

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("q", "back", "Back"),
        Binding("r", "resume", "Resume"),
        Binding("s", "switch_resume", "Switch & resume"),
        Binding("a", "toggle_all", "All folders"),
        Binding("R", "refresh", "Refresh"),
    ]

    DEFAULT_CSS = CSS

    def __init__(self, cwd: Path | None = None, show_all: bool = False) -> None:
        super().__init__()
        self._cwd = (cwd or Path.cwd()).resolve()
        self._show_all = show_all
        self._sessions: list[CodexSession] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="ses-header"):
            yield Static("Sessions", id="ses-title", markup=False)
            yield Static("r resume · s switch & resume · a all folders · Esc back", id="ses-hint", markup=False)
        with Vertical(id="ses-body"):
            yield Static("", id="ses-filter", markup=False)
            yield DataTable(id="ses-table", zebra_stripes=True)
        yield Static("", id="ses-error", markup=False)
        with Horizontal(id="ses-actions"):
            yield Button("Resume", id="btn-ses-resume", variant="primary", classes="chip", compact=True)
            yield Button("Switch & Resume", id="btn-ses-switch-resume", variant="warning", classes="chip", compact=True)
            yield Button("All folders", id="btn-ses-all", classes="chip", compact=True)
            yield Button("Back", id="btn-ses-back", classes="chip", compact=True)

    def on_mount(self) -> None:
        table = self.query_one("#ses-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("When", "Project", "Owner", "Size", "Session")
        self._refresh()
        table.focus()

    # -- data ------------------------------------------------------------

    def _current_label(self) -> str:
        record = active_account(TARGET_CODEX)
        return record.label if record is not None else "the current login"

    def _set_error(self, message: str) -> None:
        self.query_one("#ses-error", Static).update(message)

    def _refresh(self) -> None:
        table = self.query_one("#ses-table", DataTable)
        table.clear(columns=False)
        try:
            self._sessions = list_codex_sessions(cwd=None if self._show_all else self._cwd)
        except SessionError as exc:
            self._sessions = []
            self._set_error(str(exc))

        for session in self._sessions:
            when = datetime.fromtimestamp(session.updated_at).strftime("%m-%d %H:%M")
            owner = session.owner_label or (
                f"other {session.creator_account_id[:8]}" if session.creator_account_id else "unknown"
            )
            owner_text = Text(owner, style="#4ADE80" if session.owner_active else "#CBD5E1")
            if session.owner_active:
                owner_text.append(" *", style="#4ADE80")
            table.add_row(
                Text(when, style="#94A3B8"),
                Text(session.project, style="#F8FAFC"),
                owner_text,
                Text(f"{session.size // 1024}K", style="#64748B"),
                Text(session.uuid, style="#A78BFA"),
                key=session.uuid,
            )
        if self._sessions:
            table.move_cursor(row=0)

        scope = "all folders" if self._show_all else f"this folder ({self._cwd})"
        self.query_one("#ses-filter", Static).update(
            f"{len(self._sessions)} session(s) · {scope}"
        )
        has_rows = bool(self._sessions)
        self.query_one("#btn-ses-resume", Button).disabled = not has_rows
        self.query_one("#btn-ses-switch-resume", Button).disabled = not has_rows
        self.query_one("#btn-ses-all", Button).label = (
            "This folder" if self._show_all else "All folders"
        )

    def _selected(self) -> CodexSession | None:
        table = self.query_one("#ses-table", DataTable)
        if not self._sessions or table.cursor_row is None:
            return None
        row = table.cursor_row
        if 0 <= row < len(self._sessions):
            return self._sessions[row]
        return None

    # -- resume ----------------------------------------------------------

    def _run(self, session: CodexSession) -> None:
        notice = (
            f"Resuming {session.uuid} in {session.cwd or '(unknown folder)'} "
            f"as {self._current_label()} (no daemon)."
        )
        try:
            if getattr(self.app, "is_headless", False):
                resume_codex_session(session)
            else:
                with self.app.suspend():
                    print(notice)
                    resume_codex_session(session)
        except (SessionError, OSError) as exc:
            self._set_error(f"Resume failed: {exc}")
            self.notify(f"Resume failed: {exc}", severity="error")
            return
        self._set_error("")
        self._refresh()
        self.notify(f"Resumed session {session.uuid}.")

    @on(Button.Pressed, "#btn-ses-resume")
    def action_resume(self) -> None:
        session = self._selected()
        if session is None:
            self.notify("Select a session first.", severity="warning")
            return

        if session.owner_active or not session.owner_account_id:
            if not session.owner_active and session.creator_account_id:
                self.notify(
                    "Owner is not a saved account; resuming with the current login.",
                    severity="warning",
                )
            self._run(session)
            return

        def _chosen(choice: str | None) -> None:
            if choice == "here":
                self._run(session)
            elif choice == "switch":
                self.action_switch_resume()

        self.app.push_screen(_ResumeChoiceModal(session, self._current_label()), _chosen)

    @on(Button.Pressed, "#btn-ses-switch-resume")
    def action_switch_resume(self) -> None:
        session = self._selected()
        if session is None:
            self.notify("Select a session first.", severity="warning")
            return
        if not session.owner_account_id:
            self.notify("The session's account is not saved in szswap.", severity="warning")
            return
        try:
            activate_account("codex", session.owner_account_id)
        except (AccountError, OSError) as exc:
            self._set_error(f"Switch failed: {exc}")
            self.notify(f"Switch failed: {exc}", severity="error")
            return
        self._run(session)

    @on(DataTable.RowSelected, "#ses-table")
    def _on_row_selected(self) -> None:
        self.action_resume()

    @on(Button.Pressed, "#btn-ses-all")
    def action_toggle_all(self) -> None:
        self._show_all = not self._show_all
        self._set_error("")
        self._refresh()

    @on(Button.Pressed, "#btn-ses-back")
    def action_back(self) -> None:
        self.dismiss(None)

    def action_refresh(self) -> None:
        self._set_error("")
        self._refresh()

