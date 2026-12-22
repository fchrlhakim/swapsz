from __future__ import annotations

import json
import os
import re
from contextlib import nullcontext
from pathlib import Path

from swapsz.antigravity import auth as antigravity
from swapsz.claudecode import auth as claudecode
from swapsz.codex import auth as codex
from swapsz.codex import switch as codex_switch
from swapsz.identity import (
    AccountError,
    AccountRecord,
    UnsavedCurrentLogin,
    TARGETS,
    TARGET_ANTIGRAVITY,
    TARGET_CLAUDE,
    TARGET_CODEX,
    TARGET_LABELS,
    _ACCOUNT_ID_RE,
    _Payload,
    _now,
    _write_private,
    accounts_root,
    validate_target,
)


def _slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")
    return slug[:48]


def validate_account_id(account_id: str) -> str:
    cleaned = (account_id or "").strip()
    if not _ACCOUNT_ID_RE.fullmatch(cleaned):
        raise AccountError(
            "Account id must match ^[a-z0-9][a-z0-9_-]{0,47}$ "
            "(lowercase letters, digits, '-' and '_')."
        )
    return cleaned


def _account_dir(target: str, account_id: str) -> Path:
    return accounts_root() / validate_target(target) / validate_account_id(account_id)


def _record_path(target: str, account_id: str) -> Path:
    return _account_dir(target, account_id) / "account.json"


def _credentials_path(target: str, account_id: str) -> Path:
    return _account_dir(target, account_id) / "credentials"


_BACKENDS = {
    TARGET_CLAUDE: claudecode,
    TARGET_CODEX: codex,
    TARGET_ANTIGRAVITY: antigravity,
}


def _capture_current(target: str) -> _Payload:
    return _BACKENDS[validate_target(target)].capture()


def _read_record(target: str, account_id: str) -> AccountRecord | None:
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        return None
    path = _record_path(target, account_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return AccountRecord(
            target=target,
            account_id=str(data.get("id") or account_id),
            label=str(data.get("label") or account_id),
            email=data.get("email") if isinstance(data.get("email"), str) else None,
            plan=data.get("plan") if isinstance(data.get("plan"), str) else None,
            identity=str(data.get("identity") or ""),
            captured_at=str(data.get("captured_at") or ""),
            meta=data.get("meta") if isinstance(data.get("meta"), dict) else {},
        )
    except (TypeError, ValueError):
        return None


def _write_record(record: AccountRecord, credentials: str) -> None:
    directory = _account_dir(record.target, record.account_id)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)
    except OSError:
        pass
    payload = {
        "schema": 1,
        "target": record.target,
        "id": record.account_id,
        "label": record.label,
        "email": record.email,
        "plan": record.plan,
        "identity": record.identity,
        "captured_at": record.captured_at,
        "meta": record.meta,
    }
    _write_private(_record_path(record.target, record.account_id), json.dumps(payload, indent=2) + "\n")
    _write_private(_credentials_path(record.target, record.account_id), credentials)


def _current_identity(target: str) -> str | None:
    try:
        return _BACKENDS[validate_target(target)].current_identity()
    except AccountError:
        return None


def _stored_credentials(target: str, account_id: str) -> str | None:
    path = _credentials_path(target, account_id)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def list_accounts(target: str | None = None, *, mark_active: bool = True) -> list[AccountRecord]:
    """List stored accounts, marking the one currently logged in."""
    targets = (validate_target(target),) if target else TARGETS
    records: list[AccountRecord] = []
    for item_target in targets:
        root = accounts_root() / item_target
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            # In-progress sign-ins live in ".login-*" temp homes; skip anything
            # that is not a valid account directory.
            if not child.is_dir() or not _ACCOUNT_ID_RE.fullmatch(child.name):
                continue
            record = _read_record(item_target, child.name)
            if record is not None:
                records.append(record)

    if not mark_active:
        return records

    for item_target in targets:
        identity = _current_identity(item_target)
        if not identity:
            continue
        for record in records:
            if record.target == item_target and record.identity == identity:
                record.active = True
    return records


