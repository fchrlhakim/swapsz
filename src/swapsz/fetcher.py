"""Async/sync model discovery client with secret redaction."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from swapsz.config import AUTH_MODES, ConfigError, resolve_env_var, validate_base_url, validate_models_endpoint


class FetchError(RuntimeError):
    """Raised when fetching models from a provider fails."""


@dataclass
class FetchResult:
    """Result of a successful models list fetch."""

    models: list[str]
    endpoint_used: str
    status_code: int


_AUTH_HEADER_LEAK_RE = re.compile(
    r"(?i)(Bearer\s+|x-api-key\s*[:=]\s*)([^\s\"',;]+)"
)


def _sanitize_error(message: str, secret: str) -> str:
    """Remove any occurrence of the raw secret token from an error string."""
    sanitized = message
    if secret:
        sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _AUTH_HEADER_LEAK_RE.sub(r"\1[REDACTED]", sanitized)
    return sanitized


def build_models_url(base_url: str, models_endpoint: str = "/v1/models") -> str:
    base = validate_base_url(base_url)
    endpoint = validate_models_endpoint(models_endpoint)
    version = endpoint.split("/")[1]
    if version in {"v1", "v1beta"} and base.endswith("/" + version):
        base = base[: -len(version) - 1]
    return base + endpoint


async def _request_models(
    url: str, headers: dict[str, str], token: str, timeout: float,
    client: httpx.AsyncClient | None, parse: Callable[[object], list[str]],
) -> FetchResult:
    if not token.isascii() or not token.isprintable():
        raise FetchError("API key must be printable ASCII.")
    active = client if client is not None else httpx.AsyncClient()
    try:
        try:
            response = await active.get(url, headers=headers, timeout=timeout, follow_redirects=False)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise FetchError(_sanitize_error(f"Request to {url} failed: {exc}", token)) from None
        if not response.is_success:
            message = f"HTTP {response.status_code} from {url}"
            snippet = _sanitize_error(response.text, token).strip()[:200]
            if snippet:
                message += f": {snippet}"
            raise FetchError(_sanitize_error(message, token))
        try:
            payload = response.json()
        except ValueError:
            raise FetchError(f"Invalid JSON response from {url}.") from None
        return FetchResult(parse(payload), url, response.status_code)
    finally:
        if client is None:
            await active.aclose()


def parse_models_payload(payload: object) -> list[str]:
    """Extract a deduplicated, order-preserving list of model IDs from JSON payload."""
    items: list[object]
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("models"), list):
            items = payload["models"]
        else:
            raise FetchError("Unexpected models payload: expected 'data' or 'models' list.")
    elif isinstance(payload, list):
        items = payload
    else:
        raise FetchError("Unexpected models payload: expected JSON object or array.")

    seen: set[str] = set()
    models: list[str] = []
    for item in items:
        model_id = ""
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            raw = item.get("id") or item.get("name")
            if isinstance(raw, str):
                model_id = raw.strip()
        if model_id and model_id not in seen:
            seen.add(model_id)
            models.append(model_id)
    return models


async def fetch_models_async(
    base_url: str,
    auth_mode: str,
    auth_env: str,
    models_endpoint: str = "/v1/models",
    timeout: float = 15.0,
    client: httpx.AsyncClient | None = None,
    token: str | None = None,
) -> FetchResult:
    """Fetch available model IDs from a provider asynchronously.

    ``token`` lets callers (e.g. the editor) use a key that has not been stored
    yet; when omitted the key is resolved from the environment/secrets store.
    """
    if auth_mode not in AUTH_MODES:
        raise FetchError(f"Unsupported auth mode '{auth_mode}'.")

    if token is not None:
        token = token.strip()
        if not token:
            raise FetchError("API key is empty.")
    else:
        if not auth_env:
            raise FetchError("Provider auth_env is not configured.")
        token = resolve_env_var(auth_env)
        if not token:
            raise FetchError(
                f"No API key for '{auth_env}': export it or store it in the provider editor."
            )

    try:
        url = build_models_url(base_url, models_endpoint)
    except ConfigError as exc:
        raise FetchError(str(exc)) from None

    headers: dict[str, str] = {"Accept": "application/json"}
    if auth_mode == "bearer":
        headers["Authorization"] = f"Bearer {token}"
    else:
        headers["x-api-key"] = token
        headers["anthropic-version"] = "2023-06-01"

    return await _request_models(url, headers, token, timeout, client, parse_models_payload)


def _parse_gemini_payload(payload: object) -> list[str]:
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise FetchError("Unexpected Gemini models payload: expected a 'models' list.")
    models: list[str] = []
    seen: set[str] = set()
    for item in payload["models"]:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("id")
        if not isinstance(name, str):
            continue
        model_id = name.strip()
        if model_id.startswith("models/"):
            model_id = model_id[len("models/") :]
        if model_id and model_id not in seen:
            seen.add(model_id)
            models.append(model_id)
    return models


async def fetch_gemini_models_async(
    base_url: str,
    token: str,
    timeout: float = 15.0,
    client: httpx.AsyncClient | None = None,
) -> FetchResult:
    """Use only the native Gemini endpoint and header."""
    try:
        url = build_models_url(base_url, "/v1beta/models")
    except ConfigError as exc:
        raise FetchError(str(exc)) from None
    if not token.strip():
        raise FetchError("Gemini API key is empty.")
    headers = {"x-goog-api-key": token, "Accept": "application/json"}
    return await _request_models(url, headers, token, timeout, client, _parse_gemini_payload)


def fetch_gemini_models(
    base_url: str,
    token: str,
    timeout: float = 15.0,
) -> FetchResult:
    return asyncio.run(fetch_gemini_models_async(base_url, token, timeout=timeout))


def fetch_models(
    base_url: str,
    auth_mode: str,
    auth_env: str,
    models_endpoint: str = "/v1/models",
    timeout: float = 15.0,
    token: str | None = None,
) -> FetchResult:
    """Synchronous wrapper around fetch_models_async."""
    return asyncio.run(
        fetch_models_async(
            base_url=base_url,
            auth_mode=auth_mode,
            auth_env=auth_env,
            models_endpoint=models_endpoint,
            timeout=timeout,
            token=token,
        )
    )
