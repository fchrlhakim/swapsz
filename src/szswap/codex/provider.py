from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import tomli_w

from pathlib import Path
from szswap.config import ProviderConfig, get_szswap_dir
from szswap.runtime import EngineError, LaunchSpec, _has_cli_flag, _require_token
from typing import Any


def codex_env_key(provider: ProviderConfig) -> str:
    """Environment variable Codex reads the provider key from."""
    return f"SZSWAP_CODEX_{provider.id.upper().replace('-', '_')}_API_KEY"


def _codex_provider_name(provider: ProviderConfig) -> str:
    return f"szswap_{provider.id}"


_CODEX_PERMISSION_FLAGS: dict[str, list[str]] = {
    "read-only": ["--sandbox", "read-only"],
    "workspace-write": ["--sandbox", "workspace-write"],
    "danger-full-access": ["--sandbox", "danger-full-access"],
    "ask-on-request": ["--ask-for-approval", "on-request"],
    "ask-never": ["--ask-for-approval", "never"],
    "bypass": ["--dangerously-bypass-approvals-and-sandbox"],
}


_CODEX_PERMISSION_OWNER_FLAGS: dict[str, tuple[str, ...]] = {
    "read-only": ("-s", "--sandbox"),
    "workspace-write": ("-s", "--sandbox"),
    "danger-full-access": ("-s", "--sandbox"),
    "ask-on-request": ("-a", "--ask-for-approval"),
    "ask-never": ("-a", "--ask-for-approval"),
    "bypass": ("--dangerously-bypass-approvals-and-sandbox",),
}


