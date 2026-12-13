# szSwap

Safe multi-provider and model-override switcher for [Claude Code](https://docs.anthropic.com/en/docs/claude-code).

Switch between third-party Anthropic-compatible gateways and your default Anthropic account from a Textual TUI or CLI without manually editing `~/.claude/settings.json`.

## Features

- **Mode A — Isolated launch (`szswap run`)**: Prepares a per-provider `CLAUDE_CONFIG_DIR` under `~/.szswap/profiles/<id>`, links/copies safe Claude Code directories and settings, and injects API credentials via process environment variables only (raw tokens are never written to disk).
- **Mode B — Hot-Swap (`szswap use`)**: Atomically updates `~/.claude/settings.json` with a provider's base URL, auth credentials, and `modelOverrides`. Restore default Anthropic settings with `szswap use off`.
- **Accounts (`szswap account …` / TUI `Accounts`)**: Captures the current Claude Code or Codex login and switches between saved ones (personal, work, …) without logging out. Separate from providers: this swaps the *subscription login*, not the API gateway.
- **Interactive TUI (`szswap` / `szswap ui`)**: A landing screen first asks whether you want **Providers & Mapping** or **Accounts**; then manage providers, fetch models, map overrides, launch isolated sessions, toggle Hot-Swap, or switch logins.
- **Model discovery (`szswap fetch`)**: Queries `<base_url>/v1/models` and caches available models per provider.
- **Env-var-only secret references**: `~/.szswap/config.toml` stores only environment variable names (`auth_env`), never raw API keys. On Windows, user/machine registry environment variables are also resolved.

## Requirements

- Python 3.12+ (also required when installing through npm/bun)
- Claude Code CLI (`claude`) available on `PATH`

## Installation

szSwap is a Python program. Any of these installers give you the same `szswap`
command — pick whatever you already use.

### Python installers

```bash
uv tool install .                                       # from a checkout
uv tool install git+https://github.com/seiz888/szswap   # from git
pipx install .                                          # or from git
pip install --user .                                    # plain pip
```

After a plain `pip install` you can also run it as a module:

```bash
python -m szswap status
```

### npm / bun

```bash
npm install -g .        # from a checkout
bun add -g .
npx szswap --help       # without installing globally
bunx szswap --help
```

The npm/bun package is a thin wrapper around the Python program: it creates a
private virtualenv at `~/.szswap/venv` (override with `SZSWAP_VENV`), installs
the Python sources into it — using `uv` when available, `pip` otherwise — and
reuses it for every later run. Nothing runs at install time; the first `szswap`
invocation performs the one-time setup, so `postinstall` restrictions (bun
blocks them by default) and npm's git-install lifecycle bug do not matter.

### From source (development)

```bash
uv sync --extra dev
uv run szswap
# or
pip install -e ".[dev]"
pytest -q
```

Packaging entry points:

```bash
uv build                     # dist/szswap-<version>.tar.gz + .whl
npm pack                     # szswap-<version>.tgz for the npm/bun wrapper
```

## Quickstart

1. Run `szswap`. The first screen asks which mode you want:

   - **Providers & Mapping** — API gateways plus Claude model overrides;
   - **Accounts** — which Claude Code / Codex login is active.

   `p` / `a` jump straight to a mode, `Esc` inside the TUI returns to the menu,
   and `szswap ui --mode providers|accounts` skips the menu entirely.

2. Add a provider (paste the API key right into the editor, or leave it blank and
   export `SZ_API_KEY` in your shell instead), or capture the current login under
   **Accounts**.

3. Run Claude Code using an isolated profile or Hot-Swap:

   ```bash
   # Mode A: isolated CLAUDE_CONFIG_DIR, token stays in process env only
   szswap run mygw --dir /path/to/project

   # Mode B: apply directly to ~/.claude/settings.json
   szswap use mygw

   # Restore default Anthropic settings
   szswap use off
   ```

## CLI Commands

| Command | Description |
| --- | --- |
| `szswap` / `szswap ui [--mode home\|providers\|accounts]` | Launch the TUI, optionally skipping the mode menu |
| `szswap run <provider> [--dir PATH] [-- <claude_args>...]` | Launch an isolated Claude Code session for `<provider>`; unrecognized flags are forwarded to `claude` |
| `szswap use <provider\|off\|anthropic\|default>` | Toggle Hot-Swap in `~/.claude/settings.json`; `off` restores the values that existed before |
| `szswap status` | Show current Hot-Swap status, Claude account, and configured providers |
| `szswap fetch <provider>` | Fetch and cache models from the provider's models endpoint |
| `szswap key set\|clear <provider>` | Store (prompted) or remove an API key in `~/.szswap/secrets.json` |
| `szswap account list [claude\|codex]` | List saved logins and mark the active one |
| `szswap account capture <claude\|codex> <name>` | Save the login that is active right now |
| `szswap account login <claude\|codex> <name>` | Sign in to another account and save it (`--device-auth` for Codex) |
| `szswap account use <claude\|codex> <name>` | Switch to a saved login |
| `szswap account remove <claude\|codex> <name>` | Delete a saved login |
| `szswap providers` | List configured providers and model overrides |

## Mapping: per-launch vs global

The model mapping behaves differently depending on how Claude Code is started:

| How you start it | Where the provider + mapping live | Scope |
| --- | --- | --- |
| `szswap run <provider>` / TUI **Launch** | private `CLAUDE_CONFIG_DIR` under `~/.szswap/profiles/<id>` | that process only |
| `szswap use <provider>` / TUI **Hot-Swap** | `~/.claude/settings.json` | every `claude` invocation afterwards |

So if you start `claude` yourself in a terminal, a provider you only launched
through szswap will **not** be applied. Run Hot-Swap once instead:

```bash
szswap use seiz
claude --permission-mode bypassPermissions   # uses szswap's provider + mapping
szswap use off                               # restore what you had before
```

## Permission mode

Set it per provider (editor → **Permission Mode**, or `permission_mode` in
`config.toml`) so you don't retype flags:

| Field value | `szswap run` / Launch | `szswap use` / Hot-Swap |
| --- | --- | --- |
| `inherit` (blank) | nothing added | leaves `permissions` untouched |
| `default`, `acceptEdits`, `plan`, `bypassPermissions` | appends `--permission-mode <mode>` | writes `permissions.defaultMode` and restores the previous value on `use off` |

Ad-hoc, without changing config:

```bash
szswap run seiz --permission-mode bypassPermissions
```

`bypassPermissions` disables prompts for every `claude` session while Hot-Swap
is on; the confirmation dialog calls that out before applying it.

## Accounts (logins)

Providers and accounts are different things:

| | What it changes | Command |
| --- | --- | --- |
| Provider | API gateway, token, model mapping for Claude Code | `szswap use` / `szswap run` |
| Account | Which Claude Code or Codex **login** is active | `szswap account …` |

Accounts are useful when you alternate between subscriptions (personal, work,
two ChatGPT workspaces).

```bash
# save the login Claude Code is using right now
szswap account capture claude personal

# log in to the other account in Claude Code, then save it too
claude            # /login, then quit
szswap account capture claude work

szswap account list claude
szswap account use claude work
```

Codex works the same way:

```bash
codex login                 # sign in to the account you want to save
szswap account capture codex personal
codex login                 # sign in to the next account
szswap account capture codex work
szswap account use codex work    # plain `codex` now uses it
```

In the TUI, choose **Accounts** on the start menu (or press **`s`** on the
provider dashboard), pick the target, then:

- **Add Current Login** (`c`) — save the login that is active now;
- **Add via Login…** (`n`) — sign in to another account and save it;
- **Use** (`u`) / **Delete** (`d`).

### Adding another account

**Codex** runs `codex login` in a throwaway `CODEX_HOME` with the file credential
store, so your current login is never signed out. The new login is captured and
the temporary home is deleted:

```bash
szswap account login codex work
szswap account login codex work --device-auth   # no browser
```

**Claude Code** cannot be automated without reimplementing its OAuth flow, so
szswap suspends the TUI and opens `claude`: type `/login`, sign in with the other
account, then exit. The new login is captured automatically.

```bash
szswap account login claude work
```

### What is captured and where

| Target | Live location | Notes |
| --- | --- | --- |
| Claude Code | macOS: Keychain item `Claude Code-credentials`; Linux/Windows: `~/.claude/.credentials.json` | the `oauthAccount` entry in `~/.claude.json` is saved too, so the displayed email follows the account |
| Codex | `$CODEX_HOME/auth.json` (`~/.codex` by default) | requires `cli_auth_credentials_store = "file"`; keyring/ephemeral stores are refused |

Snapshots live in `~/.szswap/accounts/<target>/<id>/` with mode `0600`. On
macOS the first capture may make Keychain ask for permission once.

### Safety behaviour

- `use` refuses to switch when the current login was never captured, so you
  cannot lose it by accident (`--allow-unsaved` overrides that).
- Before switching, the outgoing login is synced back into its slot, keeping
  tokens that Claude Code / Codex refreshed in place.
- Capturing the same identity again refreshes that slot instead of creating a
  duplicate; two workspaces on one email must be selected by account id.
- Switching warns when shell variables would override the account
  (`OPENAI_API_KEY`, `CODEX_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, …).
- Running sessions cache their login. Restart Codex/Claude Code (and the IDE
  extension) after a switch.

No usage/quota tracking or automatic switching is included yet; szswap only
captures, lists, and swaps logins.

## Configuration

Configuration is stored in `~/.szswap/config.toml` (override directory with `SZSWAP_HOME`; override Claude Code config directory with `SZSWAP_CLAUDE_DIR`).

> **API keys are entered in the UI, never in `config.toml`.** The provider editor
> has an optional `API Key` field (masked). It is stored in
> `~/.szswap/secrets.json` with mode `0600`, keyed by the env var name. Leave
> `Auth Env Var` blank and szswap derives `SZ_<ID>_API_KEY`. That field itself
> only accepts a variable *name* — pasting a token there is rejected with a hint.
>
> A value exported in your shell always wins over the stored file, which is handy
> for CI or temporary rotation:
>
> ```bash
> export SZ_API_KEY="ah-..."
> szswap use seiz        # or: szswap run seiz
> ```

```toml
schema_version = 1
default_provider = "mygw"
share_projects_history = true

# Optional: extra Claude model IDs always shown in the override matrix,
# on top of the built-in fallback list (see src/szswap/catalog.py).
claude_model_slots = ["claude-opus-5-5", "claude-sonnet-5-5"]

[providers.mygw]
id = "mygw"
display_name = "My Gateway"
base_url = "https://api.example.com"
auth_mode = "bearer" # "bearer" or "x-api-key"
auth_env = "MY_GATEWAY_API_KEY"
models_endpoint = "/v1/models"
default_model = ""
permission_mode = "" # "", "default", "acceptEdits", "plan", "bypassPermissions"
cached_models = []

[providers.mygw.model_overrides]
"claude-opus-5-5" = "glm-5.3"
"claude-sonnet-5-5" = "deepseek-v4-pro"
```

## Updating

```bash
# npm / bun installs
npm install -g git+https://github.com/seiz888/szswap.git   # or: npm install -g szswap
bun add -g   git+https://github.com/seiz888/szswap.git

# Python tool installs
uv tool upgrade szswap
pipx upgrade szswap
```

The npm/bun wrapper fingerprints the packaged Python sources, so a reinstall
refreshes `~/.szswap/venv` even when the version number did not change. Verify
with `szswap --version`. If a venv ever gets wedged, delete it and rerun:

```bash
rm -rf ~/.szswap/venv && szswap --version
```

## Security Notes

- `config.toml` only stores `auth_env` (the environment variable name), never secret values.
- Keys pasted in the UI live in `~/.szswap/secrets.json` (mode `0600`, owner-only). Resolution order is: process env → secrets file → Windows user/machine registry. Deleting the provider removes its key unless another provider shares the same env var.
- **Mode A (`szswap run`)** injects the token through the process environment only; it is never written into the profile's `settings.json`.
- **Mode B (`szswap use`)** writes the resolved token into `~/.claude/settings.json` (`env.ANTHROPIC_AUTH_TOKEN` or `env.ANTHROPIC_API_KEY`) as required by Claude Code's settings file, and sets the file mode to `0600`.
- Before the first Hot-Swap, the previous `env` / `modelOverrides` values are snapshotted to `~/.szswap/state.json` (mode `0600`; it may contain a token you configured yourself). `szswap use off` restores that snapshot exactly, so a key or override you configured yourself is never destroyed. The snapshot is deleted once restored.
- Invalid provider entries in `config.toml` are skipped with a warning instead of making the whole configuration unreadable.

## Development

```bash
uv sync --extra dev
pytest -q
```

## Releasing

The version in `pyproject.toml` and `package.json` must match the tag.

```bash
# bump both version fields, then:
git tag v0.1.0 && git push origin v0.1.0
```

`.github/workflows/release.yml` builds the wheel/sdist and publishes them to
PyPI (trusted publishing, `release` environment) and the npm wrapper to npm.
Setup required for the first release:

- PyPI: add a trusted publisher for this repo with environment `release`.
- npm: add an `NPM_TOKEN` repository secret.
- Also bump `version` in `package.json` — the workflow fails if they diverge.

## License

[MIT](LICENSE)
