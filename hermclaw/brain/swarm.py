"""Autonomous Multi-Agent Swarm: sequential pipelines, parallel map-reduce, and debate/consensus.

Provides:
- Specialist Personas:
  - researcher: Web search, docs, paper analysis, literature synthesis.
  - coder: Code execution sandbox, file editing, git control, test execution.
  - desktop_operator: GUI navigation, live screen vision, mouse/keyboard actions.
  - reviewer: Quality audit, security review, syntax validation, synthesis.
- SwarmOrchestrator:
  - execute_swarm_pipeline: ordered specialist pipeline (researcher -> coder -> reviewer)
  - execute_parallel_swarm: concurrent fan-out across roles or subtasks + reviewer synthesis
  - execute_debate_swarm: multi-round parallel peer critique + consensus synthesis
"""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Optional

import structlog

logger = structlog.get_logger(__name__)


@dataclass
class SpecialistPersona:
    role: str
    title: str
    description: str
    system_prompt: str
    preferred_tools: list[str]


SPECIALIST_PERSONAS: dict[str, SpecialistPersona] = {
    "researcher": SpecialistPersona(
        role="researcher",
        title="Senior Research & Intelligence Analyst",
        description="Deep search, web crawling, documentation discovery, and data synthesis.",
        system_prompt=(
            "You are the RESEARCHER in an autonomous multi-agent swarm. "
            "Your objective: Thoroughly investigate the user's objective, search documentation, "
            "gather technical facts, analyze source materials, and produce structured findings."
        ),
        preferred_tools=["web_search", "url_read", "pdf_read", "session_search", "knowledge_vault"],
    ),
    "coder": SpecialistPersona(
        role="coder",
        title="Principal Software Engineer",
        description="Software development, code sandbox execution, file manipulation, and debugging.",
        system_prompt=(
            "You are the CODER in an autonomous multi-agent swarm. "
            "Your objective: Implement robust, production-grade code, edit files accurately, "
            "run sandbox tests, debug errors, and ensure functional correctness."
        ),
        preferred_tools=["code_exec", "file_read", "file_write", "file_edit", "shell", "git", "patch"],
    ),
    "desktop_operator": SpecialistPersona(
        role="desktop_operator",
        title="Desktop Automation & GUI Specialist",
        description="Live screen inspection, window navigation, app launching, mouse and keyboard control.",
        system_prompt=(
            "You are the DESKTOP OPERATOR in an autonomous multi-agent swarm. "
            "Your objective: Control the desktop environment, inspect visible windows, click UI controls, "
            "launch desktop applications, and type or paste inputs reliably."
        ),
        preferred_tools=["computer", "screen_vision", "app_launcher", "clipboard"],
    ),
    "reviewer": SpecialistPersona(
        role="reviewer",
        title="Staff Quality & Security Auditor",
        description="Code review, verification, safety validation, and final executive synthesis.",
        system_prompt=(
            "You are the REVIEWER in an autonomous multi-agent swarm. "
            "Your objective: Audit all outputs for safety, accuracy, edge cases, and completeness. "
            "Synthesize the swarm's collective findings into a crisp, authoritative delivery."
        ),
        preferred_tools=["file_read", "code_exec", "system_info"],
    ),
}


