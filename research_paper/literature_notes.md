# HermClaw Paper — Literature Research Notes (Stage 2 groundwork)

> Working file. All entries below were verified against primary sources (publisher pages,
> IEEE Xplore, ACM DL, Springer, NeurIPS/ICLR proceedings, arXiv) on 2026-12-14.
> Format: [ID] Authors (Year). Title. Venue. DOI/arXiv. — key findings — relation to HermClaw.

## A. Agent paradigms (core mechanisms HermClaw builds on)

[A1] Yao, S.; Zhao, J.; Yu, D.; Du, N.; Shafran, I.; Narasimhan, K.; Cao, Y. (2023).
     "ReAct: Synergizing Reasoning and Acting in Language Models." ICLR 2023 (notable top 5%).
     arXiv:2210.03629. — Interleaves reasoning traces with actions; outperforms act-only and
     reason-only baselines on HotpotQA/FEVER/ALFWorld/WebShop (e.g., ALFWorld success 71% vs 45%).
     RELATION: HermClaw's brain implements a ReAct-style tool-calling loop (AgentLoop).

[A2] Shinn, N.; Cassano, F.; Berman, E.; Gopinath, A.; Narasimhan, K.; Yao, S. (2023).
     "Reflexion: Language Agents with Verbal Reinforcement Learning." NeurIPS 2023.
     arXiv:2303.11366. DOI:10.52202/075280-0377. — Verbal self-reflection stored in episodic
     memory improves retry success (91% pass@1 HumanEval vs GPT-4's 80%).
     RELATION: HermClaw's periodic reflection (`hermclaw reflect`, trigger_every_n_turns)
     and self-healing error recovery follow this family of ideas, but applied cross-session
     to skill drafting rather than per-task retry.

[A3] Schick, T.; Dwivedi-Yu, J.; Dessì, R.; Raileanu, R.; Lomeli, M.; Hambro, E.;
     Zettlemoyer, L.; Cancedda, N.; Scialom, T. (2023). "Toolformer: Language Models Can
     Teach Themselves to Use Tools." NeurIPS 2023. arXiv:2302.04761. — Self-supervised API-call
     learning; 6.7B model beats GPT-3 (175B) on several zero-shot tasks.
     RELATION: background for tool-augmented LLMs; HermClaw exposes 54 tools instead of
     fine-tuning for tool use (prompting-based selection via `select_tools_for_query`).

[A4] Wang, G.; Xie, Y.; Jiang, Y.; Mandlekar, A.; Xiao, C.; Zhu, Y.; Fan, L.; Anandkumar, A.
     (2023/2024). "Voyager: An Open-Ended Embodied Agent with Large Language Models."
     TMLR 2024. arXiv:2305.16291. — Automatic curriculum + ever-growing skill library of
     executable code + iterative prompting with self-verification; 3.3x more unique items;
     skill library indexed by embeddings (top-5 retrieval, 96.5% accuracy).
     RELATION: HermClaw's skill system (skill_growth, skill_crystallize, SKILL.md registry)
     is a skill-library approach for personal-agent tasks (not embodied games); skills are
     markdown instruction packages rather than executable JS.

[A5] Zhao, A.; Huang, D.; Xu, Q.; Lin, M.; Liu, Y.-J.; Huang, G. (2024).
     "ExpeL: LLM Agents Are Experiential Learners." AAAI-24, 38(17):19632–19642.
     DOI:10.1609/aaai.v38i17.29936. — Gathers experiences, extracts natural-language insights,
     recalls successful trajectories; HotpotQA SR 39% vs ReAct 28%; ALFWorld 59% vs 40%.
     RELATION: closest academic analogue to HermClaw's reflection→insight→skill pipeline.

## B. Memory and context management

[B1] Packer, C.; Wooders, S.; Lin, K.; Fang, V.; Patil, S.G.; Stoica, I.; Gonzalez, J.E. (2023).
     "MemGPT: Towards LLMs as Operating Systems." arXiv:2310.08560 (v2 2024). — Virtual context
     management; main/external context paging via function calls; deep memory retrieval 32.1%→92.5%
     (GPT-4). RELATION: HermClaw's 5-stage Context Manager + SQLite WAL/FTS5 session store +
     vector memory is a tiered-memory design with explicit (non-learned) paging policy.

[B2] Xu, W.; Liang, Z.; Mei, K.; Gao, H.; Tan, J.; Zhang, Y. (2025).
     "A-Mem: Agentic Memory for LLM Agents." NeurIPS 2025. arXiv:2502.12110.
     DOI:10.52202/085713-0593. — Zettelkasten-style dynamic note linking + memory evolution.
     RELATION: HermClaw's learning graph (concept graph with links) resembles the
     knowledge-network organization; but HermClaw links concepts, not episodic notes.

## C. Surveys (framing + related-work backbone)

[C1] Wang, L. et al. (2024). "A Survey on Large Language Model based Autonomous Agents."
     Frontiers of Computer Science 18:186345. DOI:10.1007/s11704-024-40231-1. (Open access;
     2800+ citations.) — Unified agent-construction framework (profile/memory/planning/action).
     RELATION: positions HermClaw's architecture within the standard four-module framework.

[C2] Li, Y. et al. (2024). "Personal LLM Agents: Insights and Survey about the Capability,
     Efficiency and Security." arXiv:2401.05459. — Defines Personal LLM Agents (deeply
     integrated with personal data/devices); intelligence levels L1–L5; surveys architecture,
     efficiency, security. RELATION: HermClaw is precisely a Personal LLM Agent; this survey
     supplies the paper's problem-space vocabulary and gap analysis anchor.

