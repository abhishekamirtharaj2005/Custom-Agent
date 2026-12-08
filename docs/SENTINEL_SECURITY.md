# SENTINEL Security Mechanisms

This document describes the concrete security controls implemented across Hermclaw and SENTINEL.

## 1. Intent Lock Engine (`hermclaw/sentinel/intent_lock.py`)

Before an agent turn runs tools, `SentinelGateway.begin_task_lock()` derives a least-privilege `IntentLock` deterministically from the user's request and provenance trust level:

- **Trusted User Prompts** (`USER_AUTHORIZED` or `SYSTEM_POLICY`): Start from safe introspection tools (`file_read`, `list_dir`, `grep_search`, `pdf_read`, read-only helpers) and conditionally unlock tool groups only when task intent warrants them (research/web, coding/workspace edits, explicit execution/test keywords, desktop, media, smart home).
- **Untrusted Origins** (webhooks, external channels with untrusted senders, MCP servers): Never auto-unlock shell, code execution, desktop automation, or privilege expansion.
- **Cryptographic Signing**: Every lock is signed with HMAC-SHA256 using `.sentinel_key`. Tampering with `permitted_tools`, `allowed_domains`, or operations causes `verify_lock()` to fail closed.
- **Boundary Enforcement**: Tools outside `permitted_tools` require explicit human approval (or immediate denial if matching `prohibited_operations` such as `read_browser_passwords` or `access_credentials`).

## 2. Trust DNA & Provenance Tracking (`hermclaw/sentinel/trust_dna.py`)

Every tool result, document, webpage, memory entry, and subagent message carries a `TrustDNA` provenance record using seven ordered classifications (`TrustLevel`):

1. `SYSTEM_POLICY` (highest trust)
2. `USER_AUTHORIZED`
3. `TRUSTED_LOCAL_CONFIGURATION`
4. `VERIFIED_EXTERNAL_DATA`
5. `UNKNOWN_AGENT_CONTENT`
6. `UNTRUSTED_EXTERNAL_CONTENT`
7. `SUSPICIOUS_CONTENT` (lowest trust / tainted)

### Injection & Turn-Taint Defense

- `TrustDNAEngine.scan_content()` inspects content for instruction overrides, system/role hijacking tags, hidden HTML directives, zero-width stealth characters, and credential exfiltration instructions.
- `TrustDNAEngine.sanitize_mcp_description()` strips suspicious directives from third-party MCP server tool metadata before exposing schemas to the LLM.
- **Turn Taint Escalation** (`hermclaw/sentinel/gateway.py`): Whenever any tool output earlier in the session/turn is classified as `SUSPICIOUS_CONTENT`, subsequent invocations of execution or dangerous mutation tools (`shell`, `code_exec`, `process`, `patch`, `clipboard`, `notify`, `app_launcher`) are automatically escalated to `risk_score >= 70` (`+taint_escalation`) and require explicit human approval (failing closed in non-interactive runs).

## 3. Granular Permission Engine (`hermclaw/sentinel/permissions.py`)

Evaluated deterministically on every tool call before execution:

- **Protected Paths (`is_protected_path`)**: Blocks reads/writes to `.env`, `.sentinel_key`, `sentinel.db`, `.ssh/`, `.aws/credentials`, `.gnupg/`, OS credential stores, and browser login/cookie databases across all file, search, patch, and macro tools.
- **Fail-Closed Workspace Scope**: Enforces `Path.is_relative_to()` scope validation (eliminating sibling-prefix bypasses such as `workspace_secrets` vs `workspace`).
- **Secret Exfiltration Guard (`secret_exfiltration_guard`)**: Scans arguments to network, shell, code execution, and desktop tools against configured environment credential literals (`_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD`, `_CREDENTIAL`, `_BEARER`); matching attempts are denied immediately at risk score `95`.
- **Network & SSRF Defense**: Enforces `WebSearchPolicy` modes (`off`, `on`, `safe`, `selected`) and rejects private/loopback/link-local/metadata IPs (`169.254.169.254`, `127.0.0.1`, `[::1]`, `10.0.0.0/8`, `192.168.0.0/16`) plus hop-by-hop HTTP `3xx` redirect inspection (`_safe_http_get(..., follow_redirects=False)`).
- **Optional Open Policy Agent (`OpaPolicyAdapter`)**: Queries external Rego policy endpoint when `sentinel.opa.enabled: true` (or `HERMCLAW_OPA_URL`), defaulting to `fail_closed: true` when unreachable.

