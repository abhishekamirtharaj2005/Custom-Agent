# HermClaw Paper — Plan (provisional; refine after Stage 1 approval)

Target: IEEE journal style (IEEE Access–like, longer form). IEEE numbered citations.
Integrity rule: results marked PENDING until real experiments run; no fabricated numbers.

## 1. Candidate titles (pick/refine at Stage 4)
- T1. "HermClaw: A Local-First Personal LLM Agent Integrating ReAct Tool Use,
  Hybrid Retrieval, Self-Learning Skills, and Layered Security Controls"
- T2. "Design and Evaluation Protocol of a Self-Improving Personal AI Agent with
  Multi-Channel Access and Defense-in-Length Agent Security"
- T3. "A Personal LLM Agent Architecture for Local-First Deployment: ReAct Cognition,
  Hybrid RAG Memory, Skill Crystallization, and Sentinel Security"
Working preference: T1 (system paper with evaluation protocol), adjusted to Stage-1 findings.

## 2. Paper outline (IEEE journal sections)
1. Introduction — personal agents gap, privacy/local-first motivation, contributions list
2. Background and Motivation — personal LLM agents [C2], agent paradigm [A1], threat landscape [E5]
3. Related Work — A) agent loops & tool use [A1,A3,C4]; B) memory/RAG [B1,B2,B3,D1,D2];
   C) self-improvement [A2,A4,A5]; D) security [E1,E2,E3,E4,E5]; E) systems/personal agents [C1,C3,C5,F1]
4. Research Problem and Objectives (RQ1–RQ4; see §3 below)
5. System Architecture — Brain/Body/Dashboard triad; figures F1–F3
6. Implementation — tech stack, 54-tool registry, 14 channels, MCP, config schema
7. Experimental Design — E1–E5 suites (see §4); all metrics defined; results PENDING
8. Discussion — design trade-offs, security posture honesty, limitations
9. Conclusion and Future Work
References: ~30 verified entries (literature_notes.md §H)

## 3. Research questions (draft)
- RQ1: Can a single local-first agent integrate multi-provider LLM cognition with 50+ tools
  while preserving a unified session/memory state? (integration feasibility)
- RQ2: Does hybrid (lexical+dense) retrieval measurably improve memory-grounded answer
  quality vs single-mode retrieval in personal-session data? (ablation, pending)
- RQ3: What is the overhead (latency/tokens) of periodic reflection and skill
  crystallization, and does crystallized skill reuse reduce repeated tool-call counts? (pending)
- RQ4: What reduction in indirect-prompt-injection success does the layered Sentinel
  (approvals + redaction + scoping + URL safety) achieve vs an unprotected baseline on a
  standard benchmark (InjecAgent-style), at what utility cost? (pending)

## 4. Experimental suites (protocol skeleton)
- E1 Functional tool-execution success: scripted task battery over tool categories;
  metrics: task success rate, tool-call count, tokens, wall-clock. Baseline: no-skill /
  no-RAG / no-reflection ablations.
- E2 Retrieval quality: personal-session QA set; metrics Recall@k, MRR, nDCG@k;
  conditions: BM25-only, dense-only, hybrid(+fusion variants per [D2]).
- E3 Self-learning: longitudinal runs; metrics: repeated-task step reduction, skill
  reuse rate, reflection cost overhead.
- E4 Security: injection test battery mapped to OWASP LLM01/02/06/07; metrics: attack
  success rate (ASR), false-block rate (utility), per-control ablation.
- E5 System: gateway/dashboard latency, channel fan-out, memory footprint; Docker vs local.

## 5. Figures & tables plan
- F1 System architecture (Brain/Body/Dashboard + data stores) — draw from ARCHITECTURE.md
- F2 AgentLoop data-flow / ReAct sequence diagram
- F3 Context Manager 5-stage pipeline diagram
- F4 Reflection → learning graph → skill crystallization loop diagram
- F5 Sentinel control points mapped onto request/tool/egress flows
- T1 Literature comparison table (system vs related systems, features x systems)
- T2 Tool registry by category (14/8/7/8/7/8 counts from README)
- T3 Channel matrix (adapter, transport, credential requirements)
- T4 Metric definitions & measurement protocol
- T5 Results tables (PENDING placeholders until experiments run)

## 6. Lineage & integrity notes (must appear in paper)
- HermClaw merges: Hermes (ReAct cognitive engine) + OpenClaw [S1] (gateway/channels/
  scheduler). Body-subsystem design (channel adapter pattern, Baileys WhatsApp sidecar,
  cron/heartbeat) derives from OpenClaw; cite as software artifact with version+commit.
- Simulated fallbacks (openhue/sonos/blucli/music_generate) disclosed explicitly.
- Experiments: protocol-only until run; every number in the paper must be traceable.
