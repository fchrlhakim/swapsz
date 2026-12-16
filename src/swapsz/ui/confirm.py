from __future__ import annotations


from rich.markup import escape
from swapsz.config import ProviderConfig
from swapsz.identity import TARGET_LABELS
from swapsz.ui.theme import _step_focus
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static


class ConfirmHotSwapModal(ModalScreen[str | None]):
    """Confirmation modal before enabling, switching, or disabling live Hot-Swap."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmHotSwapModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #hotswap-dialog {
        width: 72;
        height: auto;
        border: round $warning;
        border-title-color: $warning;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #hotswap-note {
        color: #94A3B8;
        margin-bottom: 1;
    }
    #hotswap-body {
        margin-bottom: 1;
        padding: 1 2;
        background: #11151E;
    }
    #hotswap-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    #hotswap-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, provider: ProviderConfig, active_provider_id: str | None = None) -> None:
        super().__init__()
        self._provider = provider
        self._active_provider_id = active_provider_id

    def compose(self) -> ComposeResult:
        is_switch = bool(self._active_provider_id)
        confirm_label = f"Switch to {self._provider.id}" if is_switch else "Enable Hot-Swap"
        active_line = (
            f"[#64748B]Active   [/] [#FBBF24]{escape(self._active_provider_id)}[/]\n"
            if self._active_provider_id
            else ""
        )
        with Vertical(id="hotswap-dialog"):
            yield Static(
                "Ensure Claude Code is idle before updating ~/.claude/settings.json.\n"
                "The token is written there in plaintext (mode 600). Hot-Swap OFF\n"
                "restores the values that were present before.",
                id="hotswap-note",
                markup=False,
            )
            yield Static(
                (
                    f"{active_line}"
                    f"[#64748B]Target   [/] [bold #F8FAFC]{escape(self._provider.id)}[/] "
                    f"[#94A3B8]({escape(self._provider.display_name)})[/]\n"
                    f"[#64748B]Base URL [/] [#38BDF8]{escape(self._provider.base_url)}[/]\n"
                    f"[#64748B]Overrides[/] [#A78BFA]{len(self._provider.model_overrides)} mapped[/]\n"
                    f"[#64748B]Perms    [/] "
                    + (
                        "[#FBBF24]bypassPermissions for every claude session[/]"
                        if self._provider.permission_mode == "bypassPermissions"
                        else "[#CBD5E1]"
                        + escape(self._provider.permission_mode or "inherit")
                        + "[/]"
                    )
                ),
                id="hotswap-body",
                markup=True,
            )
            with Horizontal(id="hotswap-buttons"):
                yield Button(confirm_label, id="btn-confirm-hotswap", variant="warning", classes="chip", compact=True)
                if is_switch:
                    yield Button(
                        "Turn Hot-Swap Off",
                        id="btn-disable-hotswap",
                        variant="primary",
                        classes="chip",
                        compact=True,
                    )
                yield Button("Cancel", id="btn-cancel-hotswap", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#hotswap-dialog", Vertical)
        dialog.border_title = "Switch Live Hot-Swap" if self._active_provider_id else "Enable Live Hot-Swap"
        dialog.border_subtitle = "←/→ choose · Enter confirm · Esc cancel"
        self.query_one("#btn-confirm-hotswap", Button).focus()

    def _modal_buttons(self) -> list[Widget]:
        return list(self.query("#hotswap-buttons Button"))

    def on_key(self, event: events.Key) -> None:
        if event.key == "left":
            if _step_focus(self._modal_buttons(), self.focused, -1):
                event.stop()
                event.prevent_default()
        elif event.key == "right":
            if _step_focus(self._modal_buttons(), self.focused, 1):
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Button.Pressed, "#btn-confirm-hotswap")
    def _confirm(self) -> None:
        self.dismiss("apply")

    @on(Button.Pressed, "#btn-disable-hotswap")
    def _disable(self) -> None:
        self.dismiss("off")

    @on(Button.Pressed, "#btn-cancel-hotswap")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmDeleteModal(ModalScreen[bool]):
    """Confirmation dialog for deleting a provider."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmDeleteModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #delete-dialog {
        width: 62;
        height: auto;
        border: round $error;
        border-title-color: $error;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #delete-body {
        margin-bottom: 1;
    }
    #delete-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    #delete-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, provider: ProviderConfig) -> None:
        super().__init__()
        self._provider = provider

    def compose(self) -> ComposeResult:
        with Vertical(id="delete-dialog"):
            yield Static(
                (
                    f"Delete provider [bold #F8FAFC]{escape(self._provider.id)}[/] "
                    f"[#94A3B8]({escape(self._provider.display_name)})[/]?\n"
                    "[#64748B]Its stored API key is removed too (unless another provider "
                    "uses the same env var).[/]"
                ),
                id="delete-body",
                markup=True,
            )
            with Horizontal(id="delete-buttons"):
                yield Button("Delete", id="btn-confirm-delete", variant="error", classes="chip", compact=True)
                yield Button("Cancel", id="btn-cancel-delete", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#delete-dialog", Vertical)
        dialog.border_title = "Delete Provider"
        dialog.border_subtitle = "←/→ choose · Esc cancel"
        self.query_one("#btn-cancel-delete", Button).focus()

    def on_key(self, event: events.Key) -> None:
        btns = list(self.query("#delete-buttons Button"))
        if event.key == "left":
            if _step_focus(btns, self.focused, -1):
                event.stop()
                event.prevent_default()
        elif event.key == "right":
            if _step_focus(btns, self.focused, 1):
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(False)

    @on(Button.Pressed, "#btn-confirm-delete")
    def _confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#btn-cancel-delete")
    def action_cancel(self) -> None:
        self.dismiss(False)


class ConfirmReplaceProviderModal(ModalScreen[bool]):
    """Confirmation dialog shown before an Add overwrites an existing provider ID."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmReplaceProviderModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #replace-dialog {
        width: 64;
        height: auto;
        border: round $warning;
        border-title-color: $warning;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #replace-body {
        margin-bottom: 1;
    }
    #replace-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    #replace-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, provider: ProviderConfig) -> None:
        super().__init__()
        self._provider = provider

    def compose(self) -> ComposeResult:
        with Vertical(id="replace-dialog"):
            yield Static(
                (
                    f"A provider with id [bold #F8FAFC]{escape(self._provider.id)}[/] already exists.\n"
                    "[#64748B]Saving will overwrite its base URL, auth env, model mappings, "
                    "and cached models.[/]"
                ),
                id="replace-body",
                markup=True,
            )
            with Horizontal(id="replace-buttons"):
                yield Button("Overwrite", id="btn-confirm-replace", variant="warning", classes="chip", compact=True)
                yield Button("Cancel", id="btn-cancel-replace", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#replace-dialog", Vertical)
        dialog.border_title = "Overwrite Provider?"
        dialog.border_subtitle = "←/→ choose · Esc cancel"
        self.query_one("#btn-cancel-replace", Button).focus()

    def on_key(self, event: events.Key) -> None:
        btns = list(self.query("#replace-buttons Button"))
        if event.key == "left":
            if _step_focus(btns, self.focused, -1):
                event.stop()
                event.prevent_default()
        elif event.key == "right":
            if _step_focus(btns, self.focused, 1):
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(False)

    @on(Button.Pressed, "#btn-confirm-replace")
    def _confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#btn-cancel-replace")
    def action_cancel(self) -> None:
        self.dismiss(False)


class ConfirmUnsavedLoginModal(ModalScreen[str | None]):
    """Switch away from a live login that is not stored (possibly revoked)."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmUnsavedLoginModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #unsaved-dialog {
        width: 74;
        height: auto;
        border: round $warning;
        border-title-color: $warning;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #unsaved-body {
        margin-bottom: 1;
        padding: 1 2;
        background: #11151E;
    }
    #unsaved-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    #unsaved-buttons Button { margin-left: 1; }
    """

    def __init__(
        self,
        target: str,
        account_id: str,
        *,
        allow_capture: bool = True,
    ) -> None:
        super().__init__()
        self._target = target
        self._account_id = account_id
        self._allow_capture = allow_capture

    def compose(self) -> ComposeResult:
        label = TARGET_LABELS.get(self._target, self._target)
        with Vertical(id="unsaved-dialog"):
            yield Static(
                (
                    f"The current [bold #F8FAFC]{escape(label)}[/] login is not saved as an "
                    "account.\n"
                    "[#94A3B8]If it is revoked or banned, capturing it only stores a dead "
                    "credential. Switching discards it.[/]\n\n"
                    f"Target: [bold #38BDF8]{escape(self._account_id)}[/]"
                ),
                id="unsaved-body",
                markup=True,
            )
            with Horizontal(id="unsaved-buttons"):
                yield Button(
                    "Switch anyway",
                    id="btn-unsaved-switch",
                    variant="warning",
                    classes="chip",
                    compact=True,
                )
                if self._allow_capture:
                    yield Button(
                        "Capture current",
                        id="btn-unsaved-capture",
                        classes="chip",
                        compact=True,
                    )
                yield Button("Cancel", id="btn-unsaved-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#unsaved-dialog", Vertical)
        dialog.border_title = "Current Login Not Saved"
        dialog.border_subtitle = "←/→ choose · Enter confirm · Esc cancel"
        self.query_one("#btn-unsaved-switch", Button).focus()

    def _buttons(self) -> list[Widget]:
        return list(self.query("#unsaved-buttons Button"))

    def on_key(self, event: events.Key) -> None:
        if event.key == "left":
            if _step_focus(self._buttons(), self.focused, -1):
                event.stop()
                event.prevent_default()
        elif event.key == "right":
            if _step_focus(self._buttons(), self.focused, 1):
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Button.Pressed, "#btn-unsaved-switch")
    def _switch(self) -> None:
        self.dismiss("switch")

    @on(Button.Pressed, "#btn-unsaved-capture")
    def _capture(self) -> None:
        self.dismiss("capture")

    @on(Button.Pressed, "#btn-unsaved-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
