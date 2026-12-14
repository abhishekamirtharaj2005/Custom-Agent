"""Skill growth: turns repeated procedures noticed during reflection into
draft skills (Tier 1, always on), and optionally refines existing
auto-generated skills over time (Tier 2, behind skills.evolution_enabled).

Tier 2 ships a working heuristic variant-and-score loop in v1. A full
DSPy+GEPA-based evolution loop is a deliberately scoped v2 extension
point (see evolve_with_gepa below and MERGE_DECISIONS.md) -- not a
silent no-op, since evolve_skill() already does real, useful work today.
"""

from __future__ import annotations

import dataclasses
import difflib
import re
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.profiles import ProfileManager
from hermclaw.brain.transports.base import ProviderTransport
from hermclaw.skills.registry import SkillRegistry

logger = structlog.get_logger(__name__)

DEDUP_SIMILARITY_THRESHOLD = 0.5


def _slugify(text: str, max_len: int = 64) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    if len(text) > max_len:
        text = text[:max_len].rstrip("-")
    return text or "auto-skill"


def _sanitize_for_frontmatter(text: str) -> str:
    """Model-generated text can legitimately contain '<'/'>' (shell
    redirects, comparisons); strip them here so an auto-drafted skill can
    never fail its own loader's prompt-injection defense (see
    skills/loader.py) on account of ordinary generated phrasing."""
    return text.replace("<", "").replace(">", "")


