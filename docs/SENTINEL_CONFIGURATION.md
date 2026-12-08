# SENTINEL Configuration Reference

SENTINEL integrates into `hermclaw.yaml` via `SentinelConfig` alongside `tools.*` security controls. All fields are schema-validated by Pydantic (`hermclaw/config.py`, `ConfigDict(extra="forbid")`).

## 1. `sentinel` Configuration Section

Default values active when `hermclaw.yaml` is initialized or omitted:

```yaml
sentinel:
  enabled: true
  intent_lock_ttl_seconds: 1800
  approval_timeout_seconds: 120
  dashboard_auth_required: true
  memory_protection_enabled: true
  reversible_snapshots_enabled: true
  strict_subagent_isolation: true
  protected_paths: []
  thresholds:
    low_risk: 20
    suspicious: 40
    high_risk: 60
    critical: 80
  opa:
    enabled: false
    url: null
    fail_closed: true
  budget:
    daily_limit_usd: null
    monthly_limit_usd: null
    per_turn_warn_usd: null
    warn_at_percent: 80
    pause_on_limit: true
    spike_multiplier: 3.0
  alerts:
    enabled: false
    notify_on_block: true
    notify_on_emergency: true
    notify_on_budget: true
    notify_on_approval: false
    remote_control_enabled: false
    telegram_chat_id: null
    telegram_bot_token_env: "TELEGRAM_BOT_TOKEN"
    discord_webhook_url_env: "SENTINEL_DISCORD_WEBHOOK_URL"
    slack_webhook_url_env: "SENTINEL_SLACK_WEBHOOK_URL"
    custom_webhook_url_env: "SENTINEL_ALERT_WEBHOOK_URL"
    min_risk_score: 60
```

### Field Reference

| Key | Default | Description |
| --- | --- | --- |
| `sentinel.enabled` | `true` | Master toggle for SENTINEL gateway enforcement |
| `sentinel.intent_lock_ttl_seconds` | `1800` | Expiration window (seconds) for task-scoped `IntentLock` policies |
| `sentinel.approval_timeout_seconds` | `120` | Max wait duration (seconds) before pending interactive approvals expire (`status='expired'`) |
| `sentinel.dashboard_auth_required` | `true` | Requires Bearer/session authentication for Dashboard `/api/*` and WebSocket endpoints |
| `sentinel.memory_protection_enabled` | `true` | Enables `MemoryGuard` write authorization, SHA-256 integrity checks, quarantine, and versioning |
| `sentinel.reversible_snapshots_enabled` | `true` | Enables `ReversibleActionEngine` pre-mutation backups and diff previews |
| `sentinel.strict_subagent_isolation` | `true` | Enables `AgentIsolationManager` capability tokens, scratch scopes, and stored tool ACL enforcement |
| `sentinel.protected_paths` | `[]` | Personal folders or paths always blocked across all tools even when approvals are OFF |
| `sentinel.thresholds.low_risk` | `20` | Threshold (`0–19` Normal, `20–39` Low risk) |
| `sentinel.thresholds.suspicious` | `40` | Threshold (`40–59` Suspicious — requires additional human verification) |
| `sentinel.thresholds.high_risk` | `60` | Threshold (`60–79` High risk — blocked or requires explicit approval) |
| `sentinel.thresholds.critical` | `80` | Threshold (`80–100` Critical — triggers automatic Emergency Containment) |
| `sentinel.opa.enabled` | `false` | Enables external Open Policy Agent HTTP query (`POST <url>/v1/data/sentinel/allow`) |
| `sentinel.opa.url` | `null` | OPA REST base URL (can also be supplied via `HERMCLAW_OPA_URL`) |
| `sentinel.opa.fail_closed` | `true` | Denies requests if OPA is enabled but unreachable |
| `sentinel.budget.daily_limit_usd` | `null` | Optional daily AI spending cap in USD (`null` disables cap) |
| `sentinel.budget.monthly_limit_usd` | `null` | Optional monthly AI spending cap in USD (`null` disables cap) |
| `sentinel.budget.per_turn_warn_usd` | `null` | Optional single-turn spend alert threshold in USD |
| `sentinel.budget.warn_at_percent` | `80` | Fires early budget warning when daily/monthly spend reaches this percentage |
| `sentinel.budget.pause_on_limit` | `true` | Automatically pauses paid cloud AI turns when budget is exceeded (free `$0.00` local models still run) |
| `sentinel.budget.spike_multiplier` | `3.0` | Alerts when a paid turn exceeds `N x` recent paid-turn average |
| `sentinel.alerts.enabled` | `false` | Enables outbound Telegram/Discord/Slack/HTTPS webhook alerts |
| `sentinel.alerts.notify_on_block` | `true` | Alerts on blocked actions matching `min_risk_score` |
| `sentinel.alerts.notify_on_emergency` | `true` | Alerts on Containment / Kill Switch / Resume state transitions |
| `sentinel.alerts.notify_on_budget` | `true` | Alerts on spending limit warnings, caps, or spikes |
| `sentinel.alerts.notify_on_approval` | `false` | Alerts when human approval confirmation is requested |
| `sentinel.alerts.remote_control_enabled` | `false` | Enables 2-way Telegram 1-tap approval buttons and phone commands (`/status`, `/pending`, `/kill`, `/contain`, `/resume`, `/budget`) |
| `sentinel.alerts.telegram_chat_id` | `null` | Target Telegram chat ID (credentials stored privately in `.env`) |
| `sentinel.alerts.min_risk_score` | `60` | Minimum risk score (`0–100`) for blocked-action notifications |