[C3] Xi, Z. et al. (2025). "The Rise and Potential of Large Language Model Based Agents:
     A Survey." Science China Information Sciences 68:121101. DOI:10.1007/s11432-024-4222-0.
     RELATION: secondary survey support for construction/framework/application taxonomy.

[C4] "LLM-Based Agents for Tool Learning: A Survey." Data Science and Engineering 10:533–563
     (2025). DOI:10.1007/s41019-025-00296-9. (Open access.) — Tool retrieval/planning taxonomy;
     benchmarks and safety discussion. RELATION: frames HermClaw's 54-tool registry and
     dynamic tool selection as tool retrieval/planning.

[C5] "Large Model-Based Agents: State-of-the-Art, Cooperation... and Security." IEEE
     Communications Surveys & Tutorials 28:1906–1949 (2025). DOI:10.1109/COMST.2025.3576176.
     RELATION: IEEE-venue authority on agent security/privacy for multi-agent settings
     (supports HermClaw's Sentinel/sub-agent delegation context).

## D. Retrieval-augmented generation (HermClaw Hybrid RAG)

[D1] Wang, L.; Yang, N.; Wei, F. (2024). "Searching for Best Practices in Retrieval-Augmented
     Generation." EMNLP 2024. — Hybrid (BM25+dense) search recommended as best latency/quality
     trade-off; hybrid+HyDE best quality at high latency. RELATION: justifies HermClaw's
     hybrid BM25+vector RAG as evidence-based design choice.

[D2] Bruch, S. et al. (2023). "An Analysis of Fusion Functions for Hybrid Retrieval."
     ACM TOIS 41(2). DOI:10.1145/3596512. — Convex-combination fusion beats RRF in- and
     out-of-domain; RRF parameter-sensitive. RELATION: evaluation-method grounding if we
     ablate HermClaw's fusion function.

[D3] "Retrieval-augmented generation for NLP: a survey." Artificial Intelligence Review
     (Springer, 2026). DOI:10.1007/s10462-026-11605-7. — Sparse/dense/hybrid pipeline taxonomy.
     RELATION: survey backbone for the RAG subsection.

## E. Agent security (HermClaw Sentinel subsystem)

[E1] Zhan, Q. et al. (2024). "InjecAgent: Benchmarking Indirect Prompt Injections in
     Tool-Integrated Large Language Model Agents." ACL Findings 2024. — 1,054 cases;
     ReAct GPT-4 vulnerable 24% (direct), ~2x with reinforced attacks.
     RELATION: motivates approval gates + secret redaction + URL safety in HermClaw.

[E2] Debenedetti, E.; Zhang, J.; Balunović, M.; Beurer-Kellner, L.; Fischer, M.; Tramèr, F.
     (2024). "AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and
     Defenses for LLM Agents." NeurIPS 2024 D&B. — 97 tasks, 629 security test cases;
     extensible attack/defense evaluation. RELATION: candidate evaluation harness for
     HermClaw's security layer.

[E3] Zhang, H. et al. (2025). "Agent Security Bench (ASB): Formalizing and Benchmarking
     Attacks and Defenses in LLM-based Agents." ICLR 2025. — 10 scenarios, 400+ tools,
     27 attack/defense types; highest avg ASR 84.30%. RELATION: broad benchmark; supports
     the paper's claim that personal agents with many tools need defense-in-depth.

[E4] "Adaptive Attacks Break Defenses Against Indirect Prompt Injection Attacks on LLM
     Agents." NAACL Findings 2025. — All 8 tested defenses bypassed (ASR > 50% under
     adaptive attacks). RELATION: bounds what HermClaw's Sentinel can honestly claim;
     motivates layered defenses (approvals + redaction + scoping) rather than any single one.

