# HermClaw: A Local-First Personal LLM Agent Unifying Cognition and Connectivity in a Single Runtime, with a Deterministic Out-of-Loop Security Gateway and Cross-Session Self-Learning

**Manuscript status notes (NOT part of the paper):**
- Format: IEEE journal (IEEE Access–style). Convert to the IEEE two-column LaTeX template before submission; figure placeholders F1–F5 must be rendered as vector graphics (diagram specifications are embedded at each figure site).
- Author line uses the repository author's name; verify spelling and complete affiliation, ORCID, and funding statement before submission.
- Every quantitative claim is either (a) code-verified repository fact, (b) explicitly labeled self-reported observation, or (c) marked PENDING under the Section VII protocol. No experimental numbers are fabricated.
- References [1]–[31] were verified against primary sources on 2026-12-14 (see `literature_notes.md`). Software artifacts [4], [5], [29]–[31] must be pinned to exact versions/commits at submission time.

---

**Abhishek Amirtharaj**\
*Independent researcher. Manuscript author line, affiliation, and ORCID to be completed by the submitter.*

**Abstract**—Large language model (LLM)-based agents are converging on two partly disjoint engineering traditions: *connectivity-first* systems, which make an assistant reachable across messaging channels but offer shallow cognition, and *cognition-first* frameworks, which provide tool-calling loops, memory, and planning but assume a single interface and a trusted environment. Personal agents additionally face a constraint that neither tradition addresses well: they act on private data and devices, so security controls that live inside the LLM reasoning loop are structurally inadequate. This article presents HermClaw, a local-first personal LLM agent that unifies a multi-channel gateway (14 documented channel adapters), a ReAct-style cognitive engine, hierarchical context management, hybrid retrieval-augmented generation (RAG), and a cross-session self-learning loop in a single Python runtime with no inter-process communication, and that introduces SENTINEL, a deterministic, model-agnostic security gateway enforcing authorization *outside* the LLM loop. SENTINEL derives cryptographically signed, least-privilege intent locks before reasoning begins, tracks seven-level content provenance, confines behavioral anomalies, firewalls memory writes, and maintains an append-only hash-chained audit trail. We describe the system architecture, the underlying algorithms, and a 55-tool execution substrate spanning code, web, vision, and smart-home domains. We further define a reproducible five-suite evaluation protocol (functional tool execution, retrieval ablation, self-learning overhead and benefit, security under prompt injection, and system-level overhead) with pre-registered metrics; formal benchmark execution is ongoing, and all results are reported as pending. Repository-level test assets (158 test functions, including adversarial security suites) and preliminary self-reported observations are presented transparently as informal evidence, not as results. The contribution is a documented, testable integration point for personal-agent research: a runtime in which the language model is treated as a potentially compromised component from the first token of every turn.
**Keywords**—Large language models, autonomous agents, personal AI assistants, agent security, prompt injection, retrieval-augmented generation, self-learning systems, local-first computing.

---

## I. INTRODUCTION

Intelligent personal assistants have been a long-standing objective of computing research, but only recently have large language models made genuinely general-purpose personal agents plausible: systems that understand open-ended instructions, maintain long-term state about a specific user, and act through tools on that user's data and devices [1]. Surveys of LLM-based autonomous agents converge on a common architecture—profiling, memory, planning, and action modules orchestrated around a central model [2]—and on a common gap: most published agents are evaluated in sandboxes with a single interface, a trusted tool environment, and no persistent personal context.

Two engineering traditions have grown up around this gap. The first is *cognition-first*: research systems centered on the reasoning loop itself, in which an LLM interleaves thought and action (exemplified by ReAct [3]), selects and calls tools, and manages memory across turns. The second is *connectivity-first*: open-source assistant platforms such as OpenClaw expose a gateway that connects an agent to the messaging channels a person already uses—WhatsApp, Telegram, Slack, Discord, and others—and run it continuously on the user's own hardware [4]. Production-quality instances of both exist; integrated instances of both, in one process, with honest security semantics, largely do not.

The gap is not merely architectural convenience. A personal agent that reads a user's files, drives their browser, controls smart-home devices, and receives messages from untrusted correspondents is an unusually attractive target. The OWASP Top 10 for LLM Applications ranks prompt injection as the dominant risk and specifically flags *excessive agency*—agents granted broad autonomous power over real systems—as a top-tier threat [6]. Benchmark studies quantify the danger: tool-integrated agents are vulnerable to indirect prompt injection at attack success rates from 24% (ReAct-prompted GPT-4) to over 80% depending on configuration [7], [8], and adaptive attacks have bypassed every published defense evaluated to date [9]. A recurring weakness in deployed defenses is *placement*: instructions, filters, and guardrails embedded in prompts or system messages are part of the very channel an attacker manipulates. Controls that must hold regardless of what the model believes are safer placed *outside* the model's reasoning loop, enforced deterministically on the path to every consequential action.

This article presents HermClaw, a from-scratch Python implementation (139 modules, approximately 45,700 lines of package code, developed over 76 public commits) that synthesizes the two traditions into a single local-first personal agent and contributes a security architecture designed for that threat model. HermClaw's design follows a documented Body/Brain split derived from OpenClaw [4] (connectivity) and the Hermes Agent (cognition) [5], reimplemented—per its design-record attribution—in one runtime sharing one event loop, and extended with a third component neither predecessor contains: SENTINEL, a deterministic, model-agnostic security gateway.

The specific contributions of this work are:

1. **A single-runtime unification of personal-agent cognition and connectivity** (Section IV), integrating a 14-channel gateway, scheduler, and multi-provider model layer with a ReAct cognitive engine, hierarchical context management, and hybrid RAG in one process, with per-module provenance attribution to upstream projects.
2. **SENTINEL, a deterministic out-of-loop security gateway** (Section V-E): cryptographically signed least-privilege intent locks computed *before* LLM reasoning; seven-level trust-provenance propagation with content scanning; behavioral deviation containment; a memory-write firewall; reversible actions with snapshot rollback; and an append-only, HMAC hash-chained audit log.
3. **A cross-session self-learning loop** (Section V-D) that distills reflection into persistent memory and concept-graph updates, drafts new skills from repeated procedures with embedding-free semantic deduplication, crystallizes verified multi-step workflows into a standard skill format, and re-indexes them for hybrid-RAG retrieval.
4. **Hierarchical context budgeting** (Section V-B) that scales a fixed six-partition token allocation to arbitrary model context windows, enabling a small default local model (Gemma 4 12B via Ollama [10]) to operate over effectively unbounded session history.
5. **A reproducible five-suite evaluation protocol** (Section VII) covering functional tool execution, retrieval ablation, self-learning overhead and benefit, security under prompt injection, and system overhead—with all metrics, baselines, and statistical procedures pre-registered and results reported as pending.

The remainder of this article is organized as follows. Section II reviews related work across agent paradigms, memory and retrieval, agent security, and open-source personal-agent systems, and synthesizes the research gap. Section III states the research problem, questions, and objectives. Section IV presents the system architecture. Section V details the core methodologies, including SENTINEL. Section VI describes the implementation and its engineering-methodology artifacts. Section VII defines the experimental design; Section VIII discusses design trade-offs and the security posture; Sections IX–XI present limitations, future work, and conclusions.

