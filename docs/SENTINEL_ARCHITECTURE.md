# SENTINEL Architecture

**SENTINEL** is Hermclaw's independent, model-agnostic security and defense layer. It enforces deterministic authorization, provenance tracking, behavioral anomaly containment, memory protection, zero-trust subagent isolation, snapshot rollback, and fail-closed API/UI authentication outside the LLM loop. The language model cannot bypass, weaken, or disable SENTINEL policies.

## 1. High-Level Request & Execution Pipeline

```text
USER / OPERATOR (CLI, Cyberdeck Dashboard, Gateway Channels)
  │
  ▼
HERMCLAW AGENT / RUNTIME (`HermclawAgent`, `Gateway`, `MCP`, `Playbooks`, `Dashboard`)
  │  binds ExecutionContext + IntentLock (`begin_task_lock`)
  │
  ▼
SENTINEL SECURITY GATEWAY (`hermclaw/sentinel/gateway.py`)
  ├── 0. EmergencyController (`emergency.py`)   — kill switch & containment state
  ├── 0.5 AgentIsolationManager (`agent_isolation.py`) — stored subagent ACL & status
  ├── 1. PermissionEngine (`permissions.py`)    — schema, protected paths, secret guard, SSRF/web policy, OPA
  ├── 2. IntentLockEngine (`intent_lock.py`)    — HMAC-signed task-scoped tool/op/domain boundaries
  ├── 3. BehavioralDeviationDetector (`behavior.py`) — sliding window & Z-score anomaly scoring
  ├── 3.5 Turn Taint Escalation                 — blocks execution tools after SUSPICIOUS_CONTENT in turn
  ├── 4. Human Approval Queue + Diff Preview    — async WebSocket/REST/CLI confirmation
  └── 5. ReversibleActionEngine (`recovery.py`) — pre-mutation snapshot backup
  │
  ▼
CONTROLLED EXECUTION (`ToolDispatcher.dispatch` & `parallel_exec.py`)
  │
  ▼
POST-EXECUTION PROVENANCE & IMMUTABLE AUDIT
  ├── TrustDNAEngine (`trust_dna.py`)           — mints provenance & scans outputs for injection
  ├── MemoryGuard (`memory_guard.py`)           — governs Tier-A & VectorMemory writes
  └── SentinelStore (`store.py`)                — SQLite WAL HMAC hash-chained `sentinel_audit_log`
```

## 2. Package Inventory (`hermclaw/sentinel/`)

| Module | Primary Class / Functions | Responsibility |
| --- | --- | --- |
| `models.py` | `TrustLevel`, `ExecutionContext`, `IntentLock`, `TrustDNA`, `PermissionRule`, `GatewayDecision`, `ApprovalRequest` | Core Pydantic schemas, trust rank ordering, and `contextvars` execution context manager (`use_execution_context`) |
| `store.py` | `SentinelStore`, `sanitize_for_log` | SQLite WAL persistence, `.sentinel_key` management (`0o600`), HMAC signing, append-only hash-chained audit ledger (`sentinel_audit_log`) |
| `trust_dna.py` | `TrustDNAEngine` | Provenance minting, lineage derivation, hidden injection/stealth unicode detection, MCP description sanitization |
| `intent_lock.py` | `IntentLockEngine` | Deterministic NLP-free keyword extraction of allowed tools/ops, HMAC signatures, expiry/revocation, operator-only expansion |
| `permissions.py` | `PermissionEngine`, `OpaPolicyAdapter`, `is_protected_path` | JSON-schema check, dynamic & static ACL rules, OS/credential path blocks, secret exfiltration guard, WebSearch/SSRF checks, optional OPA HTTP adapter |
| `behavior.py` | `BehavioralDeviationDetector`, `BehaviorThresholds` | Rate limiting, denial burst tracking, sensitive-read-to-network exfil chain detection, velocity Z-score, automatic containment trigger |
| `emergency.py` | `EmergencyController` | Global kill switch (`mode='kill_switch'`), selective containment (`mode='containment'`), PID & asyncio task termination, human-authorized `resume()` |
| `recovery.py` | `ReversibleActionEngine` | Pre-mutation backups & unified diff previews for `file_write`, `file_edit`, `patch`, and `config_save`, with verified rollback |
| `memory_guard.py` | `MemoryGuard`, `MemoryWriteDenied` | Enforces provenance & trust constraints on `USER.md`, `MEMORY.md`, `SOUL.md`, `VectorMemory`, and `ContextManager` RAG retrieval; quarantine & rollback |
| `agent_isolation.py` | `AgentIsolationManager` | Per-subagent identities, capability attenuation, isolated workspaces, secret capability tokens, termination |
| `gateway.py` | `SentinelGateway` | Single enforcement entrypoint uniting all engines before and after tool execution |

