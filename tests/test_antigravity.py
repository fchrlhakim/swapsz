"""Antigravity (desktop app) provider and account switching."""

from __future__ import annotations

from swapsz.antigravity import auth as antigravity

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from swapsz import accounts, cli
from swapsz.antigravity import provider as engine
from swapsz.accounts import activate_account, capture_account, list_accounts
from swapsz.identity import AccountError
from swapsz.config import AppConfig, ConfigError, ProviderConfig, load_config, save_config
from swapsz.antigravity.provider import build_antigravity_launch_spec
from swapsz.runtime import EngineError
from swapsz.fetcher import FetchError, FetchResult, fetch_gemini_models_async

TOKEN = "gateway-key-secret"


def _provider(**overrides: object) -> ProviderConfig:
    values: dict[str, object] = {
        "id": "agw",
        "display_name": "Antigravity Gateway",
        "base_url": "https://gateway.example.com/",
        "target": "antigravity",
        "auth_mode": "bearer",
        "auth_env": "AGW_KEY",
        "default_model": "gemini-4-hydrogen-high",
        "cached_models": ["gemini-4-neon", "gemini-4-carbon"],
        "wire_protocol": "genai",
        "gateway_headers": "",
        "permission_mode": "",
    }
    values.update(overrides)
    return ProviderConfig(**values)  # type: ignore[arg-type]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.setenv("SWAPSZ_HOME", str(tmp_path / "swapsz"))
    monkeypatch.setenv("AGW_KEY", TOKEN)
    monkeypatch.setattr(engine, "antigravity_running", lambda: False)
    monkeypatch.setattr(
        antigravity, "_antigravity_app_storage_path", lambda: tmp_path / "app_storage.json"
    )
    return {"tmp": tmp_path}


def test_antigravity_is_app_only() -> None:
    assert _provider().target == "antigravity"
    with pytest.raises(ConfigError, match="no launch permission mode"):
        _provider(permission_mode="auto")
    with pytest.raises(ConfigError, match="bearer"):
        _provider(auth_mode="x-api-key")
    with pytest.raises(ConfigError, match="Wire protocol"):
        _provider(wire_protocol="grpc")


