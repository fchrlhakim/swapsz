"""Antigravity (agy) providers and account switching."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from szswap import accounts, cli, engine
from szswap.accounts import AccountError, activate_account, capture_account, list_accounts
from szswap.config import AppConfig, ConfigError, ProviderConfig, load_config, save_config
from szswap.engine import EngineError, build_antigravity_launch_spec
from szswap.fetcher import FetchError, fetch_gemini_models_async

TOKEN = "gemini-key-secret"


def _provider(**overrides: object) -> ProviderConfig:
    values: dict[str, object] = {
        "id": "agw",
        "display_name": "Antigravity Gateway",
        "base_url": "https://gemini.example.com/",
        "target": "antigravity",
        "auth_mode": "bearer",
        "auth_env": "AGW_KEY",
        "default_model": "gemini-4-hydrogen-high",
        "model_overrides": {"gemini-4-neon": "relay/neon"},
        "permission_mode": "auto",
    }
    values.update(overrides)
    return ProviderConfig(**values)  # type: ignore[arg-type]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.setenv("SZSWAP_HOME", str(tmp_path / "szswap"))
    monkeypatch.setenv("AGW_KEY", TOKEN)
    monkeypatch.setattr(
        engine.shutil, "which", lambda name: "/usr/local/bin/agy" if name.startswith("agy") else None
    )
    monkeypatch.setattr(
        accounts, "_antigravity_app_storage_path", lambda: tmp_path / "app_storage.json"
    )
    return {"tmp": tmp_path}


def test_antigravity_permission_modes() -> None:
    assert _provider(permission_mode="yolo").permission_mode == "bypass"
    assert _provider(permission_mode="accept-edits").permission_mode == "accept-edits"
    with pytest.raises(ConfigError, match="Antigravity permission mode"):
        _provider(permission_mode="workspace-write")


def test_antigravity_requires_bearer_and_roundtrips(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="bearer"):
        _provider(auth_mode="x-api-key")
    cfg_path = tmp_path / "config.toml"
    save_config(AppConfig(providers={"agw": _provider()}), path=cfg_path)
    loaded = load_config(path=cfg_path)
    assert loaded.providers["agw"].target == "antigravity"
    assert loaded.providers["agw"].permission_mode == "auto"


def test_antigravity_launch_uses_private_settings(env: dict[str, Path]) -> None:
    spec = build_antigravity_launch_spec(_provider(), cwd=env["tmp"])

    assert spec.command[:2] == ["/usr/local/bin/agy", "--settings"]
    settings_path = Path(spec.command[2])
    assert settings_path == env["tmp"] / "szswap" / "profiles" / "antigravity" / "agw" / "settings.json"
    assert spec.command[3:] == ["--mode", "auto"]

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["modelProvider"] == "gemini"
    assert settings["model"] == "gemini-4-hydrogen-high"
    customs = settings["customModelsConfig"]["customModels"]
    assert customs["gemini-4-neon"] == {
        "modelName": "gemini-api:///models/relay/neon",
        "label": "gemini-4-neon",
    }
    assert customs["gemini-4-hydrogen-high"]["modelName"] == (
        "gemini-api:///models/gemini-4-hydrogen-high"
    )

    assert spec.env["GEMINI_API_KEY"] == TOKEN
    assert spec.env["GOOGLE_GEMINI_BASE_URL"] == "https://gemini.example.com"
    assert "GOOGLE_API_KEY" not in spec.env

    # No user settings file is involved.
    assert not (env["tmp"] / ".gemini").exists()


def test_antigravity_rejects_user_settings_flag(env: dict[str, Path]) -> None:
    with pytest.raises(EngineError, match="--settings"):
        build_antigravity_launch_spec(_provider(), cwd=env["tmp"], agy_args=["--settings", "x.json"])


def test_antigravity_requires_default_model(env: dict[str, Path]) -> None:
    with pytest.raises(EngineError, match="default Antigravity model"):
        build_antigravity_launch_spec(_provider(default_model=""), cwd=env["tmp"])


def test_antigravity_account_switch(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    current = {"blob": "token-for-work"}

    def read() -> str:
        if "blob" not in current:
            raise AccountError("not logged in")
        return current["blob"]

    def write(value: str) -> None:
        current["blob"] = value

    monkeypatch.setattr(accounts, "_use_keychain", lambda: True)
    monkeypatch.setattr(accounts, "_antigravity_credentials_read", read)
    monkeypatch.setattr(accounts, "_antigravity_credentials_write", write)

    work = capture_account("antigravity", "work")
    assert work.email is None
    assert work.identity.startswith("blob:")

    current["blob"] = "token-for-personal"
    capture_account("antigravity", "personal")

    activate_account("antigravity", "work")
    assert current["blob"] == "token-for-work"

    listed = list_accounts("antigravity")
    assert next(item for item in listed if item.account_id == "work").active


def test_antigravity_switch_refuses_unsaved(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    current = {"blob": "work-token"}
    monkeypatch.setattr(accounts, "_use_keychain", lambda: True)
    monkeypatch.setattr(accounts, "_antigravity_credentials_read", lambda: current["blob"])
    monkeypatch.setattr(accounts, "_antigravity_credentials_write", lambda value: current.update(blob=value))

    capture_account("antigravity", "work")
    current["blob"] = "stranger-token"
    with pytest.raises(AccountError, match="not saved"):
        activate_account("antigravity", "work")
    activate_account("antigravity", "work", allow_unsaved_current=True)
    assert current["blob"] == "work-token"


def test_cli_run_dispatches_to_antigravity(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(AppConfig(providers={"agw": _provider()}))
    seen: dict[str, object] = {}

    def fake_run(provider, cwd=None, agy_args=None):  # type: ignore[no-untyped-def]
        seen.update(provider=provider.id, cwd=cwd, args=agy_args)
        return 0

    monkeypatch.setattr(cli, "run_antigravity_isolated", fake_run)
    assert cli.main(["run", "agw", "--dir", str(env["tmp"]), "--", "--sandbox"]) == 0
    assert seen == {"provider": "agw", "cwd": env["tmp"], "args": ["--sandbox"]}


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
        seen["key_header"] = request.headers.get("x-goog-api-key", "")
        return httpx.Response(
            200,
            json={"models": [{"name": "models/gemini-4-neon"}, {"name": "models/gemini-4-carbon"}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_gemini_models_async(
            "https://gemini.example.com", "key-123", client=client
        )

    assert seen["path"] == "/v1beta/models"
    assert seen["key_header"] == "key-123"
    assert result.models == ["gemini-4-neon", "gemini-4-carbon"]


@pytest.mark.asyncio
async def test_fetch_gemini_models_falls_back_to_openai_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1beta/models":
            return httpx.Response(404, text="no")
        return httpx.Response(200, json={"data": [{"id": "relay/neon"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_gemini_models_async(
            "https://gemini.example.com", "key-123", client=client
        )

    assert result.endpoint_used.endswith("/v1/models")
    assert result.models == ["relay/neon"]


async def test_editor_switches_to_antigravity(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from szswap import tui as tui_module
    from szswap.tui import SzSwapApp
    from textual.widgets import DataTable, Input, Select

    monkeypatch.setattr(
        tui_module,
        "list_antigravity_models",
        lambda: [("gemini-4-neon", "Gemini 4 Neon")],
    )

    app = SzSwapApp(initial_mode="providers")
    async with app.run_test(size=(150, 50)) as pilot:
        await pilot.pause()
        await pilot.click("#btn-add")
        await pilot.pause()

        screen = app.screen
        screen.query_one("#inp-id", Input).value = "agw"
        screen.query_one("#inp-name", Input).value = "Antigravity Gateway"
        screen.query_one("#inp-url", Input).value = "https://gemini.example.com"
        screen.query_one("#inp-auth-env", Input).value = "AGW_KEY"
        screen.query_one("#inp-default-model", Input).value = "gemini-4-neon"
        screen.query_one("#sel-target", Select).value = "antigravity"
        await pilot.pause()

        label = str(screen.query_one("#lbl-default-model").render())
        assert "Antigravity" in label
        permission = screen.query_one("#sel-permission-mode", Select)
        assert any(value == "auto" for _text, value in permission._options)

        table = screen.query_one("#tbl-mappings", DataTable)
        assert table.row_count == 1

        await pilot.click("#btn-save")
        await pilot.pause()

    saved = load_config().providers["agw"]
    assert saved.target == "antigravity"
    assert saved.default_model == "gemini-4-neon"
    assert saved.permission_mode == ""


def test_antigravity_email_hint_and_app_warning(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = env["tmp"] / "app_storage.json"
    storage.write_text(
        json.dumps({"agy.onboarding.lastLoginUsername": "me@example.com"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(accounts, "_antigravity_app_storage_path", lambda: storage)
    assert accounts._antigravity_email_hint() == "me@example.com"

    for name in accounts._ANTIGRAVITY_OVERRIDE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(accounts, "antigravity_running", lambda: True)
    warnings = accounts.activation_warnings("antigravity")
    assert warnings and "Antigravity.app" in warnings[0]


def test_antigravity_capture_records_app_email(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = env["tmp"] / "app_storage.json"
    storage.write_text(
        json.dumps({"agy.onboarding.lastLoginUsername": "me@example.com"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(accounts, "_antigravity_app_storage_path", lambda: storage)
    monkeypatch.setattr(accounts, "_use_keychain", lambda: True)
    monkeypatch.setattr(accounts, "_antigravity_credentials_read", lambda: "blob-token")
    monkeypatch.setattr(accounts, "_antigravity_credentials_write", lambda value: None)

    record = capture_account("antigravity", "work")
    assert record.email == "me@example.com"


def test_antigravity_app_config() -> None:
    app = _provider(
        target="antigravity-app",
        wire_protocol="openai",
        gateway_headers="X-Team: dev",
        permission_mode="",
    )
    assert app.target == "antigravity-app"
    assert app.wire_protocol == "openai"
    assert app.gateway_headers == "X-Team: dev"
    with pytest.raises(ConfigError, match="Wire protocol"):
        _provider(target="antigravity-app", wire_protocol="grpc")
    with pytest.raises(ConfigError, match="no launch permission mode"):
        _provider(target="antigravity-app", permission_mode="auto")


def test_antigravity_app_launch_uses_gateway_env(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_app = env["tmp"] / "Antigravity"
    fake_app.write_text("#!/bin/sh\nexit 0\n")
    fake_app.chmod(0o755)
    monkeypatch.setenv("SZSWAP_ANTIGRAVITY_APP", str(fake_app))
    monkeypatch.setattr(engine, "antigravity_running", lambda: False)

    provider = _provider(
        target="antigravity-app",
        wire_protocol="openai",
        gateway_headers="X-Team: dev",
        cached_models=["relay/neon", "relay/carbon"],
        model_overrides={"tier-pro": "relay/pro"},
        permission_mode="",
    )
    spec = engine.build_antigravity_app_launch_spec(provider, cwd=env["tmp"])

    assert spec.command == [str(fake_app)]
    assert spec.env["AGY_LLM_GATEWAY_URL"] == "https://gemini.example.com"
    assert spec.env["AGY_LLM_GATEWAY_API_KEY"] == TOKEN
    assert spec.env["AGY_LLM_GATEWAY_WIRE_PROTOCOL"] == "openai"
    assert spec.env["AGY_LLM_GATEWAY_HEADERS"] == "X-Team: dev"
    models = spec.env["AGY_LLM_GATEWAY_MODELS"].split(",")
    assert models[0] == "gemini-4-hydrogen-high"
    assert set(models) == {"gemini-4-hydrogen-high", "relay/neon", "relay/carbon", "relay/pro"}
    assert "GEMINI_API_KEY" not in spec.env
    assert "GOOGLE_GEMINI_BASE_URL" not in spec.env


def test_antigravity_app_refuses_while_running(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "antigravity_running", lambda: True)
    with pytest.raises(EngineError, match="already running"):
        engine.build_antigravity_app_launch_spec(
            _provider(target="antigravity-app", permission_mode=""),
            cwd=env["tmp"],
        )


def test_cli_run_dispatches_to_antigravity_app(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(AppConfig(providers={"app": _provider(id="app", target="antigravity-app", permission_mode="")}))
    seen: dict[str, object] = {}

    def fake_run(provider, cwd=None, app_args=None):  # type: ignore[no-untyped-def]
        seen.update(provider=provider.id, cwd=cwd, args=app_args)
        return 0

    monkeypatch.setattr(cli, "run_antigravity_app", fake_run)
    assert cli.main(["run", "app", "--dir", str(env["tmp"])]) == 0
    assert seen == {"provider": "app", "cwd": env["tmp"], "args": []}