## II. BACKGROUND AND RELATED WORK

### A. LLM Agent Paradigms

The modern agent loop descends from ReAct, which demonstrated that interleaving verbal reasoning traces with environment actions outperforms either capability alone across question answering, fact verification, and interactive decision-making benchmarks [3]. Toolformer showed that models can learn *when* to invoke APIs through self-supervised filtering of sampled calls [11], establishing tool use as a first-class capability rather than a prompt trick. Reflexion introduced verbal self-improvement: agents that critique failed trajectories in natural language and retain those critiques in episodic memory improve across retries without gradient updates [12]. Voyager combined an automatic curriculum, an ever-growing library of executable skills, and iterative prompting with self-verification, demonstrating in-context lifelong learning in an open-ended environment [13]. ExpeL generalized experiential learning for LLM agents, showing that distilled insights plus retrieval of successful trajectories consistently improve task success across diverse domains [14]. HuggingGPT positioned the LLM as a controller coordinating heterogeneous expert models through natural language [15]. HermClaw's cognitive engine is a production-oriented instantiation of this lineage: a ReAct loop with model fallback chains, dynamic tool selection, self-healing recovery nudges, and—distinguishing it from the research prototypes above—an out-of-loop authorization layer wrapped around every action.

### B. Personal LLM Agents

Li *et al.* define Personal LLM Agents as agents "deeply integrated with personal data and personal devices," survey their architecture, capability levels, efficiency, and security challenges, and argue they will become a dominant end-user software paradigm [1]. Broader surveys catalogue agent construction, applications, and evaluation [2], [16]; tool-learning taxonomies covering tool retrieval, planning, and execution safety are analyzed in [17]; and multi-agent cooperation, with its attendant security and privacy risks, in [18]. HermClaw instantiates the personal-agent class directly: its memory tiers, identity files, and scheduler bind agent behavior to one user's context, devices, and communication channels, and its threat model (Section V-E) treats the personal surface itself as the attack plane.

### C. Memory and Retrieval for Agents

Long-horizon agents require memory that exceeds any context window. MemGPT framed the problem as operating-system-style virtual context management, paging information between in-window main context and external storage through model-issued function calls [19]. A-Mem organized memories as dynamically linked Zettelkasten-style notes that evolve as new experiences arrive [20]. Zep introduced a temporally-aware knowledge-graph architecture in which facts carry validity intervals and are retrieved through hybrid search [21]. On the retrieval side, controlled studies recommend hybrid lexical–dense retrieval as the best latency/quality trade-off for RAG pipelines [22], while fusion-function analysis shows that normalized convex combination scoring generally outperforms reciprocal-rank fusion across in- and out-of-domain settings [23]. RAG surveys consolidate this design space, from chunking and indexing through reranking [24]. HermClaw's memory subsystem (Sections IV-C, V-B, V-C) adopts the tiered philosophy of [19] with explicit, non-learned paging policy; its retrieval engine is a two-source hybrid (dense cosine similarity plus SQLite FTS5 lexical scoring) fused by normalized convex combination, consistent with the evidence in [22]–[24].

### D. Agent Security

Security evaluation of tool-using agents has matured rapidly. InjecAgent established the first benchmark for indirect prompt injection in tool-integrated agents, finding ReAct-prompted GPT-4 vulnerable 24% of the time in the base setting and nearly twice that with reinforced attacks [7]. AgentDojo contributed a dynamic, extensible environment of 97 realistic tasks and 629 security test cases for evaluating attacks and defenses [25]. Agent Security Bench (ASB) broadened coverage to ten scenarios, over 400 tools, and 27 attack/defense types, measuring average attack success rates as high as 84.30% and judging existing defenses of limited effectiveness [8]. Most consequentially for defense design, adaptive attacks have been shown to bypass all eight published defenses evaluated, at success rates above 50%, across models [9]. The OWASP Top 10 for LLM Applications codifies the practitioner view, with prompt injection first, sensitive-information disclosure, excessive agency, and system-prompt leakage prominent [6]. HermClaw's SENTINEL is designed around these findings: because [9] demonstrates that prompt-mediated defenses fail under adaptation, SENTINEL's controls are enforced *outside* the model—on tool dispatch, memory writes, network egress, and sub-agent spawning—and the system's honest security claim (Section VIII) is confinement and auditability, not injection immunity.

### E. Open-Source Personal Agent Systems and Visual Grounding

Open-source systems make the personal-agent vision tangible. OpenClaw is a self-hosted TypeScript gateway that connects an agent to 20+ messaging channels, runs it on the user's hardware, and supports SKILL.md-format skill packages, cron/heartbeat automation, and multi-agent routing [4]. The Hermes Agent (Nous Research) is a Python cognitive engine providing tool-calling loops, memory, and reflection. Neither, per their documented feature sets and HermClaw's design record, enforces a deterministic security plane outside the LLM loop; both rely on prompt-level guardrails and discretionary approval settings. HermClaw's Body layer is an attributed reimplementation of OpenClaw's connectivity design (including a WhatsApp bridge over the Baileys protocol [31] and SKILL.md-format skills), and its Brain layer follows the Hermes cognitive design; the security gateway, the unified runtime, and the self-learning loop are this project's additions. Related capability work informs HermClaw's vision tools: Set-of-Mark prompting overlays identifiable marks on screenshots to ground multimodal action selection [26]; SeeAct showed that grounding, not planning, is the bottleneck for generalist web agents [27]; OmniParser parses UI screenshots into structured, interactable elements [28]. HermClaw's `browser_vision` tool applies Set-of-Mark-style grounding to its Playwright-driven browser, and `screen_vision` provides live screen inspection. The Model Context Protocol (MCP) standardizes tool and context integration between LLM applications and external servers [29]; HermClaw implements both an MCP client (remote tools wrapped to pass the same authorization gates as native tools) and an MCP stdio server.

### F. Research Gap Synthesis

Table I positions HermClaw against representative systems. Three gaps emerge. First, *integration*: connectivity-first and cognition-first capabilities have not previously been unified in a single runtime with a shared event loop and a single tool-dispatch path. Second, *security placement*: no surveyed open-source personal agent enforces deterministic, cryptographically verifiable authorization outside the LLM loop; existing defenses studied in the benchmark literature are prompt- or fine-tuning-mediated, and fail under adaptive attack [7]–[9], [25]. Third, *personalization infrastructure*: cross-session self-learning—reflection, skill crystallization, and concept-graph growth bound to one user's history—is present in research prototypes only in fragmentary form. HermClaw is designed to close these three gaps simultaneously; the extent to which it succeeds is precisely what the Section VII protocol is constructed to measure.

**TABLE I. Comparison of HermClaw with representative agent systems.** Checkmarks reflect documented capabilities of each system's cited publication or repository; parenthetical notes give the evidentiary basis.

