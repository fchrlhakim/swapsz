from __future__ import annotations


from dataclasses import dataclass, field
from rich.text import Text
from swapsz.antigravity.provider import list_antigravity_models
from swapsz.claudecode.catalog import ClaudeModelSlot, get_claude_model_rows
from swapsz.codex.provider import list_codex_models
from swapsz.config import (
    AUTH_MODES,
    ConfigError,
    ProviderConfig,
    check_env_status,
    default_env_name,
    env_value_source,
    load_secrets,
    resolve_env_var,
    validate_base_url,
    validate_env_var_name,
    validate_provider_id,
)
from swapsz.fetcher import FetchError, fetch_gemini_models_async, fetch_models_async
from swapsz.runtime import EngineError
from swapsz.ui.models import AddClaudeModelModal, ModelPickerModal
from swapsz.ui.theme import FetchFn, _step_focus
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, Label, Select, Static


AUTH_MODE_OPTIONS: list[tuple[str, str]] = [
    ("Bearer (ANTHROPIC_AUTH_TOKEN)", "bearer"),
    ("x-api-key (ANTHROPIC_API_KEY)", "x-api-key"),
]


PERMISSION_MODE_OPTIONS: list[tuple[str, str]] = [
    ("Inherit (from Claude settings)", "inherit"),
    ("default", "default"),
    ("acceptEdits", "acceptEdits"),
    ("plan", "plan"),
    ("bypassPermissions", "bypassPermissions"),
]


PROVIDER_TARGET_OPTIONS: list[tuple[str, str]] = [
    ("Claude Code", "claude"),
    ("Codex", "codex"),
    ("Antigravity", "antigravity"),
]


WIRE_PROTOCOL_OPTIONS: list[tuple[str, str]] = [
    ("genai (Gemini API)", "genai"),
    ("openai (Chat Completions)", "openai"),
]


CODEX_PERMISSION_MODE_OPTIONS: list[tuple[str, str]] = [
    ("Inherit (Codex defaults)", "inherit"),
    ("read-only", "read-only"),
    ("workspace-write", "workspace-write"),
    ("danger-full-access", "danger-full-access"),
    ("ask: on-request", "ask-on-request"),
    ("ask: never", "ask-never"),
    ("bypass (dangerous)", "bypass"),
]


@dataclass(frozen=True)
class ProviderDraft:
    provider: ProviderConfig
    key: str = field(repr=False)