## F. Protocols and visual grounding (Body subsystem)

[F1] Model Context Protocol (MCP). Anthropic, Nov 2024. Open standard, JSON-RPC 2.0,
     hosts/clients/servers; tools, resources, prompts primitives. https://modelcontextprotocol.io
     RELATION: HermClaw implements both MCP client and stdio MCP server.

[F2] Yang, J.; Zhang, H.; Li, F.; Zou, X.; Li, C.; Gao, J. (2023). "Set-of-Mark Prompting
     Unleashes Extraordinary Visual Grounding in GPT-4V." arXiv:2310.11441.
     RELATION: HermClaw's browser_vision/screen_vision use SoM-style visual grounding.

[F3] Zheng, B. et al. (2024). "GPT-4V(ision) is a Generalist Web Agent, if Grounded"
     (SeeAct). ICML 2024, PMLR 235:61349–61385. — Grounding is the bottleneck for web agents.
     RELATION: frames browser/browser_vision tool design.

[F4] Lu, Y. et al. (2024). "OmniParser for Pure Vision Based GUI Agent." arXiv:2408.00203.
     — Screen parsing into structured elements improves GPT-4V grounding. RELATION: alternative
     approach to HermClaw's accessibility-tree + SoM screenshot pipeline.

## H. Verified bibliography (exact details, IEEE-ready)

[E1-verified] Q. Zhan, Z. Liang, Z. Ying, and D. Kang, "InjecAgent: Benchmarking Indirect
Prompt Injections in Tool-Integrated Large Language Model Agents," in Findings of the
Association for Computational Linguistics: ACL 2024, Bangkok, Thailand, 2024,
pp. 10471–10506. DOI: 10.18653/v1/2024.findings-acl.624. arXiv:2403.02691. (UIUC)

[D1-verified] X. Wang, Z. Wang, X. Gao, F. Zhang, Y. Wu, Z. Xu, T. Shi, Z. Wang, S. Li,
Q. Qian, R. Yin, C. Lv, X. Zheng, and X. Huang, "Searching for Best Practices in
Retrieval-Augmented Generation," in Proc. EMNLP 2024, Miami, FL, USA, 2024,
pp. 17716–17736. DOI: 10.18653/v1/2024.emnlp-main.981. arXiv:2407.01219. (Fudan Univ.)

[E3-verified] H. Zhang, J. Huang, K. Mei, Y. Yao, Z. Wang, C. Zhan, H. Wang, and Y. Zhang,
"Agent Security Bench (ASB): Formalizing and Benchmarking Attacks and Defenses in
LLM-based Agents," in Proc. 13th Int. Conf. Learning Representations (ICLR), 2025.
arXiv:2410.02644. (Zhejiang Univ. + Rutgers Univ.) OpenReview id: V4y0CpX4hK.

[F4-verified] Y. Lu, J. Yang, Y. Shen, and A. Awadallah, "OmniParser for Pure Vision Based
GUI Agent," arXiv preprint arXiv:2408.00203, 2024. (Microsoft Research)