def _bundled_codex_catalog() -> dict[str, dict[str, Any]]:
    """The model catalog of the installed Codex build (slug -> entry)."""
    binary = _resolve_codex_executable()
    # Use an empty throwaway home so the bundled catalog is used and the user's
    # ~/.codex (and any custom catalog there) is neither read nor written.
    temp_home = Path(tempfile.mkdtemp(prefix="szswap-codex-catalog-"))
    env = dict(os.environ)
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "CODEX_ACCESS_TOKEN",
        "OPENAI_ACCESS_TOKEN",
        "CODEX_SQLITE_HOME",
    ):
        env.pop(name, None)
    env["CODEX_HOME"] = str(temp_home)
    try:
        result = subprocess.run(
            [binary, "debug", "models"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EngineError(f"Could not read Codex's model catalog: {exc}") from exc
    finally:
        shutil.rmtree(temp_home, ignore_errors=True)
    if result.returncode != 0 or not result.stdout.strip():
        raise EngineError(
            "`codex debug models` failed; cannot apply Codex model mappings."
        )
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise EngineError(f"Unexpected `codex debug models` output: {exc}") from exc
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        raise EngineError("`codex debug models` returned no model list.")
    catalog: dict[str, dict[str, Any]] = {}
    for item in models:
        if isinstance(item, dict) and isinstance(item.get("slug"), str):
            catalog[item["slug"]] = item
    return catalog


def list_codex_models() -> list[tuple[str, str]]:
    """(slug, display_name) of the Codex models Codex itself lists."""
    catalog = _bundled_codex_catalog()
    rows: list[tuple[str, str]] = []
    for slug, entry in catalog.items():
        if entry.get("visibility") == "hide":
            continue
        rows.append((slug, str(entry.get("display_name") or slug)))
    return rows


def write_codex_model_catalog(provider: ProviderConfig, profile_dir: Path) -> Path | None:
    """Build a Codex model catalog mapping Codex models to provider model ids.

    Codex sends the catalog entry's ``slug`` as the wire model name, so each
    mapped entry keeps the Codex display name while using the provider's model id.
    """
    if not provider.model_overrides:
        return None
    profile_dir.mkdir(parents=True, exist_ok=True)
    bundled = _bundled_codex_catalog()
    entries: dict[str, dict[str, Any]] = {}
    for source_slug, target_slug in provider.model_overrides.items():
        template = bundled.get(source_slug)
        if template is None:
            raise EngineError(f"Unknown Codex source model '{source_slug}'. Refresh the mapping.")
        if target_slug in entries:
            raise EngineError(f"Duplicate Codex target model '{target_slug}'.")
        entry = dict(template)
        entry["slug"] = target_slug
        entries[target_slug] = entry

    if provider.default_model and provider.default_model not in entries:
        template = bundled.get(provider.default_model)
        if template is None:
            raise EngineError("Map the default provider model to a Codex model before launch.")
        entry = dict(template)
        entry["slug"] = provider.default_model
        entry["display_name"] = provider.default_model
        entries[provider.default_model] = entry

    catalog_path = profile_dir / "models.json"
    rendered = json.dumps({"models": list(entries.values())}, indent=2)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=profile_dir,
            prefix=".models.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, catalog_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    try:
        catalog_path.chmod(0o600)
    except OSError:
        pass
    return catalog_path


def _resolve_codex_executable() -> str:
    found = shutil.which("codex")
    if found:
        return found
    raise EngineError("Could not locate 'codex' executable on PATH.")


def write_codex_profile_config(provider: ProviderConfig, profile_dir: Path) -> Path:
    """Write the profile's config.toml defining the custom provider.

    Only the szswap-owned profile directory is written; ``~/.codex/config.toml``
    is never touched.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    provider_name = _codex_provider_name(provider)
    payload: dict[str, Any] = {
        "model_provider": provider_name,
        "cli_auth_credentials_store": "file",
        "model_providers": {
            provider_name: {
                "name": provider.display_name,
                "base_url": provider.base_url,
                "env_key": codex_env_key(provider),
                "wire_api": "responses",
            }
        },
    }
    if provider.default_model:
        payload["model"] = provider.default_model
    catalog_path = profile_dir / "models.json"
    if provider.model_overrides:
        payload["model_catalog_json"] = str(catalog_path.resolve())
    config_path = profile_dir / "config.toml"
    rendered = tomli_w.dumps(payload)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=profile_dir,
            prefix=".config.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, config_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    try:
        config_path.chmod(0o600)
    except OSError:
        pass
    return config_path


def build_codex_launch_spec(
    provider: ProviderConfig,
    cwd: Path | None = None,
    codex_args: list[str] | None = None,
    szswap_dir: Path | None = None,
) -> LaunchSpec:
    """Build LaunchSpec for a Codex provider in an isolated CODEX_HOME."""
    if provider.target != "codex":
        raise EngineError(f"Provider '{provider.id}' targets Claude Code, not Codex.")
    if provider.auth_mode != "bearer":
        raise EngineError("Codex providers must use auth mode 'bearer'.")
    token = _require_token(provider)

    launch_cwd = cwd if cwd is not None else Path.cwd()
    if not launch_cwd.is_dir():
        raise EngineError(f"Working directory '{launch_cwd}' does not exist or is not a directory.")

    sdir = szswap_dir if szswap_dir is not None else get_szswap_dir()
    profile_dir = sdir / "profiles" / "codex" / provider.id
    catalog_path = write_codex_model_catalog(provider, profile_dir)
    write_codex_profile_config(provider, profile_dir)
    if catalog_path is None:
        try:
            (profile_dir / "models.json").unlink()
        except OSError:
            pass

    child_env = dict(os.environ)
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "CODEX_ACCESS_TOKEN",
        "OPENAI_ACCESS_TOKEN",
        "OPENAI_BASE_URL",
        "CODEX_HOME",
        "CODEX_SQLITE_HOME",
    ):
        child_env.pop(name, None)
    child_env["CODEX_HOME"] = str(profile_dir)
    child_env[codex_env_key(provider)] = token

    codex_bin = _resolve_codex_executable()
    extra_args = list(codex_args) if codex_args else []
    command = [codex_bin]
    if not _has_cli_flag(extra_args, "--no-daemon"):
        command.append("--no-daemon")

    flags = _CODEX_PERMISSION_FLAGS.get(provider.permission_mode, [])
    if flags:
        owners = _CODEX_PERMISSION_OWNER_FLAGS.get(provider.permission_mode, ())
        if not any(_has_cli_flag(extra_args, flag) for flag in owners):
            command.extend(flags)
    command.extend(extra_args)

    return LaunchSpec(
        command=command,
        env=child_env,
        profile_dir=profile_dir,
        cwd=launch_cwd,
    )


def run_codex_isolated(
    provider: ProviderConfig,
    cwd: Path | None = None,
    codex_args: list[str] | None = None,
) -> int:
    """Launch Codex against a provider without touching ~/.codex."""
    spec = build_codex_launch_spec(provider, cwd=cwd, codex_args=codex_args)
    try:
        completed = subprocess.run(spec.command, env=spec.env, cwd=spec.cwd)
    except OSError as exc:
        raise EngineError(f"Failed to launch '{spec.command[0]}': {exc}") from exc
    return completed.returncode
