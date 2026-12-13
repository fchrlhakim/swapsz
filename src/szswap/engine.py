"""Runtime switching engine for Mode A (isolated profile) and Mode B (hotswap)."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli_w

from szswap.accounts import antigravity_running
from szswap.config import (
    AUTH_MODES,
    AppConfig,
    ProviderConfig,
    get_claude_dir,
    get_szswap_dir,
    resolve_env_var,
)


class EngineError(RuntimeError):
    """Raised when profile preparation, launch, or hotswap operations fail."""


MANAGED_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
)

_SAFE_LINK_DIRS: tuple[str, ...] = (
    "skills",
    "hooks",
    "plugins",
    "commands",
    "agents",
)

_SAFE_COPY_FILES: tuple[str, ...] = (
    "CLAUDE.md",
    "keybindings.json",
)

_SAFE_SETTINGS_KEYS: tuple[str, ...] = (
    "permissions",
    "hooks",
    "statusLine",
    "enabledPlugins",
    "skillOverrides",
    "effortLevel",
    "skipDangerousModePermissionPrompt",
    "enableWorkflows",
    "extraKnownMarketplaces",
    "model",
)


@dataclass
class RuntimeStatus:
    """Snapshot of the active Claude Code settings.json state."""

    mode: str
    base_url: str
    matched_provider_id: str | None
    model_overrides: dict[str, str]
    nonessential_disabled: bool
    account_email: str | None
    claude_default_model: str | None


@dataclass
class LaunchSpec:
    """Resolved command, environment, profile path, and cwd for Mode A launch."""

    command: list[str]
    env: dict[str, str]
    profile_dir: Path
    cwd: Path


def _require_token(provider: ProviderConfig) -> str:
    """Fail-closed lookup of the provider's API key from environment."""
    if not provider.auth_env:
        raise EngineError(f"Provider '{provider.id}' has no auth_env configured.")
    token = resolve_env_var(provider.auth_env)
    if not token:
        raise EngineError(
            f"No API key for provider '{provider.id}': set '{provider.auth_env}' in your "
            "environment or paste it in the provider editor (szswap)."
        )
    return token


def _read_json_dict(path: Path, *, strict: bool = False) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise EngineError(f"Failed to parse JSON file '{path}': {exc}") from exc
        return {}
    if not isinstance(data, dict):
        if strict:
            raise EngineError(f"Expected JSON object in '{path}'.")
        return {}
    return data


def _write_json_atomic(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    # settings.json can contain a raw API token in Mode B: keep it owner-only.
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(callable(isjunction) and isjunction(path))


def _remove_link_or_path(path: Path) -> None:
    isjunction = getattr(os.path, "isjunction", None)
    if callable(isjunction) and isjunction(path):
        os.rmdir(path)
    elif path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        try:
            path.rmdir()
        except OSError as exc:
            raise EngineError(
                f"Refusing to delete non-empty directory '{path}'. "
                "Move it aside manually, then retry."
            ) from exc


def _link_dir_idempotent(src: Path, dst: Path) -> None:
    """Link dst -> src using Windows junctions or POSIX symlinks idempotently."""
    src_resolved = src.resolve()
    if dst.exists() or _is_link_or_junction(dst):
        if _is_link_or_junction(dst):
            try:
                if dst.resolve() == src_resolved:
                    return
            except OSError:
                pass
        _remove_link_or_path(dst)

    if sys.platform == "win32":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src_resolved)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise EngineError(
                f"Failed to create directory junction '{dst}' -> '{src_resolved}': "
                f"{(result.stderr or result.stdout).strip()}"
            )
    else:
        os.symlink(src_resolved, dst, target_is_directory=True)


def read_claude_account_readonly(claude_dir: Path | None = None) -> str | None:
    """Read oauthAccount.emailAddress from .claude.json without modifying it."""
    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    candidates = [cdir / ".claude.json"]
    if cdir.name == ".claude":
        candidates.append(cdir.parent / ".claude.json")
    for candidate in candidates:
        data = _read_json_dict(candidate, strict=False)
        oauth = data.get("oauthAccount")
        if isinstance(oauth, dict):
            email = oauth.get("emailAddress")
            if isinstance(email, str) and email.strip():
                return email.strip()
    return None

