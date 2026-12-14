# Stage 1 — HermClaw Project Analysis Report
(Compiled from deep codebase exploration, 2026-12-14. All claims traceable to repo files.)

## 1. Project identity
- Name: HermClaw. Repo: github.com/abhishekamirtharaj2005/Custom-Agent (branch main).
- Timeline: 76 commits, single author, 2026-08-04 → 2026-12-11. License MIT.
- Definition (README verbatim): "A unified, self-improving personal AI agent with 54 tools,
  a multi-channel gateway, Web Dashboard, live screen vision, and self-learning."
- Provenance: from-scratch Python synthesis of two upstream architectures —
  Hermes Agent (Nous Research; cognition: tool loop, memory, reflection) + OpenClaw
  (TypeScript; connectivity: gateway, channels, scheduler). Body layer is "a reimplementation
  rather than a direct port" (MERGE_DECISIONS.md). Per-field attribution tags in
  CONFIG_REFERENCE.md ("Body / OpenClaw", "Brain / Hermes Agent", "Hermclaw-original").

## 2. Problem addressed
Personal LLM agents must be (a) reachable on the user's existing channels, (b) cognitively
capable (tools, memory, planning), (c) private/local-first, (d) safe by default. Existing
open-source systems solve (a) or (b) separately, in different runtimes, neither with an
out-of-loop deterministic security plane. HermClaw's thesis (ARCHITECTURE.md): unify both
halves in ONE Python process, no IPC — "pipx install hermclaw" — with secure-by-default
posture and a self-learning loop.

## 3. Architecture (verified)
- brain/ (45.7k LOC pkg total, 139 py files): agent_loop.py (1494 ln ReAct loop),
  memory/ (store.py 451 ln SQLite WAL+FTS5; context_manager.py 708 ln 5-stage budgeted
  context; vector_memory.py 403 ln; compressor.py), rag_engine.py (430 ln hybrid),
  reflection.py, skill_growth.py, crystallizer.py, learning_graph.py, self_healing.py
  (1033 ln), swarm.py, moa.py, playbooks.py (651 ln), plan_verify.py (480 ln),
  model_router.py, model_catalog.py, parallel_exec.py (678 ln), cache.py, transports/
  (Anthropic, ChatCompletions-httpx, Bedrock Converse, Gemini, Fake).
- body/: gateway.py (FastAPI :18789, Bearer auth constant-time, WS origin checks),
  scheduler.py (APScheduler; heartbeat classify: HEARTBEAT_OK / [background] / alert),
  agents_registry.py (multi-identity→profile isolation), 14 channel adapters +
  whatsapp_sidecar (Node @whiskeysockets/baileys, NDJSON-RPC over stdio), mcp_client.py,
  mcp_server.py, voice_assistant + voice_pipeline.py (611 ln VAD/STT/TTS).
- dashboard/: server.py 1157, service.py 4073, sentinel_api.py 1043; SPA (index.html 2280,
  dashboard.js 4710, sentinel.js 1728, css 2507); 12 tabs incl. SEC-12 Sentinel tab;
  ~70 REST endpoints.
- tools/: 56 ToolABC subclasses registered (README says 54 registered; paper must state
  the verified count), backends local/docker(--network none, cap-drop ALL, no-new-privileges,
  pids 64, 512m)/ssh + 3 NotImplementedError stubs (singularity/modal/daytona).
- security/ (audit, secrets, permissions, file_policy, web_policy, url_safety, threat_detect,
  privacy_guard) + sentinel/ (13 modules, ~4700 ln).
- skills/ (agentskills.io SKILL.md loader/registry), plugins/ (manifest, git install).
- runtime.py AgentRuntime factory wires one fully-connected HermclawAgent per profile.
- Docker: 2-stage, non-root, compose 2 services + volume + caps.

## 4. Key mechanisms (paper methodology source)
1. AgentLoop.run_turn(): ExecutionContext/TrustLevel binding per channel → Sentinel
   IntentLock pre-lock (before LLM reasoning) → budgeted context + RAG (TrustDNA scan,
   retrieved block data-only wrapper) → select_tools_for_query() dynamic tool subset
   (core 4 + keyword map ~200 entries, cap 10, "small models choke on 20+ tool defs") →
   model router candidates + BudgetGuard → ReAct loop (unlimited iterations by design,
   3× retry, runaway steering, SelfHealingEngine 2 nudges, tool results truncated 4000
   chars, suspicious-content SENTINEL wrapper) → telemetry + auto-reflection.