## 2. Companion Tool & Backend Security Defaults (`tools.*`)

- `tools.approvals.mode: "smart"` — SENTINEL default approval policy (enforces least privilege and human approval on escalated/high-risk mutations; previously `"off"`).
- `tools.filesystem_scope` — Fail-closed workspace boundary applied across `file_read`, `file_write`, `file_edit`, `list_dir`, `grep_search`, `patch`, and `git` (`cwd`).
- `tools.websearch.mode` — Supports `off`, `on`, `safe` (fixed trusted list + strict SafeSearch), and `selected` (custom domain allowlist), enforced consistently with SSRF/redirect guards.
- `tools.backend: "docker"` — When Docker execution is selected (`hermclaw/tools/backends/docker.py`), commands automatically run with:
  - `--cap-drop=ALL`
  - `--security-opt=no-new-privileges`
  - `--pids-limit=64`
  - `--memory=512m`
  - `--cpus=1`

## 3. Environment Variables & Sensitive Files

| Variable | Purpose | Storage / Generation |
| --- | --- | --- |
| `HERMCLAW_HOME` | Override profile & SENTINEL DB directory (defaults to `~/.hermclaw`) | Host environment |
| `HERMCLAW_DASHBOARD_TOKEN` | Dashboard operator Bearer token | Read from env or auto-generated into `<HERMCLAW_HOME>/.env` (`0o600`) |
| `HERMCLAW_GATEWAY_TOKEN` | Channel Gateway REST & `/ws` Bearer token | Auto-generated into `<HERMCLAW_HOME>/.env` (`0o600`) when gateway auth token is missing |
| `HERMCLAW_OPA_URL` | External Open Policy Agent base URL | Host environment |

### Persistent Security Artifacts (`<HERMCLAW_HOME>`)

- `sentinel.db` — SQLite WAL database with append-only HMAC hash-chained audit logs, approvals, rules, incidents, locks, snapshots, and memory provenance
- `.sentinel_key` — 32-byte binary HMAC signing key (`0o600` owner-only permissions)
- `sentinel_snapshots/` — Pre-modification backup copies referenced by `ReversibleActionEngine`