def get_status(cfg: AppConfig, claude_dir: Path | None = None) -> RuntimeStatus:
    """Inspect current Claude Code settings.json and match against configured providers."""
    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    settings = _read_json_dict(cdir / "settings.json", strict=False)
    env = settings.get("env")
    env_dict = env if isinstance(env, dict) else {}

    base_url = str(env_dict.get("ANTHROPIC_BASE_URL") or "").strip()

    raw_overrides = settings.get("modelOverrides")
    model_overrides: dict[str, str] = {}
    if isinstance(raw_overrides, dict):
        for k, v in raw_overrides.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                model_overrides[k.strip()] = v.strip()

    nonessential_disabled = (
        str(env_dict.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") or "").strip() == "1"
    )

    raw_model = settings.get("model")
    claude_default_model = (
        raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
    )

    matched_provider_id: str | None = None
    if base_url:
        normalized_base = base_url.rstrip("/")
        for provider in cfg.providers.values():
            if provider.base_url.rstrip("/") == normalized_base:
                matched_provider_id = provider.id
                break

    # Only a base URL or model overrides indicate szSwap-managed Hot-Swap. A bare
    # ANTHROPIC_API_KEY/AUTH_TOKEN may simply be the user's own Claude Code config.
    mode = "proxy" if (base_url or model_overrides) else "anthropic"
    account_email = read_claude_account_readonly(cdir)

    return RuntimeStatus(
        mode=mode,
        base_url=base_url,
        matched_provider_id=matched_provider_id,
        model_overrides=model_overrides,
        nonessential_disabled=nonessential_disabled,
        account_email=account_email,
        claude_default_model=claude_default_model,
    )


def prepare_isolated_profile(
    provider: ProviderConfig,
    cfg: AppConfig,
    claude_dir: Path | None = None,
    szswap_dir: Path | None = None,
) -> Path:
    """Prepare an isolated CLAUDE_CONFIG_DIR profile for Mode A without writing secrets."""
    _require_token(provider)
    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    sdir = szswap_dir if szswap_dir is not None else get_szswap_dir()

    profile_dir = sdir / "profiles" / provider.id
    profile_dir.mkdir(parents=True, exist_ok=True)

    for dirname in _SAFE_LINK_DIRS:
        src_dir = cdir / dirname
        if src_dir.is_dir():
            _link_dir_idempotent(src_dir, profile_dir / dirname)

    projects_dst = profile_dir / "projects"
    if cfg.share_projects_history:
        projects_src = cdir / "projects"
        if projects_src.is_dir():
            _link_dir_idempotent(projects_src, projects_dst)
    elif _is_link_or_junction(projects_dst):
        _remove_link_or_path(projects_dst)

    for filename in _SAFE_COPY_FILES:
        src_file = cdir / filename
        if src_file.is_file():
            shutil.copy2(src_file, profile_dir / filename)

    orig_settings = _read_json_dict(cdir / "settings.json", strict=False)
    isolated_settings: dict[str, Any] = {
        key: copy.deepcopy(orig_settings[key])
        for key in _SAFE_SETTINGS_KEYS
        if key in orig_settings
    }
    if provider.model_overrides:
        isolated_settings["modelOverrides"] = dict(provider.model_overrides)

    # Never persist raw API tokens to disk in Mode A; inject them only via process env.
    isolated_settings["env"] = {
        "ANTHROPIC_BASE_URL": provider.base_url,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }

    _write_json_atomic(profile_dir / "settings.json", isolated_settings)
    return profile_dir


def _resolve_claude_executable() -> str:
    for candidate in ("claude", "claude.cmd", "claude.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    raise EngineError("Could not locate 'claude' executable on PATH.")


def _has_cli_flag(args: list[str], flag: str) -> bool:
    return any(arg == flag or arg.startswith(f"{flag}=") for arg in args)


def build_launch_spec(
    provider: ProviderConfig,
    cfg: AppConfig,
    cwd: Path | None = None,
    claude_args: list[str] | None = None,
    claude_dir: Path | None = None,
    szswap_dir: Path | None = None,
) -> LaunchSpec:
    """Build LaunchSpec for running Claude Code in an isolated Mode A profile."""
    if provider.target != "claude":
        raise EngineError(
            f"Provider '{provider.id}' targets Codex; use the Codex launch instead."
        )
    if provider.auth_mode not in AUTH_MODES:
        raise EngineError(f"Unsupported auth mode '{provider.auth_mode}'.")
    launch_cwd = cwd if cwd is not None else Path.cwd()
    if not launch_cwd.is_dir():
        raise EngineError(f"Working directory '{launch_cwd}' does not exist or is not a directory.")
    token = _require_token(provider)
    profile_dir = prepare_isolated_profile(
        provider=provider,
        cfg=cfg,
        claude_dir=claude_dir,
        szswap_dir=szswap_dir,
    )

    child_env = dict(os.environ)
    for key in list(child_env.keys()):
        if key.startswith("ANTHROPIC_") or key == "CLAUDE_CONFIG_DIR":
            child_env.pop(key, None)

    child_env["CLAUDE_CONFIG_DIR"] = str(profile_dir)
    child_env["ANTHROPIC_BASE_URL"] = provider.base_url
    child_env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"

    if provider.auth_mode == "bearer":
        child_env["ANTHROPIC_AUTH_TOKEN"] = token
        child_env.pop("ANTHROPIC_API_KEY", None)
    else:
        child_env["ANTHROPIC_API_KEY"] = token
        child_env.pop("ANTHROPIC_AUTH_TOKEN", None)

    claude_bin = _resolve_claude_executable()
    extra_args = list(claude_args) if claude_args else []
    command = [claude_bin]
    if provider.default_model and not _has_cli_flag(extra_args, "--model"):
        command.extend(["--model", provider.default_model])
    # A per-provider permission mode runs the isolated session in that mode
    # without the user having to retype flags in a separate terminal.
    if provider.permission_mode and not _has_cli_flag(extra_args, "--permission-mode"):
        command.extend(["--permission-mode", provider.permission_mode])
    command.extend(extra_args)

    launch_cwd = cwd if cwd is not None else Path.cwd()
    return LaunchSpec(
        command=command,
        env=child_env,
        profile_dir=profile_dir,
        cwd=launch_cwd,
    )


def run_isolated(
    provider: ProviderConfig,
    cfg: AppConfig,
    cwd: Path | None = None,
    claude_args: list[str] | None = None,
) -> int:
    """Execute Claude Code using an isolated Mode A profile and return its exit code."""
    spec = build_launch_spec(
        provider=provider,
        cfg=cfg,
        cwd=cwd,
        claude_args=claude_args,
    )
    try:
        completed = subprocess.run(spec.command, env=spec.env, cwd=spec.cwd)
    except OSError as exc:
        raise EngineError(f"Failed to launch '{spec.command[0]}': {exc}") from exc
    return completed.returncode


# ---------------------------------------------------------------------------
# Codex providers: isolated CODEX_HOME, never the user's ~/.codex
# ---------------------------------------------------------------------------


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
    try:
        catalog = _bundled_codex_catalog()
    except EngineError:
        return []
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
        if template is None or target_slug in entries:
            continue
        entry = dict(template)
        entry["slug"] = target_slug
        entries[target_slug] = entry

    if not entries:
        raise EngineError(
            "None of the mapped Codex models exist in this Codex build; "
            "reopen the provider editor to refresh the model list."
        )

    if provider.default_model and provider.default_model not in entries:
        template = next(iter(bundled.values()))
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
    for candidate in ("codex", "codex.cmd", "codex.exe"):
        found = shutil.which(candidate)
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


# ---------------------------------------------------------------------------
# Antigravity providers: agy with a per-run --settings file
# ---------------------------------------------------------------------------


_ANTIGRAVITY_PERMISSION_FLAGS: dict[str, list[str]] = {
    "accept-edits": ["--mode", "accept-edits"],
    "auto": ["--mode", "auto"],
    "plan": ["--mode", "plan"],
    "bypass": ["--dangerously-skip-permissions"],
}

_ANTIGRAVITY_PERMISSION_OWNER_FLAGS: dict[str, tuple[str, ...]] = {
    "accept-edits": ("--mode",),
    "auto": ("--mode",),
    "plan": ("--mode",),
    "bypass": ("--dangerously-skip-permissions",),
}


def _resolve_agy_executable() -> str:
    for candidate in ("agy", "agy.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    raise EngineError("Could not locate the 'agy' (Antigravity CLI) executable on PATH.")


def list_antigravity_models() -> list[tuple[str, str]]:
    """(id, label) from ``agy models``; [] when the CLI or login is unavailable."""
    try:
        binary = _resolve_agy_executable()
    except EngineError:
        return []
    try:
        result = subprocess.run(
            [binary, "models"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    rows: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        model_id, label = parts[0].strip(), parts[1].strip()
        if model_id:
            rows.append((model_id, label or model_id))
    return rows


def _antigravity_settings(provider: ProviderConfig) -> dict[str, Any]:
    custom: dict[str, Any] = {}
    for slot, model in provider.model_overrides.items():
        custom[slot] = {
            "modelName": f"gemini-api:///models/{model}",
            "label": slot,
        }
    if provider.default_model and provider.default_model not in custom:
        custom[provider.default_model] = {
            "modelName": f"gemini-api:///models/{provider.default_model}",
            "label": provider.default_model,
        }
    settings: dict[str, Any] = {"modelProvider": "gemini"}
    if provider.default_model:
        settings["model"] = provider.default_model
    if custom:
        settings["customModelsConfig"] = {"customModels": custom}
    return settings


def write_antigravity_settings(provider: ProviderConfig, profile_dir: Path) -> Path:
    profile_dir.mkdir(parents=True, exist_ok=True)
    path = profile_dir / "settings.json"
    rendered = json.dumps(_antigravity_settings(provider), indent=2) + "\n"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=profile_dir,
            prefix=".settings.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def build_antigravity_launch_spec(
    provider: ProviderConfig,
    cwd: Path | None = None,
    agy_args: list[str] | None = None,
    szswap_dir: Path | None = None,
) -> LaunchSpec:
    """Launch Antigravity CLI with an API-key gateway and a private settings file.

    The user's ``~/.gemini/antigravity-cli/settings.json`` is never read or written.
    """
    if provider.target != "antigravity":
        raise EngineError(f"Provider '{provider.id}' does not target Antigravity.")
    if provider.auth_mode != "bearer":
        raise EngineError("Antigravity providers must use auth mode 'bearer'.")
    if not provider.default_model:
        raise EngineError(
            f"Provider '{provider.id}' needs a default Antigravity model."
        )
    token = _require_token(provider)

    launch_cwd = cwd if cwd is not None else Path.cwd()
    if not launch_cwd.is_dir():
        raise EngineError(f"Working directory '{launch_cwd}' does not exist or is not a directory.")

    sdir = szswap_dir if szswap_dir is not None else get_szswap_dir()
    profile_dir = sdir / "profiles" / "antigravity" / provider.id
    settings_path = write_antigravity_settings(provider, profile_dir)

    child_env = dict(os.environ)
    for name in (
        "GEMINI_API_KEY",
        "GOOGLE_GEMINI_BASE_URL",
        "GOOGLE_API_KEY",
    ):
        child_env.pop(name, None)
    child_env["GEMINI_API_KEY"] = token
    child_env["GOOGLE_GEMINI_BASE_URL"] = provider.base_url.rstrip("/")

    binary = _resolve_agy_executable()
    extra_args = list(agy_args) if agy_args else []
    if _has_cli_flag(extra_args, "--settings"):
        raise EngineError(
            "Do not pass --settings yourself; szswap supplies it for the provider."
        )
    command = [binary, "--settings", str(settings_path)]

    flags = _ANTIGRAVITY_PERMISSION_FLAGS.get(provider.permission_mode, [])
    if flags:
        owners = _ANTIGRAVITY_PERMISSION_OWNER_FLAGS.get(provider.permission_mode, ())
        if not any(_has_cli_flag(extra_args, flag) for flag in owners):
            command.extend(flags)
    command.extend(extra_args)

    return LaunchSpec(
        command=command,
        env=child_env,
        profile_dir=profile_dir,
        cwd=launch_cwd,
    )


def run_antigravity_isolated(
    provider: ProviderConfig,
    cwd: Path | None = None,
    agy_args: list[str] | None = None,
) -> int:
    spec = build_antigravity_launch_spec(provider, cwd=cwd, agy_args=agy_args)
    try:
        completed = subprocess.run(spec.command, env=spec.env, cwd=spec.cwd)
    except OSError as exc:
        raise EngineError(f"Failed to launch '{spec.command[0]}': {exc}") from exc
    return completed.returncode


# ---------------------------------------------------------------------------
# Antigravity desktop app: enterprise-gateway env, no files touched
# ---------------------------------------------------------------------------


def _resolve_antigravity_app() -> str:
    override = os.environ.get("SZSWAP_ANTIGRAVITY_APP", "").strip()
    if override and Path(override).is_file():
        return override
    candidates = [
        Path("/Applications/Antigravity.app/Contents/MacOS/Antigravity"),
        Path.home() / "Applications/Antigravity.app/Contents/MacOS/Antigravity",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise EngineError(
        "Could not locate Antigravity.app. Set SZSWAP_ANTIGRAVITY_APP to its executable."
    )


def build_antigravity_app_launch_spec(
    provider: ProviderConfig,
    cwd: Path | None = None,
    app_args: list[str] | None = None,
    szswap_dir: Path | None = None,
) -> LaunchSpec:
    """Launch Antigravity.app against an enterprise gateway via env only."""
    if provider.target != "antigravity-app":
        raise EngineError(f"Provider '{provider.id}' does not target the Antigravity app.")
    if provider.auth_mode != "bearer":
        raise EngineError("Antigravity app providers must use auth mode 'bearer'.")
    if not provider.default_model:
        raise EngineError(f"Provider '{provider.id}' needs a default model.")
    token = _require_token(provider)
    if antigravity_running():
        raise EngineError(
            "Antigravity.app (or its language server) is already running and would "
            "ignore the gateway environment. Quit it completely, then retry."
        )

    launch_cwd = cwd if cwd is not None else Path.cwd()
    if not launch_cwd.is_dir():
        raise EngineError(f"Working directory '{launch_cwd}' does not exist or is not a directory.")

    sdir = szswap_dir if szswap_dir is not None else get_szswap_dir()
    profile_dir = sdir / "profiles" / "antigravity-app" / provider.id

    models: list[str] = [provider.default_model]
    for model in list(provider.cached_models) + list(provider.model_overrides.values()):
        if model and model not in models:
            models.append(model)

    child_env = dict(os.environ)
    for name in list(child_env):
        if name.startswith("AGY_LLM_GATEWAY_"):
            child_env.pop(name, None)
    for name in ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_API_KEY"):
        child_env.pop(name, None)
    child_env["AGY_LLM_GATEWAY_URL"] = provider.base_url.rstrip("/")
    child_env["AGY_LLM_GATEWAY_API_KEY"] = token
    child_env["AGY_LLM_GATEWAY_WIRE_PROTOCOL"] = provider.wire_protocol
    child_env["AGY_LLM_GATEWAY_MODELS"] = ",".join(models)
    if provider.gateway_headers:
        child_env["AGY_LLM_GATEWAY_HEADERS"] = provider.gateway_headers

    command = [_resolve_antigravity_app()]
    command.extend(list(app_args or []))
    return LaunchSpec(
        command=command,
        env=child_env,
        profile_dir=profile_dir,
        cwd=launch_cwd,
    )


def run_antigravity_app(
    provider: ProviderConfig,
    cwd: Path | None = None,
    app_args: list[str] | None = None,
) -> int:
    spec = build_antigravity_app_launch_spec(provider, cwd=cwd, app_args=app_args)
    try:
        completed = subprocess.run(spec.command, env=spec.env, cwd=spec.cwd)
    except OSError as exc:
        raise EngineError(f"Failed to launch '{spec.command[0]}': {exc}") from exc
    return completed.returncode


# ---------------------------------------------------------------------------
# Mode B state: snapshot of the settings.json values szSwap overwrites.
# ---------------------------------------------------------------------------

_STATE_FILENAME = "state.json"
_STATE_VERSION = 1


def _state_path(szswap_dir: Path | None = None) -> Path:
    sdir = szswap_dir if szswap_dir is not None else get_szswap_dir()
    return sdir / _STATE_FILENAME


def _load_state(path: Path) -> dict[str, Any]:
    state = _read_json_dict(path, strict=False)
    if not isinstance(state.get("hotswap"), dict):
        state["hotswap"] = {}
    return state


def _save_state(path: Path, state: dict[str, Any]) -> None:
    hotswap = state.get("hotswap")
    if isinstance(hotswap, dict) and hotswap:
        state["version"] = _STATE_VERSION
        _write_json_atomic(path, state)
        return
    try:
        path.unlink()
    except OSError:
        pass


def _claude_dir_key(claude_dir: Path) -> str:
    try:
        return str(claude_dir.resolve())
    except OSError:
        return str(claude_dir)


def _snapshot_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Record the pre-Hot-Swap values so `use off` can restore them exactly."""
    raw_env = settings.get("env")
    env_dict: dict[str, Any] = raw_env if isinstance(raw_env, dict) else {}
    saved_env: dict[str, Any] = {}
    for key in MANAGED_ENV_KEYS:
        saved_env[key] = env_dict.get(key) if key in env_dict else None

    raw_overrides = settings.get("modelOverrides")
    raw_permissions = settings.get("permissions")
    permissions = raw_permissions if isinstance(raw_permissions, dict) else {}
    saved_mode = permissions.get("defaultMode")
    return {
        "saved_env": saved_env,
        "saved_has_model_overrides": "modelOverrides" in settings,
        "saved_model_overrides": raw_overrides if isinstance(raw_overrides, dict) else {},
        "saved_has_permissions": "permissions" in settings,
        "saved_permissions_default_mode": saved_mode if isinstance(saved_mode, str) else None,
    }


def apply_hotswap(
    provider: ProviderConfig,
    claude_dir: Path | None = None,
    szswap_dir: Path | None = None,
) -> Path:
    """Apply Mode B hotswap directly to Claude Code's settings.json atomically."""
    if provider.target != "claude":
        raise EngineError(
            f"Provider '{provider.id}' targets Codex and is launch-only; "
            "hot-swap would rewrite ~/.codex/config.toml."
        )
    if provider.auth_mode not in AUTH_MODES:
        raise EngineError(f"Unsupported auth mode '{provider.auth_mode}'.")
    token = _require_token(provider)

    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    settings_path = cdir / "settings.json"
    settings = _read_json_dict(settings_path, strict=True)

    # Snapshot the previous values exactly once per Claude dir, before the first
    # overwrite, so `restore_anthropic` never destroys the user's own settings.
    state_file = _state_path(szswap_dir)
    state = _load_state(state_file)
    hotswap = state["hotswap"]
    dir_key = _claude_dir_key(cdir)
    created_entry = False
    if dir_key not in hotswap:
        hotswap[dir_key] = {
            "provider_id": provider.id,
            **_snapshot_settings(settings),
        }
        created_entry = True
        _save_state(state_file, state)

    raw_env = settings.get("env")
    env_dict: dict[str, Any] = dict(raw_env) if isinstance(raw_env, dict) else {}

    env_dict["ANTHROPIC_BASE_URL"] = provider.base_url
    if provider.auth_mode == "bearer":
        env_dict["ANTHROPIC_AUTH_TOKEN"] = token
        env_dict["ANTHROPIC_API_KEY"] = ""
    else:
        env_dict["ANTHROPIC_AUTH_TOKEN"] = ""
        env_dict["ANTHROPIC_API_KEY"] = token

    env_dict["ANTHROPIC_DEFAULT_OPUS_MODEL"] = ""
    env_dict["ANTHROPIC_DEFAULT_SONNET_MODEL"] = ""
    env_dict["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = ""
    env_dict["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    settings["env"] = env_dict

    if provider.model_overrides:
        settings["modelOverrides"] = dict(provider.model_overrides)
    else:
        settings.pop("modelOverrides", None)

    if provider.permission_mode:
        raw_permissions = settings.get("permissions")
        permissions: dict[str, Any] = (
            dict(raw_permissions) if isinstance(raw_permissions, dict) else {}
        )
        permissions["defaultMode"] = provider.permission_mode
        settings["permissions"] = permissions

    try:
        written = _write_json_atomic(settings_path, settings)
    except OSError:
        if created_entry:
            hotswap.pop(dir_key, None)
            _save_state(state_file, state)
        raise

    if not created_entry and isinstance(hotswap.get(dir_key), dict):
        hotswap[dir_key]["provider_id"] = provider.id
        _save_state(state_file, state)
    return written


def restore_anthropic(
    claude_dir: Path | None = None,
    szswap_dir: Path | None = None,
) -> Path:
    """Restore the settings.json values that existed before Hot-Swap was enabled."""
    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    settings_path = cdir / "settings.json"

    state_file = _state_path(szswap_dir)
    state = _load_state(state_file)
    hotswap = state["hotswap"]
    dir_key = _claude_dir_key(cdir)
    raw_entry = hotswap.get(dir_key)
    entry: dict[str, Any] | None = raw_entry if isinstance(raw_entry, dict) else None

    if not settings_path.exists():
        # Nothing to restore; never create a settings file just to write blanks.
        if entry is not None:
            hotswap.pop(dir_key, None)
            _save_state(state_file, state)
        return settings_path

    settings = _read_json_dict(settings_path, strict=True)
    raw_env = settings.get("env")
    env_dict: dict[str, Any] = dict(raw_env) if isinstance(raw_env, dict) else {}

    if entry is not None:
        saved_env = entry.get("saved_env")
        saved_env = saved_env if isinstance(saved_env, dict) else {}
        for key in MANAGED_ENV_KEYS:
            if key not in saved_env:
                continue
            previous = saved_env[key]
            if previous is None:
                env_dict.pop(key, None)
            else:
                env_dict[key] = previous
        if entry.get("saved_has_model_overrides"):
            saved_overrides = entry.get("saved_model_overrides")
            settings["modelOverrides"] = (
                dict(saved_overrides) if isinstance(saved_overrides, dict) else {}
            )
        else:
            settings.pop("modelOverrides", None)

        raw_permissions = settings.get("permissions")
        permissions: dict[str, Any] = (
            dict(raw_permissions) if isinstance(raw_permissions, dict) else {}
        )
        saved_mode = entry.get("saved_permissions_default_mode")
        if saved_mode is None:
            permissions.pop("defaultMode", None)
        else:
            permissions["defaultMode"] = saved_mode
        if permissions:
            settings["permissions"] = permissions
        else:
            settings.pop("permissions", None)
    else:
        # Legacy install (no snapshot): fall back to clearing managed keys only.
        for key in MANAGED_ENV_KEYS:
            env_dict[key] = ""
        settings.pop("modelOverrides", None)

    settings["env"] = env_dict
    written = _write_json_atomic(settings_path, settings)

    if entry is not None:
        hotswap.pop(dir_key, None)
        _save_state(state_file, state)
    return written