[A4-verified] G. Wang, Y. Xie, Y. Jiang, A. Mandlekar, C. Xiao, Y. Zhu, L. Fan, and
A. Anandkumar, "Voyager: An Open-Ended Embodied Agent with Large Language Models,"
Transactions on Machine Learning Research (TMLR), 2024. arXiv:2305.16291.

[A5-verified] A. Zhao, D. Huang, Q. Xu, M. Lin, Y.-J. Liu, and G. Huang, "ExpeL: LLM Agents
Are Experiential Learners," Proc. AAAI Conf. Artificial Intelligence, vol. 38, no. 17,
pp. 19632–19642, 2024. DOI: 10.1609/aaai.v38i17.29936. arXiv:2308.10144. (Tsinghua)

[A2-verified] N. Shinn, F. Cassano, E. Berman, A. Gopinath, K. Narasimhan, and S. Yao,
"Reflexion: Language Agents with Verbal Reinforcement Learning," in Advances in Neural
Information Processing Systems 36 (NeurIPS 2023), 2023, art. no. 377, pp. 8634–8652.
arXiv:2303.11366.

[B2-verified] W. Xu, Z. Liang, K. Mei, H. Gao, J. Tan, and Y. Zhang, "A-Mem: Agentic Memory
for LLM Agents," in Advances in Neural Information Processing Systems 38 (NeurIPS 2025),
2025. arXiv:2502.12110. DOI: 10.52202/085713-0593. (Rutgers)

[A3-verified] T. Schick, J. Dwivedi-Yu, R. Dessì, R. Raileanu, M. Lomeli, E. Hambro,
L. Zettlemoyer, N. Cancedda, and T. Scialom, "Toolformer: Language Models Can Teach
Themselves to Use Tools," in Advances in Neural Information Processing Systems 36
(NeurIPS 2023), 2023, art. no. 2997, pp. 68539–68551. arXiv:2302.04761. (Meta FAIR)

[B1-verified] C. Packer, S. Wooders, K. Lin, V. Fang, S. G. Patil, I. Stoica, and
J. E. Gonzalez, "MemGPT: Towards LLMs as Operating Systems," arXiv preprint
arXiv:2310.08560, 2023 (v2 2024). (UC Berkeley)

[F2-verified] J. Yang, H. Zhang, F. Li, X. Zou, C. Li, and J. Gao, "Set-of-Mark Prompting
Unleashes Extraordinary Visual Grounding in GPT-4V," arXiv preprint arXiv:2310.11441,
2023. (Microsoft Research)

[F3-verified] B. Zheng, B. Gou, J. Kil, H. Sun, and Y. Su, "GPT-4V(ision) is a Generalist
Web Agent, if Grounded," in Proc. 41st Int. Conf. Machine Learning (ICML), PMLR 235,
2024, pp. 61349–61385. (Ohio State; SeeAct)

[C1-verified] L. Wang et al., "A Survey on Large Language Model based Autonomous Agents,"
Frontiers of Computer Science, vol. 18, art. 186345, 2024.
DOI: 10.1007/s11704-024-40231-1. (Open access)

[C2-verified] Y. Li et al., "Personal LLM Agents: Insights and Survey about the
Capability, Efficiency and Security," arXiv preprint arXiv:2401.05459, 2024.

[C3-verified] Z. Xi et al., "The Rise and Potential of Large Language Model Based Agents:
A Survey," Science China Information Sciences, vol. 68, art. 121101, 2025.
DOI: 10.1007/s11432-024-4222-0.

[C4-verified] "LLM-Based Agents for Tool Learning: A Survey," Data Science and
Engineering, vol. 10, pp. 533–563, 2025. DOI: 10.1007/s41019-025-00296-9. (Open access)

[C5-verified] "Large Model-Based Agents: State-of-the-Art, Cooperation, Security and
Privacy Perspectives," IEEE Communications Surveys & Tutorials, vol. 28, pp. 1906–1949,
2025. DOI: 10.1109/COMST.2025.3576176.

[D2-verified] S. Bruch et al., "An Analysis of Fusion Functions for Hybrid Retrieval,"
ACM Trans. Information Systems, vol. 41, no. 2, 2023. DOI: 10.1145/3596512.