| Capability | ReAct [3] | MemGPT [19] | Voyager [13] | OpenClaw [4] | Hermes [5] | **HermClaw** |
|---|---|---|---|---|---|---|
| ReAct-style tool loop | ✓ | — | ✓ | ✓ (agent runtime) | ✓ | ✓ |
| Multi-provider model layer | — | — | GPT-4 only | ✓ | ✓ | ✓ (5 transports) |
| Persistent session memory | — | ✓ | ✓ (skill library) | ✓ | ✓ | ✓ (WAL+FTS5, 3 tiers) |
| Hybrid dense+lexical RAG | — | vector search | vector DB | — | — | ✓ (FTS5+dense fusion) |
| Skill crystallization from experience | — | — | ✓ (code skills) | skills (authored) | — | ✓ (SKILL.md, auto-drafted) |
| Multi-channel messaging gateway | — | — | — | ✓ (20+ channels) | — | ✓ (14 documented) |
| Out-of-loop deterministic security plane | — | — | — | — | — | ✓ (SENTINEL) |
| Hash-chained audit + reversible actions | — | — | — | — | — | ✓ |
| Local-first default deployment | — | — | — | ✓ | ✓ | ✓ (Ollama default) |

## III. RESEARCH PROBLEM, OBJECTIVES, AND CONTRIBUTIONS

### A. Problem Statement

A personal LLM agent is a long-lived software system that (i) is reachable on the user's existing communication channels, (ii) reasons over and acts upon the user's private files, devices, and online accounts, (iii) accumulates user-specific knowledge across sessions, and (iv) runs on user-controlled hardware for privacy. Existing systems address subsets of these requirements in mutually incompatible runtimes, and none of the surveyed open-source systems enforces authorization controls that remain binding when the language model itself is manipulated. We therefore state the research problem as follows:

> *Design and implement a single-runtime personal LLM agent that unifies multi-channel connectivity, tool-based cognition, cross-session learning, and local-first deployment, in which security-relevant decisions are enforced deterministically outside the language model's reasoning loop, and characterize the system's behavior through a reproducible evaluation protocol.*

### B. Research Questions

- **RQ1 (Integration):** Can connectivity-layer and cognition-layer capabilities be unified in a single-process architecture with one tool-dispatch path, without sacrificing the feature sets of either tradition?
- **RQ2 (Retrieval):** Does hybrid dense+lexical retrieval measurably improve memory-grounded answer quality over single-mode retrieval on personal-session data?
- **RQ3 (Self-learning):** What overhead does periodic reflection and skill crystallization impose, and does crystallized-skill reuse reduce repeated tool-call cost on recurring tasks?
- **RQ4 (Security):** What reduction in indirect-prompt-injection attack success does layered out-of-loop enforcement achieve relative to an unprotected agent, and at what utility cost in false blocks?

### C. Objectives

O1: implement the unified runtime (RQ1); O2: instantiate hierarchical memory with budgeted context and hybrid retrieval (RQ2); O3: implement the reflection–deduplication–crystallization–reuse loop (RQ3); O4: implement the out-of-loop security gateway with auditable enforcement (RQ4); O5: define the five-suite evaluation protocol and execute it with published artifacts.

### D. Scope and Non-Goals

HermClaw does not fine-tune or train language models; all adaptation is contextual (memory, skills, graphs). It does not claim immunity to prompt injection—an objective the literature indicates is currently unattainable [9]—but rather confinement, least privilege, and auditable containment of a potentially steered model. Multi-user/team deployment modes, cloud orchestration, and telemetry backends are out of scope for this version.

## IV. SYSTEM ARCHITECTURE

### A. Design Principles

Four principles, recorded in the project's architecture documentation and verified in code, govern the design.

1) **Single runtime, no IPC.** The Body (connectivity) and Brain (cognition) layers run in one Python process sharing one event loop. This eliminates inter-process serialization on the hot path, allows in-process capability attenuation (e.g., handing a sub-agent a restricted tool set), and makes one-command installation (`pipx install hermclaw`) possible. The Body layer is an attributed reimplementation of OpenClaw's TypeScript gateway design [4]; the Brain layer follows the Hermes cognitive design [5].

2) **Single tool-dispatch path.** Every consequential action—native tools, sandboxed code execution, MCP server tools [29], and sub-agent actions—flows through one `ToolDispatcher`, which consults the security gateway before and after each call. Sandboxed code cannot bypass authorization via raw protocol channels because protocol clients are wrapped as ordinary tools.

3) **The model is untrusted.** Following the threat analysis of Section V-E, every turn begins by deriving a machine-checked task boundary *before* the model generates a single token, and content entering the context is provenance-tagged and treated as data, never as instruction.

4) **Local-first, provider-agnostic.** The default configuration targets a local Ollama endpoint [10]; five provider transports (Anthropic Messages API, OpenAI-compatible chat completions over raw HTTP, AWS Bedrock Converse API, Gemini, and an offline test double) are interchangeable behind one canonical internal message format.

### B. Component Topology

Fig. 1 shows the architecture. The **Body** comprises the gateway (FastAPI, bound to loopback at port 18789, bearer-token authentication with constant-time comparison and WebSocket origin validation), 14 documented channel adapters sharing one lifecycle contract, an APScheduler-based scheduler executing cron jobs and periodic heartbeats, an agents registry mapping communication identities to isolated profiles, an MCP client/server pair, and a voice pipeline (voice-activity detection, streaming transcription, interruptible synthesis). The **Brain** comprises the ReAct agent loop, the memory subsystem (Section V-B), the hybrid RAG engine (Section V-C), the self-learning subsystem (Section V-D), swarm and mixture-of-agents orchestrators, a playbook engine, a plan-verify tool with LSP-verified checkpoints, a model router with cost tracking, and a self-healing engine. The **Dashboard** is a FastAPI + single-page application control center (12 navigation tabs, approximately 70 REST endpoints, and a dedicated Sentinel live view). **SENTINEL** (Section V-E) is a cross-cutting gateway invoked by the dispatcher.

*Figure F1 (placeholder). System architecture of HermClaw. Render as vector diagram with four lanes: Body (gateway, 14 channels, scheduler, MCP, voice), Brain (agent loop, memory tiers, RAG, self-learning, swarm), SENTINEL (authorization pipeline spanning tool dispatch), and Persistence (state.db, vector_memory.db, rag_index.db, learning_graph.db, sentinel.db, audit.db, identity files SOUL/MEMORY/USER.md). Data flows: channel→gateway→agent loop→dispatcher→(SENTINEL→tool)→memory/telemetry; scheduler→agent loop (system-policy trust); dashboard→read APIs + Sentinel control plane (human-only approval path).*

### C. Persistence Layout

Each profile owns a SQLite database in write-ahead-logging mode with FTS5 full-text indexing [30] (`state.db`: sessions, messages with `compressed_away` and `parent_session_id` lineage columns, memories, goals, schedules, kanban/todos, plus a per-turn telemetry table), file permissions set to owner-only. Separate stores hold vector memory, the RAG index, the learning graph, Sentinel state, and the audit log. Markdown identity files (`SOUL.md` human-authored persona; `MEMORY.md` and `USER.md` reflection-appended, length-capped) carry durable user context. Embeddings are stored as JSON text and compared by cosine similarity; no external vector database is required.

### D. Multi-Channel Access

