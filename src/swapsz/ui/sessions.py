"""Search and resume Claude Code / Codex sessions without implicit switches."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from rich.markup import escape
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Input, Static

from swapsz.accounts import activate_account, active_account
from swapsz.identity import (
    AccountError,
    TARGET_CLAUDE,
    TARGET_CODEX,
    TARGET_LABELS,
    UnsavedCurrentLogin,
)
from swapsz.ui.confirm import ConfirmUnsavedLoginModal
from swapsz.claudecode.sessions import (
    ClaudeSession,
    list_claude_sessions,
    resume_claude_session,
)
from swapsz.claudecode.sessions import project_sessions as project_claude_sessions
from swapsz.codex.sessions import (
    CodexSession,
    SessionError,
    list_codex_sessions,
    project_sessions,
    resume_codex_session,
)


class ResumeChoiceModal(ModalScreen[str | None]):
    """A session belongs to another saved account: resume here or switch first."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ResumeChoiceModal { align: center middle; background: rgba(8, 10, 16, 0.76); }
    #acc-choice-dialog {
        width: 68; height: auto; padding: 1 2;
        border: round $warning; border-title-color: $warning;
        border-title-style: bold; background: $surface;
    }
    #acc-choice-buttons { height: auto; align: right middle; margin-top: 1; }
    #acc-choice-buttons Button { margin-left: 1; }
    """

    def __init__(self, session: CodexSession, current_label: str) -> None:
        super().__init__()
        self._session = session
        self._current_label = current_label

    def compose(self) -> ComposeResult:
        owner = self._session.owner_label or "another account"
        with Vertical(id="acc-choice-dialog"):
            yield Static(
                (
                    f"Session owner  [bold #F8FAFC]{escape(owner)}[/]\n"
                    f"Active login   [bold #38BDF8]{escape(self._current_label)}[/]\n\n"
                    "The app checks whether the selected login can resume this session."
                ),
                markup=True,
            )
            with Horizontal(id="acc-choice-buttons"):
                yield Button("Resume here", id="btn-acc-ses-here", variant="primary", classes="chip", compact=True)
                if self._session.owner_account_id:
                    yield Button(
                        f"Switch to {owner} & resume",
                        id="btn-acc-ses-switch",
                        variant="warning",
                        classes="chip",
                        compact=True,
                    )
                yield Button("Cancel", id="btn-acc-ses-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        self.query_one("#acc-choice-dialog", Vertical).border_title = "Resume Session"
        self.query_one("#btn-acc-ses-cancel", Button).focus()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Button.Pressed, "#btn-acc-ses-here")
    def _here(self) -> None:
        self.dismiss("here")

    @on(Button.Pressed, "#btn-acc-ses-switch")
    def _switch(self) -> None:
        self.dismiss("switch")

    @on(Button.Pressed, "#btn-acc-ses-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionsScreen(Screen[None]):
    """Independent session browser shared by Home and Accounts."""

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("slash", "search", "Search"),
        Binding("ctrl+r", "refresh", "Refresh"),
        Binding("ctrl+f", "toggle_session_folders", "Scope"),
        Binding("t", "toggle_target", "Target"),
    ]

    DEFAULT_CSS = """
    SessionsScreen { padding: 1 2; }
    #session-heading { height: 2; color: $primary; text-style: bold; }
    #acc-session-search { height: 3; margin-bottom: 1; }
    #acc-sessions { height: 1fr; border: round #334155; padding: 0 1; }
    #acc-sessions:focus-within { border: round $primary; }
    #acc-sessions-table { height: 1fr; background: $surface; }
    #session-empty { height: 1fr; content-align: center middle; text-align: center; color: #94A3B8; }
    #session-path { color: #CBD5E1; height: 2; margin-top: 1; }
    #acc-session-actions { height: auto; }
    #acc-session-actions Button { margin-right: 1; }
    #session-keys { color: #94A3B8; margin-top: 1; height: 1; }
    #session-error { color: $error; height: auto; }
    """

    def __init__(self, target: str = TARGET_CLAUDE) -> None:
        super().__init__()
        self._target = target
        self._available: list[CodexSession | ClaudeSession] = []
        self._sessions: list[CodexSession | ClaudeSession] = []
        self._session_cwd = Path.cwd()
        self._all_session_folders = True
        self._login = ""

    def compose(self) -> ComposeResult:
        yield Static("", id="session-heading", markup=False)
        yield Input(placeholder="Search project, title, owner or UUID", id="acc-session-search")
        with Vertical(id="acc-sessions"):
            yield DataTable(id="acc-sessions-table", zebra_stripes=True, cursor_type="row")
            yield Static("", id="session-empty", markup=False)
        yield Static("", id="session-path", markup=False)
        yield Static("", id="session-error", markup=False)
        with Horizontal(id="acc-session-actions"):
            yield Button("Resume", id="btn-acc-session-resume", variant="primary", classes="chip", compact=True)
            yield Button("Switch & Resume", id="btn-acc-session-switch", classes="chip", compact=True)
            yield Button("This project", id="btn-acc-session-folders", classes="chip", compact=True)
            yield Button("Codex", id="btn-acc-session-target", classes="chip", compact=True)
            yield Button("Back", id="session-back", classes="chip", compact=True)
        yield Static(
            "/ Search  ↑↓ Move  Enter Resume  t Target  Ctrl+F Scope  Ctrl+R Refresh  Esc Back",
            id="session-keys",
        )

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("Project", "Title", "Owner", "Updated")
        self.action_refresh()
        self.query_one(DataTable).focus()

    def action_search(self) -> None:
        self.query_one(Input).focus()

    @on(Button.Pressed, "#session-back")
    def action_back(self) -> None:
        search = self.query_one(Input)
        if search.has_focus:
            search.value = ""
            self.query_one(DataTable).focus()
            return
        self.dismiss(None)

    def _set_error(self, message: str) -> None:
        self.query_one("#session-error", Static).update(message)

    def _other_target(self) -> str:
        return TARGET_CODEX if self._target == TARGET_CLAUDE else TARGET_CLAUDE

    @on(Button.Pressed, "#btn-acc-session-target")
    def action_toggle_target(self) -> None:
        self._target = self._other_target()
        self._set_error("")
        self._refresh_sessions()

    def _sync_target_button(self) -> None:
        other = TARGET_LABELS.get(self._other_target(), self._other_target())
        button = self.query_one("#btn-acc-session-target", Button)
        button.label = other
        button.tooltip = f"Show {other} sessions"

    def action_refresh(self) -> None:
        self._set_error("")
        self._refresh_sessions()

    def _refresh_sessions(self) -> None:
        try:
            current = active_account(self._target)
            self._login = current.label if current else "Current login"
            label = TARGET_LABELS.get(self._target, self._target)
            self.query_one("#session-heading", Static).update(
                f"{label} Sessions    ·    {self._login}"
            )
            self._sync_target_button()
            if self._target == TARGET_CLAUDE:
                self._available = list_claude_sessions(limit=None)
                if not self._all_session_folders:
                    self._available = project_claude_sessions(
                        self._available, self._session_cwd
                    )
            else:
                self._available = list_codex_sessions(limit=None)
                if not self._all_session_folders:
                    self._available = project_sessions(self._available, self._session_cwd)
        except (SessionError, AccountError, OSError) as exc:
            self._available = []
            self._set_error(str(exc))
        self._filter_sessions()

    @on(Input.Changed, "#acc-session-search")
    def _filter_sessions(self) -> None:
        previous = self._selected_session()
        query = self.query_one("#acc-session-search", Input).value
        matched = [s for s in self._available if s.matches(query)]
        unique: dict[str, object] = {}
        for item in matched:
            unique.setdefault(item.uuid, item)
        self._sessions = list(unique.values())
        table = self.query_one("#acc-sessions-table", DataTable)
        table.clear(columns=False)
        selected_row = 0
        # Allow room for the timestamp, padding, borders and scrollbar.
        available = max(32, self.app.size.width - 30)
        project_width = max(9, available * 3 // 10)
        owner_width = max(8, available // 4)
        title_width = available - project_width - owner_width
        for row, session in enumerate(self._sessions):
            if previous and previous.uuid == session.uuid:
                selected_row = row
            when = datetime.fromtimestamp(session.updated_at).strftime("%m-%d %H:%M")
            owner = session.owner_label or "Unknown"
            owner_text = Text(owner, style="#4ADE80" if session.owner_active else "#CBD5E1")
            if session.owner_active:
                owner_text.append(" *", style="#4ADE80")
            project = Text(session.project, style="#F8FAFC")
            title = Text(session.title or "Untitled", style="#CBD5E1")
            project.truncate(project_width, overflow="ellipsis")
            title.truncate(title_width, overflow="ellipsis")
            owner_text.truncate(owner_width, overflow="ellipsis")
            table.add_row(
                project,
                title,
                owner_text,
                Text(when, style="#94A3B8"),
                key=session.uuid,
            )
        if self._sessions:
            table.move_cursor(row=selected_row)

        panel = self.query_one("#acc-sessions", Vertical)
        scope = "all folders" if self._all_session_folders else "this project"
        empty = self.query_one("#session-empty", Static)
        empty.display = not self._sessions
        empty.update("No matching sessions. Clear the search or change scope." if query
                     else "No local sessions yet." if self._all_session_folders
                     else "No sessions in this project. Press Ctrl+F for all folders.")
        panel.border_subtitle = f"{len(self._sessions)} of {len(self._available)}"
        label = TARGET_LABELS.get(self._target, self._target)
        panel.border_title = f"{label} sessions \u00b7 {scope}"
        self.query_one("#btn-acc-session-folders", Button).label = (
            "This project" if self._all_session_folders else "All folders"
        )
        self.query_one("#btn-acc-session-resume", Button).disabled = not self._sessions
        self._sync_switch_button()

    @on(DataTable.RowHighlighted, "#acc-sessions-table")
    def _sync_switch_button(self) -> None:
        selected = self._selected_session()
        details = ""
        if selected:
            details = f"{selected.cwd}\n{selected.uuid}   ·   {selected.size // 1024} KiB"
        self.query_one("#session-path", Static).update(details)
        self.query_one("#btn-acc-session-switch", Button).disabled = (
            selected is None or not selected.owner_account_id or selected.owner_active
        )

    @on(Input.Submitted, "#acc-session-search")
    def _focus_results(self) -> None:
        self.query_one("#acc-sessions-table", DataTable).focus()

    def _selected_session(self) -> CodexSession | None:
        table = self.query_one("#acc-sessions-table", DataTable)
        if not self._sessions or table.cursor_row is None:
            return None
        row = table.cursor_row
        if 0 <= row < len(self._sessions):
            return self._sessions[row]
        return None

    def _run_session(self, session: CodexSession | ClaudeSession) -> None:
        label = TARGET_LABELS.get(self._target, self._target)
        notice = (
            f"Resuming {session.uuid} in {session.cwd or '(unknown folder)'} "
            f"as {self._login}."
        )
        resume = (
            resume_claude_session
            if self._target == TARGET_CLAUDE
            else resume_codex_session
        )
        try:
            if getattr(self.app, "is_headless", False):
                code = resume(session)
            else:
                with self.app.suspend():
                    print(notice)
                    code = resume(session)
            if code:
                raise SessionError(f"{label} exited with status {code}.")
        except (SessionError, OSError, SuspendNotSupported) as exc:
            self._set_error(f"Resume failed: {exc}")
            self.notify(f"Resume failed: {exc}", severity="error")
            return
        self._set_error("")
        self._refresh_sessions()
        self.notify(f"Resumed session {session.uuid}.")

    @on(DataTable.RowSelected, "#acc-sessions-table")
    def _on_session_selected(self) -> None:
        self.action_resume_session()

    @on(Button.Pressed, "#btn-acc-session-resume")
    def action_resume_session(self) -> None:
        session = self._selected_session()
        if session is None:
            self.notify("Select a session first.", severity="warning")
            return

        if session.owner_active:
            self._run_session(session)
            return

        def _chosen(choice: str | None) -> None:
            if choice == "here":
                self._run_session(session)
            elif choice == "switch":
                self.action_switch_and_resume()

        self.app.push_screen(
            ResumeChoiceModal(session, self._login), _chosen
        )

    @on(Button.Pressed, "#btn-acc-session-switch")
    def action_switch_and_resume(self) -> None:
        session = self._selected_session()
        if session is None:
            self.notify("Select a session first.", severity="warning")
            return
        if not session.owner_account_id:
            self.notify("The session's account is not saved in swapsz.", severity="warning")
            return
        self._switch_to_owner(session)

    def _switch_to_owner(self, session, *, allow_unsaved: bool = False) -> None:
        try:
            activate_account(
                self._target,
                session.owner_account_id,
                allow_unsaved_current=allow_unsaved,
            )
        except UnsavedCurrentLogin:
            def _choice(choice: str | None) -> None:
                if choice == "switch":
                    self._switch_to_owner(session, allow_unsaved=True)

            self.app.push_screen(
                ConfirmUnsavedLoginModal(
                    self._target,
                    session.owner_account_id or "",
                    allow_capture=False,
                ),
                _choice,
            )
            return
        except (AccountError, OSError) as exc:
            self._set_error(f"Switch failed: {exc}")
            self.notify(f"Switch failed: {exc}", severity="error")
            return
        self.action_refresh()
        self._run_session(session)

    @on(Button.Pressed, "#btn-acc-session-folders")
    def action_toggle_session_folders(self) -> None:
        self._all_session_folders = not self._all_session_folders
        self.action_refresh()
