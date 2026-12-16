from __future__ import annotations


from rich.markup import escape
from swapsz.ui.theme import _step_focus
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option


class AddClaudeModelModal(ModalScreen[str | None]):
    """Modal to add a custom model id to the list."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        title: str = "Add Custom Claude Model ID",
        placeholder: str = "e.g. claude-opus-6",
        noun: str = "Claude model",
    ) -> None:
        super().__init__()
        self._title = title
        self._placeholder = placeholder
        self._noun = noun

    DEFAULT_CSS = """
    AddClaudeModelModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #add-claude-dialog {
        width: 64;
        height: auto;
        border: round $primary;
        border-title-color: $primary;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #inp-custom-claude-model {
        margin-bottom: 1;
    }
    #add-claude-buttons {
        height: auto;
        align: right middle;
    }
    #add-claude-buttons Button {
        margin-left: 1;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="add-claude-dialog"):
            yield Input(placeholder=self._placeholder, id="inp-custom-claude-model")
            with Horizontal(id="add-claude-buttons"):
                yield Button("Add Model", id="btn-add-model-ok", variant="primary", classes="chip", compact=True)
                yield Button("Cancel", id="btn-add-model-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#add-claude-dialog", Vertical)
        dialog.border_title = self._title
        dialog.border_subtitle = "Enter to add · Esc cancel"
        self.query_one("#inp-custom-claude-model", Input).focus()

    def on_key(self, event: events.Key) -> None:
        inp = self.query_one("#inp-custom-claude-model", Input)
        btns = list(self.query("#add-claude-buttons Button"))
        if self.focused is inp and event.key == "down":
            btns[0].focus()
            event.stop()
            event.prevent_default()
        elif self.focused in btns:
            if event.key == "up":
                inp.focus()
                event.stop()
                event.prevent_default()
            elif event.key == "left":
                _step_focus(btns, self.focused, -1)
                event.stop()
                event.prevent_default()
            elif event.key == "right":
                _step_focus(btns, self.focused, 1)
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Input.Submitted, "#inp-custom-claude-model")
    @on(Button.Pressed, "#btn-add-model-ok")
    def _submit(self) -> None:
        value = self.query_one("#inp-custom-claude-model", Input).value.strip()
        if not value:
            self.notify(f"Enter a {self._noun} id.", severity="warning")
            return
        self.dismiss(value)

    @on(Button.Pressed, "#btn-add-model-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ModelPickerModal(ModalScreen[str | None]):
    """Searchable modal for selecting or typing a provider model replacement."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ModelPickerModal {
        align: center middle;
        background: rgba(8, 10, 16, 0.76);
    }
    #picker-dialog {
        width: 82;
        height: 26;
        border: round $primary;
        border-title-color: $primary;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    #lbl-picker-title {
        color: #94A3B8;
        margin-bottom: 1;
    }
    #inp-model-filter {
        margin-bottom: 1;
    }
    #opt-models {
        height: 1fr;
        margin-bottom: 1;
        background: #11151E;
        border: round #2A3245;
        border-subtitle-color: #64748B;
    }
    #opt-models:focus {
        border: round $primary;
        background-tint: transparent;
    }
    #picker-buttons {
        height: auto;
        align: right middle;
    }
    #picker-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        claude_model_id: str,
        cached_models: list[str],
        current_value: str = "",
    ) -> None:
        super().__init__()
        self._claude_model_id = claude_model_id
        self._cached_models = list(cached_models)
        self._current_value = current_value
        self._filtered_models: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-dialog"):
            yield Static(
                f"Map [bold #F8FAFC]{escape(self._claude_model_id)}[/] → provider model",
                id="lbl-picker-title",
                markup=True,
            )
            yield Input(
                value=self._current_value,
                placeholder="Type to filter or enter custom model ID (↑/↓ navigate list, Enter apply)...",
                id="inp-model-filter",
            )
            yield OptionList(id="opt-models")
            with Horizontal(id="picker-buttons"):
                yield Button("Apply", id="btn-picker-apply", variant="primary", classes="chip", compact=True)
                yield Button("Clear Override", id="btn-picker-clear", variant="warning", classes="chip", compact=True)
                yield Button("Cancel", id="btn-picker-cancel", classes="chip", compact=True)

    def on_mount(self) -> None:
        dialog = self.query_one("#picker-dialog", Vertical)
        dialog.border_title = "Select Provider Model"
        dialog.border_subtitle = "↑/↓ pick · Click or Enter apply · Esc cancel"
        self._refresh_options(self._current_value)
        self.query_one("#inp-model-filter", Input).focus()

    def _refresh_options(self, query_text: str) -> None:
        query = query_text.strip().lower()
        if query:
            self._filtered_models = [m for m in self._cached_models if query in m.lower()]
        else:
            self._filtered_models = list(self._cached_models)

        opt_list = self.query_one("#opt-models", OptionList)
        opt_list.clear_options()
        for model_id in self._filtered_models:
            opt_list.add_option(Option(model_id))
        if self._filtered_models:
            opt_list.highlighted = 0
        opt_list.border_subtitle = f"{len(self._filtered_models)} / {len(self._cached_models)} models"

    def on_key(self, event: events.Key) -> None:
        inp = self.query_one("#inp-model-filter", Input)
        opt_list = self.query_one("#opt-models", OptionList)
        btns = list(self.query("#picker-buttons Button"))

        # Let Up/Down/PageUp/PageDown step through the filtered list directly from the search box.
        if self.focused is inp:
            if event.key == "down":
                if self._filtered_models:
                    cur = opt_list.highlighted
                    if cur is None:
                        opt_list.highlighted = 0
                    elif cur < len(self._filtered_models) - 1:
                        opt_list.action_cursor_down()
                    else:
                        btns[0].focus()
                else:
                    btns[0].focus()
                event.stop()
                event.prevent_default()
            elif event.key == "up":
                if self._filtered_models:
                    opt_list.action_cursor_up()
                event.stop()
                event.prevent_default()
            elif event.key == "pagedown" and self._filtered_models:
                opt_list.action_page_down()
                event.stop()
                event.prevent_default()
            elif event.key == "pageup" and self._filtered_models:
                opt_list.action_page_up()
                event.stop()
                event.prevent_default()
            return

        if self.focused is opt_list:
            if event.key == "up" and (opt_list.highlighted is None or opt_list.highlighted <= 0):
                inp.focus()
                event.stop()
                event.prevent_default()
            elif event.key == "down" and (
                not self._filtered_models
                or opt_list.highlighted is None
                or opt_list.highlighted >= len(self._filtered_models) - 1
            ):
                btns[0].focus()
                event.stop()
                event.prevent_default()
            return

        if self.focused in btns:
            if event.key == "left":
                _step_focus(btns, self.focused, -1)
                event.stop()
                event.prevent_default()
            elif event.key == "right":
                _step_focus(btns, self.focused, 1)
                event.stop()
                event.prevent_default()
            elif event.key == "up":
                if self._filtered_models:
                    opt_list.focus()
                else:
                    inp.focus()
                event.stop()
                event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)

    @on(Input.Changed, "#inp-model-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._refresh_options(event.value)

    @on(OptionList.OptionSelected, "#opt-models")
    def _on_option_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._filtered_models):
            self.dismiss(self._filtered_models[idx])

    def _resolve_apply_choice(self) -> str | None:
        typed = self.query_one("#inp-model-filter", Input).value.strip()
        opt_list = self.query_one("#opt-models", OptionList)
        highlighted = opt_list.highlighted

        if highlighted is not None and 0 <= highlighted < len(self._filtered_models):
            if not typed or typed in self._filtered_models:
                return typed or self._filtered_models[highlighted]
            return self._filtered_models[highlighted]

        if typed:
            return typed
        return None

    @on(Input.Submitted, "#inp-model-filter")
    @on(Button.Pressed, "#btn-picker-apply")
    def _on_apply(self) -> None:
        choice = self._resolve_apply_choice()
        if choice is None:
            self.notify("Select a model or type a custom model ID.", severity="warning")
            return
        self.dismiss(choice)

    @on(Button.Pressed, "#btn-picker-clear")
    def _on_clear(self) -> None:
        self.dismiss("")

    @on(Button.Pressed, "#btn-picker-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
