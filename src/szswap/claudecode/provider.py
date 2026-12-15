from __future__ import annotations

import copy
import os
import shutil
import subprocess
import sys

from pathlib import Path
from szswap.claudecode.settings import _read_settings, _write_json_atomic
from szswap.config import AUTH_MODES, AppConfig, ProviderConfig, get_claude_dir, get_szswap_dir
from szswap.runtime import EngineError, LaunchSpec, _has_cli_flag, _require_token
from typing import Any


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

    orig_settings = _read_settings(cdir / "settings.json")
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
    found = shutil.which("claude")
    if found:
        return found
    raise EngineError("Could not locate 'claude' executable on PATH.")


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
