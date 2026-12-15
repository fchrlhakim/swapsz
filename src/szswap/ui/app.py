from __future__ import annotations


from pathlib import Path
from rich.markup import escape
from rich.text import Text
from szswap.ui.accounts import AccountsScreen
from szswap.claudecode.catalog import get_claude_model_rows
from szswap.claudecode.hotswap import apply_hotswap, restore_anthropic
from szswap.claudecode.settings import RuntimeStatus, get_status
from szswap.config import (
    AppConfig,
    ConfigError,
    ProviderConfig,
    check_env_status,
    delete_secret,
    load_config,
    load_secrets,
    resolve_env_var,
    save_config,
    save_secret,
)
from szswap.fetcher import FetchError, fetch_gemini_models_async, fetch_models_async
from szswap.ui.dashboard import ProviderListItem, provider_details
from szswap.ui.home import HomeScreen
from szswap.ui.sessions import SessionsScreen
from szswap.runtime import EngineError
from szswap.ui.confirm import ConfirmDeleteModal, ConfirmHotSwapModal, ConfirmReplaceProviderModal
from szswap.ui.editor import ProviderDraft, ProviderEditorScreen
from szswap.ui.models import ModelPickerModal
from szswap.ui.theme import FetchFn, LaunchRequest, SHARED_WIDGET_CSS, SZSWAP_THEME, _step_focus
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Button, DataTable, Footer, ListView, Static