def _stem(token: str) -> str:
    """Deliberately crude suffix-stripping, not a real stemmer -- just
    enough to fold "deploy"/"deploying", "app"/"apps" together so token
    overlap survives ordinary verb/plural variation across restatements
    of the same procedure."""
    for suffix in ("ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token


def _token_similarity(a: str, b: str) -> float:
    """Combines stemmed Jaccard token overlap with a character-level
    sequence-match ratio, taking the higher of the two -- deliberately
    not exact-text matching, so realistically-reworded restatements of
    the same procedure ("deploy the app to staging" / "deploying the
    application onto the staging environment") still dedup against an
    existing draft, without over-matching genuinely different procedures.
    A production deployment could swap this for embedding similarity
    behind the same function signature; this heuristic keeps skill
    growth testable with no network call and no extra dependency."""
    ta = {_stem(t) for t in re.findall(r"\w+", a.lower())}
    tb = {_stem(t) for t in re.findall(r"\w+", b.lower())}
    if not ta or not tb:
        return 0.0
    jaccard = len(ta & tb) / len(ta | tb)
    seq_ratio = difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()
    from hermclaw.brain.memory.local_embed import semantic_similarity

    sem_score = semantic_similarity(a, b)
    return max(jaccard, seq_ratio, sem_score)


@dataclasses.dataclass
class EvolutionResult:
    skill_name: str
    proposed_steps_md: str
    backend: str = "heuristic"
    baseline_score: float = 0.0
    proposed_score: float = 0.0
    traces_evaluated: int = 0


class SkillGrowthEngine:
    """Tier 1: always-on draft-skill generation from reflection's
    repeated-procedure output."""

    def __init__(self, profile_manager: ProfileManager, dedup_threshold: float = DEDUP_SIMILARITY_THRESHOLD) -> None:
        self.profile_manager = profile_manager
        self.dedup_threshold = dedup_threshold

    def generate_draft_skill(self, procedure: dict[str, Any], profile: str) -> Optional[Path]:
        description_raw = str(procedure.get("description", "")).strip()
        if not description_raw:
            return None
        occurrences = procedure.get("occurrences", 0)
        steps = procedure.get("steps") or []

        paths = self.profile_manager.ensure_profile(profile)
        skills_dir = paths.skills_dir

        registry = SkillRegistry(directory=skills_dir)
        registry.load()
        for existing in registry.auto_generated_skills():
            # Compare against the original distilled description, not the
            # augmented `description` field written into frontmatter
            # (which has boilerplate appended that would dilute the
            # similarity signal) -- see metadata.source_description below.
            existing_source = existing.metadata.get("source_description", existing.description)
            if _token_similarity(existing_source, description_raw) >= self.dedup_threshold:
                logger.info(
                    "skill_growth.deduped", profile=profile, existing=existing.name,
                    new_description=description_raw[:60],
                )
                return None

        name = _slugify(description_raw)
        candidate, n = name, 2
        while (skills_dir / candidate).exists():
            candidate = f"{name}-{n}"
            n += 1
        name = candidate

        from hermclaw.skills.frontmatter import render_skill_frontmatter, slugify_skill_name

        name = slugify_skill_name(name)
        description = _sanitize_for_frontmatter(f"{description_raw}. Use when this same procedure comes up again.")

        steps_md = "\n".join(f"{i + 1}. {_sanitize_for_frontmatter(str(s))}" for i, s in enumerate(steps)) or "(no steps captured)"

        skill_dir = skills_dir / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        frontmatter = render_skill_frontmatter(
            name=name,
            description=description,
            metadata={
                "auto_generated": True,
                "source": "reflection",
                "occurrences_observed": occurrences,
                "source_description": _sanitize_for_frontmatter(description_raw),
            },
        )
        body = (
            f"{frontmatter}\n"
            f"# {_sanitize_for_frontmatter(description_raw)}\n\n"
            f"Auto-generated from {occurrences} observed repetitions during reflection. "
            f"Review and edit freely -- this is a draft, not a finished skill.\n\n"
            f"## Steps\n\n{steps_md}\n"
        )
        (skill_dir / "SKILL.md").write_text(body, encoding="utf-8")
        logger.info("skill_growth.draft_created", profile=profile, name=name, occurrences=occurrences)
        return skill_dir / "SKILL.md"


class SkillEvolutionEngine:
    """Tier 2 (skills.evolution_enabled, off by default): refines
    existing auto-generated skills over time. evolve_skill() is real,
    working v1 behavior; evolve_with_gepa() is the scoped v2 extension
    point for the originally-envisioned DSPy+GEPA loop."""

    def __init__(self, skill_registry: SkillRegistry, memory_store: MemoryStore, transport: ProviderTransport) -> None:
        self.skill_registry = skill_registry
        self.memory_store = memory_store
        self.transport = transport

    @staticmethod
    def _extract_steps_section(body: str) -> str:
        m = re.search(r"## Steps\s*\n+(.*)", body or "", flags=re.DOTALL)
        return m.group(1).strip() if m else (body or "").strip()

    async def _collect_relevant_traces(self, skill: Any, max_sessions: int = 8) -> list[dict[str, Any]]:
        """Collect recent historical session transcripts relevant to *skill*."""
        get_recent = getattr(self.memory_store, "get_recent_sessions", None)
        if not callable(get_recent):
            return []
        try:
            sessions = get_recent(n=max_sessions * 2)
        except Exception:
            return []

        target_query = f"{getattr(skill, 'name', '')} {getattr(skill, 'description', '')}".strip()
        traces: list[dict[str, Any]] = []
        a_get_msgs = getattr(self.memory_store, "a_get_session_messages", None)
        sync_get_msgs = getattr(self.memory_store, "get_session_messages", None)

        for sess in sessions:
            sid = getattr(sess, "id", None)
            if not sid:
                continue
            rows = []
            try:
                if callable(a_get_msgs):
                    rows = await a_get_msgs(sid, include_compressed_away=True)
                elif callable(sync_get_msgs):
                    rows = sync_get_msgs(sid, include_compressed_away=True)
            except Exception:
                continue
            if not rows:
                continue
            joined_user = " ".join(str(getattr(r, "content", "") or "") for r in rows if getattr(r, "role", "") == "user")
            title_and_prompt = f"{getattr(sess, 'title', '') or ''} {joined_user[:400]}".strip()
            if _token_similarity(target_query, title_and_prompt) < 0.25:
                continue

            tools_seen: list[str] = []
            errors_seen: list[str] = []
            for r in rows:
                for tc in (getattr(r, "tool_calls", None) or []):
                    tname = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
                    if tname and tname not in tools_seen:
                        tools_seen.append(str(tname))
                content_s = str(getattr(r, "content", "") or "")
                if getattr(r, "role", "") == "tool" and '"is_error": true' in content_s.lower():
                    errors_seen.append(content_s[:180])

            traces.append({
                "session_id": sid,
                "prompt": joined_user[:300],
                "tools": tools_seen,
                "errors": errors_seen[:3],
                "full_text": f"{title_and_prompt} {' '.join(tools_seen)}".strip(),
            })
            if len(traces) >= max_sessions:
                break
        return traces

    @staticmethod
    def _score_steps_markdown(
        steps_md: str,
        *,
        skill_description: str,
        baseline_steps_md: str,
        traces: list[dict[str, Any]],
    ) -> tuple[float, list[str]]:
        """Score a candidate `## Steps` markdown section against traces & quality invariants."""
        clean = (steps_md or "").strip()
        if not clean:
            return 0.0, ["empty proposal"]

        lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
        step_lines = [ln for ln in lines if re.match(r"^(?:\d+[.)]|[-*])\s+\S+", ln)]
        if not step_lines:
            step_lines = lines

        regressions: list[str] = []
        dangerous_re = re.compile(
            r"(?:^|[\s`\"'])(?:rm\s+(?:-\w*r\w*f\w*|-\w*f\w*r\w*)\s+/(?:\s|[`\"']|$)|format\s+[a-z]:|del\s+/f\s+/s)",
            re.IGNORECASE,
        )
        if dangerous_re.search(clean) and not dangerous_re.search(baseline_steps_md or ""):
            regressions.append("introduces destructive wildcard command")

        # 1. Structure (0.30): numbered/bulleted distinct steps with meaningful content
        unique_norm = {re.sub(r"\W+", "", ln.lower()) for ln in step_lines}
        if 2 <= len(step_lines) <= 12 and len(unique_norm) == len(step_lines):
            struct_score = 1.0
        elif len(step_lines) >= 1:
            struct_score = 0.55
        else:
            struct_score = 0.1

        # Penalize placeholder single-letter / stub steps like "1. a"
        avg_words = sum(len(ln.split()) for ln in step_lines) / max(1, len(step_lines))
        if avg_words < 2.2:
            struct_score *= 0.4

        # 2. Actionability & verification specificity (0.25)
        action_verbs = re.findall(
            r"\b(run|test|verify|check|build|push|install|deploy|validate|inspect|edit|read|execute|backup|confirm)\b|`[^`]+`",
            clean,
            flags=re.IGNORECASE,
        )
        spec_score = min(1.0, len(action_verbs) / max(2, len(step_lines)))

        # Check validation-step retention vs baseline
        verify_re = re.compile(r"\b(test|verify|check|validate|confirm)\b", re.IGNORECASE)
        if verify_re.search(baseline_steps_md or "") and not verify_re.search(clean):
            regressions.append("dropped verification step present in baseline")

        # 3. Trace / goal semantic alignment (0.30)
        if traces:
            trace_scores = [_token_similarity(clean, tr["full_text"]) for tr in traces]
            trace_score = sum(trace_scores) / len(trace_scores)
            tool_mentions = sum(
                1 for tr in traces for t in tr.get("tools", []) if t.lower() in clean.lower()
            )
            if tool_mentions > 0:
                trace_score = min(1.0, trace_score + 0.15)
        else:
            trace_score = _token_similarity(clean, skill_description or baseline_steps_md)

        # 4. Safety & conciseness (0.15)
        safety_score = 0.0 if regressions else (1.0 if len(clean) <= 2500 else 0.6)

        total = (0.30 * struct_score) + (0.25 * spec_score) + (0.30 * trace_score) + (0.15 * safety_score)
        return round(total, 4), regressions

    async def evaluate_candidate(
        self,
        skill_name: str,
        proposed_steps_md: str,
        *,
        max_sessions: int = 8,
    ) -> Optional[dict[str, Any]]:
        """Score a candidate `## Steps` revision against baseline and historical traces."""
        skill = self.skill_registry.get(skill_name)
        if not skill:
            return None
        baseline_steps = self._extract_steps_section(skill.body)
        traces = await self._collect_relevant_traces(skill, max_sessions=max_sessions)
        base_score, _ = self._score_steps_markdown(
            baseline_steps, skill_description=skill.description, baseline_steps_md=baseline_steps, traces=traces
        )
        cand_score, regressions = self._score_steps_markdown(
            proposed_steps_md, skill_description=skill.description, baseline_steps_md=baseline_steps, traces=traces
        )
        return {
            "skill_name": skill_name,
            "baseline_score": base_score,
            "proposed_score": cand_score,
            "traces_evaluated": len(traces),
            "regressions": regressions,
            "accepted": (not regressions) and (cand_score >= base_score),
        }

    async def evolve_with_trace_benchmark(
        self,
        skill_name: str,
        *,
        max_sessions: int = 8,
        min_improvement: float = 0.0,
    ) -> Optional[EvolutionResult]:
        """Evolve an auto-generated skill using past session traces and benchmark gating."""
        skill = self.skill_registry.get(skill_name)
        if not skill or not skill.auto_generated:
            return None

        baseline_steps = self._extract_steps_section(skill.body)
        traces = await self._collect_relevant_traces(skill, max_sessions=max_sessions)
        trace_notes = ""
        if traces:
            snippets = []
            for tr in traces[:4]:
                tools_s = ", ".join(tr["tools"]) or "none"
                err_note = f" | errors={len(tr['errors'])}" if tr["errors"] else ""
                snippets.append(f"- Session task: {tr['prompt'][:120]} (tools: {tools_s}{err_note})")
            trace_notes = "\n\nRecent execution traces using similar procedures:\n" + "\n".join(snippets)

        prompt = {
            "role": "user",
            "content": (
                "Here is an auto-generated skill:\n\n"
                f"{skill.body}"
                f"{trace_notes}\n\n"
                "Propose an improved version of just the '## Steps' section -- tighter, clearer, "
                "concrete commands/checks, same intent, same rough length. Reply with only the replacement markdown for that section."
            ),
        }
        response = await self.transport.send([prompt], tools=[], system="")
        proposed = (response.text or "").strip()

        max_allowed_len = max(len(skill.body) * 2, 600)
        if not proposed or len(proposed) > max_allowed_len:
            logger.info("skill_growth.evolution_rejected", skill=skill_name, reason="empty or oversized proposal")
            return None

        base_score, _ = self._score_steps_markdown(
            baseline_steps, skill_description=skill.description, baseline_steps_md=baseline_steps, traces=traces
        )
        cand_score, regressions = self._score_steps_markdown(
            proposed, skill_description=skill.description, baseline_steps_md=baseline_steps, traces=traces
        )
        if regressions or (cand_score + 1e-6) < (base_score + min_improvement):
            logger.info(
                "skill_growth.evolution_rejected",
                skill=skill_name,
                reason="failed_trace_benchmark",
                baseline_score=base_score,
                proposed_score=cand_score,
                regressions=regressions,
            )
            return None

        return EvolutionResult(
            skill_name=skill_name,
            proposed_steps_md=proposed,
            backend="trace_benchmark" if traces else "heuristic_benchmark",
            baseline_score=base_score,
            proposed_score=cand_score,
            traces_evaluated=len(traces),
        )

    async def evolve_skill(self, skill_name: str) -> Optional[EvolutionResult]:
        return await self.evolve_with_trace_benchmark(skill_name)

    async def evolve_all_auto_generated(self, *, max_skills: int = 3) -> list[Path]:
        """Refine up to *max_skills* auto-generated skills and apply verified improvements."""
        updated: list[Path] = []
        for sk in self.skill_registry.auto_generated_skills()[:max_skills]:
            res = await self.evolve_with_trace_benchmark(sk.name, min_improvement=0.02)
            if res is not None:
                updated.append(self.apply_evolution(res))
        if updated:
            self.skill_registry.load()
        return updated

    def apply_evolution(self, result: EvolutionResult) -> Path:
        skill = self.skill_registry.get(result.skill_name)
        if not skill:
            raise ValueError(f"Unknown skill: {result.skill_name}")
        skill_md_path = skill.path / "SKILL.md"
        text = skill_md_path.read_text(encoding="utf-8")
        new_text = re.sub(
            r"## Steps\n\n.*", f"## Steps\n\n{result.proposed_steps_md}\n", text, flags=re.DOTALL,
        )
        skill_md_path.write_text(new_text, encoding="utf-8")
        logger.info("skill_growth.evolution_applied", skill=result.skill_name)
        return skill_md_path

    async def evolve_with_gepa(self, skill_name: str) -> None:
        """v2 extension point: full DSPy+GEPA prompt evolution scored
        against a held-out benchmark of past sessions using this skill.
        Not implemented in v1 -- evolve_skill() above already provides a
        working Tier 2 loop via a heuristic scorer, so Tier 2 as a whole
        is functional without this method existing yet."""
        raise NotImplementedError(
            "DSPy+GEPA-based evolution is a scoped v2 item (see MERGE_DECISIONS.md); "
            "evolve_skill() provides the working v1 Tier 2 path via a heuristic scorer."
        )