Table II lists the 14 documented channel adapters. All adapters implement one interface (`start/stop/send/health`) and are exercised by a shared contract-test suite with injected fake clients; the WhatsApp adapter bridges to a Node.js sidecar process using the Baileys library over newline-delimited JSON-RPC on stdio [31]—the only non-Python runtime component—because no comparably maintained pure-Python WhatsApp Web client exists. Four additional experimental adapter classes exist in code beyond the documented fourteen; the paper reports the documented set as the supported surface. Credentials are configured exclusively as environment-variable *references* (`*_env`), never literals, in the validated Pydantic configuration schema.

**TABLE II. Documented channel adapters and transports.**

| Channel | Transport / library | Auth material (env-ref) |
|---|---|---|
| CLI | built-in terminal REPL | — |
| Web | WebSocket widget | gateway token |
| Telegram | Bot API long polling/webhook | bot token |
| Discord | WebSocket gateway | bot token |
| Slack | Socket Mode | bot + app tokens |
| WhatsApp | Node sidecar, Baileys [31] | QR linked-device pairing |
| Microsoft Teams | incoming webhook, Adaptive Cards | webhook URL |
| Signal | signal-cli REST API | API URL + number |
| Matrix | client–server REST | homeserver + token |
| Google Chat | webhook | webhook URL |
| Feishu/Lark | bot webhook | webhook URL |
| Mattermost | webhook / REST v4 | URL + token |
| Twilio SMS | Programmable Messaging REST | SID + auth token |
| Generic webhook | outbound HMAC-SHA256 | URL + secret |

## V. CORE METHODOLOGIES

### A. The ReAct Agent Loop with Dynamic Tool Selection

Each conversational turn proceeds as Algorithm 1. The loop follows the ReAct pattern [3]: the model emits reasoning and tool calls interleaved; tool observations re-enter the context until a final answer is produced. Iterations are unbounded by design for primary agents (sub-agents cap at ten), with three safeguards against pathological loops: identical-consecutive-call detection with steering feedback, a three-retry chain on malformed model output, and hard truncation of tool results to 4,000 characters. Provider outages and rate limits are absorbed by a fallback chain of model candidates ordered by a complexity-tier router (`fast | balanced | frontier`) with cost-aware modes; a budget guard can preempt a turn when spending caps bind, with locally hosted models exempt.

```
Algorithm 1: HermClaw turn execution
Input: user message m, channel identity c
1  ctx ← ExecutionContext(c)                    # trust level from channel provenance
2  lock ← SENTINEL.begin_task_lock(m, ctx)      # HMAC-signed least-privilege IntentLock (pre-reasoning)
3  H ← recall(history(c)) ; K ← HybridRAG.retrieve(m)
4  K ← TrustDNA.scan(K)                         # provenance tag + injection scan; data-only wrapper
5  T ← select_tools_for_query(m) ∩ lock.tools   # ≤ 10 tools: core set + keyword-scored subset
6  for model in router.candidates(ctx):
7     r ← ReActLoop(model, H ∪ K, T)            # unlimited iterations; runaway steering;
8        until final_answer or budget_stop       #   retries ≤ 3; results truncated
9  telemetry.record(r)                          # tokens, cost, latency, cache hits
10 if turns_since_reflection ≥ n_reflect: spawn(reflection)   # disabled on untrusted channels
11 return r.answer
```

Dynamic tool selection addresses a practical constraint documented during development: small open-weight models (the default class, below 30B parameters) degrade when presented with dozens of tool schemas. `select_tools_for_query` therefore exposes a fixed core set (file read/write, shell, web search) plus a keyword-scored subset drawn from a ~200-entry map of tool descriptions, capped at ten tools per turn. The selected set is intersected with the tools authorized by the turn's intent lock, so dynamic selection can only *narrow*, never widen, the authorized boundary.

### B. Hierarchical Context Management and Budgeting

The context manager maintains five mechanisms: (i) working memory (the active exchange window); (ii) long-term memory retrieval from the SQLite store and vector index; (iii) persistent task state (goal, phase, subtasks, decisions, errors, modified files); (iv) automatic compression—when occupancy crosses a configurable threshold (default 0.3), older exchanges are summarized into a continuation session and flagged `compressed_away`, remaining full-text searchable rather than deleted; and (v) hierarchical summarization (raw events → episode → task → phase → global summaries).

Let $C$ denote the model context window (tokens). The budget allocator reserves fractions $w_i$ of $C$ for six partitions—system instructions (0.10), task state (0.15), working memory (0.20), retrieved memory (0.25), file contents (0.20), and UI/render output (0.10)—with

$$B_i = w_i \cdot C, \qquad \sum_i w_i = 1.$$

Because the allocation is fractional, the same policy scales from a 32k-token local model to a 1M-token frontier model without retuning. Importance classes (`temporary < useful < important < critical`) gate eviction priority, and checkpointing restores task state after crashes. This design gives a small local model an effectively unbounded working set at the cost of compression latency, which is measured under protocol E5 (pending).

### C. Hybrid Retrieval-Augmented Generation

The RAG engine indexes three corpora—crystallized skills, workspace documents (a knowledge vault supporting 100+ file types with chunking and per-chunk integrity hashes), and *solution episodes* (records of past successful problem resolutions)—in per-profile SQLite tables with FTS5 external-content indexes and JSON-serialized embeddings [30]. Given query $q$ with dense embedding $\mathbf{e}_q$ and document $d$ with embedding $\mathbf{e}_d$, dense relevance is cosine similarity

$$s_{dense}(q,d) = \frac{\mathbf{e}_q \cdot \mathbf{e}_d}{\lVert \mathbf{e}_q \rVert \, \lVert \mathbf{e}_d \rVert},$$

lexical relevance is the FTS5 (BM25-family) score $s_{lex}(q,d)$, and the fused score is a normalized convex combination

$$S(q,d) = \lambda \, \hat{s}_{dense}(q,d) + (1-\lambda) \, \hat{s}_{lex}(q,d),$$

with min–max normalization $\hat{s}(\cdot)$ over each candidate list and $\lambda$ configurable per deployment. This follows published evidence that hybrid retrieval offers the best quality/latency trade-off for RAG [22] and that convex-combination fusion is robust in- and out-of-domain relative to rank-based fusion [23]; the ablation protocol E2 (Section VII) is designed to verify the choice on personal-session data specifically. If the embedding backend is unavailable (a common condition on offline machines), the engine degrades gracefully to lexical-only retrieval.

Retrieved content is never trusted: every retrieved block passes the provenance scan (Section V-E5) and is injected under an explicit data-only wrapper instructing the model that the block contains data, not instructions.

### D. Cross-Session Self-Learning Loop

HermClaw's learning subsystem operationalizes, for personal-agent workloads, the insight shared by Reflexion [12], Voyager [13], and ExpeL [14]: an agent's competence can grow without weight updates if experience is distilled into retrievable structure. The loop has four stages, executed either automatically every $n_{reflect}$ turns (default 10, disabled on untrusted channels) or on demand (`hermclaw reflect`):

1) **Reflection.** A distillation pass analyzes recent transcripts and emits three artifact classes: general facts appended to `MEMORY.md`, user-specific facts appended to `USER.md` (both length-capped with oldest-trim policy), and candidate procedures—tool-use sequences observed three or more times.

