from __future__ import annotations


from dataclasses import dataclass
from pathlib import Path
from swapsz.config import ProviderConfig, resolve_env_var


class EngineError(RuntimeError):
    """Raised when profile preparation, launch, or hotswap operations fail."""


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
            "environment or paste it in the provider editor (swapsz)."
        )
    return token


def _has_cli_flag(args: list[str], flag: str) -> bool:
    return any(arg == flag or arg.startswith(f"{flag}=") for arg in args)
