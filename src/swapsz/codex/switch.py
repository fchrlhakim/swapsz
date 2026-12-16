"""Serialize swapsz switches sharing a Codex home and verify the live file."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from swapsz.codex import auth
from swapsz.identity import AccountError, _write_private


@contextmanager
def switch_lock() -> Iterator[None]:
    home = auth.get_codex_home()
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(home / ".szswap-switch.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise AccountError("Cannot open the Codex switch lock.") from exc
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AccountError("Cannot lock Codex. Another switch may be running. Retry shortly.") from exc
        yield
    finally:
        # Keep the inode stable for contenders. Exit also releases the kernel lock.
        os.close(fd)


def _snapshot() -> str | None:
    try:
        return auth._codex_auth_file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise AccountError("Cannot verify the live Codex login.") from exc


def prepare_switch(current: str | None) -> str | None:
    auth._stop_codex_daemon()
    # Shutdown can flush a refreshed token. Keep that version for recovery.
    previous = _snapshot()
    identity = auth._codex_identity(previous) if previous is not None else None
    if identity != current:
        raise AccountError("Codex login changed during shutdown. Check the active account and retry.")
    return previous


def commit_switch(credentials: str, previous: str | None) -> None:
    if _snapshot() != previous:
        raise AccountError("Codex login changed before switching. Check the active account and retry.")
    try:
        auth._codex_write(credentials)
        if _snapshot() != credentials:
            raise AccountError("Codex login changed during verification.")
    except (AccountError, OSError) as exc:
        try:
            live = _snapshot()
            if live == previous:
                raise AccountError("Codex switch failed. Previous login unchanged.") from exc
            if live != credentials:
                raise AccountError("Unexpected Codex login. Left it untouched. Check the active account.") from exc
            path = auth._codex_auth_file()
            if previous is None:
                path.unlink()
            else:
                _write_private(path, previous)
            if _snapshot() != previous:
                raise AccountError("Could not verify recovery. Check the active Codex login.")
        except OSError as recovery_error:
            raise AccountError("Codex recovery failed. Check the active login before retrying.") from recovery_error
        raise AccountError("Codex switch failed. Previous login state restored.") from exc