## 3. Codebase Integration Points

- **Tool Execution**: `ToolDispatcher.dispatch()` in `hermclaw/tools/base.py` invokes `SentinelGateway.authorize_tool_call()` prior to any handler and `SentinelGateway.record_tool_outcome()` afterward. Cached parallel reads in `hermclaw/brain/parallel_exec.py` check `SentinelGateway.precheck_cached_read()` and key cache entries by `policy_epoch` so mid-session rule changes or containment take effect immediately.
- **Agent Loop & Memory**: `hermclaw/brain/agent_loop.py` initializes per-turn `IntentLock` instances, executes turns inside `use_execution_context(ctx)`, wraps `SUSPICIOUS_CONTENT` tool outputs with explicit untrusted markers, and disables automatic reflection (`_auto_reflect`) for untrusted channels, subagents, or background surfaces.
- **File & Shell Backends**: `hermclaw/runtime.py` binds workspace `filesystem_scope` across all file tools and `GitTool`. `hermclaw/tools/backends/docker.py` enforces container capability drops, resource caps, and timeout cleanup.
- **Web Channels & MCP**: `hermclaw/body/gateway.py` enforces fail-closed Bearer auth (`_ensure_gateway_token`), WebSocket Origin validation, and `AllowlistManager` sender filtering. `hermclaw/body/mcp_client.py` & `hermclaw/body/mcp_server.py` sanitize MCP descriptions, enforce initialization handshakes, hide dangerous host tools, and bind MCP calls to `UNTRUSTED_EXTERNAL_CONTENT`.
- **Web Dashboard**: `hermclaw/dashboard/server.py` and `hermclaw/dashboard/sentinel_api.py` enforce fail-closed token/cookie auth, loopback CORS/WebSocket `Origin` checks, HMAC-signed artifact preview tokens, sandboxed preview iframes, and live `/api/sentinel/*` + `/ws/sentinel` control endpoints rendered in `SEC-12 // SENTINEL`.

## 4. Storage Schema (`sentinel.db`)

Stored under `<HERMCLAW_HOME>/sentinel.db` alongside an owner-only HMAC key (`<HERMCLAW_HOME>/.sentinel_key`):

- `sentinel_audit_log` — append-only cryptographically chained records guarded by `BEFORE UPDATE` and `BEFORE DELETE` SQLite triggers (`ABORT`)
- `intent_locks` — signed task capability boundaries
- `permission_rules` — operator-configured allow/deny/approval ACL rules
- `agent_identities` — registered primary/subagent identities, allowed tool lists, and active/terminated states
- `approval_requests` — pending, approved, denied, or expired human authorization requests
- `security_incidents` — anomalous/high-risk events and containment logs
- `emergency_state` — singleton table (`id = 1`) holding live emergency/containment flags across restarts
- `recovery_snapshots` — file backup metadata and SHA-256 verification digests
- `memory_provenance` & `memory_revisions` — Trust DNA records, quarantine status, and historical snapshots for identity/memory stores
