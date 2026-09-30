"""Dynamic Skill Crystallization Engine for Hermclaw.

Synthesizes complex, verified multi-step workflows, tool calls, and problem
solutions into permanent, reusable skills adhering to the agentskills.io standard.

Newly crystallized skills are:
1. Validated against the agentskills.io spec.
2. Saved to ~/.hermclaw/profiles/<profile>/skills/<name>/SKILL.md.
3. Reloaded into the active SkillRegistry on-the-fly.
4. Indexed in the HybridRAGEngine for semantic zero-shot retrieval.
"""

from __future__ import annotations

import dataclasses
import re
import time
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.brain.rag_engine import HybridRAGEngine
from hermclaw.skills.loader import parse_skill_md
from hermclaw.skills.registry import SkillRegistry

logger = structlog.get_logger(__name__)


def _slugify(text: str, max_len: int = 64) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    if len(text) > max_len:
        text = text[:max_len].rstrip("-")
    return text or "custom-skill"


def _sanitize(text: str) -> str:
    """Strip '<' and '>' to pass agentskills.io prompt-injection defense."""
    return str(text).replace("<", "").replace(">", "").strip()


@dataclasses.dataclass
class CrystallizationResult:
    name: str
    description: str
    skill_path: Path
    passed_validation: bool
    rag_indexed: bool
    body: str
    errors: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "skill_path": str(self.skill_path),
            "passed_validation": self.passed_validation,
            "rag_indexed": self.rag_indexed,
            "errors": self.errors,
        }


class SkillCrystallizer:
    """Turns repeatable multi-step workflows into persistent, validated skills."""

    def __init__(
        self,
        skills_dir: Path,
        skill_registry: Optional[SkillRegistry] = None,
        rag_engine: Optional[HybridRAGEngine] = None,
    ) -> None:
        self.skills_dir = Path(skills_dir)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.skill_registry = skill_registry
        self.rag_engine = rag_engine

    async def crystallize(
        self,
        name: str,
        description: str,
        steps: list[str],
        commands_or_code: Optional[list[str]] = None,
        tips: Optional[list[str]] = None,
        tags: Optional[list[str]] = None,
    ) -> CrystallizationResult:
        """Crystallize a verified procedure into a full agentskills.io SKILL.md."""
        slug = _slugify(name)
        candidate_slug = slug
        counter = 2
        # If directory already exists and isn't auto-generated, find unique name
        while (self.skills_dir / candidate_slug).exists() and not (self.skills_dir / candidate_slug / "SKILL.md").exists():
            candidate_slug = f"{slug}-{counter}"
            counter += 1
        slug = candidate_slug

        desc_clean = _sanitize(description)
        if not desc_clean:
            desc_clean = f"Automated playbook for {slug}."
        if len(desc_clean) > 1024:
            desc_clean = desc_clean[:1021] + "..."

        # Assemble markdown body sections
        steps_md = "\n".join(f"{i + 1}. {_sanitize(s)}" for i, s in enumerate(steps)) if steps else "1. Execute workflow steps as documented."
        
        commands_md = ""
        if commands_or_code:
            cmds_formatted = []
            for c in commands_or_code:
                c_clean = _sanitize(c)
                cmds_formatted.append(f"```bash\n{c_clean}\n```")
            commands_md = "## Verified Commands & Code Scaffolds\n\n" + "\n\n".join(cmds_formatted) + "\n\n"

        tips_md = ""
        if tips:
            tips_list = "\n".join(f"- {_sanitize(t)}" for t in tips)
            tips_md = f"## Self-Healing & Edge Cases\n\n{tips_list}\n\n"

        import yaml

        tag_list = tags or ["general"]
        fm_dict = {
            "name": slug,
            "description": desc_clean,
            "metadata": {
                "auto_generated": True,
                "crystallized": True,
                "source": "dynamic_crystallization",
                "created_at": time.time(),
                "tags": [_sanitize(t) for t in tag_list],
            },
        }
        fm_yaml = yaml.safe_dump(fm_dict, sort_keys=False).strip()
        frontmatter = f"---\n{fm_yaml}\n---\n\n"

        body_content = (
            f"# {_sanitize(name).title()}\n\n"
            f"{desc_clean}\n\n"
            f"## Execution Playbook\n\n"
            f"{steps_md}\n\n"
            f"{commands_md}"
            f"{tips_md}"
            f"---\n"
            f"*Crystallized autonomously by Hermclaw Skill Engine.*\n"
        )

        full_skill_text = frontmatter + body_content

        # Write to destination folder
        skill_dir = self.skills_dir / slug
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_md_path = skill_dir / "SKILL.md"
        skill_md_path.write_text(full_skill_text, encoding="utf-8")

        # Validate with agentskills.io parser
        validation = parse_skill_md(skill_dir)
        passed = validation.passed
        errors = validation.errors if not passed else []

        if not passed:
            logger.error("crystallizer.validation_failed", skill=slug, errors=errors)

        # Reload registry if present
        if self.skill_registry and passed:
            try:
                self.skill_registry.load()
                logger.info("crystallizer.registry_reloaded", skill=slug)
            except Exception as e:
                logger.warning("crystallizer.registry_reload_error", error=str(e))

        # Index in Hybrid RAG Engine
        rag_indexed = False
        if self.rag_engine and passed:
            try:
                await self.rag_engine.index_skill(
                    name=slug,
                    description=desc_clean,
                    body=body_content,
                    metadata={"crystallized": True, "tags": tag_list},
                )
                rag_indexed = True
                logger.info("crystallizer.rag_indexed", skill=slug)
            except Exception as e:
                logger.warning("crystallizer.rag_index_error", error=str(e))

        return CrystallizationResult(
            name=slug,
            description=desc_clean,
            skill_path=skill_md_path,
            passed_validation=passed,
            rag_indexed=rag_indexed,
            body=full_skill_text,
            errors=errors,
        )

    async def crystallize_from_session(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        fallback_name: str = "workflow-crystallization",
    ) -> CrystallizationResult:
        """Extract tool actions, commands, and results from a completed session."""
        steps: list[str] = []
        commands: list[str] = []
        tips: list[str] = []
        extracted_goal = ""

        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "user" and not extracted_goal and len(content) > 5:
                extracted_goal = content.strip()[:100]

            # Inspect tool calls
            tool_calls = m.get("tool_calls") or []
            for tc in tool_calls:
                t_name = tc.get("name", "")
                t_args = tc.get("arguments", {})
                if isinstance(t_args, str):
                    try:
                        import json
                        t_args = json.loads(t_args)
                    except Exception:
                        t_args = {}

                if t_name == "shell":
                    cmd = t_args.get("command", "")
                    if cmd:
                        commands.append(cmd)
                        steps.append(f"Execute shell command: `{cmd}`")
                elif t_name == "file_write":
                    path = t_args.get("path", "")
                    steps.append(f"Write configuration or source code to `{path}`")
                elif t_name:
                    steps.append(f"Use tool `{t_name}` with configured parameters")

        name = extracted_goal if extracted_goal else fallback_name
        description = f"Autonomous playbook crystallized from session '{session_id}' to accomplish: {extracted_goal or fallback_name}."
        tips.append("Validate local directory context and installed dependencies before running.")

        return await self.crystallize(
            name=name,
            description=description,
            steps=steps or ["Perform procedural actions established during session."],
            commands_or_code=commands,
            tips=tips,
            tags=["crystallized", "session-extracted"],
        )
