# Configuration Reference

Every field in `hermclaw.yaml`, in one table. This file is kept honest by `tests/test_config_reference_coverage.py`, which diffs this table's field list against `HermclawConfig`'s actual pydantic schema and fails the build if they diverge -- so if a field is missing from this table, that's a bug, not a gap you need to work around.

**Source** reflects the architectural mapping in `ARCHITECTURE.md`: which of the two merged projects a field's underlying capability originates from, or whether it's a Hermclaw-original addition needed to unify them. It's an attribution for context, not a claim that the field is byte-for-byte identical to something in either source project.

Every `*_env` field names an **environment variable**, never a literal secret -- see `security/secrets.py`.

## agent

| Field | Type | Default | Source |
|---|---|---|---|
| `agent.name` | string | `"hermclaw"` | Hermclaw-original |
| `agent.default_profile` | string | `"default"` | Hermclaw-original |
| `agent.list` | list of identity entries (`id`, `identity.name`, `identity.emoji`, `profile`, `heartbeat?`) | `[]` | Hermclaw-original -- multi-identity routing to unify Body's channel model with Brain's profile isolation |

## body.gateway

| Field | Type | Default | Source |
|---|---|---|---|
| `body.gateway.bind` | `"loopback"` \| `"all"` | `"loopback"` | Body / OpenClaw |
| `body.gateway.host` | string | `"127.0.0.1"` | Body / OpenClaw |
| `body.gateway.port` | int | `18789` | Body / OpenClaw |
| `body.gateway.auth.mode` | `"token"` | `"token"` | Body / OpenClaw |
| `body.gateway.auth.token_env` | string (env var name) | `"HERMCLAW_GATEWAY_TOKEN"` | Body / OpenClaw |

## body.channels

| Field | Type | Default | Source |
|---|---|---|---|
| `body.channels.telegram.enabled` | bool | `false` | Body / OpenClaw |
| `body.channels.telegram.bot_token_env` | string (env var name) | `"TELEGRAM_BOT_TOKEN"` | Body / OpenClaw |
| `body.channels.telegram.mode` | `"polling"` \| `"webhook"` | `"polling"` | Body / OpenClaw |
| `body.channels.telegram.webhook_url` | string \| null | `null` | Body / OpenClaw |
| `body.channels.discord.enabled` | bool | `false` | Body / OpenClaw |
| `body.channels.discord.bot_token_env` | string (env var name) | `"DISCORD_BOT_TOKEN"` | Body / OpenClaw |
| `body.channels.slack.enabled` | bool | `false` | Body / OpenClaw |
| `body.channels.slack.bot_token_env` | string (env var name) | `"SLACK_BOT_TOKEN"` | Body / OpenClaw |
| `body.channels.slack.app_token_env` | string (env var name) | `"SLACK_APP_TOKEN"` | Body / OpenClaw |
| `body.channels.slack.socket_mode` | bool | `true` | Body / OpenClaw |
| `body.channels.cli.enabled` | bool | `true` | Body / OpenClaw |
| `body.channels.web.enabled` | bool | `false` | Body / OpenClaw |
| `body.channels.whatsapp.enabled` | bool | `false` | Body / OpenClaw (bridged via a Node/Baileys sidecar -- see ARCHITECTURE.md) |
| `body.channels.whatsapp.sidecar_command` | string \| null | `null` (resolves to the bundled sidecar) | Hermclaw-original |
| `body.channels.teams.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.teams.webhook_url_env` | string (env var name) | `"TEAMS_WEBHOOK_URL"` | Body / Messaging Extras |
| `body.channels.signal.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.signal.api_url_env` | string (env var name) | `"SIGNAL_API_URL"` | Body / Messaging Extras |
| `body.channels.signal.number_env` | string (env var name) | `"SIGNAL_NUMBER"` | Body / Messaging Extras |
| `body.channels.matrix.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.matrix.homeserver_env` | string (env var name) | `"MATRIX_HOMESERVER"` | Body / Messaging Extras |
| `body.channels.matrix.access_token_env` | string (env var name) | `"MATRIX_ACCESS_TOKEN"` | Body / Messaging Extras |
| `body.channels.matrix.room_id_env` | string (env var name) | `"MATRIX_ROOM_ID"` | Body / Messaging Extras |
| `body.channels.google_chat.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.google_chat.webhook_url_env` | string (env var name) | `"GOOGLE_CHAT_WEBHOOK"` | Body / Messaging Extras |
| `body.channels.feishu.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.feishu.webhook_url_env` | string (env var name) | `"FEISHU_WEBHOOK"` | Body / Messaging Extras |
| `body.channels.mattermost.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.mattermost.server_url_env` | string (env var name) | `"MATTERMOST_URL"` | Body / Messaging Extras |
| `body.channels.mattermost.token_env` | string (env var name) | `"MATTERMOST_TOKEN"` | Body / Messaging Extras |
| `body.channels.twilio.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.twilio.account_sid_env` | string (env var name) | `"TWILIO_ACCOUNT_SID"` | Body / Messaging Extras |
| `body.channels.twilio.auth_token_env` | string (env var name) | `"TWILIO_AUTH_TOKEN"` | Body / Messaging Extras |
| `body.channels.twilio.from_number_env` | string (env var name) | `"TWILIO_FROM_NUMBER"` | Body / Messaging Extras |
| `body.channels.webhook.enabled` | bool | `false` | Body / Messaging Extras |
| `body.channels.webhook.webhook_url_env` | string (env var name) | `"WEBHOOK_URL"` | Body / Messaging Extras |
| `body.channels.webhook.secret_env` | string (env var name) | `"WEBHOOK_SECRET"` | Body / Messaging Extras |

