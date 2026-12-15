from __future__ import annotations

import os
import subprocess
import sys

from szswap.identity import AccountError


CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"


ANTIGRAVITY_KEYCHAIN_SERVICE = "gemini"


ANTIGRAVITY_KEYCHAIN_ACCOUNT = "antigravity"


_SECURITY = "/usr/bin/security"


_SECURITY_TIMEOUT = 10.0


_SECURITY_STDIN_LIMIT = 4096 - 64


def _use_keychain() -> bool:
    """Claude Code uses the macOS Keychain for its default profile."""
    return sys.platform == "darwin"


def _keychain_account_name() -> str:
    user = os.environ.get("USER", "").strip()
    if user:
        return user
    import getpass
    try:
        return getpass.getuser()
    except (OSError, KeyError) as exc:
        raise AccountError("Cannot identify the current Keychain user.") from exc


def _keychain_read(
    service: str = CLAUDE_KEYCHAIN_SERVICE, account: str | None = None
) -> str:
    resolved_account = account or _keychain_account_name()
    try:
        result = subprocess.run(
            [
                _SECURITY,
                "find-generic-password",
                "-a",
                resolved_account,
                "-w",
                "-s",
                service,
            ],
            capture_output=True,
            text=True,
            timeout=_SECURITY_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccountError(f"Could not read the macOS Keychain: {exc}") from exc
    if result.returncode == 0:
        return result.stdout.removesuffix("\n")
    if result.returncode == 44:
        raise AccountError(
            f"No saved login: Keychain item '{service}/{resolved_account}' "
            "was not found (not logged in)."
        )
    raise AccountError(
        f"Could not read the Keychain item '{service}/{resolved_account}' "
        f"(rc={result.returncode}): {result.stderr.strip()}"
    )


def _keychain_write(
    value: str, service: str = CLAUDE_KEYCHAIN_SERVICE, account: str | None = None
) -> None:
    """Create or replace a Keychain generic-password item."""
    hex_value = value.encode("utf-8").hex()
    account_name = account or _keychain_account_name()
    command = (
        f'add-generic-password -U -a "{account_name}" '
        f'-s "{service}" -X {hex_value}\n'
    )
    try:
        if len(command.encode("utf-8")) <= _SECURITY_STDIN_LIMIT:
            result = subprocess.run(
                [_SECURITY, "-i"],
                input=command,
                capture_output=True,
                text=True,
                timeout=_SECURITY_TIMEOUT,
                check=False,
            )
        else:  # pragma: no cover - credentials are far below the limit
            result = subprocess.run(
                [
                    _SECURITY,
                    "add-generic-password",
                    "-U",
                    "-a",
                    account_name,
                    "-s",
                    service,
                    "-X",
                    hex_value,
                ],
                capture_output=True,
                text=True,
                timeout=_SECURITY_TIMEOUT,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccountError(f"Could not write the macOS Keychain: {exc}") from exc
    if result.returncode != 0:
        raise AccountError(
            f"Could not update the Keychain item '{service}/{account_name}' "
            f"(rc={result.returncode}): {result.stderr.strip()}"
        )