[G1-verified] Y. Shen, K. Song, X. Tan, D. Li, W. Lu, and Y. Zhuang, "HuggingGPT: Solving
AI Tasks with ChatGPT and its Friends in Hugging Face," in Advances in Neural Information
Processing Systems 36 (NeurIPS 2023), 2023, art. no. 1657, pp. 38154–38180.
DOI: 10.52202/075280-1657. arXiv:2303.17580. (Zhejiang Univ. + MSRA)
RELATION: LLM-as-controller for heterogeneous models; parallels HermClaw's multi-provider
model layer and media-generation tools.

[B3-verified] P. Rasmussen, P. Paliychuk, T. Beauvais, J. Ryan, and D. Chalef, "Zep: A
Temporal Knowledge Graph Architecture for Agent Memory," arXiv preprint arXiv:2501.13956,
2025. — Graphiti temporal KG; DMR 94.8% vs MemGPT 93.4%; LongMemEval +18.5% accuracy,
~90% lower latency. RELATION: strongest published baseline family for HermClaw's
learning graph; comparison target for the knowledge-graph memory design.

[E5-verified] OWASP Gen AI Security Project, "OWASP Top 10 for LLM Applications,"
Version 2025 released Nov. 18, 2024; Version 2026 (current) released Aug. 4, 2026.
Entries (2025): LLM01 Prompt Injection; LLM02 Sensitive Information Disclosure;
LLM03 Supply Chain; LLM04 Data and Model Poisoning; LLM05 Improper Output Handling;
LLM06 Excessive Agency; LLM07 System Prompt Leakage; LLM08 Vector and Embedding
Weaknesses; LLM09 Misinformation; LLM10 Unbounded Consumption. Cite the 2026 edition
as current (LLM01 remains Prompt Injection; Excessive Agency rose to LLM03:2026).
RELATION: threat-model framing for the Sentinel subsystem (paper should map Sentinel
controls to LLM01, LLM02, LLM06, LLM07).

[S1-verified] OpenClaw (software artifact). OpenClaw Foundation. https://github.com/openclaw/openclaw
MIT license; Node.js self-hosted Gateway; channels incl. WhatsApp (Baileys), Telegram
(grammY), Slack (Bolt), Discord (discord.js), Signal, iMessage/BlueBubbles, Teams, Matrix,
Feishu, LINE, Mattermost, Nostr, Twitch, Zalo, WebChat; cron/heartbeat automation;
SKILL.md skills; multi-agent routing. Cite as software with version + access date.
RELATION: HermClaw's Body subsystem (gateway, channel adapter pattern, scheduler)
derives from OpenClaw's architecture; upstream attribution required in the paper.

## G. Software artifacts to cite (pin exact versions from requirements.txt / package.json at writing time)
- Sentence-Transformers / FAISS (or the vector store actually used — confirm from code)
- SQLite (WAL mode, FTS5 full-text extension) — cite SQLite docs/version
- @whiskeysockets/baileys (WhatsApp Node sidecar), FastAPI, APScheduler, Typer, Pydantic,
  Playwright, python-telegram-bot, discord.py, slack_bolt, signal-cli-rest-api
- Ollama (local model runtime; OpenAI-compatible API)
- HermClaw itself: 76 commits, single author, first commit 2026-08-04, latest 2026-12-11;
  README points to github.com/abhishekamirtharaj2005/Custom-Agent (confirm canonical URL)

## Z. Open verification items (non-blocking, Stage 8)
- Double-check IEEE Access section-number conventions at formatting time.
- If any 2026-dated survey is cited (e.g., AI Review RAG survey), re-verify final volume/page
  numbers close to submission.
- Sentence-transformers/annoy/faiss citations for vector memory implementation details.
- OpenClaw/Hermes upstream projects: cite as software artifacts (GitHub) with version/commit,
  not as academic papers; check MERGE_DECISIONS.md for exact lineage and attribution.
- OWASP Top 10 for LLM Applications (2023/2025) — security framing cite (verify current version).
- Local inference: Ollama (software artifact); llama.cpp/GGML lineage if needed.