## body.scheduler

| Field | Type | Default | Source |
|---|---|---|---|
| `body.scheduler.heartbeat.enabled` | bool | `true` | Body / OpenClaw |
| `body.scheduler.heartbeat.every` | duration string (`30m`, `2h`, `45s`, `1d`) | `"30m"` | Body / OpenClaw |
| `body.scheduler.heartbeat.show_ok` | bool | `false` | Body / OpenClaw |
| `body.scheduler.heartbeat.show_alerts` | bool | `true` | Body / OpenClaw |
| `body.scheduler.jobs` | list of `{cron, prompt, id?}` | `[]` | Body / OpenClaw |
| `body.scheduler.per_channel` | map of `channel_id -> HeartbeatConfig` overrides | `{}` | Hermclaw-original -- per-channel heartbeat interval/visibility overrides |
| `body.scheduler.per_account` | map of `account_id -> HeartbeatConfig` overrides | `{}` | Hermclaw-original -- per-account heartbeat interval/visibility overrides |

## brain.model

| Field | Type | Default | Source |
|---|---|---|---|
| `brain.model.provider` | `"anthropic"` \| `"openai_compat"` \| `"bedrock"` | `"anthropic"` | Brain / Hermes Agent |
| `brain.model.model_name` | string | `"claude-sonnet-4-6"` | Brain / Hermes Agent |
| `brain.model.api_key_env` | string (env var name) | `"ANTHROPIC_API_KEY"` | Brain / Hermes Agent |
| `brain.model.api_base_env` | string \| null (env var name) | `null` | Brain / Hermes Agent |
| `brain.model.context_window` | int (tokens) | `200000` | Hermclaw-original -- needed by the context compressor's threshold math |
| `brain.model.fallbacks` | list of model configs, tried in order on transport failure | `[]` | Brain / Hermes Agent |

## brain.memory

| Field | Type | Default | Source |
|---|---|---|---|
| `brain.memory.compression_threshold` | float, `0 < x <= 1` | `0.5` | Brain / Hermes Agent |
| `brain.memory.keep_recent_exchanges` | int | `2` | Brain / Hermes Agent |
| `brain.memory.memory_char_limit` | int | `2200` | Brain / Hermes Agent |
| `brain.memory.user_char_limit` | int | `1375` | Brain / Hermes Agent |
| `brain.memory.max_context_percent` | float | `0.75` | Brain / Context Manager |
| `brain.memory.memory_db_path` | str | `""` | Brain / Context Manager |
| `brain.memory.recent_interactions_count` | int | `4` | Brain / Context Manager |
| `brain.memory.retrieval_count` | int | `5` | Brain / Context Manager |
| `brain.memory.summary_frequency` | int | `5` | Brain / Context Manager |
| `brain.memory.checkpoint_frequency` | int | `1` | Brain / Context Manager |
| `brain.memory.importance_threshold` | str | `"important"` | Brain / Context Manager |