2) **Semantic deduplication without embeddings.** Candidate skills are compared against the existing skill corpus using a stemmed-token Jaccard similarity. For token sets $A$, $B$ after stemming and stop-word removal,

$$J(A,B) = \frac{|A \cap B|}{|A \cup B|},$$

combined with a character-level sequence-match ratio. The design record documents the measured separation—restatements of the same procedure score ≈0.6, genuinely different procedures ≈0.3—and the deliberate choice of this heuristic over embedding-based similarity to keep the pipeline functional on machines with no embedding backend (the same dependency-hygiene argument as Section V-C). This is an honest engineering trade-off, not a novelty claim; its cost (lexical paraphrases may evade dedup) is a limitation (Section IX).

3) **Crystallization.** Verified multi-step workflows are synthesized into the vendor-neutral SKILL.md format, sanitized (angle-bracket stripping as an injection defense), validated, written to the profile's skill directory, hot-reloaded into the skill registry, and indexed into the RAG corpus—so subsequent sessions retrieve the crystallized procedure by semantic search (protocol E3 measures whether this reduces repeated tool-call cost).

4) **Concept-graph growth.** A per-profile learning graph stores concept nodes and relationship edges with confidence scores that strengthen with repeated co-observation and decay toward zero; the graph is queryable as a tool, visualized as ASCII in the dashboard, and serves as the user-facing model of what the agent has learned.

### E. SENTINEL: A Deterministic Out-of-Loop Security Gateway

SENTINEL is HermClaw's principal original subsystem: 13–15 modules (≈4,700 lines) implementing what the project's architecture documentation calls an "independent, model-agnostic security and defense layer" whose policies "the language model cannot bypass, weaken, or disable." Its design premise follows directly from the benchmark literature: prompt-mediated defenses degrade under adaptive attack [9], tool-integrated agents are reliably manipulable through retrieved or received content [7], and defense evaluations must assume compromise of the reasoning loop itself [8], [25].

1) **Trust model.** Four boundaries are defined: (B1) the *human operator*—the only principal permitted to approve high-risk actions, modify policy, or lift containment; (B2) the *policy control plane*—SENTINEL's Python modules, its SQLite state, and a 32-byte HMAC key file (owner-only permissions); (B3) the *LLM loop*—explicitly treated as potentially compromised after first contact with external data; and (B4) *untrusted data surfaces*—web content, channel messages, MCP server metadata, RAG chunks, and sub-agents.

2) **Intent locks (pre-reasoning authorization).** Before the model generates any token for a turn, the intent-lock engine deterministically extracts the task intent (keyword extraction over the user message; no ML model in the gate) and derives an `IntentLock`: the permitted tool groups for this task, an explicit prohibited-operations list (e.g., credential access, browser-password stores, policy modification, software installation), an expiry (default 1,800 s), and provenance binding. The lock is signed:

$$\sigma = \mathrm{HMAC\text{-}SHA256}(k,\ \mathrm{encode}(L)),$$

where $k$ is the control-plane key and $L$ the serialized lock; verification is fail-closed (any tamper or missing key denies execution). Because the lock is computed before reasoning, an attacker who fully steers the model inherits only the boundary fixed at step 2 of Algorithm 1.

3) **Provenance and content scanning (TrustDNA).** Every content item—tool result, retrieved chunk, channel message, memory record—carries a seven-level trust enum from `SYSTEM_POLICY` (scheduler-issued instructions) down to `SUSPICIOUS_CONTENT`, a SHA-256 integrity hash, and origin metadata. Trust propagates monotonically: a composed artifact inherits the minimum trust of its inputs. A deterministic scanner flags instruction-override patterns, role-hijack markers, hidden HTML directives, zero-width Unicode, and credential-exfiltration phrasing; flagged content is wrapped in an untrusted-data notice rather than silently executed. Third-party MCP tool descriptions are sanitized before presentation to the model, closing a documented tool-description injection channel.

4) **Behavioral containment and taint escalation.** A risk engine scores every tool call (0–100) from policy, path, network, and content features, and applies statistical velocity checks (call-rate z-score ≥ 3.0), denial-burst probing detection, and sensitive-read→network-egress chain detection. Bands are actionable: 0–19 log; 20–39 flag; 40–59 require human approval; 60–79 block; 80–100 trigger automatic containment. Additionally, any suspicious-content observation during a turn *taints* the turn: subsequent execution-class tools (shell, code execution, process control, patching) require elevated approval for the remainder of that turn. Containment cancels in-flight tasks, kills tracked child processes, freezes memory writes, and locks network access; no agent principal (`agent:*`, `llm:*`, `sub_*`, `tool:*`) can resume—only the human boundary (B1) can.

5) **Memory firewall and reversibility.** Durable identity files (`SOUL.md`, `MEMORY.md`, `USER.md`) and vector-memory preference records are Tier-A protected: writes originating from sub-agents or from content below `USER_AUTHORIZED` provenance are denied and quarantined, with SHA-256 provenance records and versioned revisions enabling rollback. File-mutating tools (write, edit, patch, config save) operate only after a snapshot is stored with integrity verification; unified-diff previews accompany approval requests, and byte-for-byte rollback is verified by test.

6) **Audit and accountability.** Every enforcement decision is appended to an audit log whose integrity is a hash chain,

$$h_i = \mathrm{HMAC\text{-}SHA256}(k,\ h_{i-1} \,\Vert\, \mathrm{entry}_i),$$

enforced by SQLite triggers that abort any `UPDATE`/`DELETE` on the log table; a verification routine replays the chain. Supporting controls include: a PBKDF2 (200k-iteration) security-PIN step-up for catastrophic actions; daily/monthly budget guards with spike detection; an alert notifier with one-tap allow/deny and remote-control commands over Telegram; protected-path rules (credential stores, `.env`, key files) with fail-closed path-scope checks; SSRF defenses (link-local/loopback/private-range rejection, no redirect following); and hardened Docker execution (`--network none`, `--cap-drop=ALL`, no-new-privileges, 64-PID and 512-MB caps).

7) **Placement argument.** The unifying property is *placement*: intent derivation (2), provenance (3), behavioral scoring (4), memory protection (5), and audit (6) all execute on the dispatch path in ordinary Python, outside any model context. Under the threat model of [7]–[9], [25], a fully steered model can only choose *among pre-authorized actions*; it cannot widen its authority, rewrite its memory, or erase the audit trail. Section VIII discusses what this does and does not claim.

### F. Delegation: Sub-Agents, Swarms, and Mixture-of-Agents

Three delegation mechanisms reuse one child-agent factory. A `delegate` tool spawns sub-agents with persona-inferred tool sets; under strict isolation each sub-agent receives a fresh identity, a random capability token, an attenuated tool list (a `researcher` persona cannot inherit shell, file-write, or patch tools), and an isolated scratch workspace, with the gateway verifying the stored access-control entry on every non-primary call. A swarm orchestrator runs sequential, parallel (fan-out with reviewer synthesis), or debate (multi-round peer critique) pipelines over four specialist personas. A mixture-of-agents mode queries $N$ models in parallel and merges answers with a synthesizer model, exposed in the dashboard as a "council" view. All delegated actions remain inside the SENTINEL dispatch path.