class SzSwapApp(App[LaunchRequest | None]):
    """Application navigation and provider dashboard."""

    TITLE = "szSwap"
    SUB_TITLE = "Providers & accounts for Claude Code, Codex, Antigravity"

    BINDINGS = [
        Binding("n", "add_provider", "Add"),
        Binding("e", "edit_provider", "Edit"),
        Binding("f", "fetch_models", "Fetch"),
        Binding("r", "run_isolated", "Launch"),
        Binding("u", "toggle_hotswap", "Hot-Swap"),
        Binding("a", "accounts", "Accounts"),
        Binding("s", "sessions", "Sessions"),
        Binding("x", "delete_provider", "Delete"),
        Binding("escape", "home", "Menu"),
        Binding("q", "quit", "Quit"),
    ]

    CSS = SHARED_WIDGET_CSS + """
    #top-bar {
        height: 2;
        padding: 0 2;
        background: #121620;
        border-bottom: solid #222838;
        align: left middle;
    }
    #brand-badge {
        width: auto;
        margin-right: 2;
    }
    #lbl-mode-status {
        width: 1fr;
    }
    #lbl-claude-account {
        width: auto;
        text-align: right;
    }
    #main-panes {
        height: 1fr;
        padding: 1 2 0 2;
    }
    #left-pane {
        width: 42;
        min-width: 34;
        max-width: 48;
        border: round #2A3245;
        border-title-color: #94A3B8;
        border-title-style: bold;
        border-subtitle-color: #64748B;
        background: $surface;
        padding: 0 1;
    }
    #left-pane:focus-within {
        border: round $primary;
        border-title-color: $primary;
    }
    #provider-list {
        height: 1fr;
        background: transparent;
        border: none;
        padding: 0;
    }
    #provider-list:focus {
        background-tint: transparent;
    }
    #right-pane {
        width: 1fr;
        margin-left: 1;
    }
    #details-panel {
        height: auto;
        border: round #2A3245;
        border-title-color: #94A3B8;
        border-title-style: bold;
        border-subtitle-color: #64748B;
        background: $surface;
        padding: 0 2;
    }
    #lbl-provider-details {
        height: auto;
    }
    #overrides-panel {
        height: 1fr;
        margin-top: 1;
        border: round #2A3245;
        border-title-color: #94A3B8;
        border-title-style: bold;
        border-subtitle-color: #64748B;
        background: $surface;
        padding: 0 1;
    }
    #overrides-panel:focus-within {
        border: round $primary;
        border-title-color: $primary;
    }
    #tbl-detail-overrides {
        height: 1fr;
    }
    #lbl-overrides-empty {
        height: 1fr;
        content-align: center middle;
        color: #64748B;
        display: none;
    }
    #action-bar {
        height: 3;
        padding: 1 2;
        align: left middle;
    }
    #action-bar Button {
        margin-right: 1;
    }
    #action-spacer {
        width: 1fr;
    }
    #btn-delete {
        margin-right: 0;
    }
    Footer {
        background: #11151E;
    }
    """

    def __init__(
        self,
        *,
        fetch_fn: FetchFn | None = None,
        config_path: Path | None = None,
        claude_dir: Path | None = None,
        launch_cwd: Path | None = None,
        initial_mode: str = "home",
    ) -> None:
        super().__init__()
        if initial_mode not in ("home", "providers", "accounts", "sessions"):
            raise ValueError("initial_mode must be home, providers, accounts or sessions.")
        self.register_theme(SZSWAP_THEME)
        self.theme = "szswap"
        self._fetch_fn: FetchFn = fetch_fn or fetch_models_async
        self._config_path = config_path
        self._claude_dir = claude_dir
        self._launch_cwd = launch_cwd
        self._initial_mode = initial_mode
        self.cfg: AppConfig = load_config(path=config_path)
        self.selected_provider_id: str | None = None
        self._last_status: RuntimeStatus | None = None
        self._last_pane: str = "left"
        self._detail_override_keys: list[str] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Static("[bold #60A5FA]szSwap[/] [#334155]│[/]", id="brand-badge", markup=True)
            yield Static("", id="lbl-mode-status", markup=True)
            yield Static("", id="lbl-claude-account", markup=True)
        with Horizontal(id="main-panes"):
            with Vertical(id="left-pane"):
                yield ListView(id="provider-list")
            with Vertical(id="right-pane"):
                with Vertical(id="details-panel"):
                    yield Static("", id="lbl-provider-details", markup=True)
                with Vertical(id="overrides-panel"):
                    yield DataTable(id="tbl-detail-overrides", zebra_stripes=True)
                    yield Static(
                        "No model overrides configured — press 'e' or click Edit / Map to add.",
                        id="lbl-overrides-empty",
                        markup=False,
                    )
        with Horizontal(id="action-bar"):
            yield Button("+ New", id="btn-add", variant="primary", classes="chip", compact=True)
            yield Button("Edit", id="btn-edit", classes="chip", compact=True)
            yield Button("Fetch", id="btn-fetch", classes="chip", compact=True)
            yield Button("▶ Launch", id="btn-run", variant="success", classes="chip", compact=True)
            yield Button("Hot-Swap: OFF", id="btn-hotswap", variant="default", classes="chip", compact=True)
            yield Button("Accounts", id="btn-accounts", classes="chip", compact=True)
            yield Static("", id="action-spacer")
            yield Button("Delete", id="btn-delete", variant="error", classes="chip", compact=True)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#left-pane", Vertical).border_title = "Providers"
        self.query_one("#details-panel", Vertical).border_title = "Provider Details"
        overrides_panel = self.query_one("#overrides-panel", Vertical)
        overrides_panel.border_title = "Model Overrides"
        overrides_panel.border_subtitle = "Click or Enter row to quick-map"

        detail_tbl = self.query_one("#tbl-detail-overrides", DataTable)
        detail_tbl.cursor_type = "row"
        detail_tbl.add_columns("Source Model", "Provider Model")
        self._refresh_all()
        self.query_one("#provider-list", ListView).focus()

        if self._initial_mode == "home":
            self.show_home()
        elif self._initial_mode == "sessions":
            self.push_screen(SessionsScreen(), lambda _: self._refresh_all())
        elif self._initial_mode == "accounts":
            self.push_screen(AccountsScreen(), lambda _result: self._refresh_all())

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # Keep dashboard bindings out of forms, account actions and search.
        if len(self.screen_stack) > 1 and action in {
            "add_provider", "edit_provider", "fetch_models", "run_isolated",
            "toggle_hotswap", "accounts", "sessions", "delete_provider", "home",
        }:
            return False
        return super().check_action(action, parameters)

    def action_sessions(self) -> None:
        self.push_screen(SessionsScreen(), lambda _: self._refresh_all())

    def action_home(self) -> None:
        self.show_home()

    def show_home(self) -> None:
        self._refresh_status_banner()
        self.push_screen(
            HomeScreen(self.cfg, self._claude_dir),
            lambda _result: self._refresh_all(),
        )

    def _action_buttons(self) -> list[Widget]:
        return list(self.query("#action-bar Button"))

    def on_key(self, event: events.Key) -> None:
        # Only intercept arrow navigation on the main dashboard screen.
        if len(self.screen_stack) > 1:
            return

        focused = self.focused
        lv = self.query_one("#provider-list", ListView)
        tbl = self.query_one("#tbl-detail-overrides", DataTable)
        btns = self._action_buttons()

        if focused is lv:
            self._last_pane = "left"
            if event.key == "right":
                if tbl.display and tbl.row_count > 0:
                    tbl.focus()
                else:
                    btns[0].focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "down":
                count = len(lv.children)
                if count == 0 or (lv.index is not None and lv.index >= count - 1):
                    btns[0].focus()
                    event.stop()
                    event.prevent_default()
                    return
            if event.key == "enter" and self._get_selected_provider() is not None:
                self.action_edit_provider()
                event.stop()
                event.prevent_default()
                return
            return

        if focused is tbl:
            self._last_pane = "right"
            if event.key == "left":
                lv.focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "right":
                self.query_one("#btn-edit", Button).focus()
                event.stop()
                event.prevent_default()
                return
            if event.key == "down":
                if tbl.row_count == 0 or (tbl.cursor_row is not None and tbl.cursor_row >= tbl.row_count - 1):
                    self.query_one("#btn-edit", Button).focus()
                    event.stop()
                    event.prevent_default()
                    return
            return

        if focused in btns:
            if event.key == "left":
                _step_focus(btns, focused, -1, wrap=True)
                event.stop()
                event.prevent_default()
                return
            if event.key == "right":
                _step_focus(btns, focused, 1, wrap=True)
                event.stop()
                event.prevent_default()
                return
            if event.key == "up":
                if self._last_pane == "right" and tbl.display and tbl.row_count > 0:
                    tbl.focus()
                else:
                    lv.focus()
                event.stop()
                event.prevent_default()
                return

    def on_click(self, event: events.Click) -> None:
        if len(self.screen_stack) > 1:
            return
        # Double-clicking a provider item opens the editor directly.
        if event.chain == 2 and event.widget is not None:
            widget: Widget | None = event.widget
            while widget is not None:
                if isinstance(widget, ProviderListItem):
                    self.selected_provider_id = widget.provider_id
                    self.action_edit_provider()
                    return
                widget = widget.parent if isinstance(widget.parent, Widget) else None

    def _get_selected_provider(self) -> ProviderConfig | None:
        if self.selected_provider_id and self.selected_provider_id in self.cfg.providers:
            return self.cfg.providers[self.selected_provider_id]
        return None

    def _refresh_status_banner(self) -> None:
        status = get_status(self.cfg, claude_dir=self._claude_dir)
        self._last_status = status

        tel_text = "nonessential=OFF" if status.nonessential_disabled else "nonessential=default"
        tel_color = "#4ADE80" if status.nonessential_disabled else "#64748B"

        if status.mode == "anthropic":
            mode_markup = (
                "[#4ADE80]●[/] [bold #E6EAF2]Hot-Swap: OFF[/] "
                "[#94A3B8](Anthropic Direct)[/]"
            )
        else:
            pid_label = escape(status.matched_provider_id or "custom")
            url_label = escape(status.base_url or "")
            mode_markup = (
                f"[#FBBF24]●[/] [bold #FBBF24]Hot-Swap: ON[/] "
                f"[#E6EAF2]— {pid_label}[/] [#38BDF8]({url_label})[/]"
            )

        account_email = escape(status.account_email or "not detected")
        self.query_one("#lbl-mode-status", Static).update(mode_markup)
        self.query_one("#lbl-claude-account", Static).update(
            f"[#64748B]Account[/] [#CBD5E1]{account_email}[/]  "
            f"[#334155]│[/]  [{tel_color}]{tel_text}[/]"
        )
        self._refresh_hotswap_button()

    def _refresh_hotswap_button(self) -> None:
        btn = self.query_one("#btn-hotswap", Button)
        status = self._last_status
        if status is None or status.mode == "anthropic":
            btn.label = "Hot-Swap: OFF"
            btn.variant = "default"
            return
        active_id = status.matched_provider_id or "custom"
        btn.label = f"Hot-Swap: ON ({active_id})"
        btn.variant = "warning"

    def _refresh_provider_list(self) -> None:
        lv = self.query_one("#provider-list", ListView)
        lv.clear()
        provider_ids = sorted(self.cfg.providers.keys())
        active_id = (
            self._last_status.matched_provider_id
            if (self._last_status and self._last_status.mode != "anthropic")
            else None
        )

        if self.selected_provider_id not in self.cfg.providers:
            if self.cfg.default_provider in self.cfg.providers:
                self.selected_provider_id = self.cfg.default_provider
            elif provider_ids:
                self.selected_provider_id = provider_ids[0]
            else:
                self.selected_provider_id = None

        selected_idx: int | None = None
        for idx, pid in enumerate(provider_ids):
            lv.append(
                ProviderListItem(
                    self.cfg.providers[pid],
                    is_hotswap_active=(pid == active_id),
                )
            )
            if pid == self.selected_provider_id:
                selected_idx = idx

        count = len(provider_ids)
        self.query_one("#left-pane", Vertical).border_subtitle = (
            f"{count} configured" if count else "empty"
        )

        if selected_idx is not None:
            lv.index = selected_idx

    def _refresh_provider_details(self, select_model_id: str | None = None) -> None:
        details_panel = self.query_one("#details-panel", Vertical)
        details_lbl = self.query_one("#lbl-provider-details", Static)
        detail_tbl = self.query_one("#tbl-detail-overrides", DataTable)
        empty_lbl = self.query_one("#lbl-overrides-empty", Static)
        overrides_panel = self.query_one("#overrides-panel", Vertical)

        prev_row = detail_tbl.cursor_row if detail_tbl.row_count > 0 else 0
        detail_tbl.clear(columns=False)
        self._detail_override_keys = []

        provider = self._get_selected_provider()
        if provider is None:
            empty_lbl.update("Select a provider to see mappings.")
            details_panel.border_subtitle = ""
            details_lbl.update(
                "[#94A3B8]No provider selected.[/]\n"
                "[#64748B]Press 'n' or click + New to configure a gateway.[/]"
            )
            detail_tbl.display = False
            empty_lbl.display = True
            overrides_panel.border_subtitle = ""
            return

        details_panel.border_subtitle, details = provider_details(provider)
        details_lbl.update(details)
        if provider.target == "claude":
            default = self._last_status.claude_default_model if self._last_status else None
            slots = get_claude_model_rows(provider.model_overrides, default, self.cfg.claude_model_slots)
            model_ids = [slot.id for slot in slots]
        else:
            model_ids = list(provider.model_overrides)
        if not model_ids:
            detail_tbl.display = False
            empty_lbl.display = True
            empty_lbl.update("No mappings yet. Edit this provider to choose models.")
            overrides_panel.border_subtitle = ""
            return
        mapped_count = sum(bool(provider.model_overrides.get(key)) for key in model_ids)
        detail_tbl.display = True
        empty_lbl.display = False
        overrides_panel.border_subtitle = (
            f"{mapped_count}/{len(model_ids)} mapped · Click / Enter to quick-map"
        )
        target_row: int | None = None
        for idx, model_id in enumerate(model_ids):
            target_model = provider.model_overrides.get(model_id, "")
            target_cell = (
                Text(target_model, style="#A78BFA")
                if target_model
                else Text("— (default)", style="#475569")
            )
            detail_tbl.add_row(
                Text(model_id, style="#E6EAF2"),
                target_cell,
                key=model_id,
            )
            self._detail_override_keys.append(model_id)
            if select_model_id is not None and model_id == select_model_id:
                target_row = idx

        if self._detail_override_keys:
            if target_row is None:
                target_row = min(max(prev_row, 0), len(self._detail_override_keys) - 1)
            detail_tbl.move_cursor(row=target_row)

    def _refresh_all(self) -> None:
        self._refresh_status_banner()
        self._refresh_provider_list()
        self._refresh_provider_details()

    @on(ListView.Highlighted, "#provider-list")
    @on(ListView.Selected, "#provider-list")
    def _on_provider_list_change(self, event: ListView.Highlighted | ListView.Selected) -> None:
        item = event.item
        if isinstance(item, ProviderListItem):
            self.selected_provider_id = item.provider_id
            self._refresh_provider_details()
            self._refresh_hotswap_button()

    @on(DataTable.RowSelected, "#tbl-detail-overrides")
    def _on_detail_override_selected(self, event: DataTable.RowSelected) -> None:
        """Quick-map a Claude model override directly from the dashboard."""
        provider = self._get_selected_provider()
        if provider is None:
            return
        claude_model = (
            str(event.row_key.value)
            if event.row_key is not None
            else (
                self._detail_override_keys[event.cursor_row]
                if 0 <= event.cursor_row < len(self._detail_override_keys)
                else None
            )
        )
        if not claude_model:
            return
        current = provider.model_overrides.get(claude_model, "")

        def _on_quick_picked(result: str | None) -> None:
            if result is None:
                return
            if result == "":
                provider.model_overrides.pop(claude_model, None)
            else:
                provider.model_overrides[claude_model] = result
            if not self._safe_save_config():
                self._refresh_all()
                return
            self._refresh_provider_list()
            self._refresh_provider_details(select_model_id=claude_model)
            self.notify(
                f"Updated {claude_model} → {result or '(cleared)'}."
            )

        self.push_screen(
            ModelPickerModal(
                claude_model_id=claude_model,
                cached_models=provider.cached_models,
                current_value=current,
            ),
            _on_quick_picked,
        )

    def _safe_save_config(self) -> bool:
        """Persist config, reporting failures instead of crashing the TUI."""
        try:
            save_config(self.cfg, path=self._config_path)
            return True
        except (ConfigError, OSError) as exc:
            self.notify(f"Failed to save config: {exc}", severity="error")
            self.cfg = load_config(path=self._config_path)
            return False

    def _persist_provider(self, draft: ProviderDraft) -> None:
        provider = draft.provider
        previous = self.cfg.providers.get(provider.id)
        try:
            secrets = load_secrets()
            old_key = secrets.get(provider.auth_env)
            key = draft.key
            if not key and previous and previous.auth_env != provider.auth_env and not old_key:
                key = secrets.get(previous.auth_env, "")
            if key and key != old_key:
                save_secret(provider.auth_env, key)
        except (ConfigError, OSError) as exc:
            self.notify(f"Could not save API key: {exc}", severity="error")
            return
        self.cfg.providers[provider.id] = provider
        if not self.cfg.default_provider:
            self.cfg.default_provider = provider.id
        if not self._safe_save_config():
            if key and key != old_key:
                try:
                    if old_key is None:
                        delete_secret(provider.auth_env)
                    else:
                        save_secret(provider.auth_env, old_key)
                except (ConfigError, OSError) as exc:
                    self.notify(f"Could not restore previous key: {exc}", severity="error")
            self._refresh_all()
            return
        if (
            previous is not None
            and previous.auth_env
            and previous.auth_env != provider.auth_env
            and not any(
                p.auth_env == previous.auth_env for p in self.cfg.providers.values()
            )
        ):
            delete_secret(previous.auth_env)
        self.selected_provider_id = provider.id
        self._refresh_all()
        self.notify(f"Saved provider '{provider.id}'.")

    def _on_provider_saved(self, draft: ProviderDraft | None) -> None:
        if draft is not None:
            self._persist_provider(draft)

    def _on_provider_added(self, draft: ProviderDraft | None) -> None:
        if draft is None:
            return
        if draft.provider.id not in self.cfg.providers:
            self._persist_provider(draft)
            return

        def _on_replace_confirmed(confirmed: bool) -> None:
            if confirmed:
                self._persist_provider(draft)

        self.push_screen(ConfirmReplaceProviderModal(draft.provider), _on_replace_confirmed)

    @on(Button.Pressed, "#btn-add")
    def action_add_provider(self) -> None:
        claude_default = self._last_status.claude_default_model if self._last_status else None
        self.push_screen(
            ProviderEditorScreen(
                existing=None,
                claude_default_model=claude_default,
                fetch_fn=self._fetch_fn,
                extra_slots=self.cfg.claude_model_slots,
            ),
            self._on_provider_added,
        )

    @on(Button.Pressed, "#btn-edit")
    def action_edit_provider(self) -> None:
        provider = self._get_selected_provider()
        if provider is None:
            self.notify("Select a provider to edit.", severity="warning")
            return
        claude_default = self._last_status.claude_default_model if self._last_status else None
        self.push_screen(
            ProviderEditorScreen(
                existing=provider,
                claude_default_model=claude_default,
                fetch_fn=self._fetch_fn,
                extra_slots=self.cfg.claude_model_slots,
            ),
            self._on_provider_saved,
        )

    @on(Button.Pressed, "#btn-fetch")
    def action_fetch_models(self) -> None:
        provider = self._get_selected_provider()
        if provider is None:
            self.notify("Select a provider to fetch models.", severity="warning")
            return
        self._fetch_selected_provider(provider)

    @work(exclusive=True)
    async def _fetch_selected_provider(self, provider: ProviderConfig) -> None:
        try:
            if provider.target == "antigravity" and provider.wire_protocol == "genai":
                token = resolve_env_var(provider.auth_env) or ""
                result = await fetch_gemini_models_async(provider.base_url, token)
            else:
                result = await self._fetch_fn(
                    base_url=provider.base_url,
                    auth_mode=provider.auth_mode,
                    auth_env=provider.auth_env,
                    models_endpoint=provider.models_endpoint,
                )
        except (FetchError, ConfigError) as exc:
            self.notify(f"Fetch failed for '{provider.id}': {exc}", severity="error")
            return
        except Exception as exc:  # pragma: no cover - unexpected provider payloads
            self.log.exception("Unexpected error while fetching models")
            self.notify(
                f"Fetch failed for '{provider.id}' ({type(exc).__name__}): {exc}",
                severity="error",
            )
            return

        provider.cached_models = list(result.models)
        if not self._safe_save_config():
            return
        self._refresh_provider_list()
        self._refresh_provider_details()
        self.notify(f"Fetched {len(result.models)} models from {result.endpoint_used}.")

    @on(Button.Pressed, "#btn-run")
    def action_run_isolated(self) -> None:
        provider = self._get_selected_provider()
        if provider is None:
            self.notify("Select a provider to run.", severity="warning")
            return
        is_set, _ = check_env_status(provider.auth_env)
        if not is_set:
            self.notify(
                f"Cannot launch '{provider.id}': env var '{provider.auth_env}' is not set.",
                severity="error",
            )
            return
        self.exit(LaunchRequest(provider_id=provider.id, cwd=self._launch_cwd))

    @on(Button.Pressed, "#btn-hotswap")
    def action_toggle_hotswap(self) -> None:
        status = self._last_status or get_status(self.cfg, claude_dir=self._claude_dir)
        provider = self._get_selected_provider()

        # If Hot-Swap is already ON for the selected provider (or no different provider selected), toggle OFF.
        if status.mode != "anthropic":
            active_id = status.matched_provider_id or "custom"
            if provider is None or provider.id == active_id:
                self._disable_hotswap()
                return
            is_set, _ = check_env_status(provider.auth_env)
            if not is_set:
                self.notify(
                    f"Cannot switch Hot-Swap to '{provider.id}': env var '{provider.auth_env}' is not set.",
                    severity="error",
                )
                return

            def _on_switch_choice(choice: str | None) -> None:
                if choice == "off":
                    self._disable_hotswap()
                elif choice == "apply":
                    self._enable_hotswap(provider)

            self.push_screen(
                ConfirmHotSwapModal(provider, active_provider_id=active_id),
                _on_switch_choice,
            )
            return

        # Hot-Swap is currently OFF -> enable for selected provider.
        if provider is None:
            self.notify("Select a provider to enable Hot-Swap.", severity="warning")
            return
        is_set, _ = check_env_status(provider.auth_env)
        if not is_set:
            self.notify(
                f"Cannot enable Hot-Swap for '{provider.id}': env var '{provider.auth_env}' is not set.",
                severity="error",
            )
            return

        def _on_enable_choice(choice: str | None) -> None:
            if choice == "apply":
                self._enable_hotswap(provider)

        self.push_screen(ConfirmHotSwapModal(provider), _on_enable_choice)

    def _enable_hotswap(self, provider: ProviderConfig) -> None:
        try:
            apply_hotswap(provider, claude_dir=self._claude_dir)
        except (EngineError, ConfigError, OSError) as exc:
            self.notify(f"Hot-Swap failed: {exc}", severity="error")
            return
        self._refresh_all()
        self.notify(f"Hot-Swap ON: '{provider.id}'.")

    def _disable_hotswap(self) -> None:
        try:
            restore_anthropic(claude_dir=self._claude_dir)
        except (EngineError, OSError) as exc:
            self.notify(f"Failed to turn Hot-Swap off: {exc}", severity="error")
            return
        self._refresh_all()
        self.notify("Hot-Swap OFF (Anthropic Direct).")

    @on(Button.Pressed, "#btn-accounts")
    def action_accounts(self) -> None:
        self.push_screen(AccountsScreen(), lambda _result: self._refresh_all())

    @on(Button.Pressed, "#btn-delete")
    def action_delete_provider(self) -> None:
        provider = self._get_selected_provider()
        if provider is None:
            self.notify("Select a provider to delete.", severity="warning")
            return

        def _on_confirmed(confirmed: bool) -> None:
            if not confirmed:
                return
            self.cfg.providers.pop(provider.id, None)
            if self.cfg.default_provider == provider.id:
                self.cfg.default_provider = ""
            if not self._safe_save_config():
                self._refresh_all()
                return
            if provider.auth_env and not any(
                p.auth_env == provider.auth_env for p in self.cfg.providers.values()
            ):
                delete_secret(provider.auth_env)
            self.selected_provider_id = None
            self._refresh_all()
            self.notify(f"Deleted provider '{provider.id}'.")

        self.push_screen(ConfirmDeleteModal(provider), _on_confirmed)
