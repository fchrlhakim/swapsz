"""Per-provider permission mode: `run` flag and Hot-Swap defaultMode."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from textual.widgets import Input, Select

from swapsz.cli import _parse_run_argv
from swapsz.config import (
    AppConfig,
    ConfigError,
    ProviderConfig,
    load_config,
    save_config,
    validate_permission_mode,
)
from swapsz.claudecode.hotswap import apply_hotswap, restore_anthropic
from swapsz.claudecode.provider import build_launch_spec
from swapsz.ui.app import SwapSZApp


def _provider(**overrides: object) -> ProviderConfig:
    values: dict[str, object] = {
        "id": "seiz",
        "display_name": "Seiz",
        "base_url": "https://sg.seiz.cloud/anthropic",
        "auth_mode": "bearer",
        "auth_env": "SZ_API_KEY",
    }
    values.update(overrides)
    return ProviderConfig(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        ("inherit", ""),
        ("default", "default"),
        ("acceptEdits", "acceptEdits"),
        ("plan", "plan"),
    ],
)
def test_validate_permission_mode(raw: str, expected: str) -> None:
    assert validate_permission_mode(raw) == expected


@pytest.mark.parametrize("alias", ["none", "accept-edits", "bypass", "BYPASSPERMISSIONS", "bypass_permissions", "yolo"])
def test_validate_permission_mode_rejects_unknown(alias: str) -> None:
    with pytest.raises(ConfigError, match="Permission mode"):
        validate_permission_mode(alias)


def test_config_roundtrips_permission_mode(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg = AppConfig(
        providers={"seiz": _provider(permission_mode="bypassPermissions")}
    )
    save_config(cfg, path=cfg_path)
    loaded = load_config(path=cfg_path)
    assert loaded.providers["seiz"].permission_mode == "bypassPermissions"


def test_launch_appends_provider_permission_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cdir = tmp_path / "claude"
    cdir.mkdir()
    monkeypatch.setenv("SZ_API_KEY", "token")
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/claude" if name == "claude" else None
    )

    provider = _provider(
        default_model="claude-opus-5-5",
        permission_mode="bypassPermissions",
    )
    spec = build_launch_spec(
        provider,
        AppConfig(providers={"seiz": provider}),
        cwd=tmp_path,
        claude_dir=cdir,
        swapsz_dir=tmp_path / "swapsz",
    )
    assert spec.command == [
        "/usr/bin/claude",
        "--model",
        "claude-opus-5-5",
        "--permission-mode",
        "bypassPermissions",
    ]


def test_launch_does_not_duplicate_user_permission_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cdir = tmp_path / "claude"
    cdir.mkdir()
    monkeypatch.setenv("SZ_API_KEY", "token")
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/claude" if name == "claude" else None
    )

    provider = _provider(permission_mode="bypassPermissions")
    spec = build_launch_spec(
        provider,
        AppConfig(providers={"seiz": provider}),
        cwd=tmp_path,
        claude_args=["--permission-mode", "plan"],
        claude_dir=cdir,
        swapsz_dir=tmp_path / "swapsz",
    )
    assert spec.command.count("--permission-mode") == 1
    assert spec.command[-2:] == ["--permission-mode", "plan"]


def test_cli_forwards_permission_mode_to_claude() -> None:
    args = _parse_run_argv(["seiz", "--permission-mode", "bypassPermissions"])
    assert args.provider == "seiz"
    assert args.claude_args == ["--permission-mode", "bypassPermissions"]


def test_hotswap_sets_and_restores_default_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SZ_API_KEY", "token")
    cdir = tmp_path / "claude"
    cdir.mkdir()
    sdir = tmp_path / "swapsz"
    settings_path = cdir / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(git status)"], "defaultMode": "auto"},
            }
        ),
        encoding="utf-8",
    )

    apply_hotswap(
        _provider(permission_mode="bypassPermissions"),
        claude_dir=cdir,
        swapsz_dir=sdir,
    )
    swapped = json.loads(settings_path.read_text(encoding="utf-8"))
    assert swapped["permissions"] == {
        "allow": ["Bash(git status)"],
        "defaultMode": "bypassPermissions",
    }

    restore_anthropic(claude_dir=cdir, swapsz_dir=sdir)
    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert restored["permissions"] == {
        "allow": ["Bash(git status)"],
        "defaultMode": "auto",
    }


def test_hotswap_adds_and_removes_permissions_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SZ_API_KEY", "token")
    cdir = tmp_path / "claude"
    cdir.mkdir()
    sdir = tmp_path / "swapsz"
    settings_path = cdir / "settings.json"
    settings_path.write_text("{}", encoding="utf-8")

    apply_hotswap(
        _provider(permission_mode="bypassPermissions"),
        claude_dir=cdir,
        swapsz_dir=sdir,
    )
    swapped = json.loads(settings_path.read_text(encoding="utf-8"))
    assert swapped["permissions"] == {"defaultMode": "bypassPermissions"}

    restore_anthropic(claude_dir=cdir, swapsz_dir=sdir)
    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "permissions" not in restored


async def test_editor_saves_permission_mode(tmp_path: Path) -> None:
    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 48)) as pilot:
        await pilot.pause()
        await pilot.click("#btn-add")
        await pilot.pause()
        screen = app.screen
        screen.query_one("#inp-id", Input).value = "seiz"
        screen.query_one("#inp-name", Input).value = "Seiz"
        screen.query_one("#inp-url", Input).value = "https://sg.seiz.cloud/anthropic"
        screen.query_one("#inp-auth-env", Input).value = "SZ_API_KEY"
        screen.query_one("#sel-permission-mode", Select).value = "bypassPermissions"
        await pilot.pause()
        await pilot.click("#btn-save")
        await pilot.pause()

    assert load_config().providers["seiz"].permission_mode == "bypassPermissions"

    # Switching back to "inherit" must clear it.
    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(140, 48)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        app.screen.query_one("#sel-permission-mode", Select).value = "inherit"
        await pilot.pause()
        await pilot.click("#btn-save")
        await pilot.pause()

    assert load_config().providers["seiz"].permission_mode == ""


def test_hotswap_leaves_permissions_untouched_when_inheriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SZ_API_KEY", "token")
    cdir = tmp_path / "claude"
    cdir.mkdir()
    settings_path = cdir / "settings.json"
    original = {"permissions": {"allow": ["Read"], "defaultMode": "plan"}}
    settings_path.write_text(json.dumps(original), encoding="utf-8")

    apply_hotswap(_provider(), claude_dir=cdir, swapsz_dir=tmp_path / "swapsz")
    swapped = json.loads(settings_path.read_text(encoding="utf-8"))
    assert swapped["permissions"] == original["permissions"]


def test_inherit_does_not_keep_previous_provider_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("SZ_API_KEY", "dummy")
    path = tmp_path / "settings.json"
    path.write_text('{"permissions":{"defaultMode":"plan"}}')
    apply_hotswap(_provider(permission_mode="acceptEdits"), tmp_path, tmp_path)
    apply_hotswap(_provider(permission_mode=""), tmp_path, tmp_path)
    assert json.loads(path.read_text())["permissions"]["defaultMode"] == "plan"
