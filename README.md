# swapsz

Manage providers, accounts and local Claude Code / Codex sessions from one terminal.

- **Providers** — point a CLI or the Antigravity desktop app at an API gateway:
  Anthropic-compatible routers for Claude Code, Responses-API routers for Codex,
  enterprise gateways for Antigravity.app. Model mapping and permission modes
  per target; isolated launches.
- **Accounts (Claude Code, Codex & Antigravity)** — save several subscription
  logins and switch between them without logging out.
- **Sessions (Claude Code & Codex)** — press `s` to search local conversations
  across projects and accounts. Select a row to resume without typing a UUID.

| What you need | Works with | Section |
| --- | --- | --- |
| Gateway/base URL + model mapping + permission mode | Claude Code | [Claude Code providers](#providers-claude-code) |
| Responses-API gateway + model, isolated launch | Codex | [Codex providers](#codex-providers-launch-only) |
| Enterprise-gateway env, desktop app launch | Antigravity.app | [Antigravity providers](#antigravity-providers-launch-only) |
| Swap personal / work / workspace logins | Claude Code, Codex, Antigravity | [Accounts](#accounts-claude-code-codex--antigravity) |

Everything is available from a [Textual](https://textual.textualize.io/) TUI or
plain CLI; nothing requires hand-editing `~/.claude/settings.json` or
`~/.codex/auth.json`.

## Features

**Providers — Claude Code and Codex**

- **Claude Code, Mode A — isolated launch (`swapsz run`)**: prepares a
  per-provider `CLAUDE_CONFIG_DIR` under `~/.szswap/profiles/<id>`, links/copies
  safe Claude Code directories and settings, and injects credentials through the
  process environment only.
- **Claude Code, Mode B — Hot-Swap (`swapsz use`)**: atomically updates
  `~/.claude/settings.json` with the provider's base URL, credentials, model
  overrides and optional `permissions.defaultMode`. `swapsz use off` restores the
  previous values.
- **Codex — isolated launch (`swapsz run`)**: generates a `config.toml` inside
  `~/.szswap/profiles/codex/<id>/` defining a Responses-API provider, injects the
  key through `env_key`, and starts `codex --no-daemon`. Your `~/.codex` is never
  modified.
- **Model discovery (`swapsz fetch`)**: queries `<base_url>/v1/models` and caches
  the result per provider.
- **Permission mode** per Claude provider (`inherit`, `default`, `acceptEdits`,
  `plan`, `bypassPermissions`).

**Accounts — Claude Code, Codex and Antigravity**

- Capture the login that is active now, or sign in to another account from inside
  the TUI, and switch later with one command. Works for Claude Code, Codex and
  Antigravity (macOS Keychain).
- Refuses to switch away from a login that was never saved; syncs refreshed
  tokens back into the outgoing slot before switching.
- Stops the shared Codex daemon when changing accounts and warns about shell
  variables that can override a login.

**Sessions — Claude Code and Codex**

- **Browse every local session** from the TUI (this folder or all folders), with
  title, owner account, size and full UUID. The CLIs' own `/resume` pickers hide
  sessions created by another account; swapsz lists them all.
- **Resume by UUID** with one key: runs `claude --resume <uuid>` or
  `codex --no-daemon resume <uuid>` in the session's folder with the current
  login, or switches to the owning account first if you prefer.

**Shared**

- **Interactive TUI** (`swapsz` / `swapsz ui`) with a landing screen to choose
  **Providers & Mapping**, **Accounts** or **Sessions**.
- **Secrets never land in `config.toml`**: provider API keys pasted in the UI go
  to `~/.szswap/secrets.json` (mode `0600`); the config only stores env var names.
- **Atomic, owner-only storage** for settings, state, snapshots and keys.

## Requirements

- Python 3.12+ (also required when installing through npm/bun)
- The CLIs you use:
  - `claude` on `PATH` for Claude Code providers and accounts;
  - `codex` on `PATH` for Codex providers and accounts;
  - Antigravity.app installed for Antigravity providers (macOS path, or set
    `SWAPSZ_ANTIGRAVITY_APP`); the Antigravity sign-in helper (`agy login`) is used
    only to open the browser for account login.

## Installation

swapsz is a Python program. Any of these installers give you the same `swapsz`
command — pick whatever you already use.

### Moving from szswap

The command and package name are now `swapsz`. Existing accounts, keys and
settings stay in `~/.szswap`. If you previously set `SZSWAP_HOME`, set
`SWAPSZ_HOME` to the same directory before starting. Other `SZSWAP_*`
environment variables now use the `SWAPSZ_*` prefix. The npm wrapper builds
its own environment separately from the old installation.

### Python installers

```bash
uv tool install .                                       # from a checkout
uv tool install git+https://github.com/fchrlhakim/swapsz   # from git
pipx install .                                          # or from git
pip install --user .                                    # plain pip
```

After a plain `pip install` you can also run it as a module:

```bash
python -m swapsz status
```

### npm / bun

Install Python 3.12+ first. For npm, use Node.js 18 or newer.
Check the public [npm package](https://www.npmjs.com/package/swapsz) before installing.

```bash
npm view swapsz dist-tags.latest --prefer-online
```

If you see **`0.0.0-stage`**, npm is serving a placeholder without the CLI.
Use the [GitHub install](#install-from-github) while the release is pending.
If npm returns `E404`, check the registry URL and try again later.

Once `latest` points to a release such as `0.1.0`, install and verify it.

```bash
npm install -g swapsz
swapsz --version
swapsz
```

With Bun, run `bun add -g swapsz`. To try the published CLI without a global
install, run `npx swapsz --help` or `bunx swapsz --help`.

#### Install from GitHub

```bash
npm install -g git+https://github.com/fchrlhakim/swapsz.git
swapsz --version
```

From a local checkout, run `npm install -g .` or `bun add -g .`.

#### First run

The npm/bun package is a thin wrapper around the Python program: it creates a
private virtualenv at `~/.szswap/swapsz-venv` (override with `SWAPSZ_VENV`), installs
the Python sources with `pip` and
reuses it for every later run. Nothing runs at install time; the first `swapsz`
invocation performs the one-time setup, so `postinstall` restrictions (bun
blocks them by default) and npm's git-install lifecycle bug do not matter.

The wrapper uses `python3` on macOS/Linux and `python` on Windows. Set
`SWAPSZ_PYTHON` to choose a specific interpreter with venv and pip support.
A missing interpreter or failed installation stops setup and reports an error.

### From source (development)

```bash
uv sync --extra dev
uv run swapsz
# or
pip install -e ".[dev]"
pytest -q
```

Packaging entry points:

```bash
uv build                     # dist/swapsz-<version>.tar.gz + .whl
npm pack                     # swapsz-<version>.tgz for the npm/bun wrapper
```

## Quickstart

Run `swapsz`. The landing screen asks which mode you want:

- **Providers & Mapping** — API gateways and Claude model overrides;
- **Accounts** — capture and switch saved logins.
- **Sessions** — search Claude Code and Codex conversations and continue one.

`p` / `a` / `s` jump straight to a mode, `Esc` on the provider dashboard returns to the
menu, and `swapsz ui --mode providers|accounts|sessions` skips the menu.

In Accounts, press `1` for Claude Code, `2` for Codex or `3` for Antigravity.
On the provider dashboard, press `n` to create a provider.

### Claude Code, through a gateway

1. Open **Providers & Mapping** → **+ New**.
2. Fill the base URL and paste the key into **API Key** (or leave it empty and
   export `SZ_API_KEY` in your shell).
3. Pick a **Permission Mode** if you don't want to retype
   `--permission-mode`.
4. Save, then either apply it globally or launch an isolated session:

```bash
swapsz use mygw                 # every `claude` afterwards uses it
swapsz run mygw --dir ~/project # isolated CLAUDE_CONFIG_DIR for this launch
swapsz use off                  # restore the previous settings
```

### Codex accounts

```bash
swapsz account login codex work   # sign in; the current login is untouched
swapsz account use codex work     # stop daemon and switch login
codex                             # or: codex --no-daemon
```

### Claude Code accounts

```bash
swapsz account capture claude personal   # save the login in use now
swapsz account login claude work          # opens the browser to sign in
swapsz account use claude work
```

### Antigravity accounts

```bash
swapsz account capture antigravity personal   # save the app's current login
swapsz account login antigravity work          # opens the browser to sign in
swapsz account use antigravity work            # quit/reopen Antigravity.app
```

### Antigravity provider

```bash
swapsz run agw --dir ~/project   # launches Antigravity.app with gateway env
```

In the TUI both are under **Accounts** (or press `a` on the provider dashboard).

## CLI Commands

### General

| Command | Applies to | Description |
| --- | --- | --- |
| `swapsz` / `swapsz ui [--mode home\|providers\|accounts\|sessions]` | all | Launch the TUI, optionally skipping the mode menu |
| `swapsz resume [PROJECT] [-a] [-l] [-s QUERY]` | Codex | Pick a session by number with the current login |
| `swapsz sessions [--all] [--limit N]` | Codex | List Codex rollouts with owner account and UUID (`--all` = every folder); Claude Code sessions are available in the TUI |
| `swapsz --version` | — | Print the version (useful after an update) |

### Accounts — Claude Code, Codex & Antigravity

| Command | Description |
| --- | --- |
| `swapsz account list [claude\|codex\|antigravity]` | List saved logins and mark the active one |
| `swapsz account capture <target> <name>` | Save the login that is active right now |
| `swapsz account login <target> <name>` | Sign in to another account and save it (`--device-auth` for Codex) |
| `swapsz account use <target> <name>` | Switch to a saved login |
| `swapsz account remove <target> <name>` | Delete a saved login |

### Providers — Claude Code, Codex & Antigravity

`run`/`fetch`/`key` work for every target; `use` is Claude Code only (Codex and
Antigravity are launch-only).

| Command | Description |
| --- | --- |
| `swapsz run <provider> [--dir PATH] [-- <cli_args>...]` | Launch an isolated session for a Claude Code **or Codex** provider; unknown flags are forwarded to that CLI |
| `swapsz use <provider\|off>` | Toggle Hot-Swap in `~/.claude/settings.json`; `off` restores the previous values |
| `swapsz status` | Hot-Swap state, detected Claude account, configured providers |
| `swapsz fetch <provider>` | Fetch and cache models from the provider's models endpoint |
| `swapsz key set\|clear <provider>` | Store (prompted) or remove an API key in `~/.szswap/secrets.json` |
| `swapsz providers` | List providers, permission mode, and model overrides |

## Codex providers (launch-only)

Codex supports custom OpenAI-compatible providers in `config.toml`:

```toml
model = "gpt-5.5"
model_provider = "swapsz_router"

[model_providers.swapsz_router]
name = "My Router"
base_url = "https://router.example.com/v1"
env_key = "SWAPSZ_CODEX_ROUTER_API_KEY"
wire_api = "responses"
```

swapsz generates that file inside its own profile and never edits
`~/.codex/config.toml` or `~/.codex/auth.json`.

1. Providers → **+ New** → **Target: Codex**
2. Base URL = router root. It must expose the OpenAI **Responses** API —
   `wire_api = "responses"` is the only value Codex supports.
3. Paste the key, **Fetch Models**, set the **Default Codex Model** (the model id
   sent at launch) and a **Permission Mode**.
4. In the right panel, map each **Codex model** to a provider model: the table
   lists the models from this Codex build (`codex debug models`); click/Enter a
   row and pick the provider model. Each mapping requires a known source and
   a distinct destination. With mappings enabled, the default must be a mapped
   destination or an exact model ID in the installed Codex catalog.
5. **▶ Launch** or `swapsz run router`.

The mapping is real: swapsz generates a Codex model catalog (`models.json`) and
points `model_catalog_json` at it. Each entry keeps the Codex display name but
uses the provider's model id as its `slug` — Codex sends the slug on the wire.
So `/model` inside Codex lists the familiar Codex names, and choosing one sends
the mapped provider model.

The mapping is also applied to sessions started inside Codex (the catalog
replaces the bundled one), and the **Default Codex Model** is the model Codex
starts with.

### Codex permission modes

| Selection | Codex flags added by the launch |
| --- | --- |
| `inherit` | none |
| `read-only` | `--sandbox read-only` |
| `workspace-write` | `--sandbox workspace-write` |
| `danger-full-access` | `--sandbox danger-full-access` |
| `ask: on-request` | `--ask-for-approval on-request` |
| `ask: never` | `--ask-for-approval never` |
| `bypass` | `--dangerously-bypass-approvals-and-sandbox` |

Flags you pass yourself (`swapsz run router -- --sandbox read-only`) win; swapsz
does not duplicate them.

What a launch does:

- writes `~/.szswap/profiles/codex/<id>/config.toml` and, when models are
  mapped, `models.json` (both mode `0600`);
- sets `CODEX_HOME` to that profile and removes `CODEX_SQLITE_HOME`,
  `OPENAI_API_KEY`, `CODEX_API_KEY`, `CODEX_ACCESS_TOKEN`, `OPENAI_ACCESS_TOKEN`
  from the child environment;
- passes the key through `SWAPSZ_CODEX_<ID>_API_KEY` (sent as a Bearer token);
- runs `codex --no-daemon` in your working directory (extra args forwarded).

The profile is fully isolated: your real `~/.codex` config, auth, sessions and
history are untouched and not shared. `swapsz use` refuses Codex providers —
global hot-swap for Codex does not exist on purpose.

Routers that only implement Chat Completions fail with 404s or empty streams;
put a Responses-compatible gateway (for example LiteLLM) in front.

## Antigravity providers (launch-only)

Antigravity.app reads enterprise-gateway settings from environment variables.
swapsz launches the app binary (`Contents/MacOS/Antigravity`) with them, so **no
file is touched**: not `~/.antigravity/settings.json`, not `admin_settings.json`.
This is the only Antigravity provider mode; the old `agy` CLI target is gone.

| Variable | Filled from the provider |
| --- | --- |
| `AGY_LLM_GATEWAY_URL` | Base URL (gateway origin) |
| `AGY_LLM_GATEWAY_API_KEY` | the key, injected through the environment |
| `AGY_LLM_GATEWAY_WIRE_PROTOCOL` | `genai` (default) or `openai` |
| `AGY_LLM_GATEWAY_MODELS` | default model + fetched/mapped models |
| `AGY_LLM_GATEWAY_HEADERS` | optional custom headers |

1. Providers → **+ New** → **Target: Antigravity**
2. Enter the gateway origin and key, then select the **Wire Protocol**.
3. Choose **Fetch Models** and set the **Default App Model**.
4. The right-hand table lists the built-in Antigravity models (Gemini 4 Neon,
   Hydrogen, Carbon, Argon, Flash, …) read from `agy models`. Map each one to a
   gateway model; the mapped ids, the default and the fetched models make up
   `AGY_LLM_GATEWAY_MODELS`. Click a row and pick the gateway model, or
   **+ Antigravity Model** to add a custom id. The helper reads local slots.
   Fetch sends the gateway key only to the configured provider. Select
   `genai` for `/v1beta/models` or `openai` for the configured models path.
5. **▶ Launch** or `swapsz run agw`

**Quit Antigravity.app completely first.** A running Electron instance ignores
the environment and hands off to itself, so the launch is refused while the app
or its language server is running. Gateway mode and a Google-account sign-in
cannot be used together; while the gateway env is present, the app does not
prompt for an account.

Account switching still uses the shared Keychain item described below.

## Accounts (Claude Code, Codex & Antigravity)

Providers and accounts are independent:

| | What it changes | Applies to |
| --- | --- | --- |
| Provider | API gateway, token, model list | Claude Code, Codex, Antigravity |
| Account | Which **subscription login** is active | Claude Code, Codex, Antigravity |

### Adding and switching

```bash
# Codex: sign in to a new account without signing the current one out
swapsz account login codex personal
swapsz account login codex work
swapsz account list codex
swapsz account use codex work

# Claude Code: save the current login, add another, switch
swapsz account capture claude personal
swapsz account login claude work
swapsz account list claude
swapsz account use claude personal
```

In the TUI, choose **Accounts** on the start menu (or press **`a`** on the
provider dashboard), pick the target, then:

- **Add Current Login** (`c`) — save the login that is active now;
- **Add via Login…** (`n`) — sign in to another account and save it;
- **Use** (`u`) / **Delete** (`d`).

The `*` in `swapsz account list` marks the login that is active right now.

### Codex specifics

- Live credential: `$CODEX_HOME/auth.json` (`~/.codex` by default). Only the
  `file` credential store is supported; `keyring` and `ephemeral` are refused
  with instructions to set `cli_auth_credentials_store = "file"` and log in
  again. Explicit `auto` is rejected because the credential backend is ambiguous.
- **Adding** runs `codex login` in a throwaway `CODEX_HOME` (config copied, file
  store forced, `OPENAI_API_KEY`/`CODEX_*` stripped), so the current login is
  never signed out. The new login is snapshotted and the temporary home is
  deleted. Headless: `swapsz account login codex work --device-auth`.
- **Switching** writes the snapshot to `auth.json` atomically with mode `0600`.
  `config.toml`, sessions, skills and history are shared; only the login changes.
- **Finish active work before switching.** CLI Use, TUI Use and Switch & Resume
  run `codex app-server daemon stop` for the selected Codex home before writing
  the new login. This can disconnect clients using that daemon. If shutdown
  fails, the switch stops before replacing the credentials. Selecting the
  active account leaves the daemon running. Reopen existing clients after a switch.
- **Concurrent switches** for the same Codex home are rejected while another
  swapsz switch holds the lock. The OS releases it on process exit. Leave
  `.szswap-switch.lock` in place. Other Codex clients do not take this lock.
- **Recovery** uses the latest login read after daemon shutdown. If a write
  or verification fails, swapsz restores the previous state only when the
  file still matches the attempted login. If it finds an unexpected login,
  check the active account before retrying. Recovery is in memory and cannot
  run after a forced exit. Reopen clients if the daemon stopped.
- Shell variables (`OPENAI_API_KEY`, `CODEX_API_KEY`, `CODEX_ACCESS_TOKEN`,
  `OPENAI_ACCESS_TOKEN`) can override the switched login; swapsz warns if any are
  set.
- Antigravity runs in two modes: a Google account login, or Gemini API-key mode
  when `GEMINI_API_KEY` is set. Account switching only affects the Google login;
  an exported `GEMINI_API_KEY`/`GOOGLE_GEMINI_BASE_URL` makes `agy` ignore it.
- **Antigravity.app and `agy` share the same Keychain item**, so a switch applies
  to both. Quit the desktop app completely (Cmd-Q) and close any `agy` session
  first: both cache the login, and a running app can refresh the old token back
  into the Keychain. The account list uses the email the app last signed in with
  (`app_storage.json`) as a display hint.
- One ChatGPT email can belong to several workspaces; those are distinct accounts
  (matched by workspace id), so select by account id rather than email.
- Use `swapsz resume -a` to browse local sessions across accounts. The picker
  reads active rollouts in `$CODEX_HOME/sessions`. Codex decides whether the
  current account can open a selected conversation.
- Avoid `codex login` / `codex logout` for switching: it replaces the live login
  and may invalidate the previous session. Use `swapsz account login` instead.
- Verify inside a session with `/status`; `codex login status` only reports the
  auth method.

### Claude Code specifics

- Live credential: the macOS Keychain item `Claude Code-credentials`, or
  `~/.claude/.credentials.json` on Linux/Windows. The `oauthAccount` block in
  `~/.claude.json` is snapshotted too, so the displayed email follows the switch.
- Only the **default profile** is supported (no `CLAUDE_CONFIG_DIR` /
  `CLAUDE_SECURESTORAGE_CONFIG_DIR` when capturing or switching).
- On macOS the first capture may make Keychain ask for permission once. Listing
  accounts never reads the secret (active detection uses `oauthAccount`), so
  `account list` does not prompt.
- `Add via Login…` runs the official browser flow (`claude auth login`). It does
  not sign you out first, and there is no TUI wizard or `/login` to type. After
  the browser finishes, the new login is captured; saved accounts stay untouched.
- Running sessions and the IDE extension cache the login; restart them after a
  switch. macOS picks the Keychain change up after its short cache expires.

### Sessions (Claude Code & Codex)

Press `s` on the home screen or run `swapsz ui --mode sessions`. The list opens on
Claude Code; press `t` to switch between Claude Code and Codex (opening it from
**Accounts** uses that screen's target). Press `/` to
focus the search field to filter by project path, title, saved account or UUID.
Words match together, ignoring case. Press Enter to focus results.

- **Resume** (`Enter` on a row) runs `claude --resume <uuid>` or
  `codex --no-daemon resume <uuid>` in the session's original folder with the
  login that is active now.
- **Switch & Resume** switches to the account that owns the session first.
- **Ctrl+F** switches between all folders (default) and this project. **Ctrl+R** refreshes the list.

Claude Code reads `~/.claude/projects/<project>/<session>.jsonl`; the
`session-owner` record maps each session to a saved account. If the session
belongs to another saved account, swapsz asks whether to resume here
(cross-account, by UUID) or switch first. If the owner is unavailable, the
dialog offers the current login or cancellation.

Use the CLI picker to resume with the current login. It searches the current
directory first, then the nearest parent with sessions within the repository.
It stops before your home directory or filesystem root. Select a number or press Enter to cancel.

```bash
swapsz resume                 # current project
swapsz resume my-project      # folder name across accounts
swapsz resume ./my-project    # exact directory
swapsz resume -a              # every folder
swapsz resume -al             # list without prompting
swapsz resume -a -s "work api" # search across projects
swapsz sessions --all --limit 20  # existing UUID and size listing
```

The picker hides metadata-only rollouts and reads local session details and names from Codex's
`session_index.jsonl`. To override a name locally, map a full session UUID
to a label in `$SWAPSZ_HOME/session-labels.json` (default
`~/.szswap/session-labels.json`). Redirecting input or output lists sessions
without launching Codex. Resuming uses the original project directory and
requires the current login to have access.

### What is stored where

| Target | Live location | Snapshot |
| --- | --- | --- |
| Claude Code | Keychain `Claude Code-credentials` (macOS) / `~/.claude/.credentials.json` | `~/.szswap/accounts/claude/<id>/` |
| Codex | `$CODEX_HOME/auth.json` | `~/.szswap/accounts/codex/<id>/` |

Snapshots (`account.json` + `credentials`) and the account directories are mode
`0600`/`0700`. A snapshot is a copy: switching never deletes the live login, and
`account remove` only deletes the saved copy.

### Safety behaviour

- `use` refuses to switch when the current login was never captured, so it cannot
  be lost by accident (`--allow-unsaved` overrides that).
- Before switching, the outgoing login is synced back into its slot, keeping
  tokens that Claude Code / Codex refreshed in place.
- Capturing the same identity again refreshes that slot instead of creating a
  duplicate.
- Shell variable overrides are reported after a switch.

No usage/quota tracking or automatic switching is included; swapsz captures,
lists, and swaps logins only.

## Account switching and platform policies

Account switching only moves the credentials the official client already uses;
swapsz does not modify the client or its requests.

| Target | What is read/written | By whom |
| --- | --- | --- |
| Claude Code | Keychain `Claude Code-credentials` (macOS) or `~/.claude/.credentials.json`, plus `oauthAccount` in `~/.claude.json` | the client itself |
| Codex | `$CODEX_HOME/auth.json` | the client itself |
| Antigravity | Keychain `gemini` / `antigravity`, captured after the official `agy login` browser flow | the app / helper |

swapsz does **not** patch binaries, proxy inference traffic, call provider APIs
with stolen tokens, share credentials, or rotate accounts automatically to
evade quotas. Launches use the official binaries (`claude`, `codex`,
`Antigravity.app`); Antigravity gateway mode uses the documented
`AGY_LLM_GATEWAY_*` environment variables.

Things that can still get an account restricted, independently of swapsz:

- sharing an account or its credentials with other people;
- creating accounts to bypass eligibility or limits (Antigravity requires a paid
  Google AI plan: Plus, Pro or Ultra);
- routing through a relay/gateway that is not authorized for that account — the
  Antigravity gateway is an enterprise feature, and a random relay may violate
  the provider's terms;
- running the same account in several places at once, which can rotate refresh
  tokens and sign other sessions out.

Switching between accounts you own is the same operation as logging out and back
in. Quota-driven automatic rotation is deliberately not implemented.

## Providers (Claude Code)

### Mapping: per-launch vs global

The provider and model mapping behave differently depending on how Claude Code is
started:

| How you start it | Where the provider + mapping live | Scope |
| --- | --- | --- |
| `swapsz run <provider>` / TUI **Launch** | private `CLAUDE_CONFIG_DIR` under `~/.szswap/profiles/<id>` | that process only |
| `swapsz use <provider>` / TUI **Hot-Swap** | `~/.claude/settings.json` | every `claude` invocation afterwards |

So if you start `claude` yourself in a terminal, a provider you only launched
through swapsz is **not** applied. Run Hot-Swap once instead:

```bash
swapsz use seiz
claude --permission-mode bypassPermissions   # uses swapsz's provider + mapping
swapsz use off                               # restore what you had before
```

### Permission mode

Set it per provider (editor → **Permission Mode**, or `permission_mode` in
`config.toml`) so you don't retype flags:

| Field value | `swapsz run` / Launch | `swapsz use` / Hot-Swap |
| --- | --- | --- |
| `inherit` (blank) | nothing added | leaves `permissions` untouched |
| `default`, `acceptEdits`, `plan`, `bypassPermissions` | appends `--permission-mode <mode>` | writes `permissions.defaultMode` and restores the previous value on `use off` |

Ad-hoc, without changing config:

```bash
swapsz run seiz --permission-mode bypassPermissions
```

`bypassPermissions` disables prompts for every `claude` session while Hot-Swap is
on; the confirmation dialog calls that out before applying it.

### Configuration

Configuration is stored in `~/.szswap/config.toml` (override the directory with
`SWAPSZ_HOME`; override the Claude config directory with `SWAPSZ_CLAUDE_DIR`).

> **API keys are entered in the UI, never in `config.toml`.** The provider editor
> has an optional `API Key` field (masked). It is stored in
> `~/.szswap/secrets.json` with mode `0600`, keyed by the env var name. Leave
> `Auth Env Var` blank and swapsz derives `SZ_<ID>_API_KEY`. That field itself
> only accepts a variable *name* — pasting a token there is rejected with a hint.
>
> A value exported in your shell always wins over the stored file, which is handy
> for CI or temporary rotation:
>
> ```bash
> export SZ_API_KEY="ah-..."
> swapsz use seiz        # or: swapsz run seiz
> ```

```toml
schema_version = 1
default_provider = "mygw"
share_projects_history = true

# Optional: extra Claude model IDs always shown in the override matrix,
# on top of the built-in model slots (see src/swapsz/claudecode/catalog.py).
claude_model_slots = ["claude-opus-5-5", "claude-sonnet-5-5"]

[providers.mygw]
id = "mygw"
display_name = "My Gateway"
base_url = "https://api.example.com"
auth_mode = "bearer" # "bearer" or "x-api-key"
auth_env = "MY_GATEWAY_API_KEY"
models_endpoint = "/v1/models"
target = "claude" # claude, codex or antigravity
default_model = ""
permission_mode = "" # "", "default", "acceptEdits", "plan", "bypassPermissions"
cached_models = []

[providers.mygw.model_overrides]
"claude-opus-5-5" = "glm-5.3"
"claude-sonnet-5-5" = "deepseek-v4-pro"

# A Codex provider uses the same fields, with the Codex model catalog as keys:
# [providers.router]
# id = "router"
# display_name = "My Router"
# base_url = "https://router.example.com/v1"
# auth_mode = "bearer"
# auth_env = "ROUTER_KEY"
# target = "codex"
# default_model = "router/gpt-5.5"
# permission_mode = "workspace-write"
#
# [providers.router.model_overrides]
# "gpt-6.3-astra" = "router/gpt-5.5"
# "gpt-6.2-sol" = "router/gpt-5.4"
```

## Data locations

| Path | Contents |
| --- | --- |
| `~/.szswap/config.toml` | providers, defaults, Claude model slot hints |
| `~/.szswap/secrets.json` | provider API keys pasted in the UI (`0600`) |
| `~/.szswap/accounts/<target>/<id>/` | login snapshots (`0600`) |
| `~/.szswap/state.json` | pre-Hot-Swap values, restored by `use off` |
| `~/.szswap/profiles/<id>/` | isolated Claude Code profiles for `run` |
| `~/.szswap/profiles/codex/<id>/` | generated Codex provider config + model catalog for `run` (your `~/.codex` is untouched) |
| `~/.szswap/profiles/antigravity/<id>/` | reserved for Antigravity launches; app providers write no files |
| `~/.szswap/swapsz-venv/` | private Python env used by the npm/bun wrapper |
| `$CODEX_HOME/sessions/` | Codex rollouts (read-only for swapsz; Codex scopes them per account) |

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Codex still uses the old account after `use` | `codex app-server daemon stop` (or `codex --no-daemon`), then reopen Codex |
| `/resume` shows no sessions after switching | Codex lists only the active account's sessions in the picker. Resume by UUID (`codex resume <uuid>`) to continue one under the current account, or switch back (`swapsz account use codex <name>`) |
| `use` says the current login is not saved | Run **Add Current Login** / `swapsz account capture` first |
| Codex says the credential store is not supported | Set `cli_auth_credentials_store = "file"` in `~/.codex/config.toml` and log in again |
| Claude Code ignores the switched account | Restart sessions / the IDE tab; macOS Keychain cache expires shortly |
| Pasting an API key is rejected | That field takes the **variable name**; paste the key into **API Key** instead |
| Codex provider returns 404s or an empty stream | The router must speak the OpenAI Responses API (`wire_api = "responses"`); Chat-Completions-only routers need a translating gateway |
| `swapsz use` refuses a Codex/Antigravity provider | Those providers are launch-only by design; use `swapsz run <provider>` |
| Antigravity gateway returns 404 | Model IDs must match what the gateway serves; base URL must be the origin (no `/v1` suffix) |
| Antigravity account switch has no effect | `GEMINI_API_KEY` is exported, so `agy` runs in API-key mode; unset it and restart `agy` |
| Antigravity account switching errors on Linux/Windows | Only macOS Keychain is supported for now |
| Sign-in says the account is not eligible | Antigravity needs a paid Google AI plan (Plus/Pro/Ultra); free accounts are rejected by Google. Use an eligible personal account |
| Antigravity.app still shows the old account after `use` | Quit the app (Cmd-Q), make sure no `agy`/language-server process is left, then reopen |
| Antigravity.app cannot use the gateway provider | Add a provider with **Target: Antigravity App**; it launches the app with `AGY_LLM_GATEWAY_*` env |
| `swapsz run app` refuses to launch | Antigravity.app or its language server is still running; quit it (Cmd-Q) first |
| Gateway returns 404 for app/CLI models | Model IDs must match what the gateway serves, and the wire protocol must match (`genai` = `/v1beta`, `openai` = `/v1/chat/completions`; JetBrains/Zed ACP only supports `genai`) |
| `swapsz` opens the provider dashboard instead of the menu | You used `swapsz ui --mode providers`; bare `swapsz` shows the menu |

## Updating

```bash
# Registry installs (once latest points to a public release)
npm install -g swapsz@latest
bun add -g swapsz@latest

# GitHub installs
npm install -g git+https://github.com/fchrlhakim/swapsz.git
bun add -g   git+https://github.com/fchrlhakim/swapsz.git

# Python tool installs
uv tool upgrade swapsz
pipx upgrade swapsz
```

The npm/bun wrapper fingerprints the packaged Python sources, so a reinstall
refreshes `~/.szswap/swapsz-venv` even when the version number did not change. Verify
with `swapsz --version`. If a venv ever gets wedged, delete it and rerun:

```bash
rm -rf ~/.szswap/swapsz-venv && swapsz --version
```

## Security Notes

- `config.toml` only stores `auth_env` (the environment variable name), never secret values.
- Provider keys pasted in the UI live in `~/.szswap/secrets.json` (mode `0600`, owner-only). A defined environment variable takes precedence. An empty variable disables the key. Unset it to use the stored value. Deleting the provider removes its key unless another provider shares the same env var.
- Login snapshots live in `~/.szswap/accounts/` with mode `0600`. They contain the same access/refresh tokens as the live login, so treat that directory like a password store.
- **Mode A (`swapsz run`)** injects the token through the process environment only; it is never written into the profile's `settings.json`.
- **Codex providers** are launch-only: the generated profile config contains the `env_key` *name*, never the key, and the real `~/.codex/config.toml` / `auth.json` are not modified.
- **Antigravity providers** inject the key only through `AGY_LLM_GATEWAY_API_KEY`; no settings file is written.
- **Mode B (`swapsz use`)** writes the resolved token into `~/.claude/settings.json` (`env.ANTHROPIC_AUTH_TOKEN` or `env.ANTHROPIC_API_KEY`) as required by Claude Code's settings file, and sets the file mode to `0600`.
- **Account switching** writes `~/.codex/auth.json` / the Claude credential store with mode `0600`, and the macOS Keychain item the way Claude Code itself writes it (secret passed over stdin as hex, never in argv).
- Before the first Hot-Swap, the previous `env` / `modelOverrides` / `permissions.defaultMode` values are snapshotted to `~/.szswap/state.json` (mode `0600`). `swapsz use off` restores them exactly.
- Invalid configuration, unreadable keys and incomplete restore snapshots stop
  the affected operation. Keep a private copy of older settings before editing.
  Each provider needs an explicit `target` of `claude`, `codex` or `antigravity`.
  Use the exact permission names in the tables above. Only `use off` restores
  a snapshot. Model discovery takes a path on the provider host and sends a
  single request. Set `models_endpoint = "/models"` if the gateway uses that path.

## Development

```bash
uv sync --extra dev
pytest -q
```

## Releasing

### Verify an npm release

After publishing, check both the intended version and the default install tag.
For example, for the first release run

```bash
npm view swapsz@0.1.0 version dist.shasum --prefer-online
npm view swapsz dist-tags.latest --prefer-online
```

Compare the shasum with the publish output. For a stable release, both version
checks should report the intended version. A processing notice can appear
before the registry serves the package.

If `latest` is `0.0.0-stage`, sign in to npmjs.com as a maintainer and open
**Account Settings → Staged Packages**. If the intended version is listed,
review its contents and source, click **Approve**, and complete 2FA.
Repeat the registry checks. If no entry appears, check the publish logs and
package status before retrying. Avoid republishing or bumping the version
just to clear a placeholder. See [npm staged publishing](https://docs.npmjs.com/staged-publishing/).

### Release a new version through GitHub Actions

Pushing a `v*` tag triggers [release.yml](.github/workflows/release.yml) for
**both npm and PyPI**. A push to `main` alone does not publish anything.
Do not tag a version already published manually to npm.

- The npm job currently reads the GitHub Actions secret `NPM_TOKEN`.
  It has no npm OIDC configuration.
- The PyPI job uses trusted publishing with the GitHub environment `release`.

For a new release, update `package.json`, `pyproject.toml` and
`src/swapsz/__init__.py` together. Refresh `uv.lock` with `uv lock`.
The workflow checks the tag against `pyproject.toml` only. Run the tests
and inspect the npm package before committing the version changes.

```bash
uv run --extra dev pytest -q
npm pack --dry-run
```

From the tested release commit on `main`, push the matching tag once both
publishing jobs are configured.

```bash
git push origin main
tag="v$(node -p "require('./package.json').version")"
git tag "$tag" && git push origin "$tag"
```

Check both jobs in GitHub Actions, then verify the npm release as above.

## License

[MIT](LICENSE)
