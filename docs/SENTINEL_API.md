# SENTINEL API & Control-Plane Reference

All SENTINEL Dashboard HTTP routes under `/api/sentinel/*` and WebSocket endpoints (`/ws/sentinel`, `/ws/voice`) are served by the Hermclaw Dashboard FastAPI application (`hermclaw/dashboard/server.py` + `hermclaw/dashboard/sentinel_api.py`).

## 1. Authentication & Origin Security

Every `/api/*` endpoint (except `/api/auth/status`, `/api/auth/session`, `/api/auth/logout`, `/`, and `/static/*`) **fails closed with `401 Unauthorized`** unless authenticated via:

- Header: `Authorization: Bearer <HERMCLAW_DASHBOARD_TOKEN>`
- Cookie: `hermclaw_session=<hmac_session_cookie>` (`HttpOnly; SameSite=Strict`)
- WebSocket upgrades (`/ws/sentinel`, `/ws/voice`): Bearer header, `hermclaw_session` cookie, or `?token=<token>`, **plus** mandatory loopback `Origin` header check (`localhost`, `127.0.0.1`, `[::1]`) to block Cross-Site WebSocket Hijacking (CSWSH).

### Authentication Endpoints

| Method & Path | Request Body / Query | Description |
| --- | --- | --- |
| `GET /api/auth/status` | — | Returns `{"auth_required": true, "authenticated": bool}` without leaking token material |
| `POST /api/auth/session` | `{"token": "..."}` | Verifies `HERMCLAW_DASHBOARD_TOKEN` in constant time and sets `HttpOnly; SameSite=Strict` `hermclaw_session` cookie |
| `POST /api/auth/logout` | — | Clears `hermclaw_session` cookie |

## 2. SENTINEL Security REST Endpoints

### Overview & Status

- `GET /api/sentinel/status`
  - Returns live gateway posture:
    - `active`: `bool`
    - `policy_epoch`: monotonic cache/policy version integer
    - `emergency`: `{"mode": "normal" | "containment" | "kill_switch", "reason", "triggered_by", "network_locked", "memory_frozen", ...}`
    - `thresholds`: `low_risk`, `suspicious`, `high_risk`, `critical`
    - `counts`: `pending_approvals`, `active_locks`, `permission_rules`, `open_incidents`, `agents`, `blocked_recent`, `audit_events_verified`
    - `max_recent_risk`: highest risk score in last 50 events
    - `audit_chain`: result of `verify_audit_chain()`
    - `opa_enabled`: `bool`

### Intent Locks & Permission Rules

| Method & Path | Parameters / Body | Response / Behavior |
| --- | --- | --- |
| `GET /api/sentinel/intent-locks` | `?active_only=false&limit=100` | Lists HMAC-signed task locks including computed `signature_valid` boolean |
| `POST /api/sentinel/intent-locks/{lock_id}/revoke` | — | Marks active lock `revoked`, increments `policy_epoch`, broadcasts WS event |
| `GET /api/sentinel/permissions/rules` | — | Lists all configured ACL `PermissionRule` records |
| `POST /api/sentinel/permissions/rules` | `{"effect": "allow" \| "deny" \| "require_approval", "tool_pattern": "...", "resource_pattern": "...", "priority": 50, ...}` | Creates/updates a deterministic permission rule and increments `policy_epoch` |
| `DELETE /api/sentinel/permissions/rules/{rule_id}` | — | Removes custom permission rule and increments `policy_epoch` |

### Human Approval Queue