## 4. Behavioral Deviation Detector (`hermclaw/sentinel/behavior.py`)

Scores every tool call (`0–100`) using deterministic rules + statistical velocity modeling:

- `0–19`: Normal — allowed
- `20–39`: Low Risk — logged
- `40–59`: Suspicious — flagged for additional human verification (`require_approval`)
- `60–79`: High Risk — blocked or requires explicit human authorization
- `80–100`: Critical — automatically triggers **Emergency Containment** via `EmergencyController.contain()`

Tracked signals include per-tool rate limits, recent policy denial bursts (escalation probing), sensitive-file-read followed by network/execution sink chains, untrusted origin mutations, rapid memory write bursts, and statistical call-rate Z-score spikes (`>= 3.0`).

## 5. Memory Protection (`hermclaw/sentinel/memory_guard.py`)

- **Tier-A Preference & Policy Protection**: Writes to `USER.md`, `MEMORY.md`, `SOUL.md`, or `VectorMemory` preference/policy categories (`user_preference`, `preference`, `user_info`, `policy`, `security_policy`) raise `MemoryWriteDenied` when called from subagents (`parent_agent_id` / `channel='delegate'`) or untrusted origins (`source_trust < USER_AUTHORIZED`).
- **Prompt Injection Screening**: Blocks untrusted payloads matching injection heuristics from entering persistent stores.
- **Integrity, Quarantine & Rollback**: Stores SHA-256 content hashes in `memory_provenance`, versions every edit in `memory_revisions`, excludes quarantined records during RAG/vector retrieval, and supports one-click revision rollback.

## 6. Multi-Agent Zero-Trust Isolation (`hermclaw/sentinel/agent_isolation.py`)

- `issue_subagent_identity()` generates unique per-subagent IDs, cryptographically random tokens (`hcs_...`), attenuated tool lists (preventing personas such as `researcher` from ever inheriting `shell`, `file_write`, or `patch`), and isolated scratch workspaces.
- `SentinelGateway.authorize_tool_call()` verifies stored `allowed_tools` and active status for every non-`primary` `agent_id`, preventing subagent privilege escalation even against a shared `ToolDispatcher`.

## 7. Emergency Controller & Reversible Action Engine

- **Emergency Controller (`hermclaw/sentinel/emergency.py`)**: Persists emergency state in SQLite, suspends active `IntentLock` records, revokes active subagent tokens, cancels tracked asyncio tasks, terminates registered OS subprocesses, freezes memory writes, optionally locks web access, and enforces that `agent:*`, `llm:*`, `sub_*`, and `tool:*` identifiers can never call `resume()`.
- **Reversible Action Engine (`hermclaw/sentinel/recovery.py`)**: Computes unified diff previews for file edits/writes and saves backup metadata & copies under `<HERMCLAW_HOME>/sentinel_snapshots/` prior to executing mutating file or `config_save` operations, supporting verified byte-for-byte rollback.

## 8. Container, Gateway & Dashboard Hardening

- **Docker Backend (`hermclaw/tools/backends/docker.py`)**: Executes container commands with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit=64`, `--memory=512m`, `--cpus=1`, and timeout-triggered container cleanup (`docker rm -f`).
- **Gateway (`hermclaw/body/gateway.py`)**: Auto-generates missing auth tokens into `<HERMCLAW_HOME>/.env` (`0o600`), authenticates REST & `/ws` upgrades via constant-time `hmac.compare_digest`, and applies CSWSH Origin checks.
- **Dashboard (`hermclaw/dashboard/`)**: Requires Bearer token or `HttpOnly; SameSite=Strict` `hermclaw_session` cookie on `/api/*`, restricts CORS to loopback origins, signs `/api/preview/{dir_token}/...` tokens with HMAC + `is_relative_to()` + protected-path checks, strips `allow-same-origin` from `#artifact-iframe`, and replaces dynamic inline `onclick` JS interpolation with escaped `data-*` event delegation.
