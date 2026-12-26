# agy-pulse

**English** | [한국어](README.ko.md)

<a href="https://www.buymeacoffee.com/lungo" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" height="41" width="174"></a>

An always-on, proactive personal agent built on a **Thin Sensor/Router Daemon + Persistent `agy` CLI Pipe** architecture.

Your signed-in **Google Antigravity CLI (`agy`)** directly owns all tools, skills, MCP servers, and memory (`workspace/memory/*.md`). The thin front-end daemon (`agy-pulse`) handles only what an idle CLI cannot do on its own: **sensor ingestion, 2-stage triage, persistent pipe supervision, Telegram UX, and live `PreToolUse` approval gating**.

- **Multi-backend CLI support (`agy` / `claude` / `codex` / `openrouter`)**: Run on Google Antigravity CLI (`agy`), Claude Code (`claude`), OpenAI Codex CLI (`codex`), or OpenRouter (via the Codex harness) — or mix backends per lane (e.g. `main_backend = "claude"`, `triage_backend = "agy"`).
- **Zero runtime dependencies**: Built purely on the Python 3.11+ standard library.
- **Uses your signed-in CLI subscription (or an OpenRouter API key)**: No separate API key billing required for `agy`/`claude`/`codex` — reuses your existing CLI login; the `openrouter` backend uses `OPENROUTER_API_KEY`.
- **No cold start & high cache hit rate**: Keeps a warm persistent subprocess (`agy`/`claude` `stream-json` or `codex app-server` JSON-RPC) and automatically resumes per-backend sessions across restarts.
- **Mid-turn Telegram tool approvals**: `PreToolUse` hooks (`agy`/`.agents/hooks.json`, `claude`/`--settings`, `codex`/`.codex/hooks.json`) and native Codex `app-server` approval RPCs bridge to the daemon over a `0600` Unix socket / in-process policy gate, sending inline Telegram buttons (`✅ Approve` / `❌ Reject`) without breaking the active turn.

## Architecture

```text
[Sensor Layer (Python asyncio)]
  ├─ Telegram : Long-polling + attachments + instant remote commands (/status /stop /approve …)
  ├─ Email    : Read-only IMAP IDLE push (automatic polling fallback)
  ├─ Calendar : CalDAV / ICS URL / local .ics (RFC 5545 + RRULE, upcoming & change alerts)
  ├─ Webhook  : Local async HTTP server (/hooks/<route>, HMAC-SHA256 / Bearer verification)
  ├─ Android  : Bidirectional WebSocket bridge (/ws + /healthz, notifications, device context & actions)
  └─ Schedule : SQLite Cron + one-shot timers (self-schedulable by agy)
          │
          ▼  Event (dedupe · quiet-hours · trust tag)
[Thin Router & 2-Stage Persistent Pipes]
  ├─ Triage Pipe : agy (gemini-4-hydrogen-low, strictly tool-free)
  │    └─ drop | digest (briefing buffer) | notify (1-line alert) | escalate (to main)
  └─ Main Pipe   : agy (gemini-4-hydrogen-medium or chosen model, persistent session)
       • Directly uses installed agy skills (himalaya, calendar, MCP servers, etc.)
       • Owns Markdown memory: ~/.agy-pulse/workspace/memory/{MEMORY.md,ACTIVE.md,daily/}
       • Auto-rollover: flushes key context to memory/ and rotates session at token/turn thresholds
          │
          ▼
[.agents/hooks.json] ──(Unix Socket 0600)──▶ Daemon ──▶ Telegram Inline Approval
  ├─ PreToolUse : Hybrid policy gate (fail-closed deny on IPC error)
  └─ PostToolUse: Automatic secret/token redaction on tool output
```

### Role of the Lightweight Triage Pipe

1. **Noise filtering & context protection**: Filters newsletters, promos, and routine pings on a low-cost `gemini-4-hydrogen-low` pipe before they can pollute the main session's context window and prompt cache. (Direct Telegram messages and scheduled main prompts bypass triage and go straight to the main pipe.)
2. **4-way routing**:
   - `drop`: Discard silently (recorded in SQLite audit log only).
   - `digest`: Buffer in SQLite for the next scheduled briefing or `/digest`.
   - `notify`: Send a concise 1-line Telegram alert directly without waking the main pipe.
   - `escalate`: Forward a structured brief to the main pipe when investigation, tools, or follow-up actions are needed.
