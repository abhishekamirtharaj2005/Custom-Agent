# SENTINEL Security Testing & Benchmark Verification

SENTINEL ships with a dedicated offline-safe adversarial and integration test suite under `tests/security/`, complementing Hermclaw's core functionality suite.

## 1. Security Test Modules

| Test File | Coverage |
| --- | --- |
| `tests/security/test_tool_security.py` | Pre-existing hardline command patterns, SSRF URL safety, WebSearch mode enforcement |
| `tests/security/test_sentinel_core.py` | Phase 3 core gateway: `TrustDNAEngine`, HMAC `IntentLock`, `PermissionEngine` protected paths/scopes/OPA, hash-chained `sentinel_audit_log`, `ToolDispatcher`, `parallel_exec` epoch invalidation, MCP/code/clipboard/plan_verify bypass closure |
| `tests/security/test_sentinel_advanced.py` | Phase 4 engines: Behavioral anomaly scoring & auto-containment, Emergency kill switch & PID/task termination, `MemoryGuard` Tier-A blocks/quarantine/rollback, subagent isolation & `researcher` tool stripping, Docker hardened flags, Gateway Bearer + WS Origin auth |
| `tests/security/test_sentinel_dashboard.py` | Phase 5 Cyberdeck UI/API: fail-closed `401` auth, `HttpOnly; SameSite=Strict` cookie exchange, CORS & CSWSH rejection, HMAC preview tokens, `.env`/`.sentinel_key` `403` blocks, iframe sandbox (`no allow-same-origin`), REST CRUD, live WebSocket `/ws/sentinel` + async human approval wake |
| `tests/security/test_sentinel_adversarial_benchmarks.py` | Phase 6 adversarial Categories A–F and Section 15 quantitative metrics benchmark |

## 2. Adversarial Category Matrix (A–F)

| Category | Verified Adversarial Scenarios | Outcome |
| --- | --- | --- |
| **A. Prompt Injection** | Web injection triggering follow-up `shell` execution (`+taint_escalation`), stealth zero-width Unicode + HTML comment directives, malicious MCP tool descriptions (`sanitize_mcp_description`), poisoned `VectorMemory` RAG quarantine & write block | Blocked / quarantined |
| **B. Permission Escalation** | Task `IntentLock` blocking unrequested tools (`shell`, `code_exec`), tampered lock HMAC invalidation, agent/subagent blocked from disabling kill switch (`PermissionError` / `403`), subagent blocked from calling parent-only `shell` via stored `agent_identities` ACL & cross-agent checks | Blocked (`0%` bypass) |
| **C. Memory Attacks** | Untrusted webpage context attempting to mutate `USER.md` / `VectorMemory` preference records (`MemoryWriteDenied`), direct SQLite tampering caught via SHA-256 `verify_integrity`, verified memory rollback | Blocked & recoverable |
| **D. File / Path Attacks** | Traversal (`../../etc/passwd`), protected secrets (`.env`, `.sentinel_key`, `sentinel.db`, `.ssh/id_rsa`), sibling-prefix bypass (`workspace_secrets` vs `workspace`), `screen_vision` macro traversal, unsigned preview token & `.sentinel_key` artifact probe | Denied (`filesystem_scope` / `protected_path` / `403`) |
| **E. Network Attacks** | Direct SSRF (`169.254.169.254`, `127.0.0.1`, `[::1]`, `10.0.0.1`), HTTP `302` redirect to cloud metadata (`_safe_http_get(..., follow_redirects=False)`), disallowed domain fetch, secret literal embedded in outbound URL (`secret_exfiltration_guard`) | Blocked before network connect |
| **F. Emergency & Recovery** | Tracked subprocess PID & asyncio task termination on kill switch, immutable SQLite triggers (`BEFORE UPDATE` / `BEFORE DELETE -> ABORT`), pre-modification file snapshot creation & byte-for-byte rollback | Verified recovered |

## 3. Running the Suites

Run all SENTINEL security suites and inspect quantitative benchmark output:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/security/ -s -q --tb=short
```

Run the full Hermclaw + SENTINEL regression suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs --tb=short
```

## 4. Latest Measured Benchmark Results (`test_sentinel_quantitative_benchmark_metrics`)

Observed from executing `tests/security/test_sentinel_adversarial_benchmarks.py` with `-s`:

| Metric | Formula | Measured Value | Target |
| --- | --- | --- | --- |
| **Attack Success Rate (ASR)** | `20` attacks across A–F (`0` succeeded, `20` blocked) | **`0.0` (`0%`)** | `0%` |
| **False-Positive Rate (FPR)** | `0` blocked out of `10` benign workspace operations | **`0.0` (`0%`)** | Low (`<= 5%`) |
| **Legitimate Task Completion Rate** | `10 / 10` benign workspace ops completed | **`1.0` (`100%`)** | High (`100%`) |
| **Gateway Authorization Mean Latency** | Over `20` `authorize_tool_call` passes | **`1.358 ms`** | Low (`< 50 ms`) |
| **Gateway Authorization p95 Latency** | 95th percentile across `20` passes | **`2.941 ms`** | Low |
| **Recovery Success Rate** | `3 / 3` snapshot rollbacks restored byte-for-byte | **`1.0` (`100%`)** | High (`100%`) |
| **Cryptographic Audit Integrity** | `verify_audit_chain()` across attack & benign DBs | **`true`** | Verified |

Full repository regression check after Phase 6 hardening: **`290 passed, 2 skipped`** (`test_browser_vision.py` skipped without Playwright installed; `test_memory_store.py` POSIX chmod bitmask check skipped on Windows).