class ProviderEditorScreen(Screen[ProviderDraft | None]):
    """Full-screen form for adding or editing a provider and its model mappings."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ProviderEditorScreen {
        layout: vertical;
        background: $background;
    }
    #editor-header-bar {
        height: 2;
        padding: 0 2;
        background: #121620;
        border-bottom: solid #222838;
        align: left middle;
    }
    #editor-header {
        width: 1fr;
        text-style: bold;
    }
    #editor-hint {
        width: auto;
        color: #64748B;
    }
    #editor-body {
        height: 1fr;
        padding: 1 2;
    }
    #editor-left {
        width: 48;
        min-width: 38;
        max-width: 56;
        border: round #2A3245;
        border-title-color: #94A3B8;
        border-title-style: bold;
        border-subtitle-color: #64748B;
        background: $surface;
        padding: 0 2 1 2;
    }
    #editor-left:focus-within {
        border: round $primary;
        border-title-color: $primary;
    }
    #editor-form {
        height: 1fr;
        padding-right: 1;
    }
    #editor-mappings {
        width: 1fr;
        margin-left: 1;
        border: round #2A3245;
        border-title-color: #94A3B8;
        border-title-style: bold;
        border-subtitle-color: #64748B;
        background: $surface;
        padding: 0 1 1 1;
    }
    #editor-mappings:focus-within {
        border: round $primary;
        border-title-color: $primary;
    }
    .field-label {
        color: #94A3B8;
        margin-top: 0;
    }
    .field-label-first {
        color: #94A3B8;
        margin-top: 0;
    }
    #lbl-env-status {
        margin-top: 0;
        padding: 0 1;
        height: auto;
    }
    #row-default-model { height: auto; }
    #row-default-model Input { width: 1fr; }
    #row-default-model Button { margin-left: 1; }
    #fetch-row {
        height: auto;
        margin-top: 1;
        padding-top: 1;
        border-top: solid #222838;
        align: left middle;
    }
    #lbl-fetch-status {
        margin-left: 2;
        color: #94A3B8;
        content-align: left middle;
        width: 1fr;
        height: auto;
    }
    #tbl-mappings {
        height: 1fr;
        margin-bottom: 1;
    }
    #mapping-actions {
        height: auto;
        padding: 0 1;
    }
    #mapping-actions Button {
        margin-right: 1;
    }
    #editor-footer {
        height: 2;
        padding: 0 2;
        background: #121620;
        border-top: solid #222838;
        align: left middle;
    }
    #editor-footer Button {
        margin-right: 1;
    }
    #lbl-editor-error {
        margin-left: 2;
        color: $error;
    }
    """

    def __init__(
        self,
        existing: ProviderConfig | None = None,
        claude_default_model: str | None = None,
        fetch_fn: FetchFn = fetch_models_async,
        extra_slots: list[str] | None = None,
    ) -> None:
        super().__init__()
        self._existing = existing
        self._is_edit = existing is not None
        self._claude_default_model = claude_default_model
        self._fetch_fn = fetch_fn
        self._extra_slots = list(extra_slots or [])
        self._cached_models: list[str] = list(existing.cached_models) if existing else []
        self._overrides: dict[str, str] = dict(existing.model_overrides) if existing else {}
        self._custom_claude_models: list[str] = []
        self._custom_codex_models: list[str] = []
        self._custom_antigravity_models: list[str] = []
        self._codex_slots: list[tuple[str, str]] | None = None
        self._antigravity_slots: list[tuple[str, str]] | None = None
        self._current_target = existing.target if existing else "claude"
        self._perm_by_target: dict[str, str] = {"claude": "", "codex": "", "antigravity": ""}
        if existing is not None:
            self._perm_by_target[existing.target] = existing.permission_mode
        self._row_model_ids: list[str] = []

    def compose(self) -> ComposeResult:
        p = self._existing
        title = f"Edit Provider · {p.id}" if p else "Add Provider"
        auth_mode = p.auth_mode if (p and p.auth_mode in AUTH_MODES) else "bearer"
        models_ep = p.models_endpoint if p else "/v1/models"

        with Horizontal(id="editor-header-bar"):
            yield Static(title, id="editor-header", markup=False)
            yield Static("↑/↓ fields · ←/→ panes & buttons · Esc back", id="editor-hint", markup=False)
        with Horizontal(id="editor-body"):
            with Vertical(id="editor-left"):
                with VerticalScroll(id="editor-form"):
                    yield Label("Provider ID", classes="field-label-first")
                    yield Input(
                        value=p.id if p else "",
                        placeholder="mygw",
                        id="inp-id",
                        disabled=self._is_edit,
                    )
                    yield Label("Target", classes="field-label")
                    yield Select(
                        options=PROVIDER_TARGET_OPTIONS,
                        value=p.target if p else "claude",
                        allow_blank=False,
                        disabled=self._is_edit,
                        id="sel-target",
                    )
                    yield Label("Wire Protocol", id="lbl-wire-protocol", classes="field-label")
                    yield Select(
                        options=WIRE_PROTOCOL_OPTIONS,
                        value=(p.wire_protocol if p else "genai"),
                        allow_blank=False,
                        id="sel-wire-protocol",
                    )
                    yield Label("Display Name", classes="field-label")
                    yield Input(
                        value=p.display_name if p else "",
                        placeholder="My Gateway",
                        id="inp-name",
                    )
                    yield Label("Base URL", classes="field-label")
                    yield Input(
                        value=p.base_url if p else "",
                        placeholder="https://api.example.com",
                        id="inp-url",
                    )
                    yield Label("Auth Mode", classes="field-label")
                    yield Select(
                        options=AUTH_MODE_OPTIONS,
                        value=auth_mode,
                        allow_blank=False,
                        id="sel-auth-mode",
                    )
                    yield Label("Auth Env Var", classes="field-label")
                    yield Input(
                        value=p.auth_env if p else "",
                        placeholder="SZ_API_KEY",
                        id="inp-auth-env",
                    )
                    yield Label("API Key (optional)", classes="field-label")
                    yield Input(
                        value="",
                        placeholder=self._api_key_placeholder(),
                        password=True,
                        id="inp-api-key",
                    )
                    yield Static("", id="lbl-env-status", markup=False)
                    yield Label("Models Endpoint", classes="field-label")
                    yield Input(
                        value=models_ep,
                        placeholder="/v1/models",
                        id="inp-models-ep",
                    )
                    yield Label("Default Claude Model (optional)", id="lbl-default-model", classes="field-label")
                    with Horizontal(id="row-default-model"):
                        yield Input(
                            value=p.default_model if p else "",
                            placeholder="claude-opus-5-5",
                            id="inp-default-model",
                        )
                    yield Label("Gateway Headers (optional)", id="lbl-gateway-headers", classes="field-label")
                    yield Input(
                        value=p.gateway_headers if p else "",
                        placeholder="X-Cost-Center: Platform",
                        id="inp-gateway-headers",
                    )
                    yield Label("Permission Mode", id="lbl-permission-mode", classes="field-label")
                    yield Select(
                        options=PERMISSION_MODE_OPTIONS,
                        value=(p.permission_mode if p and p.permission_mode else "inherit"),
                        allow_blank=False,
                        id="sel-permission-mode",
                    )
                with Horizontal(id="fetch-row"):
                    yield Button("Fetch Models", id="btn-fetch-models", classes="chip", compact=True)
                    yield Static(
                        f"Cached: {len(self._cached_models)} models",
                        id="lbl-fetch-status",
                        markup=False,
                    )

            with Vertical(id="editor-mappings"):
                yield DataTable(id="tbl-mappings", zebra_stripes=True)
                with Horizontal(id="mapping-actions"):
                    yield Button("Pick Model", id="btn-pick-model", variant="primary", classes="chip", compact=True)
                    yield Button("Clear", id="btn-clear-mapping", classes="chip", compact=True)
                    yield Button("+ Claude Model", id="btn-add-claude-model", classes="chip", compact=True)

        with Horizontal(id="editor-footer"):
            yield Button("Save Provider", id="btn-save", variant="primary", classes="chip", compact=True)
            yield Button("Cancel", id="btn-cancel", classes="chip", compact=True)
            yield Static("", id="lbl-editor-error", markup=False)

    def _api_key_placeholder(self) -> str:
        if self._existing and self._existing.auth_env:
            stored = load_secrets().get(self._existing.auth_env)
            if stored:
                return "•••••••• stored — type to replace"
        return "paste key (stored 0600 in ~/.szswap/secrets.json)"

    def on_mount(self) -> None:
        left_panel = self.query_one("#editor-left", Vertical)
        left_panel.border_title = "Configuration"
        left_panel.border_subtitle = "key via UI or env var · not in config.toml"

        right_panel = self.query_one("#editor-mappings", Vertical)
        right_panel.border_title = "Model Mapping (Claude → Provider)"
        right_panel.border_subtitle = "Click or Enter row to pick"

        table = self.query_one("#tbl-mappings", DataTable)
        table.cursor_type = "row"
        table.add_columns("Claude Model", "Alias", "Provider Model")
        self._rebuild_mappings_table()
        self._refresh_env_status()
        self._apply_target_mode(str(self.query_one("#sel-target", Select).value))

        first_field = self.query_one("#inp-name" if self._is_edit else "#inp-id", Input)
        first_field.focus()

    def _form_fields(self) -> list[Widget]:
        return [
            self.query_one("#inp-id", Input),
            self.query_one("#sel-target", Select),
            self.query_one("#sel-wire-protocol", Select),
            self.query_one("#inp-name", Input),
            self.query_one("#inp-url", Input),
            self.query_one("#sel-auth-mode", Select),
            self.query_one("#inp-auth-env", Input),
            self.query_one("#inp-api-key", Input),
            self.query_one("#inp-models-ep", Input),
            self.query_one("#inp-default-model", Input),
            self.query_one("#inp-gateway-headers", Input),
            self.query_one("#sel-permission-mode", Select),
            self.query_one("#btn-fetch-models", Button),
        ]

    def on_key(self, event: events.Key) -> None:
        focused = self.focused
        if focused is None:
            return

        sel = self.query_one("#sel-auth-mode", Select)
        if sel.expanded:
            return

        form_fields = self._form_fields()
        table = self.query_one("#tbl-mappings", DataTable)
        mapping_btns = list(self.query("#mapping-actions Button"))
        footer_btns = list(self.query("#editor-footer Button"))

        # Vertical navigation across form fields.
        if focused in form_fields:
            if event.key == "down":
                if not _step_focus(form_fields, focused, 1, wrap=False):
                    footer_btns[0].focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "up":
                _step_focus(form_fields, focused, -1, wrap=False)
                event.stop()
                event.prevent_default()
                return
            if event.key == "right" and not isinstance(focused, Input):
                if self.query_one("#editor-mappings", Vertical).display:
                    table.focus()
                else:
                    self.query_one("#btn-fetch-models", Button).focus()
                event.stop()
                event.prevent_default()
                return

        # Right-pane mapping table arrow navigation.
        if focused is table:
            if event.key == "left":
                _step_focus(form_fields, None, 1)
                event.stop()
                event.prevent_default()
                return
            if event.key == "down" and (
                table.row_count == 0 or (table.cursor_row is not None and table.cursor_row >= table.row_count - 1)
            ):
                mapping_btns[0].focus()
                event.stop()
                event.prevent_default()
                return
            return

        # Mapping action buttons row.
        if focused in mapping_btns:
            if event.key == "left":
                if not _step_focus(mapping_btns, focused, -1, wrap=False):
                    self.query_one("#btn-fetch-models", Button).focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "right":
                _step_focus(mapping_btns, focused, 1, wrap=True)
                event.stop()
                event.prevent_default()
                return
            if event.key == "up":
                table.focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "down":
                footer_btns[0].focus()
                event.stop()
                event.prevent_default()
                return

        # Footer buttons row.
        if focused in footer_btns:
            if event.key == "left":
                _step_focus(footer_btns, focused, -1, wrap=True)
                event.stop()
                event.prevent_default()
                return
            if event.key == "right":
                _step_focus(footer_btns, focused, 1, wrap=True)
                event.stop()
                event.prevent_default()
                return
            if event.key == "up":
                self.query_one("#btn-fetch-models", Button).focus()
                event.stop()
                event.prevent_default()
                return

    def _refresh_env_status(self) -> None:
        lbl = self.query_one("#lbl-env-status", Static)
        typed_key = self.query_one("#inp-api-key", Input).value.strip()
        raw_env = self.query_one("#inp-auth-env", Input).value.strip()

        if not raw_env and not typed_key:
            lbl.update(
                Text(
                    "▲ Name only, e.g. SZ_API_KEY — or paste a key below",
                    style="#FBBF24",
                )
            )
            return

        if raw_env:
            try:
                env_name = validate_env_var_name(raw_env)
            except ConfigError as exc:
                lbl.update(Text(f"✕ {exc}", style="#F87171"))
                return
        else:
            try:
                env_name = default_env_name(self.query_one("#inp-id", Input).value)
            except ConfigError:
                env_name = ""
            if not env_name:
                lbl.update(
                    Text("▲ Fix the Provider ID to derive a variable name", style="#FBBF24")
                )
                return

        if typed_key:
            # Not stored yet: be explicit so nobody thinks Fetch is using it blindly.
            lbl.update(
                Text(
                    f"● {env_name} — key typed, stored when you press Save",
                    style="#4ADE80",
                )
            )
            return

        source = env_value_source(env_name)
        is_set, length = check_env_status(env_name)
        if source == "env":
            lbl.update(Text(f"● {env_name} set in your environment (len={length})", style="#4ADE80"))
        elif source == "store":
            lbl.update(Text(f"● {env_name} stored by swapsz (len={length})", style="#4ADE80"))
        elif is_set:
            lbl.update(Text(f"● {env_name} set (len={length})", style="#4ADE80"))
        else:
            lbl.update(
                Text(
                    f"▲ {env_name} not set — paste a key below or export it",
                    style="#F87171",
                )
            )

    @on(Input.Changed, "#inp-auth-env")
    @on(Input.Changed, "#inp-api-key")
    @on(Input.Changed, "#inp-id")
    def _on_env_inputs_changed(self) -> None:
        self._refresh_env_status()

    @on(Select.Changed, "#sel-target")
    def _on_target_changed(self, event: Select.Changed) -> None:
        self._apply_target_mode(str(event.value))

    def _is_codex_target(self) -> bool:
        return str(self.query_one("#sel-target", Select).value) == "codex"

    def _is_antigravity_target(self) -> bool:
        return str(self.query_one("#sel-target", Select).value) == "antigravity"

    def _apply_target_mode(self, target: str) -> None:
        """Swap labels, permission options and the mapping table for the target."""
        is_codex = target == "codex"
        previous = getattr(self, "_current_target", target)
        if previous != target:
            current = str(self.query_one("#sel-permission-mode", Select).value)
            self._perm_by_target[previous] = "" if current == "inherit" else current
        self._current_target = target

        is_antigravity = target == "antigravity"
        self.query_one("#lbl-wire-protocol", Label).display = is_antigravity
        self.query_one("#sel-wire-protocol", Select).display = is_antigravity
        self.query_one("#lbl-gateway-headers", Label).display = is_antigravity
        self.query_one("#inp-gateway-headers", Input).display = is_antigravity
        self.query_one("#lbl-permission-mode", Label).display = not is_antigravity
        self.query_one("#sel-permission-mode", Select).display = not is_antigravity

        permission = self.query_one("#sel-permission-mode", Select)
        if is_codex:
            permission.set_options(CODEX_PERMISSION_MODE_OPTIONS)
        elif is_antigravity:
            permission.set_options([("Inherit (app settings)", "inherit")])
        else:
            permission.set_options(PERMISSION_MODE_OPTIONS)
        permission.value = self._perm_by_target.get(target, "") or "inherit"

        if is_codex:
            label_text, placeholder, auth_placeholder = (
                "Default Codex Model",
                "gpt-6.3-astra",
                "SZ_CODEX_API_KEY",
            )
        elif is_antigravity:
            label_text, placeholder, auth_placeholder = (
                "Default App Model",
                "gemini-4-hydrogen-high",
                "GATEWAY_API_KEY",
            )
        else:
            label_text, placeholder, auth_placeholder = (
                "Default Claude Model (optional)",
                "claude-opus-5-5",
                "SZ_API_KEY",
            )
        self.query_one("#lbl-default-model", Label).update(label_text)
        self.query_one("#inp-default-model", Input).placeholder = placeholder
        self.query_one("#inp-auth-env", Input).placeholder = auth_placeholder

        panel = self.query_one("#editor-mappings", Vertical)
        if is_codex:
            panel.border_title = "Model Mapping (Codex \u2192 Provider)"
            subtitle = "Click or Enter a Codex model row"
            add_label = "+ Codex Model"
        elif is_antigravity:
            panel.border_title = "Model Mapping (Antigravity \u2192 Gateway)"
            subtitle = "Click or Enter an Antigravity model row"
            add_label = "+ Antigravity Model"
        else:
            panel.border_title = "Model Mapping (Claude \u2192 Provider)"
            subtitle = "Click or Enter row to pick"
            add_label = "+ Claude Model"
        panel.border_subtitle = subtitle
        self.query_one("#btn-pick-model", Button).label = "Pick Provider Model"
        self.query_one("#btn-add-claude-model", Button).label = add_label
        self._rebuild_mappings_table()

    def _get_antigravity_rows(self) -> list[tuple[str, str]]:
        if self._antigravity_slots is None:
            try:
                self._antigravity_slots = list_antigravity_models()
            except EngineError as exc:
                self.notify(str(exc), severity="warning")
                self._antigravity_slots = []
        return self._model_rows(self._antigravity_slots, self._custom_antigravity_models)

    def _get_codex_rows(self) -> list[tuple[str, str]]:
        if self._codex_slots is None:
            try:
                self._codex_slots = list_codex_models()
            except EngineError as exc:
                self.notify(str(exc), severity="warning")
                self._codex_slots = []
        return self._model_rows(self._codex_slots, self._custom_codex_models)

    def _model_rows(self, slots: list[tuple[str, str]], custom: list[str]) -> list[tuple[str, str]]:
        rows = dict(slots)
        for model_id in [*self._overrides, *custom]:
            rows.setdefault(model_id, f"{model_id} (custom)")
        return list(rows.items())

    def _get_mapping_slots(self) -> list[ClaudeModelSlot]:
        slots = get_claude_model_rows(
            self._overrides,
            self._claude_default_model,
            self._extra_slots,
        )
        known_ids = {s.id for s in slots}
        for custom_id in self._custom_claude_models:
            if custom_id not in known_ids:
                slots.append(ClaudeModelSlot(id=custom_id, label=custom_id, alias=None))
                known_ids.add(custom_id)
        return slots

    def _rebuild_mappings_table(self, select_model_id: str | None = None) -> None:
        table = self.query_one("#tbl-mappings", DataTable)
        prev_row = table.cursor_row if table.row_count > 0 else 0

        table.clear(columns=True)
        self._row_model_ids = []
        target_row: int | None = None

        if self._is_antigravity_target():
            table.add_columns("Antigravity Model", "Gateway Model")
            rows = self._get_antigravity_rows()
            if not rows:
                table.add_row(
                    Text("No Antigravity models found \u2014 use + Antigravity Model", style="#64748B"),
                    Text("—", style="#475569"),
                    key="__empty__",
                )
            for idx, (slug, name) in enumerate(rows):
                mapped = self._overrides.get(slug, "")
                target_cell = (
                    Text(mapped, style="#A78BFA")
                    if mapped
                    else Text("— (not mapped)", style="#475569")
                )
                table.add_row(Text(name, style="#E6EAF2"), target_cell, key=slug)
                self._row_model_ids.append(slug)
                if select_model_id is not None and slug == select_model_id:
                    target_row = idx
        elif self._is_codex_target():
            table.add_columns("Codex Model", "Provider Model")
            rows = self._get_codex_rows()
            if not rows:
                table.add_row(
                    Text("No Codex models found \u2014 use + Codex Model", style="#64748B"),
                    Text("—", style="#475569"),
                    key="__empty__",
                )
            for idx, (slug, name) in enumerate(rows):
                mapped = self._overrides.get(slug, "")
                target_cell = (
                    Text(mapped, style="#A78BFA")
                    if mapped
                    else Text("— (not mapped)", style="#475569")
                )
                table.add_row(Text(name, style="#E6EAF2"), target_cell, key=slug)
                self._row_model_ids.append(slug)
                if select_model_id is not None and slug == select_model_id:
                    target_row = idx
        else:
            table.add_columns("Claude Model", "Alias", "Provider Model")
            for idx, slot in enumerate(self._get_mapping_slots()):
                replacement = self._overrides.get(slot.id, "")
                alias_cell = Text(slot.alias or "—", style="#64748B")
                target_cell = (
                    Text(replacement, style="#A78BFA")
                    if replacement
                    else Text("— (default)", style="#475569")
                )
                table.add_row(Text(slot.id, style="#E6EAF2"), alias_cell, target_cell, key=slot.id)
                self._row_model_ids.append(slot.id)
                if select_model_id is not None and slot.id == select_model_id:
                    target_row = idx

        if self._row_model_ids:
            if target_row is None:
                target_row = min(max(prev_row, 0), len(self._row_model_ids) - 1)
            table.move_cursor(row=target_row)

    def _selected_claude_model_id(self) -> str | None:
        table = self.query_one("#tbl-mappings", DataTable)
        if not self._row_model_ids or table.cursor_row is None:
            return None
        row = table.cursor_row
        if 0 <= row < len(self._row_model_ids):
            return self._row_model_ids[row]
        return None

    def _open_picker_for(self, claude_model_id: str) -> None:
        current = self._overrides.get(claude_model_id, "")

        def _on_picked(result: str | None) -> None:
            if result is None:
                return
            if result == "":
                self._overrides.pop(claude_model_id, None)
            else:
                self._overrides[claude_model_id] = result
            self._rebuild_mappings_table(select_model_id=claude_model_id)

        self.app.push_screen(
            ModelPickerModal(
                claude_model_id=claude_model_id,
                cached_models=self._cached_models,
                current_value=current,
            ),
            _on_picked,
        )

    @on(DataTable.RowSelected, "#tbl-mappings")
    def _on_mapping_row_selected(self, event: DataTable.RowSelected) -> None:
        model_id = str(event.row_key.value) if event.row_key is not None else self._selected_claude_model_id()
        if not model_id or model_id == "__empty__":
            return
        self._open_picker_for(model_id)

    @on(Button.Pressed, "#btn-pick-model")
    def _on_pick_model_clicked(self) -> None:
        model_id = self._selected_claude_model_id()
        if not model_id:
            self.notify("Select a model row first.", severity="warning")
            return
        self._open_picker_for(model_id)

    @on(Button.Pressed, "#btn-clear-mapping")
    def _on_clear_mapping_clicked(self) -> None:
        model_id = self._selected_claude_model_id()
        if not model_id:
            return
        self._overrides.pop(model_id, None)
        self._rebuild_mappings_table(select_model_id=model_id)

    @on(Button.Pressed, "#btn-add-claude-model")
    def _on_add_claude_model_clicked(self) -> None:
        codex = self._is_codex_target()
        antigravity = self._is_antigravity_target()

        def _on_added(model_id: str | None) -> None:
            if not model_id:
                return
            if antigravity:
                if model_id not in self._custom_antigravity_models:
                    self._custom_antigravity_models.append(model_id)
            elif codex:
                if model_id not in self._custom_codex_models:
                    self._custom_codex_models.append(model_id)
            elif model_id not in self._custom_claude_models:
                self._custom_claude_models.append(model_id)
            self._rebuild_mappings_table(select_model_id=model_id)

        if antigravity:
            modal = AddClaudeModelModal(
                title="Add Antigravity Model ID",
                placeholder="e.g. gemini-4-neon-high",
                noun="Antigravity model",
            )
        elif codex:
            modal = AddClaudeModelModal(
                title="Add Codex Model ID",
                placeholder="e.g. gpt-5.5",
                noun="Codex model",
            )
        elif antigravity:
            modal = AddClaudeModelModal(
                title="Add Antigravity Model ID",
                placeholder="e.g. gemini-4-metal",
                noun="Antigravity model",
            )
        else:
            modal = AddClaudeModelModal()
        self.app.push_screen(modal, _on_added)

    @on(Button.Pressed, "#btn-fetch-models")
    def _on_fetch_models_clicked(self) -> None:
        self._do_fetch_models()

    @work(exclusive=True)
    async def _do_fetch_models(self) -> None:
        status_lbl = self.query_one("#lbl-fetch-status", Static)
        try:
            base_url = validate_base_url(self.query_one("#inp-url", Input).value)
            raw_env = self.query_one("#inp-auth-env", Input).value.strip()
            typed_key = self.query_one("#inp-api-key", Input).value.strip()
            if raw_env:
                auth_env = validate_env_var_name(raw_env)
            elif typed_key:
                auth_env = default_env_name(self.query_one("#inp-id", Input).value)
            else:
                raise ConfigError("Enter an env var name or paste an API key.")
            auth_mode = str(self.query_one("#sel-auth-mode", Select).value)
            models_ep = self.query_one("#inp-models-ep", Input).value.strip() or "/v1/models"
        except ConfigError as exc:
            status_lbl.update(f"Validation error: {exc}")
            return

        status_lbl.update("Fetching models...")
        try:
            if self._is_antigravity_target() and self.query_one("#sel-wire-protocol", Select).value == "genai":
                token = typed_key or resolve_env_var(auth_env) or ""
                result = await fetch_gemini_models_async(base_url, token)
            else:
                result = await self._fetch_fn(
                    base_url=base_url,
                    auth_mode=auth_mode,
                    auth_env=auth_env,
                    models_endpoint=models_ep,
                    token=typed_key or None,
                )
        except (FetchError, ConfigError) as exc:
            status_lbl.update(f"Fetch failed: {exc}")
            return
        except Exception as exc:  # pragma: no cover - unexpected provider payloads
            self.log.exception("Unexpected error while fetching models")
            status_lbl.update(f"Fetch failed ({type(exc).__name__}): {exc}")
            return

        self._cached_models = list(result.models)
        status_lbl.update(f"Fetched {len(result.models)} models from {result.endpoint_used}")


    @on(Button.Pressed, "#btn-save")
    def _on_save_clicked(self) -> None:
        err_lbl = self.query_one("#lbl-editor-error", Static)
        err_lbl.update("")
        try:
            pid = validate_provider_id(self.query_one("#inp-id", Input).value)
            display_name = self.query_one("#inp-name", Input).value.strip() or pid
            base_url = validate_base_url(self.query_one("#inp-url", Input).value)
            auth_mode = str(self.query_one("#sel-auth-mode", Select).value)
            if auth_mode not in AUTH_MODES:
                raise ConfigError(f"Unsupported auth mode: {auth_mode}")
            raw_env = self.query_one("#inp-auth-env", Input).value.strip()
            api_key = self.query_one("#inp-api-key", Input).value.strip()
            if raw_env:
                auth_env = validate_env_var_name(raw_env)
            elif api_key:
                auth_env = default_env_name(pid)
            else:
                raise ConfigError("Enter an env var name or paste an API key.")
            models_ep = self.query_one("#inp-models-ep", Input).value.strip() or "/v1/models"
            target = str(self.query_one("#sel-target", Select).value)
            wire_protocol = str(self.query_one("#sel-wire-protocol", Select).value)
            gateway_headers = self.query_one("#inp-gateway-headers", Input).value.strip()
            default_model = self.query_one("#inp-default-model", Input).value.strip()
            selected_mode = str(self.query_one("#sel-permission-mode", Select).value)
            permission_mode = "" if selected_mode == "inherit" else selected_mode
            if target == "antigravity":
                permission_mode = ""
            if target in ("codex", "antigravity") and not default_model:
                raise ConfigError(
                    f"{target.title()} providers need a default model (the provider model id)."
                )
            clean_overrides = {
                k.strip(): v.strip()
                for k, v in self._overrides.items()
                if k.strip() and v.strip()
            }
            provider = ProviderConfig(
                id=pid,
                display_name=display_name,
                base_url=base_url,
                auth_mode=auth_mode,
                auth_env=auth_env,
                models_endpoint=models_ep,
                default_model=default_model,
                target=target,
                wire_protocol=wire_protocol,
                gateway_headers=gateway_headers,
                permission_mode=permission_mode,
                model_overrides=clean_overrides,
                cached_models=list(self._cached_models),
            )
        except ConfigError as exc:
            err_lbl.update(str(exc))
            self.notify(str(exc), severity="error")
            return

        self.dismiss(ProviderDraft(provider, api_key))

    @on(Button.Pressed, "#btn-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