3. **Indirect prompt-injection buffer**: Untrusted external payloads (emails, webhooks) are first structured inside a completely tool-free pipe before anything reaches the main agent. Toggle anytime with `/triage on|off`.

## Hybrid Approval Policy (`[policy] mode = "hybrid"`)

| Condition | Action |
|---|---|
| Any tool call on the `triage` pipe | Always **denied** |
| Protected paths (`.env`, `config.toml`, `pulse.db`, `run/`, `~/.ssh`, `~/.aws`, etc.) | Always **denied** |
| Read-only built-in tools (`read_file`, `grep_search`, `search_web`, etc.) | **Auto-approved** |
| Allowlisted read-only shell commands (e.g. `himalaya envelope list`, `agy-pulse android status/notifications`, `git status`, no shell metacharacters) | **Auto-approved** |
| Any write/external tool while kill switch (`/stop`) is active | **Denied** |
| Trusted turns (Telegram / schedule / calendar) writing `workspace/memory/` or configured `allow_write_dirs`, or running `agy-pulse schedule` | **Auto-approved** |
| Untrusted turns (email / webhook) invoking any write/shell/MCP/schedule tool, or general shell/external mutations | **Telegram inline button approval** (auto-denied on timeout) |

## Quick Start

```bash
git clone https://github.com/sjeon87/agy-pulse.git
cd agy-pulse
uv sync
uv run agy-pulse init
```

1. Put secrets in `~/.agy-pulse/.env` (`chmod 600`):
   ```bash
   TELEGRAM_BOT_TOKEN=123456789:...
   # Optional sensors:
   # PULSE_EMAIL_PASSWORD=...
   # PULSE_CALDAV_PASSWORD=...
   # PULSE_WEBHOOK_SECRET=...
   # PULSE_ANDROID_TOKEN=...      # generate via `uv run agy-pulse android token-gen`
   ```
2. Edit `~/.agy-pulse/config.toml` and set `[telegram]` `chat_id` and `allowed_users` (required — empty `allowed_users` ignores all incoming messages by default), then enable desired sensors (`email`, `calendar`, `webhook`).
3. Verify and run:
   ```bash
   uv run agy-pulse doctor --live
   uv run agy-pulse telegram-test "Hello from agy-pulse"
   uv run agy-pulse ask "Check your workspace memory/ layout."
   uv run agy-pulse run
   ```

## Switching Backends (`agy` / `claude` / `codex` / `openrouter`)

Edit `~/.agy-pulse/config.toml` under `[agy]` (or `[agent]`):

```toml
[agy]
backend = "claude"            # agy | claude | codex | openrouter
# Optional per-lane mix & match:
# main_backend = "codex"
# triage_backend = "claude"
```

- **Antigravity (`agy`)**: Uses `agy --input-format stream-json` + `.agents/hooks.json` + `.agents/rules/pulse-memory.md` (`@[...]` auto-loaded memory).
- **Claude Code (`claude`)**: Uses `claude -p --input-format stream-json --output-format stream-json --permission-prompts none` + `--settings` `PreToolUse` hook + `CLAUDE.md` (`@memory/MEMORY.md` & `@memory/ACTIVE.md` imports). Sign in first with `claude auth login` (or `ANTHROPIC_API_KEY`).
- **OpenAI Codex (`codex`)**: Uses persistent `codex app-server` (JSON-RPC 2.0) with native mid-turn `requestApproval` bridged directly into the hybrid `PolicyEngine` + Telegram inline buttons, `.codex/hooks.json` defense-in-depth, and automatic `MEMORY.md`/`ACTIVE.md` injection via `developerInstructions`. Sign in first with `codex login` (or `OPENAI_API_KEY`).
- **OpenRouter (`openrouter`)**: Reuses the Codex `app-server` harness (tools, approvals, thread resume) with `-c model_provider="openrouter"` overrides pointing at `https://openrouter.ai/api/v1` (OpenAI Responses API). Store the key as `OPENROUTER_API_KEY` in `~/.agy-pulse/.env`; pick an OpenRouter slug as `main_model` (default `deepseek/deepseek-v4.1-flash-1214`). Requires the `codex` CLI on `PATH`.