| Method & Path | Parameters / Body | Response / Behavior |
| --- | --- | --- |
| `GET /api/sentinel/approvals` | `?status=pending&limit=100` | Lists pending or historical approval requests (with diff preview if reversible) |
| `POST /api/sentinel/approvals/{approval_id}/decide` | `{"approved": true, "scope": "once" \| "task" \| "always", "decided_by": "dashboard-operator"}` | Resolves in-flight async approval future (`once`), unlocks tool for current task (`task`), or saves a persistent folder/site allow rule (`always`); rejects agent callers (`403`) |
| `GET /api/sentinel/approval-mode` | — | Returns active/persisted approval mode (`"smart" \| "manual" \| "off"`) and `enabled` boolean |
| `POST /api/sentinel/approval-mode` | `{"mode": "off" \| "smart" \| "manual"}` or `{"enabled": bool}` | Switches interactive approval prompts on/off, persists to `hermclaw.yaml` (`tools.approvals.mode`), hot-updates live runtime, and logs operator audit event |
| `GET /api/sentinel/presets` | — | Lists 1-click Safety Profiles (`strict`, `coding`, `safe_research`, `relaxed`) and current `active_preset` |
| `POST /api/sentinel/presets/{preset_id}` | — | Applies a safety preset atomically across `hermclaw.yaml` and live Approval/WebSearch/Behavioral engines |
| `GET /api/sentinel/protected-paths` | — | Lists custom personal folders/paths blocked from all agent access |
| `POST /api/sentinel/protected-paths` | `{"paths": [...]}` or `{"add" / "remove": "..."}` | Updates custom `sentinel.protected_paths` with snapshot backup and live gateway enforcement |
| `GET /api/sentinel/budget` | — | Returns today/month AI spend, configured USD limits, percent used, pause status, and `recent_alerts` |
| `POST /api/sentinel/budget` | `{"daily_limit_usd": 2.0, "monthly_limit_usd": 20.0, "per_turn_warn_usd": 0.5, "warn_at_percent": 80, "pause_on_limit": true, "spike_multiplier": 3.0}` | Persists `sentinel.budget.*`, hot-updates live `BudgetGuard`, and broadcasts updated budget state |
| `GET /api/sentinel/thresholds` | — | Returns live `low_risk`, `suspicious`, `high_risk`, `critical` sensitivity thresholds |
| `POST /api/sentinel/thresholds` | `{"low_risk": 20, "suspicious": 40, "high_risk": 60, "critical": 80}` | Validates ascending threshold order, saves to `hermclaw.yaml`, and hot-updates behavioral detector |
| `GET /api/sentinel/alerts` | — | Returns phone/chat alert preferences and non-secret channel readiness flags |
| `POST /api/sentinel/alerts` | `{"enabled": true, "remote_control_enabled": true, "telegram_chat_id": "...", "discord_webhook_url": "https://..."}` | Saves alert & 2-way control rules to `hermclaw.yaml`, syncs background polling, and stores credentials strictly in `<HERMCLAW_HOME>/.env` (`0o600`) |
| `POST /api/sentinel/alerts/poll-once` | — | Fetches and executes pending 2-way Telegram phone button taps / commands immediately |
| `POST /api/sentinel/alerts/telegram/verify` | `{"telegram_bot_token": "..."}` (optional) | Tests Telegram Bot API connectivity (`getMe`) and auto-detects recent `chat_id` via `getUpdates` |
| `POST /api/sentinel/alerts/test` | — | Sends an explicit test alert across configured phone/chat alert endpoints |
| `GET /api/sentinel/audit/verify` | ... | — |
| `GET /api/sentinel/report` | `?format=json\|csv&limit=500` | Downloads HMAC-signed JSON security report or formula-safe CSV audit export |

### Cryptographic Audit Log & Incidents

| Method & Path | Parameters / Body | Response / Behavior |
| --- | --- | --- |
| `GET /api/sentinel/audit` | `?limit=100&decision=deny&risk_level=high&tool_name=...&agent_id=...` | Queries immutable tamper-evident events with Trust DNA classifications and block reasons |
| `GET /api/sentinel/audit/verify` | — | Recomputes SHA-256 chain hashes across `sentinel_audit_log`; returns `{"valid": bool, "count": int, "broken_ids": [...]}` |
| `GET /api/sentinel/incidents` | `?resolved=false&limit=100` | Lists security incidents detected by Behavioral Deviation Detector or Emergency Controller |
| `POST /api/sentinel/incidents/{incident_id}/resolve` | `{"resolved_by": "dashboard-operator"}` | Marks security incident resolved by operator |

### Memory Provenance, Zero-Trust Agents, Live Processes & Recovery