def find_account(target: str, query: str) -> AccountRecord:
    """Resolve an account by id, label (case-insensitive), or email.

    Ambiguous names are rejected: with several workspaces on one email (or an
    alias shared by accident) the user must pick the account id.
    """
    wanted = query.strip()
    if not wanted:
        raise AccountError("Account name is required.")
    lowered = wanted.lower()
    records = list_accounts(target, mark_active=False)

    for record in records:
        if record.account_id == wanted:
            return record

    matches = [
        record
        for record in records
        if record.label.lower() == lowered
        or (record.email is not None and record.email.lower() == lowered)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(sorted(record.account_id for record in matches))
        raise AccountError(
            f"'{wanted}' matches several {TARGET_LABELS[target]} accounts ({ids}). "
            "Use the account id instead."
        )
    raise AccountError(
        f"No '{wanted}' account for {TARGET_LABELS[target]}. "
        "Run `swapsz account list` to see the saved ones."
    )


def activation_warnings(target: str) -> list[str]:
    """Shell variables and background processes that could override the account."""
    validate_target(target)
    names = _BACKENDS[target].OVERRIDE_ENV
    found = [name for name in names if os.environ.get(name)]

    warnings: list[str] = []
    if found:
        joined = ", ".join(found)
        if target == TARGET_CODEX:
            warnings.append(
                f"{joined} is set in this shell and can override the Codex login. "
                "Unset it (or start Codex from a clean shell) to use the switched account."
            )
        elif target == TARGET_ANTIGRAVITY:
            warnings.append(
                f"{joined} is set, so agy runs in Gemini API-key mode and ignores the "
                "Google account login. Unset it to use the switched account."
            )
        else:
            warnings.append(
                f"{joined} is set and may take precedence over the Claude Code login "
                "(a provider hot-swap or shell export wins over the account)."
            )

    if target == TARGET_ANTIGRAVITY and antigravity.antigravity_running():
        warnings.append(
            "Antigravity.app / its language server is running and caches the old "
            "login. Quit the app completely (Cmd-Q) and any agy session, then "
            "reopen it."
        )
    return warnings


def capture_account(
    target: str,
    label: str,
    account_id: str | None = None,
    *,
    overwrite: bool = False,
) -> AccountRecord:
    """Save the login that is active right now under a name."""
    payload = _capture_current(target)
    return _store_payload(target, payload, label, account_id, overwrite=overwrite)


def _store_payload(
    target: str,
    payload: _Payload,
    label: str,
    account_id: str | None,
    *,
    overwrite: bool = False,
) -> AccountRecord:
    validate_target(target)
    name = label.strip()
    if not name:
        raise AccountError("Account name is required.")
    slug = validate_account_id(account_id) if account_id else _slugify(name)
    if not slug:
        raise AccountError("Account name must contain letters or digits.")

    existing = _read_record(target, slug)
    if existing is not None and not overwrite:
        raise AccountError(
            f"Account '{slug}' already exists. Use another name or pass --overwrite."
        )

    # If the same login is already stored under another name, refresh that slot
    # instead of creating a duplicate.
    if not overwrite:
        for record in list_accounts(target, mark_active=False):
            if record.identity == payload.identity and record.account_id != slug:
                updated = AccountRecord(
                    target=target,
                    account_id=record.account_id,
                    label=record.label,
                    email=payload.email,
                    plan=payload.plan,
                    identity=payload.identity,
                    captured_at=_now(),
                    meta=payload.meta,
                )
                _write_record(updated, payload.credentials)
                return updated

    record = AccountRecord(
        target=target,
        account_id=slug,
        label=name,
        email=payload.email,
        plan=payload.plan,
        identity=payload.identity,
        captured_at=_now(),
        meta=payload.meta,
    )
    _write_record(record, payload.credentials)
    return record


def login_capture(
    target: str,
    label: str,
    account_id: str | None = None,
    *,
    device_auth: bool = False,
    overwrite: bool = False,
) -> AccountRecord:
    """Sign in to another account and save it.

    Codex runs `codex login` in a throwaway ``CODEX_HOME`` (file store), so the
    active login is never signed out. Claude Code runs its official browser
    flow (``claude auth login``); the new login becomes current, and every
    previously saved account stays untouched.
    """
    payload = _BACKENDS[validate_target(target)].login(device_auth=device_auth)
    return _store_payload(target, payload, label, account_id, overwrite=overwrite)


def sync_current(target: str) -> AccountRecord | None:
    """Persist refreshed credentials from the live login back into its slot."""
    validate_target(target)
    try:
        payload = _capture_current(target)
    except AccountError:
        return None
    for record in list_accounts(target, mark_active=False):
        if record.identity != payload.identity:
            continue
        stored = _stored_credentials(target, record.account_id)
        if stored == payload.credentials:
            return record
        updated = AccountRecord(
            target=target,
            account_id=record.account_id,
            label=record.label,
            email=payload.email,
            plan=payload.plan,
            identity=payload.identity,
            captured_at=_now(),
            meta=payload.meta,
        )
        _write_record(updated, payload.credentials)
        return updated
    return None


def activate_account(
    target: str,
    account_id: str,
    *,
    allow_unsaved_current: bool = False,
) -> AccountRecord:
    """Make a stored login the active one for the selected application."""
    with codex_switch.switch_lock() if target == TARGET_CODEX else nullcontext():
        return _activate_locked(target, account_id, allow_unsaved_current)


def _activate_locked(target: str, account_id: str, allow_unsaved_current: bool) -> AccountRecord:
    record = find_account(target, account_id)
    credentials = _stored_credentials(target, record.account_id)
    if credentials is None:
        raise AccountError(
            f"Account '{record.account_id}' has no stored credential file. Re-capture it."
        )

    # Keep the outgoing login fresh before replacing it.
    if target == TARGET_CODEX:
        current = codex.validate_switch(credentials, record.identity)
    else:
        current = _current_identity(target)
    synced = sync_current(target) if current else None
    if current and synced is None and not allow_unsaved_current:
        raise UnsavedCurrentLogin(
            "The current login is not saved as an account. Capture it first "
            f"(`swapsz account capture {target} <name>`) so switching back is possible. "
            "If that login is revoked or banned, pass --allow-unsaved."
        )

    if synced and synced.account_id == record.account_id:
        return synced
    if target == TARGET_CODEX:
        previous = codex_switch.prepare_switch(current)
        if synced and sync_current(target) is None:
            raise AccountError("Could not sync the outgoing Codex login after shutdown.")
        codex_switch.commit_switch(credentials, previous)
    else:
        _BACKENDS[target].apply(credentials, record.meta)
    return record


def remove_account(target: str, account_id: str) -> bool:
    record = find_account(target, account_id)
    directory = _account_dir(target, record.account_id)
    if not directory.is_dir():
        return False
    for child in directory.iterdir():
        try:
            child.unlink()
        except OSError as exc:
            raise AccountError(f"Could not remove {child}: {exc}") from exc
    try:
        directory.rmdir()
    except OSError as exc:
        raise AccountError(f"Could not remove {directory}: {exc}") from exc
    return True


def active_account(target: str) -> AccountRecord | None:
    for record in list_accounts(target):
        if record.active:
            return record
    return None
