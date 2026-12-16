from __future__ import annotations


from pathlib import Path
from swapsz.claudecode.settings import (
    MANAGED_ENV_KEYS,
    _read_json_dict,
    _read_settings,
    _write_json_atomic,
)
from swapsz.config import AUTH_MODES, ProviderConfig, get_claude_dir, get_swapsz_dir
from swapsz.runtime import EngineError, _require_token
from typing import Any


_STATE_FILENAME = "state.json"


_STATE_VERSION = 1


def _state_path(swapsz_dir: Path | None = None) -> Path:
    sdir = swapsz_dir if swapsz_dir is not None else get_swapsz_dir()
    return sdir / _STATE_FILENAME


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"hotswap": {}}
    state = _read_json_dict(path, strict=True)
    if state.get("version") != _STATE_VERSION or not isinstance(state.get("hotswap"), dict):
        raise EngineError(f"Invalid hot-swap state in {path}.")
    for entry in state["hotswap"].values():
        if not (isinstance(entry, dict) and isinstance(entry.get("saved_env"), dict)
                and set(MANAGED_ENV_KEYS) <= entry["saved_env"].keys()
                and isinstance(entry.get("saved_has_model_overrides"), bool)
                and isinstance(entry.get("saved_model_overrides"), dict)
                and isinstance(entry.get("saved_has_permissions"), bool)
                and "saved_permissions_default_mode" in entry
                and isinstance(entry["saved_permissions_default_mode"], (str, type(None)))):
            raise EngineError(f"Incomplete hot-swap snapshot in {path}.")
    return state


def _save_state(path: Path, state: dict[str, Any]) -> None:
    hotswap = state.get("hotswap")
    if isinstance(hotswap, dict) and hotswap:
        state["version"] = _STATE_VERSION
        _write_json_atomic(path, state)
        return
    path.unlink(missing_ok=True)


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


def _set_permissions(settings: dict[str, Any], snapshot: dict[str, Any], mode: str = "") -> None:
    """Inherit the original mode, even when changing providers mid-swap."""
    permissions = dict(settings.get("permissions", {}))
    value = mode or snapshot["saved_permissions_default_mode"]
    if value is None:
        permissions.pop("defaultMode", None)
    else:
        permissions["defaultMode"] = value
    if permissions or snapshot["saved_has_permissions"]:
        settings["permissions"] = permissions
    else:
        settings.pop("permissions", None)


def apply_hotswap(
    provider: ProviderConfig,
    claude_dir: Path | None = None,
    swapsz_dir: Path | None = None,
) -> Path:
    """Apply Mode B hotswap directly to Claude Code's settings.json atomically."""
    if provider.target != "claude":
        raise EngineError(
            f"Provider '{provider.id}' targets {provider.target} and is launch-only."
        )
    if provider.auth_mode not in AUTH_MODES:
        raise EngineError(f"Unsupported auth mode '{provider.auth_mode}'.")
    token = _require_token(provider)

    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    settings_path = cdir / "settings.json"
    settings = _read_settings(settings_path)

    # Snapshot the previous values exactly once per Claude dir, before the first
    # overwrite, so `restore_anthropic` never destroys the user's own settings.
    state_file = _state_path(swapsz_dir)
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

    _set_permissions(settings, hotswap[dir_key], provider.permission_mode)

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
    swapsz_dir: Path | None = None,
) -> Path:
    """Restore the settings.json values that existed before Hot-Swap was enabled."""
    cdir = claude_dir if claude_dir is not None else get_claude_dir()
    settings_path = cdir / "settings.json"

    state_file = _state_path(swapsz_dir)
    state = _load_state(state_file)
    hotswap = state["hotswap"]
    dir_key = _claude_dir_key(cdir)
    entry = hotswap.get(dir_key)
    if entry is None:
        if not settings_path.exists():
            return settings_path
        raise EngineError("No hot-swap snapshot for this folder. Settings left unchanged.")
    if not settings_path.exists():
        raise EngineError("Settings file missing. The hot-swap snapshot was preserved.")

    settings = _read_settings(settings_path)
    env_dict = dict(settings.get("env", {}))
    for key in MANAGED_ENV_KEYS:
        previous = entry["saved_env"][key]
        if previous is None:
            env_dict.pop(key, None)
        else:
            env_dict[key] = previous
    if entry["saved_has_model_overrides"]:
        settings["modelOverrides"] = entry["saved_model_overrides"]
    else:
        settings.pop("modelOverrides", None)
    _set_permissions(settings, entry)
    settings["env"] = env_dict
    written = _write_json_atomic(settings_path, settings)

    hotswap.pop(dir_key)
    _save_state(state_file, state)
    return written