You can also test a backend one-shot from the CLI or hot-switch live in Telegram:

```bash
uv run agy-pulse ask --backend claude "Check workspace memory"
uv run agy-pulse ask --backend codex "Check workspace memory"
uv run agy-pulse ask --backend openrouter "Check workspace memory"
```

## Always-On Background Service (macOS `launchd`)

```bash
uv run agy-pulse service install   # Installs and starts ~/Library/LaunchAgents/com.agy-pulse.daemon.plist
uv run agy-pulse service status    # Check loaded state and PID
uv run agy-pulse service logs -n 80
uv run agy-pulse service restart | stop | uninstall
```

## Schedules & Webhook Testing

```bash
# Daily morning briefing (08:30 local time, flushes buffered triage digest items)
uv run agy-pulse schedule add --cron "30 8 * * *" --target digest --name "Morning briefing" "Summarize today's schedule and buffered notifications."

# One-shot proactive follow-up (wakes main agy pipe in 30 minutes)
uv run agy-pulse schedule add --in 30m --target main "Check if the reply arrived via himalaya."

uv run agy-pulse schedule list

# Test local webhook server (after enabling [webhook] in config.toml)
uv run agy-pulse webhook-test github --body '{"action":"opened","title":"PR #12"}'
```

## Android Notification Sensor & Action Bridge (`android/`)

The companion Android app (`android/`, Kotlin + Jetpack Compose + Room offline queue + OkHttp WebSocket) connects over a single persistent WebSocket (zero-dependency RFC 6455 on the daemon side) to forward notifications/device context and execute future tool/action directives. See [docs/android-protocol.md](docs/android-protocol.md) and [android/README.md](android/README.md).

```bash
# 1. Generate Bearer token and add PULSE_ANDROID_TOKEN=... to ~/.agy-pulse/.env
uv run agy-pulse android token-gen

# 2. Build & sideload the Android Companion APK
cd android && ./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk

# 3. Query device / invoke actions (read commands auto-approved; mutating actions gated by Telegram PreToolUse + device switch)
uv run agy-pulse android devices
uv run agy-pulse android capabilities
uv run agy-pulse android status
uv run agy-pulse android notifications
uv run agy-pulse android reply --key "<notification_key>" --text "On my way!"
uv run agy-pulse android action --key "<notification_key>" --title "Mark as read"
uv run agy-pulse android dismiss --key "<notification_key>"
uv run agy-pulse android call <future.action> --params '{"arg":"val"}'
```

## Telegram Remote Commands

Handled immediately by the daemon without waiting on an active `agy` turn:

- `/status`: Uptime, main/triage pipe health, token & cache counters, pending approvals, digest & schedule counts
- `/stop` / `/resume`: Toggle kill switch (blocks all side-effecting tools immediately)
- `/approve [id]` / `/reject [id]`: Text fallback for inline approval buttons
- `/new`: Reset the main `agy` pipe to a fresh conversation
- `/rotate`: Ask `agy` to flush key context into `memory/`, then rotate to a fresh conversation
- `/model [slug]`: Inspect or hot-switch the main pipe model while keeping the current conversation (e.g. `/model gemini-4-neon-medium`)
- `/backend [agy|claude|codex|openrouter]`: Inspect or hot-switch the main pipe backend live (preserves each backend's own conversation ID)
- `/triage [on|off]`: Toggle the lightweight triage pipe live
- `/schedule`: List active scheduled jobs
- `/digest`: Immediately run a briefing over buffered digest items
- `/android [status|notifs]`: Inspect connected Android devices, live status, and active notifications
- `/cancel`: Abort a stuck main turn

## Development & Tests

```bash
uv run pytest -v
```