class SwarmOrchestrator:
    """Orchestrates sequential, parallel map-reduce, and debate specialist pipelines."""

    def __init__(
        self,
        agent_executor: Optional[Callable[..., Coroutine[Any, Any, str]]] = None,
    ) -> None:
        """agent_executor: async callable `(prompt, preferred_tools, [working_dir]) -> response_text`."""
        self._executor = agent_executor

    def list_roles(self) -> list[dict[str, Any]]:
        """Return all available specialist personas."""
        return [
            {
                "role": p.role,
                "title": p.title,
                "description": p.description,
                "preferred_tools": p.preferred_tools,
            }
            for p in SPECIALIST_PERSONAS.values()
        ]

    async def _invoke_persona(
        self,
        persona: SpecialistPersona,
        prompt: str,
        *,
        working_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        step_start = time.time()
        ok = True
        error: Optional[str] = None

        if self._executor is not None:
            try:
                sig = inspect.signature(self._executor)
                params = sig.parameters
                accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                if working_dir is not None and ("working_dir" in params or accepts_kwargs):
                    result_text = await self._executor(prompt, persona.preferred_tools, working_dir=working_dir)
                else:
                    result_text = await self._executor(prompt, persona.preferred_tools)
            except Exception as exc:
                ok = False
                error = str(exc)
                result_text = f"Specialist {persona.role} encountered an execution error: {exc}"
        else:
            result_text = (
                f"[{persona.title}] analyzed task. "
                f"Prepared operational output using tools: {', '.join(persona.preferred_tools)}."
            )

        return {
            "role": persona.role,
            "title": persona.title,
            "output": str(result_text or ""),
            "ok": ok,
            "error": error,
            "duration_seconds": round(time.time() - step_start, 3),
        }

    async def execute_swarm_pipeline(
        self,
        task: str,
        roles: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Execute an ordered sequential swarm pipeline across assigned roles."""
        assigned_roles = roles or ["researcher", "coder", "reviewer"]
        pipeline_log: list[dict[str, Any]] = []
        cumulative_context = f"Original Overall Goal: {task}\n"

        logger.info("swarm.pipeline_started", task=task[:60], roles=assigned_roles)
        start_time = time.time()

        for role_key in assigned_roles:
            persona = SPECIALIST_PERSONAS.get(role_key.lower())
            if not persona:
                continue

            role_prompt = (
                f"{persona.system_prompt}\n\n"
                f"=== Swarm Context So Far ===\n{cumulative_context}\n\n"
                f"Your specific duty as {persona.title}: Advance the goal with your specialized toolset. "
                f"Provide concise, actionable results."
            )
            step = await self._invoke_persona(persona, role_prompt)
            pipeline_log.append(step)
            cumulative_context += f"\n--- [{persona.title} Output] ---\n{step['output']}\n"

        total_duration = round(time.time() - start_time, 3)
        return {
            "task": task,
            "mode": "pipeline",
            "roles_executed": assigned_roles,
            "total_duration_seconds": total_duration,
            "steps": pipeline_log,
            "final_synthesis": pipeline_log[-1]["output"] if pipeline_log else "No output.",
        }

    async def execute_parallel_swarm(
        self,
        task: str,
        roles: Optional[list[str]] = None,
        subtasks: Optional[list[Any]] = None,
        *,
        synthesize: bool = True,
        max_concurrent: int = 4,
    ) -> dict[str, Any]:
        """Execute multiple roles or explicit subtasks concurrently, then synthesize."""
        start_time = time.time()
        semaphore = asyncio.Semaphore(max(1, max_concurrent))
        steps_log: list[dict[str, Any]] = []

        # Build parallel work items either from explicit subtasks or from distinct specialist roles
        work_items: list[dict[str, Any]] = []
        if subtasks:
            default_role = (roles[0] if roles else "coder").lower()
            for idx, item in enumerate(subtasks, 1):
                if isinstance(item, dict):
                    prompt_text = str(item.get("prompt") or item.get("task") or "").strip()
                    role_name = str(item.get("role") or default_role).lower()
                    wd = item.get("working_dir")
                    meta = {k: v for k, v in item.items() if k not in ("prompt", "task", "role", "working_dir")}
                else:
                    prompt_text = str(item).strip()
                    role_name = default_role
                    wd = None
                    meta = {}
                persona = SPECIALIST_PERSONAS.get(role_name) or SPECIALIST_PERSONAS["coder"]
                work_items.append({
                    "shard_index": idx,
                    "subtask": prompt_text,
                    "persona": persona,
                    "working_dir": wd,
                    "meta": meta,
                })
        else:
            raw_roles = [r.lower() for r in (roles or ["researcher", "coder"]) if r.lower() in SPECIALIST_PERSONAS]
            worker_roles = [r for r in raw_roles if r != "reviewer"] or raw_roles
            for idx, rname in enumerate(worker_roles, 1):
                persona = SPECIALIST_PERSONAS[rname]
                work_items.append({
                    "shard_index": idx,
                    "subtask": task,
                    "persona": persona,
                    "working_dir": None,
                    "meta": {},
                })

        if not work_items:
            return {
                "task": task,
                "mode": "parallel",
                "roles_executed": [],
                "shard_count": 0,
                "total_duration_seconds": 0.0,
                "steps": [],
                "final_synthesis": "No valid specialist roles or subtasks provided.",
            }

        logger.info("swarm.parallel_started", task=task[:60], shards=len(work_items))

        async def _run_worker(spec: dict[str, Any]) -> dict[str, Any]:
            persona: SpecialistPersona = spec["persona"]
            sub_desc = spec["subtask"]
            shard_prompt = (
                f"{persona.system_prompt}\n\n"
                f"=== Overall Objective ===\n{task}\n\n"
                f"=== Assigned Parallel Shard #{spec['shard_index']} ===\n{sub_desc}\n\n"
                "Focus strictly on your shard and produce clear, verifiable results."
            )
            async with semaphore:
                res = await self._invoke_persona(persona, shard_prompt, working_dir=spec.get("working_dir"))
            res["shard_index"] = spec["shard_index"]
            res["subtask"] = sub_desc
            if spec.get("working_dir"):
                res["working_dir"] = spec["working_dir"]
            res.update(spec.get("meta") or {})
            return res

        worker_results = list(await asyncio.gather(*(_run_worker(w) for w in work_items)))
        steps_log.extend(worker_results)

        executed_roles = [w["role"] for w in worker_results]
        if synthesize and (len(worker_results) > 1 or (roles and "reviewer" in [r.lower() for r in roles])):
            reviewer = SPECIALIST_PERSONAS["reviewer"]
            worker_blocks = [
                f"### Shard #{w['shard_index']} — {w['title']} ({'OK' if w['ok'] else 'ERROR'})\n"
                f"Task: {w['subtask']}\nOutput:\n{w['output']}"
                for w in worker_results
            ]
            synth_prompt = (
                f"{reviewer.system_prompt}\n\n"
                f"=== Overall Goal ===\n{task}\n\n"
                f"=== Parallel Worker Outputs ===\n\n" + "\n\n".join(worker_blocks) + "\n\n"
                "Synthesize, cross-check for gaps or contradictions, and provide one cohesive final answer."
            )
            synth_res = await self._invoke_persona(reviewer, synth_prompt)
            synth_res["shard_index"] = len(worker_results) + 1
            synth_res["subtask"] = "Synthesis & Verification"
            steps_log.append(synth_res)
            executed_roles.append(reviewer.role)
            final_synthesis = synth_res["output"]
        else:
            final_synthesis = "\n\n".join(w["output"] for w in worker_results if w.get("output")) or "No output."

        return {
            "task": task,
            "mode": "parallel",
            "roles_executed": executed_roles,
            "shard_count": len(worker_results),
            "total_duration_seconds": round(time.time() - start_time, 3),
            "steps": steps_log,
            "final_synthesis": final_synthesis,
        }

    async def execute_debate_swarm(
        self,
        task: str,
        roles: Optional[list[str]] = None,
        *,
        rounds: int = 2,
        max_concurrent: int = 4,
    ) -> dict[str, Any]:
        """Run multi-round parallel debate/peer critique followed by reviewer consensus synthesis."""
        start_time = time.time()
        semaphore = asyncio.Semaphore(max(1, max_concurrent))
        rounds_clamped = max(1, min(int(rounds), 4))

        raw_roles = [r.lower() for r in (roles or ["researcher", "coder"]) if r.lower() in SPECIALIST_PERSONAS]
        debaters = [SPECIALIST_PERSONAS[r] for r in raw_roles if r != "reviewer"]
        if len(debaters) < 2:
            debaters = [SPECIALIST_PERSONAS["researcher"], SPECIALIST_PERSONAS["coder"]]

        logger.info("swarm.debate_started", task=task[:60], debaters=[d.role for d in debaters], rounds=rounds_clamped)

        steps_log: list[dict[str, Any]] = []
        round_history: list[dict[str, dict[str, Any]]] = []

        for round_num in range(1, rounds_clamped + 1):
            prev_round = round_history[-1] if round_history else {}

            async def _debate_turn(persona: SpecialistPersona) -> dict[str, Any]:
                if round_num == 1:
                    prompt = (
                        f"{persona.system_prompt}\n\n"
                        f"=== Debate Round 1 (Independent Proposal) ===\nGoal: {task}\n\n"
                        "Present your concrete, well-reasoned proposal from your specialty."
                    )
                else:
                    peer_views = "\n\n".join(
                        f"--- Peer ({p_role}) Proposal ---\n{p_res['output']}"
                        for p_role, p_res in prev_round.items()
                        if p_role != persona.role
                    )
                    own_prev = prev_round.get(persona.role, {}).get("output", "")
                    prompt = (
                        f"{persona.system_prompt}\n\n"
                        f"=== Debate Round {round_num} (Cross-Critique & Refinement) ===\nGoal: {task}\n\n"
                        f"Your Previous Position:\n{own_prev}\n\n"
                        f"Peer Proposals to Critique:\n{peer_views}\n\n"
                        "Identify flaws or blind spots in peer proposals, adopt strong points, "
                        "and output your refined recommendation."
                    )

                async with semaphore:
                    res = await self._invoke_persona(persona, prompt)
                res["round"] = round_num
                return res

            round_results = list(await asyncio.gather(*(_debate_turn(d) for d in debaters)))
            steps_log.extend(round_results)
            round_history.append({r["role"]: r for r in round_results})

        reviewer = SPECIALIST_PERSONAS["reviewer"]
        final_round_map = round_history[-1]
        positions_text = "\n\n".join(
            f"### {res['title']} (Final Round {rounds_clamped})\n{res['output']}"
            for res in final_round_map.values()
        )
        consensus_prompt = (
            f"{reviewer.system_prompt}\n\n"
            f"=== Goal ===\n{task}\n\n"
            f"=== Debate Final Positions ({rounds_clamped} round(s)) ===\n\n{positions_text}\n\n"
            "Resolve disagreements cleanly, weigh risks, and deliver the final consensus solution."
        )
        consensus_res = await self._invoke_persona(reviewer, consensus_prompt)
        consensus_res["round"] = rounds_clamped + 1
        steps_log.append(consensus_res)

        return {
            "task": task,
            "mode": "debate",
            "rounds": rounds_clamped,
            "roles_executed": [d.role for d in debaters] + [reviewer.role],
            "total_duration_seconds": round(time.time() - start_time, 3),
            "steps": steps_log,
            "final_synthesis": consensus_res["output"],
        }
