"""Provider cards and details for the dashboard."""

from rich.markup import escape
from textual.widgets import ListItem, Static

from swapsz.config import ProviderConfig, check_env_status, env_value_source


class ProviderListItem(ListItem):
    """Two-line provider card bound to a provider ID."""

    DEFAULT_CSS = """
    ProviderListItem {
        height: auto;
        padding: 1 1;
        margin: 0;
        background: transparent;
        color: $foreground;
    }
    """

    def __init__(self, provider: ProviderConfig, *, is_hotswap_active: bool = False) -> None:
        self.provider_id = provider.id
        is_set, _ = check_env_status(provider.auth_env)
        dot = "[#FBBF24]●[/]" if is_hotswap_active else "[#64748B]○[/]"
        key_badge = "[#4ADE80]KEY OK[/]" if is_set else "[#F87171]KEY MISSING[/]"
        ov_count = len(provider.model_overrides)
        cached_count = len(provider.cached_models)
        live_tag = "  [bold #FBBF24]LIVE[/]" if is_hotswap_active else ""

        target_tag = (
            "  [bold #A78BFA]codex[/]"
            if provider.target == "codex"
            else "  [bold #A78BFA]antigravity[/]"
            if provider.target == "antigravity"
            else ""
        )
        line1 = (
            f"{dot} [bold #F8FAFC]{escape(provider.id)}[/]  "
            f"[#CBD5E1]{escape(provider.display_name)}[/]{target_tag}{live_tag}"
        )
        line2 = (
            f"  {key_badge} [#64748B]·[/] "
            f"[#CBD5E1]{ov_count} mapped[/] [#64748B]·[/] "
            f"[#94A3B8]{cached_count} models[/]"
        )
        super().__init__(Static(f"{line1}\n{line2}", markup=True))


def provider_details(provider: ProviderConfig) -> tuple[str, str]:
    is_set, length = check_env_status(provider.auth_env)
    source = env_value_source(provider.auth_env) if provider.auth_env else None
    if source == "env":
        env_badge = f"[#4ADE80]● ENV SET (len={length})[/]"
    elif source == "store":
        env_badge = f"[#4ADE80]● STORED (len={length})[/]"
    elif is_set:
        env_badge = f"[#4ADE80]● SET (len={length})[/]"
    else:
        env_badge = "[#F87171]▲ NOT SET[/]"
    subtitle = "KEY OK" if is_set else "KEY MISSING"

    default_model = (
        f"[#A78BFA]{escape(provider.default_model)}[/]"
        if provider.default_model
        else "[#64748B](use app default)[/]"
    )

    details = (
        "\n".join(
            [
                f"[bold #F8FAFC]{escape(provider.display_name)}[/]  "
                f"[#64748B]({escape(provider.id)})[/]   "
                f"[#38BDF8]{escape(provider.base_url)}[/]",
                f"[#64748B]Target   [/] [#A78BFA]{escape(provider.target)}[/]"
                + ("  [#64748B]launch-only (isolated CODEX_HOME)[/]" if provider.target == "codex" else ""),
                f"[#64748B]Auth     [/] [#CBD5E1]{escape(provider.auth_mode)}[/]  "
                f"[#334155]·[/]  [#E6EAF2]{escape(provider.auth_env)}[/]  {env_badge}",
                f"[#64748B]Models   [/] [#CBD5E1]{escape(provider.models_endpoint)}[/]  "
                f"[#334155]·[/]  [#94A3B8]{len(provider.cached_models)} cached[/]",
                f"[#64748B]Default  [/] {default_model}",
                f"[#64748B]Perms    [/] "
                + (
                    f"[#A78BFA]{escape(provider.permission_mode)}[/]"
                    if provider.permission_mode
                    else "[#64748B](use app settings)[/]"
                ),
            ]
        )
    )
    return subtitle, details