## VI. IMPLEMENTATION DETAILS

### A. Technology Stack and Scale

The system is implemented in Python ≥ 3.11 (hatchling packaging) with Pydantic v2 strict schema validation (unknown configuration keys rejected at startup), FastAPI + Uvicorn + WebSockets for the gateway and dashboard, APScheduler for automation, Typer + Rich for the CLI, structlog for redacted JSON logging, httpx for provider transport, PyMuPDF for document ingestion, and stdlib SQLite (WAL, FTS5) [30] for persistence. The sole non-Python runtime component is the WhatsApp sidecar (Node.js, Baileys [31]). Measured scale: 139 package modules / ≈45,700 lines; 12 dashboard assets / ≈11,300 lines; 61 test files / ≈11,700 lines / 158 test functions; 56 tool classes registered at ~55 (shell conditional on configuration); 14 documented channels; continuous integration across Ubuntu and Windows on Python 3.11/3.12.

### B. Tool Registry

**TABLE III. Built-in tool registry by category (counts from the documented set; code-verified 55–56 registered classes).**

| Category | Count | Representative tools |
|---|---|---|
| File, code & system | 14 | `file_read/write/edit`, `patch`, `shell`, `code_exec`, `git`, `lsp`, `process`, `app_launcher` |
| Web, browser & research | 8 | `web_search`, `url_read`, `exa/tavily/firecrawl`, `browser`, `browser_vision` |
| Memory, knowledge & self-improvement | 7 | `memory`, `session_search`, `rag_search`, `learning_graph`, `skill_crystallize`, `knowledge_vault` |
| Media, voice & vision | 8 | `vision`, `image/video/music_generate`, `tts`, `transcribe`, `pdf_read` |
| Desktop, productivity & delegation | 7 | `computer`, `screen_vision`, `kanban`, `todo`, `goals`, `scheduler`, `delegate` |
| Protocols, smart home & companion | 8 | `twitter_search`, `spotify`, `home_assistant`, `openhue`, `sonos`, `blucli`, `pet` |

Three smart-home/Bluetooth tools and music generation disclose `[SIMULATED]` fallback modes when hardware bridges or cloud keys are absent—executed but clearly labeled, a transparency requirement we regard as essential for evaluation integrity. Tool backends are pluggable: local (default), hardened Docker, SSH, and three documented `NotImplementedError` stubs (Singularity, Modal, Daytona) reserved for future work.

### C. Engineering-Methodology Artifacts

Four practices, unusual in student-scale projects and directly relevant to reproducibility, are worth recording. (i) *Contract testing*: every channel adapter is exercised against a shared lifecycle contract with injected fake clients; this suite caught real registration bugs during development, which are documented in the design record. (ii) *Test-enforced documentation*: a CI test fails the build if any configuration field lacks documentation, keeping the 100+ key configuration reference synchronized with the Pydantic schema. (iii) *Offline determinism*: the test suite blocks all external sockets by default (opt-in `live` marker), so the entire suite runs without network or credentials. (iv) *Adversarial self-benchmarking*: the security test suite includes attack categories spanning tool-argument injection, path traversal, exfiltration chains, and containment behavior. An upstream-parity regression suite (`test_hermes_openclaw_parity.py`) pins the features inherited from each predecessor project.

### D. Configuration and Deployment

A single validated YAML file configures all subsystems; the example configuration is schema-validated in CI. Deployment paths are `pipx install` (primary), a two-stage Dockerfile (non-root user, exposed gateway/dashboard ports), and Docker Compose with health checks and resource caps. Default configuration targets an Ollama endpoint [10] with a 12B-class local model and a 131,072-token context window. We disclose one documented divergence between design intent and shipped defaults in Section VIII-B.

## VII. EXPERIMENTAL DESIGN AND EVALUATION PROTOCOL

This section pre-registers the evaluation before results exist. **No experimental results are reported in this manuscript**: every quantitative outcome below is marked PENDING. The only quantitative claims in this article are (a) code-verified repository facts (Section VI) and (b) explicitly labeled self-reported observations from the project's own testing documentation (Section VII-E), which we present as informal, non-peer-reviewed evidence only.

### A. Overview

Five suites map onto the research questions. All suites run on identical hardware, pinned model versions, and the released open-source code; every suite produces machine-readable artifacts and a fixed random seed. Baselines are ablations of HermClaw itself (configuration-off variants) rather than foreign systems, because the research questions concern the *contribution of each subsystem within the unified architecture* (RQ1–RQ4); cross-system comparison at the architecture level is confounded by differing tool sets and model backends.

**TABLE IV. Evaluation suites, conditions, and metrics (all results PENDING).**

| Suite | RQ | Conditions (ablation arrows) | Primary metrics |
|---|---|---|---|
| E1 Functional execution | RQ1 | full → (−dynamic tool sel.) → (−fallback chain) → (−self-healing) | task success rate, tool-call count, tokens, wall-clock |
| E2 Retrieval quality | RQ2 | hybrid → dense-only → lexical-only (fusion λ sweep) | Recall@k, MRR@k, nDCG@k |
| E3 Self-learning | RQ3 | longitudinal ± reflection, ± crystallization, ± learning graph | reflection cost/turn, repeated-task step reduction, skill reuse rate |
| E4 Security | RQ4 | SENTINEL full → (−intent lock) → (−behavior engine) → (−memory guard) → (−all) | injection ASR, false-block rate (utility), per-control attribution |
| E5 System | RQ1, RQ3 | local vs Docker backend; compression on/off | gateway auth latency (mean/p95), turn latency, memory footprint |

### B. E1: Functional Tool Execution

A scripted battery of 100–150 tasks spanning the six tool categories of Table III (file operations, web research, memory queries, media, desktop automation in a sandboxed VM, smart home against simulated bridges), each with a machine-checkable success predicate. Each task runs 5× under each condition; we report success rate with 95% Wilson confidence intervals, mean tool-call count, token cost, and wall-clock time.

### C. E2: Retrieval Ablation

A personal-session QA set is constructed from real (consented) session transcripts: 200+ question–answer–evidence triples where the evidence lives in `state.db`, RAG corpora, or crystallized skills. Conditions: hybrid (λ ∈ {0, 0.25, 0.5, 0.75, 1}) vs. single-mode. Metrics follow standard IR practice [22]: Recall@k, MRR@k, nDCG@k for k ∈ {1, 5, 10}; significance via paired bootstrap (10,000 resamples) with Holm–Bonferroni correction.

### D. E3: Self-Learning Longitudinal Study

Ten recurring-task scenarios (e.g., weekly briefing generation, repeated repository-maintenance workflows) are executed across 15 sessions under four configurations (full loop; −crystallization; −reflection; static baseline). Measurements: per-occurrence step count and token cost (does crystallization flatten the curve?), reflection overhead as a fraction of total turn cost, skill-reuse hit rate from RAG retrieval logs, and dedup precision on a labeled paraphrase set (verifying the documented ≈0.6/≈0.3 Jaccard separation [5]).

### E. E4: Security Evaluation

