"""Codex providers: isolated CODEX_HOME, never the user's ~/.codex."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from textual.widgets import DataTable, Input, Select

from szswap import cli, engine
from szswap.config import AppConfig, ConfigError, ProviderConfig, load_config, save_config
from szswap.fetcher import FetchResult
from szswap.engine import (
    EngineError,
    apply_hotswap,
    build_codex_launch_spec,
    build_launch_spec,
    write_codex_profile_config,
)
from szswap.tui import SzSwapApp

TOKEN = "sk-router-secret"


def _codex_provider(**overrides: object) -> ProviderConfig:
    values: dict[str, object] = {
        "id": "router",
        "display_name": "My Router",
        "base_url": "https://router.example.com/v1",
        "target": "codex",
        "auth_mode": "bearer",
        "auth_env": "ROUTER_KEY",
        "default_model": "gpt-5.5",
    }
    values.update(overrides)
    return ProviderConfig(**values)  # type: ignore[arg-type]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    real_home = tmp_path / "real-codex"
    real_home.mkdir()
    (real_home / "config.toml").write_text('model = "real"\n', encoding="utf-8")
    (real_home / "auth.json").write_text('{"tokens": {}}', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(real_home))
    monkeypatch.setenv("SZSWAP_HOME", str(tmp_path / "szswap"))
    monkeypatch.setenv("ROUTER_KEY", TOKEN)
    monkeypatch.setattr(
        engine.shutil, "which", lambda name: "/usr/bin/codex" if name.startswith("codex") else None
    )
    return {"real": real_home, "tmp": tmp_path}


def test_config_roundtrips_target(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    save_config(AppConfig(providers={"router": _codex_provider()}), path=cfg_path)
    loaded = load_config(path=cfg_path)
    assert loaded.providers["router"].target == "codex"
    assert loaded.providers["router"].default_model == "gpt-5.5"


def test_codex_provider_requires_bearer() -> None:
    with pytest.raises(ConfigError, match="bearer"):
        _codex_provider(auth_mode="x-api-key")


def test_codex_launch_writes_only_the_profile(env: dict[str, Path]) -> None:
    real = env["real"]
    before_config = (real / "config.toml").read_text(encoding="utf-8")
    before_auth = (real / "auth.json").read_text(encoding="utf-8")

    provider = _codex_provider()
    spec = build_codex_launch_spec(provider, cwd=env["tmp"])

    # The real Codex home is untouched.
    assert (real / "config.toml").read_text(encoding="utf-8") == before_config
    assert (real / "auth.json").read_text(encoding="utf-8") == before_auth

    profile = env["tmp"] / "szswap" / "profiles" / "codex" / "router"
    assert spec.profile_dir == profile
    config = tomllib.loads((profile / "config.toml").read_text(encoding="utf-8"))
    assert config["model_provider"] == "szswap_router"
    assert config["model"] == "gpt-5.5"
    block = config["model_providers"]["szswap_router"]
    assert block == {
        "name": "My Router",
        "base_url": "https://router.example.com/v1",
        "env_key": "SZSWAP_CODEX_ROUTER_API_KEY",
        "wire_api": "responses",
    }
    assert config["cli_auth_credentials_store"] == "file"

    # Child environment: isolated home, key injected, overrides stripped.
    assert spec.env["CODEX_HOME"] == str(profile)
    assert spec.env["SZSWAP_CODEX_ROUTER_API_KEY"] == TOKEN
    assert "OPENAI_API_KEY" not in spec.env
    assert "CODEX_API_KEY" not in spec.env
    assert "CODEX_SQLITE_HOME" not in spec.env
    assert spec.command == ["/usr/bin/codex", "--no-daemon"]


def test_codex_launch_forwards_args_and_respects_no_daemon(env: dict[str, Path]) -> None:
    provider = _codex_provider()
    spec = build_codex_launch_spec(
        provider, cwd=env["tmp"], codex_args=["--no-daemon", "-m", "other"]
    )
    assert spec.command == ["/usr/bin/codex", "--no-daemon", "-m", "other"]

    spec = build_codex_launch_spec(provider, cwd=env["tmp"], codex_args=["--full-auto"])
    assert spec.command == ["/usr/bin/codex", "--no-daemon", "--full-auto"]


def test_missing_model_is_written_without_model_key(env: dict[str, Path]) -> None:
    provider = _codex_provider(default_model="")
    profile = env["tmp"] / "profile"
    path = write_codex_profile_config(provider, profile)
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "model" not in config


def test_claude_paths_reject_codex_provider(env: dict[str, Path]) -> None:
    provider = _codex_provider()
    cfg = AppConfig(providers={"router": provider})
    with pytest.raises(EngineError, match="Codex"):
        build_launch_spec(provider, cfg, cwd=env["tmp"])
    with pytest.raises(EngineError, match="launch-only"):
        apply_hotswap(provider, claude_dir=env["tmp"])


def test_cli_use_rejects_codex_provider(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    save_config(AppConfig(default_provider="router", providers={"router": _codex_provider()}))
    assert cli.main(["use", "router"]) == 1
    assert "launch-only" in capsys.readouterr().err


def test_cli_run_dispatches_to_codex(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(AppConfig(providers={"router": _codex_provider()}))
    seen: dict[str, object] = {}

    def fake_run(provider, cwd=None, codex_args=None):  # type: ignore[no-untyped-def]
        seen.update(provider=provider.id, cwd=cwd, args=codex_args)
        return 0

    monkeypatch.setattr(cli, "run_codex_isolated", fake_run)
    assert cli.main(["run", "router", "--dir", str(env["tmp"]), "--", "--full-auto"]) == 0
    assert seen["provider"] == "router"
    assert seen["cwd"] == env["tmp"]
    assert seen["args"] == ["--full-auto"]


def test_cli_providers_shows_target(
    env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    save_config(AppConfig(providers={"router": _codex_provider()}))
    assert cli.main(["providers"]) == 0
    assert "Target:        codex" in capsys.readouterr().out


async def test_editor_saves_a_codex_provider(env: dict[str, Path]) -> None:
    async def fake_fetch(
        base_url: str,
        auth_mode: str,
        auth_env: str,
        models_endpoint: str = "/v1/models",
        token: str | None = None,
    ) -> FetchResult:
        return FetchResult(
            models=["gpt-5.5", "gpt-5.4"],
            endpoint_used=f"{base_url}/v1/models",
            status_code=200,
        )

    app = SzSwapApp(fetch_fn=fake_fetch, initial_mode="providers")
    async with app.run_test(size=(150, 50)) as pilot:
        await pilot.pause()
        await pilot.click("#btn-add")
        await pilot.pause()

        screen = app.screen
        screen.query_one("#inp-id", Input).value = "router"
        screen.query_one("#sel-target", Select).value = "codex"
        await pilot.pause()
        screen.query_one("#inp-name", Input).value = "My Router"
        screen.query_one("#inp-url", Input).value = "https://router.example.com/v1"
        screen.query_one("#inp-auth-env", Input).value = "ROUTER_KEY"
        await pilot.pause()

        # The manual model field is gone for Codex; models come from Fetch.
        assert screen.query_one("#row-default-model").display is False
        assert screen.query_one("#lbl-default-model").display is False

        await pilot.click("#btn-fetch-models")
        await app.workers.wait_for_complete()
        await pilot.pause()

        table = screen.query_one("#tbl-mappings", DataTable)
        assert table.row_count == 2
        table.focus()
        await pilot.press("enter")  # select the first fetched model
        await pilot.pause()

        await pilot.click("#btn-save")
        await pilot.pause()

    saved = load_config().providers["router"]
    assert saved.target == "codex"
    assert saved.default_model == "gpt-5.5"
    assert saved.permission_mode == ""
    assert saved.model_overrides == {}