## brain.reflection

| Field | Type | Default | Source |
|---|---|---|---|
| `brain.reflection.enabled` | bool | `true` | Brain / Hermes Agent |
| `brain.reflection.trigger_every_n_turns` | int | `20` | Brain / Hermes Agent |

## brain (recovery & agent loop)

| Field | Type | Default | Source |
|---|---|---|---|
| `brain.max_recovery_nudges` | int (`0..12`) | `4` | Hermclaw-original -- max autonomous error-recovery retries per turn |

## skills

| Field | Type | Default | Source |
|---|---|---|---|
| `skills.directory` | path | `"~/.hermclaw/profiles/default/skills"` | Shared standard (agentskills.io), config surface Hermclaw-original |
| `skills.extra_directories` | list of paths (read-only, shared/team skills) | `[]` | Hermclaw-original |
| `skills.evolution_enabled` | bool | `false` | Brain / Hermes Agent (tracks a capability noted in Hermes Agent's own architecture) |
| `skills.mcp_servers` | list of `{name, transport, command?, url?}` | `[]` | Hermclaw-original -- unifies MCP tools with the shared Tool/approval system |

## tools

| Field | Type | Default | Source |
|---|---|---|---|
| `tools.shell_enabled` | bool | `false` | Hermclaw-original default (both source projects default this on) |
| `tools.approvals.mode` | `"manual"` \| `"smart"` \| `"off"` | `"manual"` | Hermclaw-original |
| `tools.backend` | `"local"` \| `"docker"` \| `"ssh"` \| `"singularity"` \| `"modal"` \| `"daytona"` | `"local"` | Hermclaw-original |
| `tools.docker_image` | string | `"python:3.11-slim"` | Hermclaw-original |
| `tools.docker_network` | string \| null | `"none"` | Hermclaw-original |
| `tools.ssh_host` | string \| null | `null` | Hermclaw-original |
| `tools.ssh_user` | string \| null | `null` | Hermclaw-original |
| `tools.ssh_identity_file` | string \| null | `null` | Hermclaw-original |
| `tools.network_enabled` | bool | `true` | Hermclaw-original |
| `tools.filesystem_scope` | path | `"~/.hermclaw/profiles/default/workspace"` | Hermclaw-original |
| `tools.websearch.mode` | `"off"` \| `"on"` \| `"safe"` \| `"selected"` | `"on"` | Hermclaw-original -- controls websearch access policy |
| `tools.websearch.allowed_domains` | list of domain strings | `[]` | Hermclaw-original -- websites allowed when `mode` is `"selected"` |
| `tools.websearch.blocked_domains` | list of domain strings | `[]` | Hermclaw-original -- websites always blocked across all modes |
| `tools.websearch.enforce_on_fetch` | bool | `true` | Hermclaw-original -- also apply websearch policy to `url_read`, `web_readability`, `firecrawl_scrape`, and `browser` |
| `tools.file_access.mode` | `"all"` \| `"selected"` \| `"none"` | `"all"` | Hermclaw-original -- controls device folder/file access policy (`All Folders`, `Selected Folders`, or `No Folders`) |
| `tools.file_access.allowed_folders` | list of folder paths | `[]` | Hermclaw-original -- folders allowed when `mode` is `"selected"` |

## sentinel

| Field | Type | Default | Source |
|---|---|---|---|
| `sentinel.enabled` | bool | `true` | SENTINEL security gateway |
| `sentinel.intent_lock_ttl_seconds` | int | `1800` | SENTINEL Intent Lock TTL |
| `sentinel.approval_timeout_seconds` | int | `120` | SENTINEL human approval wait timeout |
| `sentinel.dashboard_auth_required` | bool | `true` | SENTINEL dashboard auth enforcement |
| `sentinel.memory_protection_enabled` | bool | `true` | SENTINEL Memory Firewall |
| `sentinel.reversible_snapshots_enabled` | bool | `true` | SENTINEL Reversible Action Engine |
| `sentinel.strict_subagent_isolation` | bool | `true` | SENTINEL Multi-Agent Zero-Trust |
| `sentinel.protected_paths` | list of path strings | `[]` | Custom personal folders/paths blocked from all agent access |
| `sentinel.thresholds.low_risk` | int | `20` | SENTINEL behavioral low-risk score cutoff |
| `sentinel.thresholds.suspicious` | int | `40` | SENTINEL behavioral suspicious score cutoff |
| `sentinel.thresholds.high_risk` | int | `60` | SENTINEL behavioral high-risk score cutoff |
| `sentinel.thresholds.critical` | int | `80` | SENTINEL behavioral critical containment cutoff |
| `sentinel.opa.enabled` | bool | `false` | Optional Open Policy Agent evaluator toggle |
| `sentinel.opa.url` | string \| null | `null` | Optional OPA server base URL |
| `sentinel.opa.fail_closed` | bool | `true` | Fail closed if OPA endpoint is unreachable |
| `sentinel.budget.daily_limit_usd` | float \| null | `null` | Maximum daily cloud AI spending limit in USD (blank/null = no daily limit) |
| `sentinel.budget.monthly_limit_usd` | float \| null | `null` | Maximum monthly cloud AI spending limit in USD (blank/null = no monthly limit) |
| `sentinel.budget.per_turn_warn_usd` | float \| null | `null` | Optional single-turn cost alert threshold in USD |
| `sentinel.budget.warn_at_percent` | int | `80` | Percentage (`1–99`) of daily/monthly budget at which an early warning alert fires |
| `sentinel.budget.pause_on_limit` | bool | `true` | Pause paid cloud model turns once daily or monthly limit is reached (free local models stay active) |
| `sentinel.budget.spike_multiplier` | float | `3.0` | Alert when a paid turn costs `>= N` times the recent paid-turn average |
| `sentinel.alerts.enabled` | bool | `false` | Master toggle for outbound phone/chat security alerts |
| `sentinel.alerts.notify_on_block` | bool | `true` | Send phone/chat alert when a high-risk action is blocked |
| `sentinel.alerts.notify_on_emergency` | bool | `true` | Send phone/chat alert when Containment or Kill Switch mode toggles |
| `sentinel.alerts.notify_on_budget` | bool | `true` | Send phone/chat alert on budget warnings, limits, or spending spikes |
| `sentinel.alerts.notify_on_approval` | bool | `false` | Send phone/chat alert whenever human approval is needed |
| `sentinel.alerts.remote_control_enabled` | bool | `false` | Enable 2-way Telegram phone control (1-tap Allow/Deny buttons + `/status`, `/pending`, `/kill`, `/contain`, `/resume`, `/budget` commands) |
| `sentinel.alerts.telegram_chat_id` | string \| null | `null` | Telegram chat/user ID to receive SENTINEL alerts |
| `sentinel.alerts.telegram_bot_token_env` | string | `"TELEGRAM_BOT_TOKEN"` | Environment/.env variable storing Telegram bot token |
| `sentinel.alerts.discord_webhook_url_env` | string | `"SENTINEL_DISCORD_WEBHOOK_URL"` | Environment/.env variable storing Discord HTTPS webhook URL |
| `sentinel.alerts.slack_webhook_url_env` | string | `"SENTINEL_SLACK_WEBHOOK_URL"` | Environment/.env variable storing Slack HTTPS webhook URL |
| `sentinel.alerts.custom_webhook_url_env` | string | `"SENTINEL_ALERT_WEBHOOK_URL"` | Environment/.env variable storing custom HTTPS alert webhook URL |
| `sentinel.alerts.min_risk_score` | int | `60` | Minimum risk score (`0–100`) required for blocked-tool phone/chat alerts |

## profiles

| Field | Type | Default | Source |
|---|---|---|---|
| `profiles` | mapping of profile name -> per-profile config overrides | `{}` | Hermclaw-original |

## Top level

| Field | Type | Default | Source |
|---|---|---|---|
| `$schema` | string \| null | `null` | Hermclaw-original -- the one top-level key allowed alongside the five sections above; every other unknown top-level key is rejected |
