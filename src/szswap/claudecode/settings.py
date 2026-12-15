from __future__ import annotations

import json
import os
import tempfile

from dataclasses import dataclass
from pathlib import Path
from szswap.config import AppConfig, get_claude_dir
from szswap.runtime import EngineError
from typing import Any


MANAGED_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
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


def _read_settings(path: Path) -> dict[str, Any]:
    data = _read_json_dict(path, strict=True)
    for key in ("env", "permissions", "modelOverrides"):
        if key in data and not isinstance(data[key], dict):
            raise EngineError(f"Expected an object for {key} in {path}.")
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
    settings = _read_settings(cdir / "settings.json")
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
