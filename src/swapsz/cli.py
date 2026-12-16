"""CLI entrypoint for swapsz."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from swapsz import __version__
from swapsz.accounts import (
    activate_account,
    activation_warnings,
    capture_account,
    list_accounts,
    login_capture,
    remove_account,
)
from swapsz.identity import AccountError, TARGETS, TARGET_LABELS
from swapsz.config import (
    AppConfig,
    ConfigError,
    ProviderConfig,
    check_env_status,
    default_env_name,
    resolve_env_var,
    delete_secret,
    env_value_source,
    load_config,
    save_config,
    save_secret,
)
from swapsz.antigravity.provider import run_antigravity_isolated
from swapsz.claudecode.hotswap import apply_hotswap, restore_anthropic
from swapsz.claudecode.provider import run_isolated
from swapsz.claudecode.settings import get_status
from swapsz.codex.provider import run_codex_isolated
from swapsz.runtime import EngineError
from swapsz.fetcher import FetchError, fetch_gemini_models, fetch_models
from swapsz.codex.sessions import (
    SessionError,
    list_codex_sessions,
    project_sessions,
    resume_codex_session,
)
from swapsz.ui.app import SwapSZApp
from swapsz.ui.theme import LaunchRequest


def _require_provider(cfg: AppConfig, provider_id: str) -> ProviderConfig:
    provider = cfg.providers.get(provider_id)
    if provider is None:
        available = ", ".join(sorted(cfg.providers.keys())) or "(none)"
        raise ConfigError(f"Unknown provider '{provider_id}'. Available: {available}")
    return provider


def _format_env_badge(var_name: str) -> str:
    is_set, length = check_env_status(var_name)
    if not is_set:
        return "NOT SET"
    source = env_value_source(var_name)
    label = {"env": "ENV", "store": "STORED"}.get(source or "", "SET")
    return f"{label} (len={length})"


def _launch(provider_id: str, cwd: Path | None, forwarded: list[str]) -> int:
    cfg = load_config()
    provider = _require_provider(cfg, provider_id)
    if provider.target == "codex":
        return run_codex_isolated(provider, cwd=cwd, codex_args=forwarded)
    if provider.target == "antigravity":
        return run_antigravity_isolated(provider, cwd=cwd, app_args=forwarded)
    return run_isolated(provider, cfg, cwd=cwd, claude_args=forwarded)


def _cmd_ui(mode: str = "home") -> int:
    result = SwapSZApp(initial_mode=mode).run()
    if isinstance(result, LaunchRequest):
        return _launch(result.provider_id, result.cwd, [])
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).expanduser() if args.dir else None
    return _launch(args.provider, cwd, args.claude_args)


def _cmd_use(args: argparse.Namespace) -> int:
    target = args.target.strip()
    if target.lower() == "off":
        settings_path = restore_anthropic()
        if settings_path.exists():
            print(f"Hot-Swap OFF (Anthropic Direct). Restored: {settings_path}")
        else:
            print("Hot-Swap OFF (Anthropic Direct). No settings.json found; nothing to restore.")
        return 0

    cfg = load_config()
    provider = _require_provider(cfg, target)
    if provider.target != "claude":
        raise ConfigError(
            f"Provider '{provider.id}' targets {provider.target} and is launch-only. "
            f"Run `swapsz run {provider.id}` instead of hot-swapping."
        )
    settings_path = apply_hotswap(provider)
    print(f"Hot-Swap ON: '{provider.id}' ({provider.display_name}).")
    print(f"  Base URL:  {provider.base_url}")
    print(f"  Auth:      {provider.auth_mode} via {provider.auth_env} [{_format_env_badge(provider.auth_env)}]")
    print(f"  Overrides: {len(provider.model_overrides)}")
    print(f"  Permission:{' (inherit)' if not provider.permission_mode else ' ' + provider.permission_mode}")
    print(f"  Updated:   {settings_path}")
    return 0


def _cmd_status() -> int:
    cfg = load_config()
    status = get_status(cfg)

    if status.mode == "anthropic":
        print("Hot-Swap:       OFF (Anthropic Direct)")
    else:
        matched = status.matched_provider_id or "custom"
        print(f"Hot-Swap:       ON ({matched}) -> {status.base_url}")
    print(f"Telemetry:      {'nonessential disabled' if status.nonessential_disabled else 'default'}")
    print(f"Claude Account: {status.account_email or 'not detected'}")
    print(f"Model:          {status.claude_default_model or '(default)'}")

    if status.model_overrides:
        print("Active Model Overrides:")
        for src, dst in sorted(status.model_overrides.items()):
            print(f"  {src} -> {dst}")
    else:
        print("Active Model Overrides: (none)")

    print("\nConfigured Providers:")
    if not cfg.providers:
        print("  (none)")
    else:
        for pid in sorted(cfg.providers.keys()):
            p = cfg.providers[pid]
            badge = _format_env_badge(p.auth_env)
            print(
                f"  - {p.id} ({p.display_name}) [{p.target}]: {p.base_url} "
                f"[{p.auth_env}: {badge}] ({len(p.model_overrides)} overrides)"
            )
    return 0


def _cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config()
    provider = _require_provider(cfg, args.provider)
    if provider.target == "antigravity" and provider.wire_protocol == "genai":
        token = resolve_env_var(provider.auth_env) or ""
        result = fetch_gemini_models(provider.base_url, token)
    else:
        result = fetch_models(
            base_url=provider.base_url,
            auth_mode=provider.auth_mode,
            auth_env=provider.auth_env,
            models_endpoint=provider.models_endpoint,
        )
    provider.cached_models = list(result.models)
    save_config(cfg)

    print(f"Fetched {len(result.models)} models for '{provider.id}' from {result.endpoint_used} (HTTP {result.status_code}).")
    sample = result.models[:10]
    for model_id in sample:
        print(f"  - {model_id}")
    if len(result.models) > len(sample):
        print(f"  ... (+{len(result.models) - len(sample)} more)")
    return 0


def _cmd_key(args: argparse.Namespace) -> int:
    import getpass

    cfg = load_config()
    provider = _require_provider(cfg, args.provider)

    if args.action == "clear":
        removed = delete_secret(provider.auth_env) if provider.auth_env else False
        if removed:
            print(f"Removed stored key for '{provider.auth_env}'.")
        else:
            print(f"No stored key for '{provider.auth_env or provider.id}'.")
        return 0

    if not provider.auth_env:
        provider.auth_env = default_env_name(provider.id)
        save_config(cfg)
        print(f"Using env var name '{provider.auth_env}'.")
    value = getpass.getpass(f"API key for '{provider.id}' ({provider.auth_env}): ")
    path = save_secret(provider.auth_env, value)
    print(f"Stored key for '{provider.auth_env}' in {path} (mode 600).")
    return 0


def _cmd_account(args: argparse.Namespace) -> int:
    action = getattr(args, "account_command", None)

    if action in (None, "list"):
        target = getattr(args, "target", None)
        records = list_accounts(target)
        if not records:
            hint = f" for {TARGET_LABELS[target]}" if target else ""
            print(f"No saved accounts{hint}. Capture the current login with:")
            print("  swapsz account capture codex work")
            return 0
        for item in records:
            mark = "*" if item.active else " "
            email = f" <{item.email}>" if item.email else ""
            plan = f" [{item.plan}]" if item.plan else ""
            print(f"{mark} {TARGET_LABELS[item.target]:<11} {item.account_id:<14} {item.label}{email}{plan}")
        return 0

    if action == "capture":
        record = capture_account(
            args.target,
            args.name,
            args.id,
            overwrite=args.overwrite,
        )
        print(
            f"Saved {TARGET_LABELS[record.target]} account '{record.account_id}'"
            f" ({record.label})."
        )
        if record.email:
            print(f"  Account: {record.email}")
        return 0

    if action == "login":
        if args.target == "codex":
            print(
                "Codex will open its sign-in flow in a separate CODEX_HOME; "
                "the current login stays untouched.",
                file=sys.stderr,
            )
        elif args.target == "antigravity":
            print(
                "Your browser will open for Antigravity sign-in. Finish there; "
                "the new login is saved afterwards.",
                file=sys.stderr,
            )
        else:
            print(
                "Claude Code will open. Type /login, sign in with the other account, "
                "then exit; the new login is saved afterwards.",
                file=sys.stderr,
            )
        record = login_capture(
            args.target,
            args.name,
            args.id,
            device_auth=getattr(args, "device_auth", False),
            overwrite=args.overwrite,
        )
        print(
            f"Saved {TARGET_LABELS[record.target]} account '{record.account_id}'"
            f" ({record.label})."
        )
        if record.email:
            print(f"  Account: {record.email}")
        return 0

    if action == "use":
        record = activate_account(
            args.target,
            args.name,
            allow_unsaved_current=args.allow_unsaved,
        )
        print(f"Switched {TARGET_LABELS[record.target]} to '{record.account_id}'.")
        print("  Restart running sessions (and the IDE extension) to pick it up.")
        for warning in activation_warnings(record.target):
            print(f"warning: {warning}", file=sys.stderr)
        return 0

    if action == "remove":
        removed = remove_account(args.target, args.name)
        if removed:
            print(f"Removed saved account '{args.name}'.")
        else:
            print(f"No saved account '{args.name}'.")
        return 0

    print(f"error: unknown account action '{action}'", file=sys.stderr)
    return 2


def _cmd_resume(args: argparse.Namespace) -> int:
    if args.all and args.project:
        raise SessionError("Choose either a project or --all.")
    folder = None
    project = args.project
    if project and (project in (".", "..") or os.path.dirname(project) or project.startswith("~")):
        folder, project = Path(project).expanduser().resolve(), None
    items = list_codex_sessions(cwd=folder, project=project, limit=None)
    if not args.all and not args.project:
        items = project_sessions(items, Path.cwd())
    if args.search:
        items = [item for item in items if item.matches(args.search)]
    if not items:
        print("No matching sessions. Try swapsz resume --all.")
        return 0

    def clean(text: str) -> str:
        return "".join(c if c.isprintable() else " " for c in text)

    for number, item in enumerate(items, 1):
        when = datetime.fromtimestamp(item.updated_at).strftime("%Y-%m-%d %H:%M")
        title = item.title or item.uuid[-8:]
        owner = item.owner_label or "unknown"
        print(f"{number:2}. {when}  {clean(item.cwd or '—')}  [{clean(owner)}]  {clean(title)[:80]}")
    if args.list or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 0
    try:
        choice = input("Session number (Enter to cancel) > ").strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if not choice:
        return 0
    if not choice.isdecimal() or len(choice) > len(str(len(items))) or not 1 <= int(choice) <= len(items):
        raise SessionError("Invalid session number.")
    selected = items[int(choice) - 1]
    return resume_codex_session(selected)


def _cmd_sessions(args: argparse.Namespace) -> int:
    cwd = None if args.all else Path.cwd()
    sessions = list_codex_sessions(cwd=cwd, limit=max(1, args.limit))
    if not sessions:
        scope = "any folder" if args.all else str(Path.cwd())
        print(f"No Codex sessions found for {scope}.")
        return 0

    print(f"{'WHEN':<12} {'PROJECT':<24} {'OWNER':<16} {'SIZE':>6}  SESSION")
    for item in sessions:
        when = datetime.fromtimestamp(item.updated_at).strftime("%m-%d %H:%M")
        owner = item.owner_label or (
            f"other {item.creator_account_id[:8]}" if item.creator_account_id else "unknown"
        )
        if item.owner_active:
            owner += " *"
        print(
            f"{when:<12} {item.project[:24]:<24} {owner[:16]:<16} "
            f"{item.size // 1024:>5}K  {item.uuid}"
        )
    print("\nResume with: codex resume <session>")
    print("Or pick by number with `swapsz resume --all`.")
    return 0


def _cmd_providers() -> int:
    cfg = load_config()
    if not cfg.providers:
        print("No providers configured. Run 'swapsz' to add one.")
        return 0

    for pid in sorted(cfg.providers.keys()):
        p = cfg.providers[pid]
        badge = _format_env_badge(p.auth_env)
        print(f"{p.id} ({p.display_name})")
        print(f"  Base URL:      {p.base_url}")
        print(f"  Target:        {p.target}")
        print(f"  Auth:          {p.auth_mode} via {p.auth_env} [{badge}]")
        print(f"  Permission:    {p.permission_mode or '(inherit)'}")
        print(f"  Cached Models: {len(p.cached_models)}")
        if p.model_overrides:
            print("  Model Overrides:")
            for src, dst in sorted(p.model_overrides.items()):
                print(f"    {src} -> {dst}")
        else:
            print("  Model Overrides: (none)")
    return 0


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("provider", help="Provider ID to launch")
    parser.add_argument(
        "--dir",
        dest="dir",
        default=None,
        help="Working directory for Claude Code (defaults to the current directory)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swapsz",
        description="Provider & account switcher for Claude Code, Codex and Antigravity",
    )
    parser.add_argument("--version", action="version", version=f"swapsz {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_ui = sub.add_parser("ui", help="Launch the interactive TUI (default)")
    p_ui.add_argument(
        "--mode",
        choices=["home", "providers", "accounts", "sessions"],
        default="home",
        help="Start view: the mode menu (default), providers, accounts or sessions",
    )

    p_run = sub.add_parser(
        "run", help="Launch an isolated Claude Code or Codex session for a provider"
    )
    _add_run_arguments(p_run)

    p_use = sub.add_parser(
        "use",
        help="Toggle Hot-Swap (~/.claude/settings.json) to a provider, or 'off'",
    )
    p_use.add_argument("target", help="Provider ID or 'off'")

    sub.add_parser("status", help="Show Hot-Swap status, Claude account, and configured providers")
    p_fetch = sub.add_parser("fetch", help="Fetch and cache available models for a provider")
    p_fetch.add_argument("provider", help="Provider ID")

    p_key = sub.add_parser(
        "key",
        help="Store or clear a provider API key in ~/.szswap/secrets.json (mode 0600)",
    )
    p_key.add_argument("action", choices=["set", "clear"], help="'set' prompts securely, 'clear' removes")
    p_key.add_argument("provider", help="Provider ID")

    p_account = sub.add_parser(
        "account",
        help="Capture and switch Claude Code / Codex logins (separate from providers)",
    )
    account_sub = p_account.add_subparsers(dest="account_command")

    p_account_list = account_sub.add_parser("list", help="List saved accounts")
    p_account_list.add_argument("target", nargs="?", choices=TARGETS)

    p_account_capture = account_sub.add_parser(
        "capture", help="Save the login that is active right now"
    )
    p_account_capture.add_argument("target", choices=TARGETS)
    p_account_capture.add_argument("name", help="Short name, e.g. work or personal")
    p_account_capture.add_argument("--id", dest="id", default=None, help="Override the account id")
    p_account_capture.add_argument("--overwrite", action="store_true")

    p_account_login = account_sub.add_parser(
        "login", help="Sign in to another account and save it"
    )
    p_account_login.add_argument("target", choices=TARGETS)
    p_account_login.add_argument("name", help="Short name, e.g. work")
    p_account_login.add_argument("--id", dest="id", default=None)
    p_account_login.add_argument(
        "--device-auth",
        action="store_true",
        help="Codex only: use device-code login when no browser is available",
    )
    p_account_login.add_argument("--overwrite", action="store_true")

    p_account_use = account_sub.add_parser("use", help="Switch to a saved account")
    p_account_use.add_argument("target", choices=TARGETS)
    p_account_use.add_argument("name", help="Account id, label, or email")
    p_account_use.add_argument(
        "--allow-unsaved",
        action="store_true",
        help="Switch even when the current login was never captured",
    )

    p_account_remove = account_sub.add_parser("remove", help="Delete a saved account")
    p_account_remove.add_argument("target", choices=TARGETS)
    p_account_remove.add_argument("name")

    resume = sub.add_parser("resume", help="Pick a local Codex session by number")
    resume.add_argument("project", nargs="?", help="Project folder name or path")
    resume.add_argument("-a", "--all", action="store_true", help="Include every folder")
    resume.add_argument("-s", "--search", help="Filter by title, path, account or UUID")
    resume.add_argument("-l", "--list", action="store_true", help="Only list matching sessions")

    p_sessions = sub.add_parser(
        "sessions", help="List Codex sessions, including those from other accounts"
    )
    p_sessions.add_argument(
        "--all", action="store_true", help="Every folder, not just the current one"
    )
    p_sessions.add_argument("--limit", type=int, default=50, help="Maximum rows (default 50)")

    sub.add_parser("providers", help="List configured providers and model overrides")

    return parser


def _parse_run_argv(argv: list[str]) -> argparse.Namespace:
    """Parse `run` separately so every non-swapsz flag is forwarded to claude verbatim.

    argparse's REMAINDER (and parse_known_args ordering) would otherwise swallow
    swapsz's own `--dir` option or drop non-flag arguments out of order.
    """
    run_parser = argparse.ArgumentParser(
        prog="swapsz run",
        description="Launch an isolated Claude Code or Codex session for a provider. "
        "Any unrecognized argument is forwarded to the CLI.",
    )
    _add_run_arguments(run_parser)
    args, rest = run_parser.parse_known_args(argv)
    args.command = "run"
    args.claude_args = rest
    return args


def _split_passthrough(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split argv at the first bare '--' so claude args can never be eaten by argparse."""
    if "--" not in argv:
        return argv, []
    split_at = argv.index("--")
    return argv[:split_at], argv[split_at + 1 :]


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser_argv, passthrough = _split_passthrough(raw)

    if parser_argv[:1] == ["run"]:
        try:
            args = _parse_run_argv(parser_argv[1:])
        except SystemExit as exc:
            return int(exc.code or 0)
        args.claude_args = passthrough + list(args.claude_args or [])
        unknown: list[str] = []
    else:
        parser = build_parser()
        args, unknown = parser.parse_known_args(parser_argv)

    if args.command != "run" and unknown:
        print(f"error: unrecognized arguments: {' '.join(unknown)}", file=sys.stderr)
        return 2

    try:
        if args.command is None or args.command == "ui":
            return _cmd_ui(getattr(args, "mode", "home"))
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "use":
            return _cmd_use(args)
        if args.command == "status":
            return _cmd_status()
        if args.command == "fetch":
            return _cmd_fetch(args)
        if args.command == "key":
            return _cmd_key(args)
        if args.command == "account":
            return _cmd_account(args)
        if args.command == "resume":
            return _cmd_resume(args)
        if args.command == "sessions":
            return _cmd_sessions(args)
        if args.command == "providers":
            return _cmd_providers()
        print(f"error: unknown command '{args.command}'", file=sys.stderr)
        return 2
    except (ConfigError, FetchError, EngineError, AccountError, SessionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