| Method & Path | Parameters / Body | Response / Behavior |
| --- | --- | --- |
| `GET /api/sentinel/memory/history` | `?store_name=user_md&limit=50` | Lists versioned `memory_revisions` and `memory_provenance` metadata |
| `GET /api/sentinel/memory/revisions/{revision_id}/diff` | — | Returns Before/After snapshots and unified diff for a memory revision |
| `POST /api/sentinel/memory/rollback` | `{"revision_id": 12}` | Restores target `user_md`, `memory_md`, `soul_md`, or `vector_memory` entry and logs new revision |
| `POST /api/sentinel/memory/{record_id}/quarantine` | `{"quarantined": true}` | Excludes (`true`) or releases (`false`) a provenance record from RAG/memory retrieval |
| `GET /api/sentinel/agents` | `?limit=100` | Lists isolated primary/subagent identities, roles, tool allowlists, and sandbox paths |
| `POST /api/sentinel/agents/{agent_id}/terminate` | `{"reason": "..."}` | Cancels tracked asyncio task, invalidates capability token, sets status `'terminated'` |
| `GET /api/sentinel/processes` | — | Lists currently running Hermclaw-tracked child processes (with `psutil` status & RAM MB) and active tasks |
| `POST /api/sentinel/processes/{pid}/stop` | `{"reason": "..."}` | Stops a tracked child process tree by PID (`403` for agent principals, `404` if untracked) |
| `GET /api/sentinel/sandbox-network` | — | Returns Docker sandbox box network state (`"none"` = internet OFF vs `"bridge"` = internet ON) |
| `POST /api/sentinel/sandbox-network` | `{"isolated": true \| false}` or `{"network": "none" \| "bridge"}` | Persists `tools.docker_network` and hot-updates active `ShellTool` container network mode |
| `GET /api/sentinel/recovery/snapshots` | `?limit=50` | Lists reversible file/configuration backup checkpoints |
| `GET /api/sentinel/recovery/snapshots/{snapshot_id}/diff` | — | Returns Before/After preview and unified diff between saved backup and disk file |
| `POST /api/sentinel/recovery/snapshots/{snapshot_id}/rollback` | — | Restores pre-modification snapshot or removes newly created file with audit logging |

### Emergency Controls

| Method & Path | Request Body | Behavior |
| --- | --- | --- |
| `POST /api/sentinel/emergency/kill-switch` | `{"active": true, "reason": "..."}` | Activates (`active=true`) kill switch (suspends tools/locks, freezes memory, kills tracked processes) or explicitly resumes (`active=false`) |
| `POST /api/sentinel/emergency/contain` | `{"reason": "...", "suspended_tools": [...], "freeze_memory": true, "lock_network": false}` | Enters selective containment without full manual kill-switch halt |
| `POST /api/sentinel/emergency/resume` | `{"reason": "..."}` | Resumes normal operations (`mode='normal'`), unfreezes memory, unlocks network, and clears behavioral denial windows |

## 3. Live WebSocket Protocol (`WS /ws/sentinel`)

- On connect: sends `{"type": "sentinel_snapshot", "status": <status_payload>}`.
- Client commands:
  - `{"type": "ping"}` -> `{"type": "pong", "ts": <epoch>}`
  - `{"type": "refresh"}` -> `{"type": "sentinel_snapshot", "status": <status_payload>}`
- Server-pushed live events: `approval_required`, `approval_resolved`, `tool_executed`, `tool_blocked`, `intent_lock_revoked`, `permission_rule_saved`, `incident_resolved`, `agent_terminated`, `memory_rolled_back`, `snapshot_rolled_back`, `emergency_state`, `budget_alert`, `budget_updated`, `thresholds_updated`, `alerts_updated`.

## 4. Programmatic Python API (`SentinelGateway`)

For non-HTTP internal integrations, `SentinelGateway` (`hermclaw/sentinel/gateway.py`) exposes:

- `begin_task_lock(user_prompt=..., context=..., workspace=..., registered_tools=...)`
- `authorize_tool_call(tool_name=..., args=..., parameters=..., requires_approval_gate=..., approval_mode=..., context=...)`
- `record_tool_outcome(decision=..., tool_name=..., args=..., output_text=..., ok=..., error=..., elapsed_s=..., context=...)`
- `precheck_cached_read(tool_name, args, context=...)`
- `resolve_approval(approval_id, approved=..., decided_by=...)`
