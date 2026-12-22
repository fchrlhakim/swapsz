"""Textual screen for swapping Claude Code / Codex accounts."""

from __future__ import annotations


from textual import events, on, work
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DataTable, Input, Label, Select, Static
from rich.text import Text

from swapsz.accounts import (
    activate_account,
    activation_warnings,
    capture_account,
    list_accounts,
    login_capture,
    remove_account,
)
from swapsz.identity import (
    AccountError,
    AccountRecord,
    UnsavedCurrentLogin,
    TARGET_ANTIGRAVITY,
    TARGET_CLAUDE,
    TARGET_CODEX,
    TARGET_LABELS,
)
from swapsz.ui.confirm import ConfirmUnsavedLoginModal
from swapsz.ui.sessions import SessionsScreen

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
    width: 28;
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
#acc-table { height: 1fr; background: $surface; border: round #334155; }
#acc-table:focus { border: round $primary; }
#acc-empty { height: 1fr; content-align: center middle; color: #CBD5E1; background: $surface; }
#btn-sessions { margin-top: 1; }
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
        Binding("s", "sessions", "Sessions"),
        Binding("1", "target('claude')", "Claude Code"),
        Binding("2", "target('codex')", "Codex"),
        Binding("3", "target('antigravity')", "Antigravity"),
    ]

    DEFAULT_CSS = SCREEN_CSS

    def __init__(self, initial_target: str = TARGET_CLAUDE) -> None:
        super().__init__()
        self._initial_target = initial_target
        self._records: list[AccountRecord] = []

    def action_target(self, target: str) -> None:
        self.query_one("#sel-account-target", Select).value = target
        self.query_one("#acc-table", DataTable).focus()

    @on(Button.Pressed, "#btn-sessions")
    def action_sessions(self) -> None:
        self.app.push_screen(SessionsScreen(self._target()), lambda _: self._refresh())

    def compose(self) -> ComposeResult:
        with Horizontal(id="acc-header"):
            yield Static("Accounts", id="acc-title", markup=False)
            yield Static("1 Claude Code   2 Codex   3 Antigravity   Esc Back", id="acc-hint", markup=False)
        with Horizontal(id="acc-body"):
            with Vertical(id="acc-side"):
                yield Label("Application", classes="field-label")
                yield Select(
                    options=TARGET_OPTIONS,
                    value=self._initial_target,
                    allow_blank=False,
                    id="sel-account-target",
                )
                yield Static("", id="acc-tip", markup=False)
                yield Static("", id="acc-note", markup=False)
                yield Button("Sessions (S)", id="btn-sessions", classes="chip", compact=True)
            with Vertical(id="acc-main"):
                yield DataTable(id="acc-table", zebra_stripes=True)
                yield Static("No saved logins yet.\n\nSave current  ·  Keep your existing login\nSign in  ·  Add another account", id="acc-empty")
        yield Static("", id="acc-error", markup=False)
        with Horizontal(id="acc-actions"):
            yield Button("Save current", id="btn-account-capture", variant="primary", classes="chip", compact=True)
            yield Button("Sign in…", id="btn-account-login", classes="chip", compact=True)
            yield Button("Switch", id="btn-account-activate", variant="success", classes="chip", compact=True)
            yield Button("Remove", id="btn-account-remove", variant="error", classes="chip", compact=True)
            yield Button("Back", id="btn-account-back", classes="chip", compact=True)

    def on_mount(self) -> None:
        side = self.query_one("#acc-side", Vertical)
        side.border_title = "Source"
        table = self.query_one("#acc-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("Account", "Email", "Plan", "Status")

        self._refresh()
        if self._records:
            table.focus()
        else:
            self.query_one("#btn-account-capture", Button).focus()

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
        previous = self._selected_record()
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
            row = next((i for i, r in enumerate(self._records)
                        if previous and previous.target == target and previous.account_id == r.account_id), 0)
            table.move_cursor(row=row)

        self.query_one("#acc-tip", Static).update(
            f"{len(self._records)} saved · {sum(1 for r in self._records if r.active)} active"
        )
        self.query_one("#btn-account-activate", Button).disabled = not self._records
        self.query_one("#btn-account-remove", Button).disabled = not self._records

        self.query_one("#btn-sessions", Button).display = target in (TARGET_CODEX, TARGET_CLAUDE)
        self.query_one("#acc-side", Vertical).border_title = TARGET_LABELS[target]
        note = {
            TARGET_CODEX: "Switching stops the shared daemon. Finish active work first.",
            TARGET_CLAUDE: "Save the current login before switching. Reopen Claude Code after switching.",
            TARGET_ANTIGRAVITY: "Quit the desktop app before switching, then reopen it.",
        }
        self.query_one("#acc-note", Static).update(note[target])
        table.border_title = "Saved logins"
        table.border_subtitle = "↑ ↓ Select   Enter Switch" if self._records else "Save current or sign in"
        self.query_one("#acc-empty", Static).display = not self._records
        table.display = bool(self._records)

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
            notice = "Your browser will open for Claude sign-in."

        if target in (TARGET_ANTIGRAVITY, TARGET_CLAUDE):
            # The helper only opens the browser and waits for its callback. Its
            # output is captured, and the wait runs in a worker so the TUI stays
            # responsive while the browser is open.
            self._set_busy(target, True)
            self._set_error("")
            self.notify("Browser opened. Complete the sign-in there.", timeout=8)
            self._browser_login(target, name)
            return

        try:
            if getattr(self.app, "is_headless", False):
                record = login_capture(target, name)
            else:
                with self.app.suspend():
                    print(notice)
                    print("Return here when the sign-in finishes.\n")
                    record = login_capture(target, name)
        except SuspendNotSupported:
            self._set_error("This terminal cannot suspend the TUI; use `swapsz account login`.")
            self.notify("Suspending the TUI is not supported here.", severity="error")
            return
        except (AccountError, OSError) as exc:
            self._login_failed(str(exc))
            return

        self._login_succeeded(record)

    def _set_busy(self, target: str, busy: bool) -> None:
        for selector in (
            "#btn-account-capture",
            "#btn-account-login",
            "#btn-account-activate",
            "#btn-account-remove",
        ):
            self.query_one(selector, Button).disabled = busy
        if busy:
            self._set_error(f"Waiting for the {TARGET_LABELS[target]} sign-in in the browser…")

    def _login_succeeded(self, record: AccountRecord) -> None:
        if not self.is_mounted:
            return
        self._set_busy(record.target, False)
        self._set_error("")
        self._refresh()
        self.notify(
            f"Saved {TARGET_LABELS[record.target]} account '{record.account_id}'."
        )

    def _login_failed(self, message: str) -> None:
        if not self.is_mounted:
            return
        try:
            self._set_busy(self._target(), False)
        except Exception:
            pass
        self._set_error(f"Login failed: {message}")
        self.notify(f"Login failed: {message}", severity="error")

    @work(thread=True, exclusive=True, group="account-login")
    def _browser_login(self, target: str, name: str) -> None:
        try:
            record = login_capture(target, name)
        except (AccountError, OSError) as exc:
            self.app.call_from_thread(self._login_failed, str(exc))
            return
        self.app.call_from_thread(self._login_succeeded, record)

    @on(Button.Pressed, "#btn-account-activate")
    def action_activate(self) -> None:
        record = self._selected_record()
        if record is None:
            self.notify("Select an account first.", severity="warning")
            return
        self._activate(record, lambda: self._after_activated(record))

    def _after_activated(self, record: AccountRecord) -> None:
        self._set_error("")
        self._refresh()
        self.notify(
            f"Switched {TARGET_LABELS[record.target]} to '{record.account_id}'. "
            "Restart running sessions to pick it up."
        )
        for warning in activation_warnings(record.target):
            self.notify(warning, severity="warning")

    def _activate(
        self,
        record: AccountRecord,
        on_success,
        *,
        allow_unsaved: bool = False,
    ) -> None:
        try:
            activate_account(
                record.target,
                record.account_id,
                allow_unsaved_current=allow_unsaved,
            )
        except UnsavedCurrentLogin:
            def _choice(choice: str | None) -> None:
                if choice == "switch":
                    self._activate(record, on_success, allow_unsaved=True)
                elif choice == "capture":
                    self.action_capture()

            self.app.push_screen(
                ConfirmUnsavedLoginModal(record.target, record.account_id), _choice
            )
            return
        except (AccountError, OSError) as exc:
            self._set_error(f"Switch failed: {exc}")
            self.notify(f"Switch failed: {exc}", severity="error")
            return
        on_success()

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