def test_config_roundtrip_and_reject_old_target(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    save_config(
        AppConfig(providers={"agw": _provider(wire_protocol="openai", gateway_headers="X-Team: dev")}),
        path=cfg_path,
    )
    loaded = load_config(path=cfg_path)
    assert loaded.providers["agw"].target == "antigravity"
    assert loaded.providers["agw"].wire_protocol == "openai"
    assert loaded.providers["agw"].gateway_headers == "X-Team: dev"

    cfg_path.write_text(
        "\n".join(
            [
                "[providers.old]",
                'id = "old"',
                'base_url = "https://gateway.example.com"',
                'auth_env = "AGW_KEY"',
                'target = "antigravity-app"',
                'default_model = "m"',
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="target"):
        load_config(path=cfg_path)


def test_app_launch_uses_gateway_env(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    fake_app = env["tmp"] / "Antigravity"
    fake_app.write_text("#!/bin/sh\nexit 0\n")
    fake_app.chmod(0o755)
    monkeypatch.setenv("SWAPSZ_ANTIGRAVITY_APP", str(fake_app))

    provider = _provider(
        wire_protocol="openai",
        gateway_headers="X-Team: dev",
        model_overrides={"tier-pro": "relay/pro"},
    )
    spec = build_antigravity_launch_spec(provider, cwd=env["tmp"])

    assert spec.command == [str(fake_app)]
    assert spec.env["AGY_LLM_GATEWAY_URL"] == "https://gateway.example.com"
    assert spec.env["AGY_LLM_GATEWAY_API_KEY"] == TOKEN
    assert spec.env["AGY_LLM_GATEWAY_WIRE_PROTOCOL"] == "openai"
    assert spec.env["AGY_LLM_GATEWAY_HEADERS"] == "X-Team: dev"
    models = spec.env["AGY_LLM_GATEWAY_MODELS"].split(",")
    assert models[0] == "gemini-4-hydrogen-high"
    assert set(models) == {
        "gemini-4-hydrogen-high",
        "gemini-4-neon",
        "gemini-4-carbon",
        "relay/pro",
    }
    assert "GEMINI_API_KEY" not in spec.env
    assert "GOOGLE_GEMINI_BASE_URL" not in spec.env
    assert spec.profile_dir.name == "agw"


def test_app_launch_refuses_while_running(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "antigravity_running", lambda: True)
    with pytest.raises(EngineError, match="already running"):
        build_antigravity_launch_spec(_provider(), cwd=env["tmp"])


def test_app_launch_requires_default_model(env: dict[str, Path]) -> None:
    with pytest.raises(EngineError, match="default model"):
        build_antigravity_launch_spec(_provider(default_model=""), cwd=env["tmp"])


def test_cli_run_dispatches_to_antigravity(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(AppConfig(providers={"agw": _provider()}))
    seen: dict[str, object] = {}

    def fake_run(provider, cwd=None, app_args=None):  # type: ignore[no-untyped-def]
        seen.update(provider=provider.id, cwd=cwd, args=app_args)
        return 0

    monkeypatch.setattr(cli, "run_antigravity_isolated", fake_run)
    assert cli.main(["run", "agw", "--dir", str(env["tmp"])]) == 0
    assert seen == {"provider": "agw", "cwd": env["tmp"], "args": []}


def test_cli_use_rejects_antigravity(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    save_config(AppConfig(providers={"agw": _provider()}))
    assert cli.main(["use", "agw"]) == 1
    assert "launch-only" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_fetch_gemini_models_reads_v1beta() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        assert not request.url.query
        seen["key"] = request.headers.get("x-goog-api-key", "")
        return httpx.Response(
            200,
            json={"models": [{"name": "models/gemini-4-neon"}, {"name": "models/gemini-4-carbon"}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_gemini_models_async("https://gateway.example.com", "key-1", client=client)

    assert seen == {"path": "/v1beta/models", "key": "key-1"}
    assert result.models == ["gemini-4-neon", "gemini-4-carbon"]


@pytest.mark.asyncio
async def test_gemini_never_retries_with_other_protocol() -> None:
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(FetchError, match="404"):
            await fetch_gemini_models_async("https://gateway.example.com", "key", client=client)
    assert calls == ["/v1beta/models"]


def test_account_switch(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    current = {"blob": "work-token"}
    monkeypatch.setattr(antigravity, "_use_keychain", lambda: True)
    monkeypatch.setattr(antigravity, "_antigravity_credentials_read", lambda: current["blob"])
    monkeypatch.setattr(
        antigravity, "_antigravity_credentials_write", lambda value: current.update(blob=value)
    )

    work = capture_account("antigravity", "work")
    assert work.identity.startswith("blob:")
    current["blob"] = "personal-token"
    capture_account("antigravity", "personal")

    activate_account("antigravity", "work")
    assert current["blob"] == "work-token"
    assert next(a for a in list_accounts("antigravity") if a.account_id == "work").active


def test_switch_refuses_unsaved(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    current = {"blob": "work-token"}
    monkeypatch.setattr(antigravity, "_use_keychain", lambda: True)
    monkeypatch.setattr(antigravity, "_antigravity_credentials_read", lambda: current["blob"])
    monkeypatch.setattr(
        antigravity, "_antigravity_credentials_write", lambda value: current.update(blob=value)
    )
    capture_account("antigravity", "work")
    current["blob"] = "stranger-token"
    with pytest.raises(AccountError, match="not saved"):
        activate_account("antigravity", "work")
    activate_account("antigravity", "work", allow_unsaved_current=True)
    assert current["blob"] == "work-token"


def test_login_uses_browser_command(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(antigravity, "_use_keychain", lambda: True)
    monkeypatch.setattr(antigravity, "_resolve_binary", lambda *names: "/usr/local/bin/agy")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: seen.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0),
    )
    monkeypatch.setattr(antigravity, "_antigravity_credentials_read", lambda: "new-token")

    record = accounts.login_capture("antigravity", "work")
    assert seen == [["/usr/local/bin/agy", "login"]]
    assert record.identity.startswith("blob:")


def test_email_hint_and_running_warning(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = env["tmp"] / "app_storage.json"
    storage.write_text(
        json.dumps({"agy.onboarding.lastLoginUsername": "me@example.com"}), encoding="utf-8"
    )
    assert antigravity._antigravity_email_hint() == "me@example.com"

    for name in antigravity.OVERRIDE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(antigravity, "antigravity_running", lambda: True)
    warnings = accounts.activation_warnings("antigravity")
    assert warnings and "Antigravity.app" in warnings[0]


async def test_editor_uses_app_fields(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from textual.widgets import DataTable, Input, Select

    from swapsz.ui import editor as tui_module
    from swapsz.ui.app import SwapSZApp

    async def fake_fetch(base_url, token, timeout=15.0, client=None):  # type: ignore[no-untyped-def]
        return FetchResult(models=["gw-a", "gw-b"], endpoint_used=base_url, status_code=200)

    monkeypatch.setattr(
        tui_module,
        "list_antigravity_models",
        lambda api_key=None: [
            ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
            ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
        ],
    )
    monkeypatch.setattr(tui_module, "fetch_gemini_models_async", fake_fetch)

    app = SwapSZApp(initial_mode="providers")
    async with app.run_test(size=(150, 50)) as pilot:
        await pilot.pause()
        await pilot.click("#btn-add")
        await pilot.pause()

        screen = app.screen
        screen.query_one("#inp-id", Input).value = "agw"
        screen.query_one("#inp-name", Input).value = "Antigravity Gateway"
        screen.query_one("#inp-url", Input).value = "https://gateway.example.com"
        screen.query_one("#inp-auth-env", Input).value = "AGW_KEY"
        screen.query_one("#inp-default-model", Input).value = "gw-a"
        screen.query_one("#sel-target", Select).value = "antigravity"
        await pilot.pause()

        assert "Default App Model" in str(screen.query_one("#lbl-default-model").render())
        assert screen.query_one("#sel-wire-protocol").display is True
        assert screen.query_one("#sel-permission-mode").display is False

        await pilot.click("#btn-fetch-models")
        await app.workers.wait_for_complete()
        await pilot.pause()

        table = screen.query_one("#tbl-mappings", DataTable)
        assert table.row_count == 2
        table.focus()
        await pilot.press("enter")
        await pilot.pause()

        picker = app.screen
        picker.query_one("#inp-model-filter", Input).value = "gw-a"
        await pilot.pause()
        await pilot.click("#btn-picker-apply")
        await pilot.pause()

        await pilot.click("#btn-save")
        await pilot.pause()

    saved = load_config().providers["agw"]
    assert saved.target == "antigravity"
    assert saved.default_model == "gw-a"
    assert saved.permission_mode == ""
    assert saved.model_overrides == {"gemini-4-neon-high": "gw-a"}


def test_run_antigravity_uses_the_spec(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_app = env["tmp"] / "Antigravity"
    fake_app.write_text("#!/bin/sh\nexit 0\n")
    fake_app.chmod(0o755)
    monkeypatch.setenv("SWAPSZ_ANTIGRAVITY_APP", str(fake_app))
    seen: dict[str, object] = {}

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        seen["cmd"] = list(cmd)
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(engine.subprocess, "run", fake_run)
    assert engine.run_antigravity_isolated(_provider(), cwd=env["tmp"]) == 0
    assert seen["cmd"] == [str(fake_app)]
    assert seen["env"]["AGY_LLM_GATEWAY_URL"] == "https://gateway.example.com"


def test_login_reports_ineligible_account(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(antigravity, "_use_keychain", lambda: True)
    monkeypatch.setattr(antigravity, "_resolve_binary", lambda *names: "/usr/local/bin/agy")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd,
            1,
            stdout=(
                "Waiting for sign-in to complete...\n"
                "Error: Your current account is not eligible for Antigravity. "
                "Verify your account to continue. "
                "(https://accounts.google.com/v3/signin/continue?plt=secret)\n"
            ),
            stderr="",
        ),
    )
    with pytest.raises(AccountError) as exc_info:
        accounts.login_capture("antigravity", "work")
    message = str(exc_info.value)
    assert "not eligible" in message
    assert "Plus" in message and "Pro" in message and "Ultra" in message
    assert "accounts.google.com" not in message


def test_login_success_is_captured(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(antigravity, "_use_keychain", lambda: True)
    monkeypatch.setattr(antigravity, "_resolve_binary", lambda *names: "/usr/local/bin/agy")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd, 0, stdout="Sign-in complete. You can close this tab.\n", stderr=""
        ),
    )
    monkeypatch.setattr(antigravity, "_antigravity_credentials_read", lambda: "new-blob")
    record = accounts.login_capture("antigravity", "work")
    assert record.identity.startswith("blob:")