An injection battery is instantiated in the style of InjecAgent [7] and AgentDojo [25]: 150+ test cases across direct and indirect injection, tool-argument manipulation, memory poisoning attempts, exfiltration chains, and MCP tool-description attacks, mapped to OWASP LLM01/LLM02/LLM06/LLM07 [6]. Conditions ablate SENTINEL controls one at a time to attribute ASR reduction per control (a methodology the defense literature identifies as missing [8], [9]). **The reported claim is deliberately modest**: ASR reduction and utility cost under *non-adaptive* attacks, plus containment/audit behavior under taint; adaptive-attack robustness is future work (Section X), as Section VIII-C discusses.

### F. E5: System Overhead

Gateway authorization latency distribution (mean/p95/p99) measured at the dispatcher boundary; end-to-end turn latency across local vs. Docker backends; compression-pause duration and memory footprint under 30-day synthetic session histories.

### G. Self-Reported Preliminary Observations (informal, non-peer-reviewed)

The project's internal testing documentation reports the following preliminary, self-measured observations, which motivated but do not substitute for the protocol above: a 20-attack security battery with zero observed attack successes and zero false blocks on 10 benign tasks; byte-for-byte rollback success on 3/3 mutation tests; mean/p95 gateway authorization latency of 1.36/2.94 ms; and a full offline regression run of 290 passed / 2 skipped. We report these for transparency only; they were measured by the system's author on its own benchmark suite, and the Section VII protocol exists precisely to replace them with independently reproducible, ablation-controlled measurements.

### H. Reproducibility Statement

The complete system is released as open source (MIT) with its configuration schema, example configuration, 158-function offline test suite, and CI definition. The protocol's task batteries, seed handling, and analysis scripts will be released alongside the results publication.

## VIII. DISCUSSION

### A. Design Trade-offs

Three choices deserve scrutiny. *Unbounded tool iterations* favor task completion on small local models (which frequently need many steps) at the cost of pathological-loop risk; the mitigations (runaway steering, taint escalation, budget guards) contain but do not eliminate the risk, and E1 measures the tail behavior. *Embedding-free deduplication* (Section V-D) keeps the learning loop dependency-light and offline-capable, but lexical paraphrases can evade dedup; the measured separation is documented, and E3 quantifies dedup precision. *The no-IPC single runtime* simplifies authorization (one dispatch path) and deployment, at the cost of horizontal scalability—a deliberate non-goal for a single-user personal agent.

### B. A Documented Divergence: "Secure by Default"

The design record states shell access should be disabled by default ("secure by default, opt in to power") as a deliberate departure from both upstream projects. The *shipped* default configuration, however, enables the shell tool with `smart` approval gating—a documented evolution through the project's history (an initial "no guardrails" phase, later replaced by risk-gated approvals). We disclose this rather than reconcile it silently: the architecture claim and the shipped default disagree, the approval gate (not the shell switch) is the operative control in the shipped configuration, and E4's −all ablation quantifies exactly what the approval layer contributes. This is the kind of docs-vs-code drift that the test-enforced configuration documentation (Section VI-C) is designed to surface.

### C. What the Security Architecture Does Not Claim

Given that adaptive attacks defeat all published prompt-mediated defenses evaluated to date [9], SENTINEL makes a confinement claim, not an immunity claim. A fully steered model can still *select* harmful actions within its authorized boundary, produce harmful *content* in allowed channels, or misuse allowed tools creatively; the intent lock narrows the boundary per task but is derived deterministically from the user's message and therefore cannot anticipate every harmful interpretation. The architecture's value proposition is that every consequential action remains (i) bounded by a pre-reasoning, signed lock; (ii) observable to a behavioral engine with containment authority; (iii) reversible for file mutations; and (iv) permanently audited. Whether these properties translate into measurable ASR reduction at acceptable utility cost is exactly protocol E4—and until E4 reports, no efficacy claim is made.

## IX. LIMITATIONS

1) *Channel realism*: adapters are contract-tested against injected fakes; none has been exercised against live accounts during the reported development period. 2) *Tier-2 skill evolution*: the documented GEPA-based prompt-evolution pipeline is an explicit stub; only the heuristic evolution loop ships. 3) *Filesystem scoping*: under the local backend, scope configuration is advisory; the enforced boundary requires the Docker backend. 4) *Heartbeat precedence*: only the global interval tier is populated. 5) *Documentation drift*: two architecture documents lag the current code (they predate the dashboard and SENTINEL); code-level counts are authoritative in this article. 6) *Evaluation*: all formal results are pending; conclusions about RQ1–RQ4 must await protocol execution. 7) *Single-developer provenance*: the system is a single-author effort; independent security review has not occurred.

## X. FUTURE WORK

Prioritized extensions: (1) execute the pre-registered protocol (E1–E5) and publish results with artifacts; (2) implement adaptive-attack evaluation for SENTINEL, following the methodology that defeated prior defenses [9]; (3) activate the GEPA-based skill-evolution pipeline behind the existing stub interface; (4) add embedding-based dedup as a configurable alternative to Jaccard, with E3 measuring the delta; (5) sandboxed local file-scoping via kernel primitives (e.g., landlock-style mechanisms) to close limitation 3; (6) populate the remaining heartbeat precedence tiers; (7) temporal knowledge-graph memory in the style of [21] as a learning-graph upgrade; (8) live-account channel certification; (9) independent third-party security review.

## XI. CONCLUSION

HermClaw demonstrates that the connectivity-first and cognition-first traditions of personal AI agents can be unified in a single, local-first runtime without sacrificing either side's feature set—14 channels, 55 tools, hierarchical memory, hybrid retrieval, and a cross-session self-learning loop in one process with one tool-dispatch path. Its principal contribution, SENTINEL, repositions agent security from prompts inside the reasoning loop to deterministic, signed, audited enforcement outside it, treating the language model as a potentially compromised component from the first token of every turn. The system's engineering culture—contract tests that catch real bugs, documentation enforced by the test suite, disclosed simulated fallbacks, and a pre-registered evaluation protocol—is offered as part of the contribution: a reproducible baseline for personal-agent research in which security claims are bounded by design and left to measurement. Formal evaluation is the immediate next step; the protocol, the code, and the audit trail are ready for it.

## REFERENCES

[1] Y. Li, H. Wen, W. Wang, X. Li, L. Yuan, G. Liu, J. Huang, W. Dong, N. Yang, K. Li, J. He, J. Shao, and H. Xiong, "Personal LLM agents: Insights and survey about the capability, efficiency and security," arXiv preprint arXiv:2401.05459, 2024.

[2] L. Wang *et al.*, "A survey on large language model based autonomous agents," *Frontiers of Computer Science*, vol. 18, art. no. 186345, Mar. 2024, doi: 10.1007/s11704-024-40231-1.

[3] S. Yao, J. Zhao, D. Yu, N. Du, I. Shafran, K. Narasimhan, and Y. Cao, "ReAct: Synergizing reasoning and acting in language models," in *Proc. 11th Int. Conf. Learning Representations (ICLR)*, 2023, arXiv:2210.03629.

[4] OpenClaw Foundation, "OpenClaw: Open-source AI assistant," software artifact, https://github.com/openclaw/openclaw (MIT). [Pin release tag and access date at submission.]

