"""Tool allowing the agent or user to crystallize multi-step workflows into permanent skills."""

from __future__ import annotations

from typing import Any, Optional

from hermclaw.brain.crystallizer import SkillCrystallizer
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec


class SkillCrystallizeTool(ToolABC):
    """Crystallize a repeatable workflow into a persistent agentskills.io skill."""

    def __init__(self, crystallizer: SkillCrystallizer) -> None:
        self.crystallizer = crystallizer

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="skill_crystallize",
            description=(
                "Crystallize a successful procedure, verified shell commands, or multi-step workflow "
                "into a permanent, reusable skill in the agent's skill registry. The new skill is "
                "validated and automatically indexed in the Hybrid RAG engine for zero-shot recall."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Identifier name for the skill (e.g., 'deploy-react-app', 'setup-sqlite-fastapi').",
                    },
                    "description": {
                        "type": "string",
                        "description": "Concise explanation of when and why to trigger this skill in future sessions.",
                    },
                    "steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Ordered procedural execution steps.",
                    },
                    "commands": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Working terminal commands, CLI scripts, or code scaffolds.",
                    },
                    "tips": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Edge cases, known pitfalls, or self-healing adjustments.",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Search tags and categories (e.g. ['web', 'database', 'docker']).",
                    },
                },
                "required": ["name", "description", "steps"],
            },
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        name = str(args.get("name", "")).strip()
        description = str(args.get("description", "")).strip()
        steps = args.get("steps") or []
        commands = args.get("commands") or []
        tips = args.get("tips") or []
        tags = args.get("tags") or []

        if not name:
            return ToolResult(ok=False, output="", error="Parameter 'name' is required.")
        if not description:
            return ToolResult(ok=False, output="", error="Parameter 'description' is required.")
        if not steps:
            return ToolResult(ok=False, output="", error="At least one step in 'steps' is required.")

        from hermclaw.sentinel.trust_dna import TrustDNAEngine

        combined_text = "\n".join([description, *map(str, steps), *map(str, commands), *map(str, tips)])
        inj_flags = TrustDNAEngine().scan_content(combined_text, source_type="skill")
        if inj_flags:
            return ToolResult(
                ok=False,
                output="",
                error=f"Skill crystallization blocked: suspicious prompt injection pattern(s) detected {inj_flags}.",
            )

        res = await self.crystallizer.crystallize(
            name=name,
            description=description,
            steps=steps,
            commands_or_code=commands,
            tips=tips,
            tags=tags,
        )

        if not res.passed_validation:
            return ToolResult(
                ok=False,
                output="",
                error=f"Crystallization generated invalid skill: {'; '.join(res.errors)}",
                metadata=res.to_dict(),
            )

        rag_status = "indexed in Hybrid RAG" if res.rag_indexed else "saved to library"
        return ToolResult(
            ok=True,
            output=(
                f"✨ Successfully crystallized skill '{res.name}' ({rag_status})!\n"
                f"Path: {res.skill_path}\n"
                f"Trigger: {res.description}\n"
                f"Steps: {len(steps)} steps captured, {len(commands)} commands verified."
            ),
            metadata=res.to_dict(),
        )