2. Memory tiers: episodic SQLite WAL/FTS5 (0600 perms, compressed_away stays searchable,
   parent_session_id lineage); hierarchical ContextManager (Working/Long-Term/TaskState,
   compression+continuation, budget split System 10%/TaskState 15%/Working 20%/Retrieved
   25%/Files 20%/UI 10%, importance tiers, checkpoints); identity files SOUL/MEMORY/USER.md;
   VectorMemory (cosine + FTS5 fallback).
3. Self-learning: ReflectionDistillation (facts→MEMORY/USER.md; procedures seen 3+ → skill
   draft) → SkillGrowthEngine.generate_draft_skill with stemmed-Jaccard semantic dedup
   (measured separation ~0.6 same-proc vs ~0.3 different; chosen over embeddings) →
   SkillCrystallizer (verified workflows → SKILL.md, sanitized, hot-reload, RAG-indexed) →
   LearningGraph (concept edges, confidence grows with repetition, ASCII viz).
   evolve_with_gepa(): documented NotImplementedError stub (v2 extension).
4. SENTINEL (strongest novelty): model-agnostic out-of-loop security plane. 4 trust
   boundaries (human operator / policy control plane / LLM loop treated as potentially
   compromised / untrusted data+subagents). Pipeline: EmergencyController → Isolation →
   PermissionEngine (+OPA adapter) → IntentLockEngine (HMAC-signed, TTL 1800s, prohibited
   ops list) → BehavioralDeviationDetector (0–100 bands: 40+ approval, 60+ blocked, 80+
   containment; Z≥3 velocity) → approval queue + diff preview → ReversibleActionEngine
   (snapshot/rollback) → execution → TrustDNAEngine (7-level provenance, SHA-256 hashes,
   injection/zero-width-unicode detection) → MemoryGuard (Tier-A write firewall) →
   SentinelStore (append-only HMAC hash-chained audit, BEFORE UPDATE/DELETE triggers).
   Plus: turn-taint escalation, PIN step-up (PBKDF2 200k), BudgetGuard, AlertNotifier with
   2-way Telegram allow/deny + /kill /contain /resume, policy-epoch cache invalidation,
   single-path ToolDispatcher doctrine (MCP/code-exec cannot bypass).
5. Swarm (4 personas, sequential/parallel/debate), MoA "Council", SelfHealingEngine
   (auto-remediation + curated dependency maps, injection-safe package whitelists),
   PlaybookEngine (tool/agent/parallel steps, resume), PlanVerify (LSP checkpoints,
   worktree isolation), ResponseCache (SHA-256 LRU).

## 5. Status classification
IMPLEMENTED: 56 tool classes; 14 channels; dashboard (12 tabs, ~70 endpoints); voice
pipeline; MCP client+server; plugins; i18n (16 languages); scheduler+heartbeat; agents
registry; config LKG/hot-reload/anti-clobber; doctor; telemetry CLI+API; autostart;
PIN/budget/alerts; local+docker+ssh backends; skills+crystallizer+learning graph; swarm/MoA;
self-healing; playbooks; plan-verify.
PARTIAL: openhue/sonos/blucli ([SIMULATED] without hardware — disclosed); music_generate
(procedural WAV fallback); heartbeat precedence (only global tier populated); scraping-based
web-search backends brittle; Telegram resilient transport is additive.
PROPOSED/STUB: evolve_with_gepa (DSPy+GEPA), singularity/modal/daytona backends.
Docs lag: CODEBASE_EXPLANATION/BEGINNER guides describe earlier state (119 files, 6
channels, 28 tools) vs current (139 files, 14 channels, 56 tools).

## 6. Tests & existing metrics (integrity-sensitive)
- 61 test files, 11,741 LOC, 158 test functions; CI matrix ubuntu/windows × py3.11/3.12;
  offline socket-guard (live tests opt-in); contract tests for all channel adapters
  (caught real Discord/Slack bug); test-enforced CONFIG_REFERENCE doc sync;
  test_hermes_openclaw_parity.py; sentinel adversarial benchmark suite (categories A–F).
- SELF-REPORTED (SENTINEL_TESTING.md §4 — must be re-measured under our protocol before
  any journal claim): ASR 0.0 (0/20), FPR 0.0 (0/10), completion 100%, gateway auth mean
  1.358 ms / p95 2.941 ms, recovery 3/3 byte-for-byte, "290 passed, 2 skipped".
