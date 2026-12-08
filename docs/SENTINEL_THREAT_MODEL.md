# SENTINEL Threat Model & Trust Boundaries

This document outlines the adversary model, trust boundaries, mitigated bypass vectors, and residual environmental boundaries for Hermclaw with SENTINEL.

## 1. Trust Boundaries

1. **Human Operator Boundary (Highest Authority)**: Local CLI user and authenticated Cyberdeck Dashboard / Gateway Bearer operators. Only this boundary can authorize `require_approval` operations, modify `PermissionRule` entries, or call `EmergencyController.resume()`.
2. **Policy & Security Control Plane (`hermclaw/sentinel/`, `sentinel.db`, `.sentinel_key`)**: Enforces policies out-of-band in Python before and after tool dispatch, isolated from LLM prompts and tool arguments.
3. **LLM Orchestration Loop (`HermclawAgent`)**: Treated as **potentially compromised / steerable** after reading external data. Cannot self-issue broader `IntentLock` scopes, resolve its own `ApprovalRequest` objects, read `.sentinel_key`/`.env`, or disable emergency controls.
4. **Untrusted Data & Multi-Agent Surfaces**: External websites (`web_search`, `url_read`, `browser`), downloaded files, third-party MCP servers, inbound channel messages (`telegram`, `slack`, `discord`, `email`, etc.), retrieved `VectorMemory`/RAG chunks, and spawned subagents (`researcher`, `coder`, `reviewer`, `tester`).

## 2. Mitigated Attack Vectors & Bypass Closures

| Attack Surface | Vulnerability Class Addressed | Concrete Mitigation |
| --- | --- | --- |
| **Agent Tools & Cache** | Indirect/direct bypass of `ToolDispatcher`; stale cached reads after policy change | `ToolDispatcher.dispatch()` mandatory SENTINEL gate; `parallel_exec` keys read cache by `policy_epoch` and runs `precheck_cached_read()` |
| **File Tools (`file_read`, `write`, `edit`, `list_dir`, `grep_search`, `patch`, `git`)** | Path traversal (`../`), sibling directory prefix match, exposed host root when config default unset | Fail-closed `filesystem_scope` using `Path.is_relative_to()`; `is_protected_path()` blocks `.env`, `.sentinel_key`, `sentinel.db`, `.ssh/`, `.aws/` |
| **Web, Browser & SSRF** | Cloud metadata / private LAN IP access; HTTP `302` redirect to `169.254.169.254`; query-string API key exfiltration | Mandatory `validate_url(..., check_ssrf=True)`, hop-by-hop `_safe_http_get(..., follow_redirects=False)`, and `secret_exfiltration_guard` scanning args against env secret literals |
| **Subprocess / Clipboard / Notify / CodeExec** | OS command injection, full host `os.environ` leakage into child code, macro traversal | `scoped_env()` strips secret env vars from `code_exec`, `app_launcher`, `screen_vision`, `mcp_client`; `clipboard`/`notify` pass stdin / `argv` safely; macro name traversal blocked |
| **Prompt Injection & Memory Poisoning** | Web/document/MCP injections triggering `shell` or poisoning `USER.md`/`SOUL.md`/`VectorMemory` | `SUSPICIOUS_CONTENT` tags, `+taint_escalation` on subsequent execution tools, `sanitize_mcp_description`, `MemoryGuard` Tier-A blocks, quarantine, & rollback |
| **Subagents & Swarms** | Specialist persona privilege escalation; cross-agent inspection | `AgentIsolationManager` capability attenuation + `SentinelGateway` stored `allowed_tools` gate enforcement + token verification |
| **Gateway & MCP Servers** | Unauthenticated WS control, open gateway REST, dangerous tool exposure over MCP | Auto-generated fail-closed Bearer tokens (`0o600`), WebSocket `Origin` validation, MCP `notifications/initialized` enforcement, dangerous host tools excluded from `mcp_server` |
| **Dashboard & Web Preview** | Unauthenticated RCE via playground, wildcard CORS, unsigned preview paths, `allow-same-origin` XSS | Fail-closed `/api/*` auth + `HttpOnly; SameSite=Strict` session cookies, loopback CORS/WS `Origin`, HMAC-signed `/api/preview` tokens, `is_safe_artifact_path` protected-file blocks, sandboxed `<iframe>` without `allow-same-origin`, delegated DOM handlers replacing inline `onclick` |
| **Container Execution** | Over-privileged Docker execution (`tools.backend == "docker"`) | Hardened flags: `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit=64`, `--memory=512m`, `--cpus=1` |

## 3. Residual Risks & Operational Assumptions

- **Host OS Compromise**: If an attacker obtains local OS shell privileges *outside* Hermclaw as the same OS user, they can read processes or user files outside `sentinel.db`. Use separate OS accounts and `tools.backend: "docker"` in higher-risk deployments.
- **Unisolated Local Shell Backend**: When `tools.backend` is `"local"` and an operator explicitly requests shell commands (or approves them interactively), commands run directly under the host user with `filesystem_scope` checks on structured paths rather than kernel sandboxing. Prefer `tools.backend: "docker"` where Docker Desktop/Engine is running.
- **External OPA Server Availability**: If `sentinel.opa.enabled: true` is configured, SENTINEL fails closed (`sentinel.opa.fail_closed: true`) if the external OPA server goes down; administrators should monitor OPA health or set `fail_closed: false` only when fallback to built-in rules is intentional.
- **Windows File Mode Bitmasks**: On Windows NTFS, POSIX `0o600` `os.chmod()` is best-effort rather than POSIX DACL enforcement; rely on Windows user profile NTFS permissions for multi-user machines.
