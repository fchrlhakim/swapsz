from __future__ import annotations


from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from szswap.fetcher import FetchResult
from textual.theme import Theme
from textual.widget import Widget


FetchFn = Callable[..., Awaitable[FetchResult]]


SZSWAP_THEME = Theme(
    name="szswap",
    primary="#60A5FA",
    secondary="#38BDF8",
    accent="#A78BFA",
    success="#4ADE80",
    warning="#FBBF24",
    error="#F87171",
    foreground="#E6EAF2",
    background="#0E1117",
    surface="#151923",
    panel="#222838",
    dark=True,
    variables={
        "border": "#2A3245",
        "border-blurred": "#222838",
        "block-cursor-background": "#263B5E",
        "block-cursor-foreground": "#F8FAFC",
        "block-cursor-blurred-background": "#1D2638",
        "block-cursor-blurred-foreground": "#E6EAF2",
        "block-hover-background": "#1B2334",
        "scrollbar": "#2E374D",
        "scrollbar-hover": "#4B5878",
        "scrollbar-active": "#60A5FA",
        "scrollbar-background": "#11151E",
        "footer-background": "#11151E",
        "footer-key-foreground": "#60A5FA",
        "footer-description-foreground": "#94A3B8",
        "input-cursor-background": "#60A5FA",
        "input-cursor-foreground": "#0E1117",
        "input-selection-background": "#60A5FA 30%",
    },
)


SHARED_WIDGET_CSS = """
Screen {
    background: $background;
    color: $foreground;
}

Input {
    background: #11151E;
    border: round #2A3245;
    color: $foreground;
    height: 3;
    padding: 0 1;
}
Input:hover {
    border: round #3E4A66;
}
Input:focus {
    border: round $primary;
    background: #131926;
}
Input:disabled {
    opacity: 0.55;
}

Select {
    height: auto;
}
Select > SelectCurrent {
    background: #11151E;
    border: round #2A3245;
    padding: 0 1;
}
Select:focus > SelectCurrent {
    border: round $primary;
}

DataTable {
    background: $surface;
    color: $foreground;
    scrollbar-size: 1 1;
}
DataTable > .datatable--header {
    background: #1B2130;
    color: #94A3B8;
    text-style: bold;
}
DataTable > .datatable--odd-row {
    background: #171C28;
}
DataTable > .datatable--even-row {
    background: $surface;
}
DataTable > .datatable--hover {
    background: #20283B;
}
DataTable > .datatable--cursor {
    background: #233350;
    color: #F8FAFC;
    text-style: bold;
}
DataTable:focus > .datatable--cursor {
    background: #2B4570;
    color: #FFFFFF;
    text-style: bold;
}

Button.chip {
    min-width: 8;
    height: 1;
    padding: 0 2;
    border: none;
    background: #1D2332;
    color: #CBD5E1;
    text-style: none;
}
Button.chip:hover {
    background: #2A3348;
    color: #FFFFFF;
}
Button.chip:focus {
    background: #60A5FA;
    color: #0B101B;
    text-style: bold;
}
Button.chip.-primary {
    background: #1B365D;
    color: #93C5FD;
}
Button.chip.-primary:hover {
    background: #24487C;
    color: #FFFFFF;
}
Button.chip.-primary:focus {
    background: #60A5FA;
    color: #0B101B;
    text-style: bold;
}
Button.chip.-success {
    background: #143A2A;
    color: #6EE7B7;
}
Button.chip.-success:hover {
    background: #1B4E39;
    color: #FFFFFF;
}
Button.chip.-success:focus {
    background: #4ADE80;
    color: #071A11;
    text-style: bold;
}
Button.chip.-warning {
    background: #453111;
    color: #FCD34D;
}
Button.chip.-warning:hover {
    background: #5C4116;
    color: #FFFFFF;
}
Button.chip.-warning:focus {
    background: #FBBF24;
    color: #1A1204;
    text-style: bold;
}
Button.chip.-error {
    background: #2C1A20;
    color: #FCA5A5;
}
Button.chip.-error:hover {
    background: #4A222C;
    color: #FFFFFF;
}
Button.chip.-error:focus {
    background: #F87171;
    color: #1D090C;
    text-style: bold;
}
"""


def _focusable_widgets(widgets: list[Widget]) -> list[Widget]:
    return [w for w in widgets if w.display and not w.disabled and w.can_focus]


def _step_focus(widgets: list[Widget], current: Widget | None, delta: int, *, wrap: bool = True) -> bool:
    """Move focus within an ordered list of widgets; returns True if focus moved."""
    items = _focusable_widgets(widgets)
    if not items:
        return False
    if current not in items:
        target = items[0] if delta >= 0 else items[-1]
        target.focus()
        return True
    idx = items.index(current)
    next_idx = idx + delta
    if wrap:
        next_idx %= len(items)
    elif next_idx < 0 or next_idx >= len(items):
        return False
    items[next_idx].focus()
    return True


@dataclass
class LaunchRequest:
    """Returned by SzSwapApp when launching an isolated Mode A Claude session."""

    provider_id: str
    cwd: Path | None = None