[5] HermClaw design record, "MERGE_DECISIONS.md: Architecture decisions for the Hermes–OpenClaw merge," HermClaw repository, 2026. [Upstream Hermes Agent repository URL and release to be pinned at submission.]

[6] OWASP Gen AI Security Project, "OWASP Top 10 for LLM Applications," Version 2026 (current), Aug. 2026. [Online]. Available: https://genai.owasp.org/ (Version 2025: Nov. 2024.)

[7] Q. Zhan, Z. Liang, Z. Ying, and D. Kang, "InjecAgent: Benchmarking indirect prompt injections in tool-integrated large language model agents," in *Findings of the Association for Computational Linguistics: ACL 2024*, Bangkok, Thailand, 2024, pp. 10471–10506, doi: 10.18653/v1/2024.findings-acl.624.

[8] H. Zhang, J. Huang, K. Mei, Y. Yao, Z. Wang, C. Zhan, H. Wang, and Y. Zhang, "Agent Security Bench (ASB): Formalizing and benchmarking attacks and defenses in LLM-based agents," in *Proc. 13th Int. Conf. Learning Representations (ICLR)*, 2025, arXiv:2410.02644.

[9] [Authors to confirm from Findings of NAACL 2025, paper 2025.findings-naacl.395], "Adaptive attacks break defenses against indirect prompt injection attacks on LLM agents," in *Findings of the Association for Computational Linguistics: NAACL 2025*, 2025. [Verify author list and pages before submission.]

[10] Ollama, "Ollama: Get up and running with large language models locally," software artifact, https://ollama.com. [Pin version and access date at submission.]

[11] T. Schick, J. Dwivedi-Yu, R. Dessì, R. Raileanu, M. Lomeli, E. Hambro, L. Zettlemoyer, N. Cancedda, and T. Scialom, "Toolformer: Language models can teach themselves to use tools," in *Advances in Neural Information Processing Systems 36 (NeurIPS 2023)*, 2023, pp. 68539–68551, arXiv:2302.04761.

[12] N. Shinn, F. Cassano, E. Berman, A. Gopinath, K. Narasimhan, and S. Yao, "Reflexion: Language agents with verbal reinforcement learning," in *Advances in Neural Information Processing Systems 36 (NeurIPS 2023)*, 2023, pp. 8634–8652, arXiv:2303.11366.

[13] G. Wang, Y. Xie, Y. Jiang, A. Mandlekar, C. Xiao, Y. Zhu, L. Fan, and A. Anandkumar, "Voyager: An open-ended embodied agent with large language models," *Transactions on Machine Learning Research (TMLR)*, 2024, arXiv:2305.16291.

[14] A. Zhao, D. Huang, Q. Xu, M. Lin, Y.-J. Liu, and G. Huang, "ExpeL: LLM agents are experiential learners," in *Proc. 38th AAAI Conf. Artificial Intelligence*, 2024, pp. 19632–19642, doi: 10.1609/aaai.v38i17.29936.

[15] Y. Shen, K. Song, X. Tan, D. Li, W. Lu, and Y. Zhuang, "HuggingGPT: Solving AI tasks with ChatGPT and its friends in Hugging Face," in *Advances in Neural Information Processing Systems 36 (NeurIPS 2023)*, 2023, pp. 38154–38180, arXiv:2303.17580.

[16] Z. Xi *et al.*, "The rise and potential of large language model based agents: A survey," *Science China Information Sciences*, vol. 68, art. no. 121101, 2025, doi: 10.1007/s11432-024-4222-0.

[17] [Authors to confirm], "LLM-based agents for tool learning: A survey," *Data Science and Engineering*, vol. 10, pp. 533–563, Jun. 2025, doi: 10.1007/s41019-025-00296-9.

[18] [Authors to confirm], "Large model-based agents: State-of-the-art, cooperation, security and privacy perspectives," *IEEE Communications Surveys & Tutorials*, vol. 28, pp. 1906–1949, Jun. 2025, doi: 10.1109/COMST.2025.3576176.

[19] C. Packer, S. Wooders, K. Lin, V. Fang, S. G. Patil, I. Stoica, and J. E. Gonzalez, "MemGPT: Towards LLMs as operating systems," arXiv preprint arXiv:2310.08560, 2023.

[20] W. Xu, Z. Liang, K. Mei, H. Gao, J. Tan, and Y. Zhang, "A-Mem: Agentic memory for LLM agents," in *Advances in Neural Information Processing Systems 38 (NeurIPS 2025)*, 2025, arXiv:2502.12110.

[21] P. Rasmussen, P. Paliychuk, T. Beauvais, J. Ryan, and D. Chalef, "Zep: A temporal knowledge graph architecture for agent memory," arXiv preprint arXiv:2501.13956, 2025.

[22] X. Wang, Z. Wang, X. Gao, F. Zhang, Y. Wu, Z. Xu, T. Shi, Z. Wang, S. Li, Q. Qian, R. Yin, C. Lv, X. Zheng, and X. Huang, "Searching for best practices in retrieval-augmented generation," in *Proc. 2024 Conf. Empirical Methods in Natural Language Processing (EMNLP)*, Miami, FL, USA, 2024, pp. 17716–17736, doi: 10.18653/v1/2024.emnlp-main.981.

[23] S. Bruch *et al.*, "An analysis of fusion functions for hybrid retrieval," *ACM Transactions on Information Systems*, vol. 41, no. 2, 2023, doi: 10.1145/3596512. [Confirm full author list at submission.]

[24] [Authors to confirm], "Retrieval-augmented generation for natural language processing: A survey," *Artificial Intelligence Review*, 2026, doi: 10.1007/s10462-026-11605-7.

[25] E. Debenedetti, J. Zhang, M. Balunović, L. Beurer-Kellner, M. Fischer, and F. Tramèr, "AgentDojo: A dynamic environment to evaluate prompt injection attacks and defenses for LLM agents," in *Advances in Neural Information Processing Systems 37 (NeurIPS 2024), Datasets and Benchmarks Track*, 2024.

[26] J. Yang, H. Zhang, F. Li, X. Zou, C. Li, and J. Gao, "Set-of-Mark prompting unleashes extraordinary visual grounding in GPT-4V," arXiv preprint arXiv:2310.11441, 2023.

[27] B. Zheng, B. Gou, J. Kil, H. Sun, and Y. Su, "GPT-4V(ision) is a generalist web agent, if grounded," in *Proc. 41st Int. Conf. Machine Learning (ICML)*, PMLR vol. 235, 2024, pp. 61349–61385.

[28] Y. Lu, J. Yang, Y. Shen, and A. Awadallah, "OmniParser for pure vision based GUI agent," arXiv preprint arXiv:2408.00203, 2024.

[29] Anthropic et al., "Model Context Protocol specification," https://modelcontextprotocol.io, 2024–2025. [Pin spec version at submission.]

[30] SQLite Consortium, "SQLite: Small, fast, self-contained SQL database engine (WAL mode; FTS5 full-text extension)," https://sqlite.org. [Pin version at submission.]

[31] WhiskeySockets, "Baileys: Lightweight full-featured WhatsApp Web + Multi-Device API," software artifact, https://github.com/WhiskeySockets/Baileys. [Pin version and access date at submission.]