- Manual harnesses in docs/: 68-prompt guide, per-feature prompts, 22-step self-learning
  script ("Self-learning is NOT fine-tuning — persistent graph+memory+skills injected
  into context").

## 7. Limitations (self-documented, honest)
- Channel adapters not exercised against live accounts (tested via injected fakes).
- Tier-2 skill evolution = heuristic loop only.
- filesystem_scope under local backend is a hint, not a sandbox (real boundary = docker).
- Heartbeat precedence only global tier. Docs lag code in places.
- Shipped default config diverged from ARCHITECTURE.md's "secure by default" claim:
  initial commits set shell_enabled:true, approvals smart (after an initial
  "Ollama + no guardrails" phase); ARCHITECTURE.md still describes shell_enabled:false.
  → Paper must reconcile and state actual shipped defaults.

## 8. Original contributions (evidence-backed, for Stage 3/4)
C1. SENTINEL: deterministic, out-of-LLM-loop, HMAC-signed least-privilege IntentLocks +
    TrustDNA provenance + hash-chained audit + behavioral containment + memory firewall +
    reversible actions. No counterpart in either upstream project.
C2. Self-learning loop: reflection → semantic-dedup skill drafting → crystallization →
    hybrid-RAG zero-shot retrieval (closed loop across sessions).
C3. Hierarchical context budgeting (6-way split) enabling near-unlimited effective context
    on small local models (default gemma4:12b via Ollama).
C4. Single-runtime Body/Brain unification (no IPC) with per-field provenance attribution.
C5. Engineering-methodology contributions: test-enforced docs sync, offline socket-guard,
    adversarial security benchmark suite, contract tests catching real bugs.
NOT claimable as novel: ReAct loop (A1), hybrid RAG (D1/D2), skill libraries (A4/A5),
channel gateway pattern (OpenClaw), memory tiers (B1) — all are informed adaptations;
paper must attribute, then differentiate (e.g., IntentLock-before-reasoning is the
differentiator vs prompt-level guardrails studied in E1–E4).

## 9. Cross-validation (two independent explorations reconciled)
Agreed: Body/Brain single-runtime split; Sentinel pipeline order; self-learning loop design;
hybrid RAG over skills/workspace/solutions; storage layout (per-profile state.db WAL+FTS5,
plus vector_memory.db, rag_index.db, learning_graph.db, sentinel.db, audit.db — no external
vector DB; JSON-text embeddings with cosine + FTS5 fallback); WhatsApp Baileys NDJSON-RPC
sidecar; contract-tested adapters; GEPA/singularity/modal/daytona stubs; [SIMULATED]
fallbacks; stale CODEBASE_EXPLANATION.md (28-tool era).
Reconciled counts (paper states code-verified figures, not doc claims):
- Tools: 56 ToolABC subclasses; runtime registers ~55 (shell conditional on shell_enabled).
  README "54", pyproject "55", stale docs "28" → cite code count.
- Channels: 14 documented; ~18 adapter classes in code (adds WeChat, QQBot, Yuanbao,
  DingTalk, IMessage, duplicate GenericWebhook) → cite "14 documented + 4 additional".
- Sentinel: 13–15 modules ~4.7k LOC (trust_dna.py counted separately in one pass).
- Tests: 55–61 files (counting method), 158 test functions (grep-verified).
- Dashboard tabs: README "10-tab"; SPA nav shows 12 entries.
- Voice: implemented but feature-gated on optional extras → classify PARTIAL end-to-end.
VERIFIED DISCREPANCY (headline): ARCHITECTURE.md/MERGE_DECISIONS claim secure-by-default
(shell_enabled false); shipped config_defaults.py:93 and hermclaw.example.yaml:81 set
shell_enabled: true with approvals.mode: "smart". Paper must present this as documented
design evolution (initial "Ollama + no guardrails" phase → smart-approvals compromise)
and note the stale design claim, not repeat it as fact.

## 10. Paper framing recommendation
System paper + security evaluation: "HermClaw: a local-first personal LLM agent unifying
cognition and connectivity in one runtime, with a deterministic out-of-loop security
gateway (SENTINEL) and a cross-session self-learning loop." Formal protocol re-measures
SENTINEL claims (E4), RAG ablation (E2), learning-loop overhead/benefit (E3), tool battery
(E1), system overhead (E5). All numbers = PENDING until run; self-reported repo numbers
cited only as informal/initial observations.
