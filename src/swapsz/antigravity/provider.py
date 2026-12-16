from __future__ import annotations

import os
import shutil
import subprocess

from pathlib import Path
from swapsz.antigravity.auth import antigravity_running
from swapsz.config import ProviderConfig, get_swapsz_dir
from swapsz.runtime import EngineError, LaunchSpec, _require_token


def list_antigravity_models() -> list[tuple[str, str]]:
    """Read the local catalog without sending provider secrets to the helper."""
    binary = shutil.which("agy")
    if not binary:
        raise EngineError("Install agy to load Antigravity model slots.")
    env = dict(os.environ)
    for name in ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_API_KEY"):
        env.pop(name, None)
    try:
        result = subprocess.run(
            [binary, "models"], capture_output=True, text=True,
            timeout=30, check=True, env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EngineError("Could not load the local agy model list.") from exc
    rows = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip():
            rows.append((parts[0].strip(), parts[1].strip() or parts[0].strip()))
    if not rows:
        raise EngineError("agy returned no model slots.")
    return rows


def _resolve_antigravity_app() -> str:
    override = os.environ.get("SWAPSZ_ANTIGRAVITY_APP", "").strip()
    if override:
        if not Path(override).is_file():
            raise EngineError("SWAPSZ_ANTIGRAVITY_APP does not point to an executable file.")
        return override
    candidates = [
        Path("/Applications/Antigravity.app/Contents/MacOS/Antigravity"),
        Path.home() / "Applications/Antigravity.app/Contents/MacOS/Antigravity",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise EngineError(
        "Could not locate Antigravity.app. Set SWAPSZ_ANTIGRAVITY_APP to its executable."
    )


def build_antigravity_launch_spec(
    provider: ProviderConfig,
    cwd: Path | None = None,
    app_args: list[str] | None = None,
    swapsz_dir: Path | None = None,
) -> LaunchSpec:
    """Launch Antigravity.app against an enterprise gateway via env only."""
    if provider.target != "antigravity":
        raise EngineError(f"Provider '{provider.id}' does not target Antigravity.")
    if provider.auth_mode != "bearer":
        raise EngineError("Antigravity providers must use auth mode 'bearer'.")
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

    sdir = swapsz_dir if swapsz_dir is not None else get_swapsz_dir()
    profile_dir = sdir / "profiles" / "antigravity" / provider.id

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


def run_antigravity_isolated(
    provider: ProviderConfig,
    cwd: Path | None = None,
    app_args: list[str] | None = None,
) -> int:
    spec = build_antigravity_launch_spec(provider, cwd=cwd, app_args=app_args)
    try:
        completed = subprocess.run(spec.command, env=spec.env, cwd=spec.cwd)
    except OSError as exc:
        raise EngineError(f"Failed to launch '{spec.command[0]}': {exc}") from exc
    return completed.returncode
