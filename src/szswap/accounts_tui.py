"""Textual screen for swapping Claude Code / Codex accounts."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from textual import events, on
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Input, Label, Select, Static
from rich.markup import escape
from rich.text import Text

from szswap.accounts import (
    TARGET_ANTIGRAVITY,
    TARGET_CLAUDE,
    TARGET_CODEX,
    TARGET_LABELS,
    AccountError,
    AccountRecord,
    activate_account,
    activation_warnings,
    capture_account,
    list_accounts,
    login_capture,
    remove_account,
)
from szswap.sessions import (
    CodexSession,
    SessionError,
    list_codex_sessions,
    project_sessions,
    resume_codex_session,
)

TARGET_OPTIONS: list[tuple[str, str]] = [
    (TARGET_LABELS[TARGET_CLAUDE], TARGET_CLAUDE),
    (TARGET_LABELS[TARGET_CODEX], TARGET_CODEX),
    (TARGET_LABELS[TARGET_ANTIGRAVITY], TARGET_ANTIGRAVITY),
]

SCREEN_CSS = """
AccountsScreen {
    layout: vertical;
    background: $background;
    color: $foreground;
}
#acc-header {
    height: 2;
    padding: 0 2;
    background: #121620;
    border-bottom: solid #222838;
    align: left middle;
}
#acc-title { width: 1fr; text-style: bold; }
#acc-hint { width: auto; color: #64748B; }
#acc-body { height: 1fr; padding: 1 2; }
#acc-side {
    width: 34;
    border: round #2A3245;
    border-title-color: #94A3B8;
    border-title-style: bold;
    background: $surface;
    padding: 1 2;
}
#acc-side:focus-within { border: round $primary; border-title-color: $primary; }
#acc-side Label { color: #94A3B8; margin-top: 0; }
#acc-tip { margin-top: 1; color: #94A3B8; height: auto; }
#acc-note { margin-top: 1; color: #64748B; height: auto; }
#acc-main { width: 1fr; margin-left: 1; }
#acc-table { height: 1fr; background: $surface; }
#acc-sessions {
    height: 1fr;
    margin-top: 1;
    border: round #2A3245;
    border-title-color: #94A3B8;
    border-title-style: bold;
    border-subtitle-color: #64748B;
    background: $surface;
    padding: 0 1;
}
#acc-sessions-table { height: 1fr; min-height: 2; }
#acc-session-search { height: 1; border: none; padding: 0 1; background: #121620; }
#acc-sessions:focus-within { border: round $primary; border-title-color: $primary; }
#acc-session-actions { height: auto; padding: 0 1; }
#acc-session-actions Button { margin-right: 1; }
#acc-actions { height: 3; padding: 0 2; align: left middle; }
#acc-actions Button { margin-right: 1; }
#acc-error { height: auto; padding: 0 2; color: $error; }
"""


class _NameModal(ModalScreen[str | None]):
    """Ask for a short account name."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    _NameModal { align: center middle; background: rgba(8, 10, 16, 0.76); }
    #acc-name-dialog {
        width: 62; height: auto; padding: 1 2;
        border: round $primary; border-title-color: $primary;
        border-title-style: bold; background: $surface;
    }
    #acc-name-dialog Input { margin-bottom: 1; }
    #acc-name-buttons { height: auto; align: right middle; }
    #acc-name-buttons Button { margin-left: 1; }
    """

    def __init__(self, title: str, placeholder: str = "work") -> None:
        super().__init__()
        self._title = title
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical(id="acc-name-dialog"):
            yield Input(placeholder=self._placeholder, id="inp-account-name")
            with Horizontal(id="acc-name-buttons"):
                yield Button("Save", id="btn-account-name-ok", variant="primary", classes="chip", compact=True)
                yield Button("Cancel", id="btn-account-name-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        self.query_one("#acc-name-dialog", Vertical).border_title = self._title
        self.query_one("#inp-account-name", Input).focus()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Input.Submitted, "#inp-account-name")
    @on(Button.Pressed, "#btn-account-name-ok")
    def _submit(self) -> None:
        value = self.query_one("#inp-account-name", Input).value.strip()
        if not value:
            self.notify("Enter a name.", severity="warning")
            return
        self.dismiss(value)

    @on(Button.Pressed, "#btn-account-name-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class _ConfirmRemoveModal(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    _ConfirmRemoveModal { align: center middle; background: rgba(8, 10, 16, 0.76); }
    #acc-remove-dialog {
        width: 60; height: auto; padding: 1 2;
        border: round $error; border-title-color: $error;
        border-title-style: bold; background: $surface;
    }
    #acc-remove-buttons { height: auto; align: right middle; margin-top: 1; }
    #acc-remove-buttons Button { margin-left: 1; }
    """

    def __init__(self, record: AccountRecord) -> None:
        super().__init__()
        self._record = record

    def compose(self) -> ComposeResult:
        with Vertical(id="acc-remove-dialog"):
            yield Static(
                f"Remove saved {TARGET_LABELS[self._record.target]} account "
                f"'{self._record.account_id}'?\n"
                "[#64748B]The live login is not touched; only the stored copy is deleted.[/]",
                markup=True,
            )
            with Horizontal(id="acc-remove-buttons"):
                yield Button("Remove", id="btn-account-remove-ok", variant="error", classes="chip", compact=True)
                yield Button("Cancel", id="btn-account-remove-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        self.query_one("#acc-remove-dialog", Vertical).border_title = "Remove Account"
        self.query_one("#btn-account-remove-cancel", Button).focus()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(False)

    @on(Button.Pressed, "#btn-account-remove-ok")
    def _confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#btn-account-remove-cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)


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
                    "Codex checks whether the selected login can resume this session."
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


class AccountsScreen(Screen[None]):
    """Capture the current login and switch between saved ones."""

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("q", "back", "Back"),
        Binding("c", "capture", "Add current"),
        Binding("n", "login", "Add via login"),
        Binding("u", "activate", "Use"),
        Binding("d", "remove", "Delete"),
        Binding("r", "refresh", "Refresh"),
    ]

    DEFAULT_CSS = SCREEN_CSS

    def __init__(self, initial_target: str = TARGET_CLAUDE) -> None:
        super().__init__()
        self._initial_target = initial_target
        self._available: list[CodexSession] = []
        self._records: list[AccountRecord] = []
        self._sessions: list[CodexSession] = []
        self._session_cwd = Path.cwd()
        self._all_session_folders = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="acc-header"):
            yield Static("Accounts", id="acc-title", markup=False)
            yield Static("c capture · u use · d delete · Esc back", id="acc-hint", markup=False)
        with Horizontal(id="acc-body"):
            with Vertical(id="acc-side"):
                yield Label("Target", classes="field-label")
                yield Select(
                    options=TARGET_OPTIONS,
                    value=self._initial_target,
                    allow_blank=False,
                    id="sel-account-target",
                )
                yield Static("", id="acc-tip", markup=False)
                yield Static(
                    "Accounts are separate from providers: this swaps the Claude Code / "
                    "Codex login, not the API gateway or model mapping.",
                    id="acc-note",
                    markup=False,
                )
            with Vertical(id="acc-main"):
                yield DataTable(id="acc-table", zebra_stripes=True)
                with Vertical(id="acc-sessions"):
                    yield Input(placeholder="Filter by project, title, account or UUID", id="acc-session-search")
                    yield DataTable(id="acc-sessions-table", zebra_stripes=True)
                    with Horizontal(id="acc-session-actions"):
                        yield Button("Resume", id="btn-acc-session-resume", variant="primary", classes="chip", compact=True)
                        yield Button("Switch & Resume", id="btn-acc-session-switch", variant="warning", classes="chip", compact=True)
                        yield Button("All folders", id="btn-acc-session-folders", classes="chip", compact=True)
        yield Static("", id="acc-error", markup=False)
        with Horizontal(id="acc-actions"):
            yield Button("Add Current Login", id="btn-account-capture", variant="primary", classes="chip", compact=True)
            yield Button("Add via Login…", id="btn-account-login", classes="chip", compact=True)
            yield Button("Use", id="btn-account-activate", variant="success", classes="chip", compact=True)
            yield Button("Delete", id="btn-account-remove", variant="error", classes="chip", compact=True)
            yield Button("Back", id="btn-account-back", classes="chip", compact=True)

    def on_mount(self) -> None:
        side = self.query_one("#acc-side", Vertical)
        side.border_title = "Source"
        table = self.query_one("#acc-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("Account", "Email", "Plan", "Status")

        sessions = self.query_one("#acc-sessions-table", DataTable)
        sessions.cursor_type = "row"
        sessions.add_columns("Project", "Title", "Owner", "Updated", "Size", "UUID")
        self.query_one("#acc-sessions", Vertical).border_title = "Codex sessions"

        self._refresh()
        if self._initial_target == TARGET_CODEX:
            self.query_one("#acc-sessions-table", DataTable).focus()
        else:
            table.focus()

    # -- helpers ---------------------------------------------------------

    def _target(self) -> str:
        return str(self.query_one("#sel-account-target", Select).value)

    def _selected_record(self) -> AccountRecord | None:
        table = self.query_one("#acc-table", DataTable)
        if not self._records or table.cursor_row is None:
            return None
        row = table.cursor_row
        if 0 <= row < len(self._records):
            return self._records[row]
        return None

    def _set_error(self, message: str) -> None:
        self.query_one("#acc-error", Static).update(message)

    def _refresh(self) -> None:
        target = self._target()
        table = self.query_one("#acc-table", DataTable)
        table.clear(columns=False)
        try:
            self._records = list_accounts(target)
        except (AccountError, OSError) as exc:  # pragma: no cover - defensive
            self._records = []
            self._set_error(str(exc))

        for record in self._records:
            status = Text("ACTIVE", style="#4ADE80") if record.active else Text("—", style="#475569")
            email = Text(record.email or "—", style="#CBD5E1" if record.email else "#475569")
            plan = Text(record.plan or "—", style="#94A3B8")
            table.add_row(
                Text(record.account_id, style="#F8FAFC"),
                email,
                plan,
                status,
                key=record.account_id,
            )
        if self._records:
            table.move_cursor(row=0)

        self.query_one("#acc-tip", Static).update(
            f"{len(self._records)} saved · {sum(1 for r in self._records if r.active)} active"
        )
        self.query_one("#btn-account-activate", Button).disabled = not self._records
        self.query_one("#btn-account-remove", Button).disabled = not self._records

        is_codex = target == TARGET_CODEX
        self.query_one("#acc-sessions", Vertical).display = is_codex
        if is_codex:
            self._refresh_sessions()
        else:
            self._sessions = []

    # -- sessions --------------------------------------------------------

    def _refresh_sessions(self) -> None:
        try:
            self._available = list_codex_sessions(limit=None)
            if not self._all_session_folders:
                self._available = project_sessions(self._available, self._session_cwd)
        except (SessionError, AccountError, OSError) as exc:
            self._available = []
            self._set_error(str(exc))
        self._filter_sessions()

    @on(Input.Changed, "#acc-session-search")
    def _filter_sessions(self) -> None:
        if self._target() != TARGET_CODEX:
            return
        previous = self._selected_session()
        query = self.query_one("#acc-session-search", Input).value
        self._sessions = [s for s in self._available if s.matches(query)]
        table = self.query_one("#acc-sessions-table", DataTable)
        table.clear(columns=False)
        selected_row = 0
        for row, session in enumerate(self._sessions):
            if previous and previous.uuid == session.uuid:
                selected_row = row
            when = datetime.fromtimestamp(session.updated_at).strftime("%m-%d %H:%M")
            owner = session.owner_label or (
                f"other {session.creator_account_id[:8]}" if session.creator_account_id else "unknown"
            )
            owner_text = Text(owner, style="#4ADE80" if session.owner_active else "#CBD5E1")
            if session.owner_active:
                owner_text.append(" *", style="#4ADE80")
            table.add_row(
                Text(session.project, style="#F8FAFC"),
                Text(session.title[:36] or "Untitled", style="#CBD5E1"),
                owner_text,
                Text(when, style="#94A3B8"),
                Text(f"{session.size // 1024}K", style="#64748B"),
                Text(session.uuid, style="#A78BFA"),
                key=session.uuid,
            )
        if self._sessions:
            table.move_cursor(row=selected_row)

        panel = self.query_one("#acc-sessions", Vertical)
        scope = "all folders" if self._all_session_folders else "this project"
        panel.border_subtitle = f"{len(self._sessions)} of {len(self._available)}"
        panel.border_title = f"Codex sessions \u00b7 {scope}"
        self.query_one("#btn-acc-session-folders", Button).label = (
            "This project" if self._all_session_folders else "All folders"
        )
        self.query_one("#btn-acc-session-resume", Button).disabled = not self._sessions
        self._sync_switch_button()

    @on(DataTable.RowHighlighted, "#acc-sessions-table")
    def _sync_switch_button(self) -> None:
        selected = self._selected_session()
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

    def _session_current_label(self) -> str:
        for record in self._records:
            if record.active:
                return record.label
        return "the current login"

    def _run_session(self, session: CodexSession) -> None:
        notice = (
            f"Resuming {session.uuid} in {session.cwd or '(unknown folder)'} "
            f"as {self._session_current_label()} (no daemon)."
        )
        try:
            if getattr(self.app, "is_headless", False):
                code = resume_codex_session(session)
            else:
                with self.app.suspend():
                    print(notice)
                    code = resume_codex_session(session)
            if code:
                raise SessionError(f"Codex exited with status {code}.")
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
            ResumeChoiceModal(session, self._session_current_label()), _chosen
        )

    @on(Button.Pressed, "#btn-acc-session-switch")
    def action_switch_and_resume(self) -> None:
        session = self._selected_session()
        if session is None:
            self.notify("Select a session first.", severity="warning")
            return
        if not session.owner_account_id:
            self.notify("The session's account is not saved in szswap.", severity="warning")
            return
        try:
            activate_account(TARGET_CODEX, session.owner_account_id)
        except (AccountError, OSError) as exc:
            self._set_error(f"Switch failed: {exc}")
            self.notify(f"Switch failed: {exc}", severity="error")
            return
        self._refresh()
        self._run_session(session)

    @on(Button.Pressed, "#btn-acc-session-folders")
    def action_toggle_session_folders(self) -> None:
        self._all_session_folders = not self._all_session_folders
        self._refresh_sessions()

    # -- actions ---------------------------------------------------------

    @on(Select.Changed, "#sel-account-target")
    def _on_target_changed(self) -> None:
        self._set_error("")
        self._refresh()

    @on(DataTable.RowSelected, "#acc-table")
    def _on_row_selected(self) -> None:
        self.action_activate()

    @on(Button.Pressed, "#btn-account-capture")
    def action_capture(self) -> None:
        target = self._target()

        def _captured(name: str | None) -> None:
            if not name:
                return
            try:
                record = capture_account(target, name)
            except (AccountError, OSError) as exc:
                self._set_error(f"Capture failed: {exc}")
                self.notify(f"Capture failed: {exc}", severity="error")
                return
            self._set_error("")
            self._refresh()
            self.notify(f"Saved {TARGET_LABELS[target]} account '{record.account_id}'.")

        self.app.push_screen(_NameModal(f"Name this {TARGET_LABELS[target]} login"), _captured)

    @on(Button.Pressed, "#btn-account-login")
    def action_login(self) -> None:
        target = self._target()

        def _named(name: str | None) -> None:
            if not name:
                return
            self._run_login(target, name)

        self.app.push_screen(
            _NameModal(f"Save the new {TARGET_LABELS[target]} login as"), _named
        )

    def _run_login(self, target: str, name: str) -> None:
        if target == TARGET_CODEX:
            notice = (
                "Codex will open its sign-in flow in a separate CODEX_HOME; "
                "the current login stays untouched."
            )
        elif target == TARGET_ANTIGRAVITY:
            notice = "Your browser will open for Antigravity sign-in."
        else:
            notice = (
                "Claude Code will open. Type /login, sign in with the other account, "
                "then exit (Ctrl-C twice or /exit)."
            )

        try:
            if target == TARGET_ANTIGRAVITY:
                # The helper only opens the browser and waits for the callback; its
                # output is captured, so there is no reason to hand over the terminal.
                self.notify("Browser opened. Complete the sign-in there.")
                record = login_capture(target, name)
            elif getattr(self.app, "is_headless", False):
                record = login_capture(target, name)
            else:
                with self.app.suspend():
                    print(notice)
                    print("Return here when the sign-in finishes.\n")
                    record = login_capture(target, name)
        except SuspendNotSupported:
            self._set_error("This terminal cannot suspend the TUI; use `szswap account login`.")
            self.notify("Suspending the TUI is not supported here.", severity="error")
            return
        except (AccountError, OSError) as exc:
            self._set_error(f"Login failed: {exc}")
            self.notify(f"Login failed: {exc}", severity="error")
            return

        self._set_error("")
        self._refresh()
        self.notify(f"Saved {TARGET_LABELS[target]} account '{record.account_id}'.")

    @on(Button.Pressed, "#btn-account-activate")
    def action_activate(self) -> None:
        record = self._selected_record()
        if record is None:
            self.notify("Select an account first.", severity="warning")
            return
        try:
            activate_account(record.target, record.account_id)
        except (AccountError, OSError) as exc:
            self._set_error(f"Switch failed: {exc}")
            self.notify(f"Switch failed: {exc}", severity="error")
            return
        self._set_error("")
        self._refresh()
        self.notify(
            f"Switched {TARGET_LABELS[record.target]} to '{record.account_id}'. "
            "Restart running sessions to pick it up."
        )
        for warning in activation_warnings(record.target):
            self.notify(warning, severity="warning")

    @on(Button.Pressed, "#btn-account-remove")
    def action_remove(self) -> None:
        record = self._selected_record()
        if record is None:
            self.notify("Select an account first.", severity="warning")
            return

        def _confirmed(confirmed: bool) -> None:
            if not confirmed:
                return
            try:
                remove_account(record.target, record.account_id)
            except (AccountError, OSError) as exc:
                self._set_error(f"Remove failed: {exc}")
                self.notify(f"Remove failed: {exc}", severity="error")
                return
            self._set_error("")
            self._refresh()
            self.notify(f"Removed saved account '{record.account_id}'.")

        self.app.push_screen(_ConfirmRemoveModal(record), _confirmed)

    @on(Button.Pressed, "#btn-account-back")
    def action_back(self) -> None:
        self.dismiss(None)

    def action_refresh(self) -> None:
        self._set_error("")
        self._refresh()
