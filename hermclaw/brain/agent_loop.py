"""HermclawAgent: the ReAct-style tool-calling loop at Hermclaw's core.

One turn = one user message in, zero or more tool round-trips, one final
reply out. Scoped strictly to a single (profile, session) pair for the
whole call -- everything it touches (MemoryStore, IdentityFiles,
SkillRegistry, ToolDispatcher) is a per-profile instance handed in by the
caller, never looked up from a global.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from typing import Any, Optional

import structlog

from hermclaw.brain.memory.store import MemoryStore, MessageRow
from hermclaw.brain.profiles import IdentityFiles
from hermclaw.brain.reflection import reflect as run_reflection
from hermclaw.brain.skill_growth import SkillGrowthEngine
from hermclaw.brain.transports.base import AgentResponse, ProviderTransport, ToolCallRequest, TransportError, Usage
from hermclaw.config import ModelConfig, ReflectionConfig
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ToolDispatcher, ToolResult

logger = structlog.get_logger(__name__)

DEFAULT_MAX_TOOL_ITERATIONS = 0  # 0 or None means unlimited tool iterations per turn


# ---------------------------------------------------------------------------
# Canonical (Anthropic-shaped) content-block helpers, shared with
# context compression, which needs to read the same message shape back
# out of a session to build its flush/summarize prompts.
# ---------------------------------------------------------------------------


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_use_block(tc: ToolCallRequest) -> dict[str, Any]:
    block = {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments}
    sig = getattr(tc, "thought_signature", None)
    if sig:
        block["thought_signature"] = sig
    return block


def tool_result_block(tool_use_id: str, result: ToolResult, extra_note: str = "") -> dict[str, Any]:
    content = result.output if result.ok else (result.error or "Tool execution failed")
    content = str(content)
    if extra_note:
        content = f"{content}\n\n{extra_note}"
    # Truncate large tool outputs to prevent overwhelming small models.
    # gemma4:26b spends reasoning tokens proportional to context size;
    # 50K char PDF outputs cause max_tokens exhaustion.
    MAX_TOOL_RESULT = 4000
    if len(content) > MAX_TOOL_RESULT:
        content = content[:MAX_TOOL_RESULT] + "\n... [output truncated]"
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": content, "is_error": not result.ok}


def assistant_content_from_response(response: AgentResponse) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if response.text:
        blocks.append(text_block(response.text))
    for tc in response.tool_calls:
        blocks.append(tool_use_block(tc))
    return blocks


def rows_to_canonical_messages(rows: list[MessageRow]) -> list[dict[str, Any]]:
    """Reconstruct the canonical message list the transport expects from
    persisted MessageRow history. `role="tool"` rows (our own storage
    convention -- see MemoryStore) become role="user" tool_result blocks,
    matching Anthropic's convention that tool results travel back on the
    user turn."""
    messages: list[dict[str, Any]] = []
    for row in rows:
        if row.role == "tool":
            try:
                blocks = json.loads(row.content)
            except (json.JSONDecodeError, TypeError):
                blocks = [text_block(row.content)]
            messages.append({"role": "user", "content": blocks})
        elif row.role == "assistant" and row.tool_calls:
            blocks: list[dict[str, Any]] = []
            if row.content:
                blocks.append(text_block(row.content))
            for tc in row.tool_calls:
                block = {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]}
                sig = tc.get("thought_signature") or tc.get("thoughtSignature")
                if sig:
                    block["thought_signature"] = sig
                blocks.append(block)
            messages.append({"role": "assistant", "content": blocks})
        else:
            messages.append({"role": row.role, "content": row.content})
    return messages


def add_usage(a: Usage, b: Usage) -> Usage:
    return Usage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cache_read_input_tokens=a.cache_read_input_tokens + b.cache_read_input_tokens,
        cache_creation_input_tokens=a.cache_creation_input_tokens + b.cache_creation_input_tokens,
    )


def approx_token_count(messages: list[dict[str, Any]], system: str) -> int:
    """Cheap 4-chars-per-token estimate used only to decide when to hand
    off to the context compressor -- not billed anywhere, so it doesn't
    need provider-exact tokenization."""
    total_chars = len(system)
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            total_chars += len(content)
        else:
            for block in content:
                total_chars += len(json.dumps(block))
    return total_chars // 4


# ---------------------------------------------------------------------------
# Smart tool selection -- small models (< 30B) choke on 20+ tool defs.
# We always include the ~8 core tools and dynamically add extras based
# on keyword signals in the user message.
# ---------------------------------------------------------------------------

_CORE_TOOLS = {
    "shell", "file_read", "file_write", "web_search",
}

_KEYWORD_TOOLS: dict[str, list[str]] = {
    # keyword -> list of tool names to include
    "file": ["file_edit", "grep_search", "list_dir"],
    "folder": ["list_dir"],
    "directory": ["list_dir"],
    "list": ["list_dir"],
    "system": ["system_info"],
    "cpu": ["system_info"],
    "ram": ["system_info"],
    "disk": ["system_info"],
    "code": ["code_exec", "file_edit", "lsp"],
    "python": ["code_exec", "lsp"],
    "execute": ["code_exec", "shell"],
    "run": ["code_exec", "shell"],
    "remember": ["memory", "session_search"],
    "recall": ["memory", "session_search"],
    "forget": ["memory"],
    "fact": ["memory"],
    "search": ["grep_search", "web_search", "url_read"],
    "grep": ["grep_search"],
    "edit": ["file_edit"],
    "git": ["git"],
    "commit": ["git"],
    "branch": ["git"],
    "push": ["git"],
    "pull": ["git"],
    "repo": ["git"],
    "url": ["url_read", "browser"],
    "website": ["url_read", "browser", "web_search"],
    "browse": ["browser", "url_read"],
    "pdf": ["pdf_read"],
    "image": ["image_generate", "vision"],
    "photo": ["vision", "image_generate"],
    "generate": ["image_generate"],
    "see": ["vision"],
    "look": ["vision"],
    "task": ["kanban", "todo"],
    "kanban": ["kanban"],
    "todo": ["todo"],
    "board": ["kanban"],
    "goal": ["goals"],
    "schedule": ["scheduler"],
    "remind": ["scheduler"],
    "cron": ["scheduler"],
    "timer": ["scheduler"],
    "alarm": ["scheduler", "notify"],
    "speak": ["tts", "transcribe"],
    "say": ["tts"],
    "voice": ["tts", "transcribe"],
    "read aloud": ["tts"],
    "transcrib": ["transcribe"],
    "audio": ["transcribe", "tts"],
    "whisper": ["transcribe"],
    "speech": ["tts", "transcribe"],
    "clipboard": ["clipboard"],
    "copy": ["clipboard"],
    "paste": ["clipboard", "computer"],
    "notify": ["notify"],
    "notification": ["notify"],
    "alert": ["notify"],
    "pet": ["pet"],
    "cat": ["pet"],
    "achievement": ["achievements"],
    "badge": ["achievements"],
    "open": ["app_launcher", "browser", "computer"],
    "launch": ["app_launcher", "computer"],
    "app": ["app_launcher"],
    "notepad": ["app_launcher", "computer"],
    "chrome": ["app_launcher"],
    "whatsapp": ["computer", "app_launcher"],
    "message": ["computer", "notify"],
    "delegate": ["delegate"],
    "learn": ["learning_graph"],
    "concept": ["learning_graph"],
    "graph": ["learning_graph"],
    "knowledge": ["learning_graph"],
    "explore": ["learning_graph"],
    "visualize": ["learning_graph"],
    "connection": ["learning_graph"],
    "confidence": ["learning_graph"],
    "learning": ["learning_graph"],
    "history": ["session_search"],
    "patch": ["patch"],
    "diff": ["patch"],
    "apply": ["patch"],
    "sandbox": ["code_exec"],
    "javascript": ["code_exec"],
    "process": ["process"],
    "background": ["process"],
    "screenshot": ["computer"],
    "screen": ["computer"],
    "live screen": ["computer"],
    "see screen": ["computer"],
    "click": ["computer"],
    "double click": ["computer"],
    "right click": ["computer"],
    "mouse": ["computer"],
    "cursor": ["computer"],
    "keyboard": ["computer"],
    "type": ["computer"],
    "hotkey": ["computer"],
    "shortcut": ["computer"],
    "key": ["computer"],
    "press": ["computer"],
    "scroll": ["computer"],
    "drag": ["computer"],
    "window": ["computer"],
    "windows": ["computer"],
    "focus": ["computer"],
    "desktop": ["computer"],
    "automate": ["computer"],
    "gui": ["computer"],
    "element": ["screen_vision", "computer"],
    "find element": ["screen_vision", "computer"],
    "click element": ["screen_vision", "computer"],
    "watch screen": ["screen_vision", "computer"],
    "macro": ["screen_vision", "computer"],
    "briefing": ["briefing", "system_info", "todo", "goals"],
    "morning": ["briefing", "scheduler"],
    "debrief": ["briefing"],
    "ergonomics": ["briefing"],
    "posture": ["briefing"],
    "focus mode": ["briefing"],
    "vault": ["knowledge_vault"],
    "obsidian": ["knowledge_vault", "learning_graph"],
    "second brain": ["knowledge_vault", "learning_graph"],
    "note": ["knowledge_vault"],
    "notes": ["knowledge_vault"],
    "swarm": ["delegate"],
    "specialist": ["delegate"],
    "jarvis": ["tts", "transcribe"],
    "video": ["video_generate"],
    "animate": ["video_generate"],
    "elevenlabs": ["elevenlabs_tts"],
    "exa": ["exa_search"],
    "tavily": ["tavily_search"],
    "semantic search": ["exa_search"],
    "twitter": ["twitter_search"],
    "tweet": ["twitter_search"],
    "spotify": ["spotify", "music_generate"],
    "music": ["music_generate", "spotify"],
    "song": ["music_generate", "spotify"],
    "beat": ["music_generate"],
    "soundtrack": ["music_generate"],
    "smart home": ["home_assistant", "openhue"],
    "lights": ["openhue", "home_assistant"],
    "hue": ["openhue"],
    "philips hue": ["openhue"],
    "sonos": ["sonos"],
    "speaker": ["sonos"],
    "bluetooth": ["blucli"],
    "blucli": ["blucli"],
    "pair device": ["blucli"],
    "readability": ["web_readability", "url_read"],
    "article": ["web_readability", "url_read"],
    "clean article": ["web_readability"],
    "firecrawl": ["firecrawl_scrape"],
    "crawl": ["firecrawl_scrape"],
    "sitemap": ["firecrawl_scrape"],
    "lsp": ["lsp"],
    "diagnostic": ["lsp"],
    "diagnostics": ["lsp"],
    "hover": ["lsp"],
    "completions": ["lsp"],
    "symbol": ["lsp"],
    "thermostat": ["home_assistant"],
    "home assistant": ["home_assistant"],
    "browser vision": ["browser_vision", "browser"],
    "som": ["browser_vision", "browser"],
    "inspect page": ["browser_vision", "browser"],
    "set of mark": ["browser_vision"],
    "rag": ["rag_search"],
    "codebase": ["rag_search", "grep_search"],
    "index": ["rag_search"],
    "crystallize": ["skill_crystallize"],
    "save skill": ["skill_crystallize"],
    "create skill": ["skill_crystallize"],
    "model": ["model_catalog"],
    "models": ["model_catalog"],
    "switch model": ["model_catalog"],
    "pricing": ["model_catalog"],
    "cost": ["model_catalog"],
    "token usage": ["model_catalog"],
    "context window": ["model_catalog"],
    "what model": ["model_catalog"],
    "which model": ["model_catalog"],
}

# Maximum total tools to send to the model
_MAX_TOOLS = 10


def select_tools_for_query(
    all_specs: list,  # list[ToolSpec]
    user_message: str,
) -> list:  # list[ToolSpec]
    """Pick the most relevant tools for a user message.

    Always includes _CORE_TOOLS. Adds keyword-matched tools first, then
    ranks remaining specs by query-token overlap against tool name and
    description up to _MAX_TOOLS total.
    """
    import re

    msg_lower = user_message.lower()
    selected_names: set[str] = set(_CORE_TOOLS)

    # Add keyword-matched tools
    for keyword, tool_names in _KEYWORD_TOOLS.items():
        if keyword in msg_lower:
            selected_names.update(tool_names)

    # Build the filtered list, preserving registration order
    core = [s for s in all_specs if s.name in _CORE_TOOLS]
    extras = [s for s in all_specs if s.name in selected_names and s.name not in _CORE_TOOLS]

    result = core + extras

    # Semantic/token-overlap fallback against tool names & descriptions so
    # paraphrased prompts still discover tools even without exact keyword hits.
    if len(result) < _MAX_TOOLS:
        query_tokens = {
            t for t in re.findall(r"[a-z0-9]{3,}", msg_lower)
            if t not in {"the", "and", "for", "with", "that", "this", "from", "you", "can", "please", "what", "how"}
        }
        if query_tokens:
            already = {s.name for s in result}
            scored: list[tuple[int, Any]] = []
            for s in all_specs:
                if s.name in already:
                    continue
                haystack = f"{s.name.replace('_', ' ')} {s.description}".lower()
                hay_tokens = set(re.findall(r"[a-z0-9]{3,}", haystack))
                score = len(query_tokens & hay_tokens)
                if score > 0:
                    scored.append((score, s))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            for _score, s in scored[: _MAX_TOOLS - len(result)]:
                result.append(s)

    if len(result) > _MAX_TOOLS:
        result = result[:_MAX_TOOLS]

    logger.debug("agent.tool_selection", total_available=len(all_specs),
                 selected=len(result), names=[s.name for s in result])
    return result


# ---------------------------------------------------------------------------


@dataclasses.dataclass
class ToolCallRecord:
    name: str
    arguments: dict[str, Any]
    result: ToolResult


@dataclasses.dataclass
class AgentTurnResult:
    session_id: str
    text: str
    tool_calls_made: list[ToolCallRecord]
    stop_reason: str
    usage: Usage
    compressed: bool = False


@dataclasses.dataclass
class FallbackEntry:
    transport: ProviderTransport
    model_config: ModelConfig


class HermclawAgent:
    def __init__(
        self,
        profile: str,
        memory_store: MemoryStore,
        identity_files: IdentityFiles,
        skill_registry: SkillRegistry,
        tool_dispatcher: ToolDispatcher,
        transport: ProviderTransport,
        model_config: ModelConfig,
        fallbacks: Optional[list[FallbackEntry]] = None,
        compressor: Optional[Any] = None,  # ContextCompressor; typed loosely to avoid a circular import
        max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS,
        vector_memory: Optional[Any] = None,  # VectorMemory for persistent recall
        context_manager: Optional[Any] = None,  # ContextManager for unlimited context management
        rag_engine: Optional[Any] = None,  # Hybrid RAG Engine
        crystallizer: Optional[Any] = None,  # Skill Crystallizer
    ) -> None:
        self.profile = profile
        self.memory_store = memory_store
        self.identity_files = identity_files
        self.skill_registry = skill_registry
        self.tool_dispatcher = tool_dispatcher
        self.transport = transport
        self.model_config = model_config
        self.fallbacks = fallbacks or []
        self.compressor = compressor
        self.max_tool_iterations = max_tool_iterations
        self.vector_memory = vector_memory
        self.context_manager = context_manager
        self.rag_engine = rag_engine
        self.crystallizer = crystallizer
        self.skill_growth_engine: Optional[SkillGrowthEngine] = None
        self.reflection_config: Optional[ReflectionConfig] = None
        self._turn_count = 0
        self._turns_since_reflection = 0

    async def _send_with_fallback(
        self, messages: list[dict[str, Any]], tools: list[Any], system: str, stream: bool = False,
    ) -> tuple[AgentResponse, ModelConfig]:
        candidates: list[tuple[ProviderTransport, ModelConfig]] = [(self.transport, self.model_config)]
        candidates.extend((f.transport, f.model_config) for f in self.fallbacks)

        last_exc: Optional[Exception] = None
        for i, (transport, model_cfg) in enumerate(candidates):
            try:
                response = await transport.send(messages, tools, system, stream=stream)
                if i > 0:
                    logger.warning(
                        "agent.failed_over", from_provider=candidates[0][0].name,
                        to_provider=transport.name, attempt=i,
                    )
                return response, model_cfg
            except TransportError as exc:
                last_exc = exc
                logger.warning("agent.transport_error", provider=transport.name, attempt=i, error=str(exc))
                continue
        raise TransportError(f"All configured transports failed for this turn. Last error: {last_exc}")

    async def _build_recent_summary(self, current_session_id: str) -> str:
        """Build a compact summary of recent past sessions to inject into
        the system prompt, giving the model cross-session awareness."""
        sessions = await self.memory_store.a_get_recent_sessions(n=5)
        # Exclude the current session from the summary
        past_sessions = [s for s in sessions if s.id != current_session_id]
        if not past_sessions:
            return ""

        parts = []
        for s in past_sessions:
            header = f"Session {s.id[:8]}"
            if s.title:
                header += f" — {s.title}"
            if s.started_at:
                header += f" ({s.started_at})"
            msgs = await self.memory_store.a_get_session_messages(s.id, include_compressed_away=False)
            previews = []
            for m in msgs[:6]:  # first few exchanges only
                if m.role in ("user", "assistant") and m.content:
                    content = m.content[:200].replace("\n", " ")
                    previews.append(f"  {m.role}: {content}")
            parts.append(header + "\n" + "\n".join(previews))

        return "\n\n".join(parts)

    def _audit_tool_call(self, session_id: str, tool_name: str, result: ToolResult) -> None:
        """Log a tool call to the audit system (best-effort, non-blocking)."""
        try:
            from hermclaw.security.audit import get_audit_logger
            risk = "high" if tool_name in ("shell", "browser", "app_launcher", "code_exec") else "low"
            get_audit_logger().log(
                event_type="tool_call",
                tool_name=tool_name,
                session_id=session_id,
                profile=self.profile,
                details={"ok": result.ok, "output_len": len(result.output)},
                risk_level=risk,
                outcome="success" if result.ok else "failure",
            )
        except Exception:
            pass  # Audit is best-effort, never break the main loop

    async def _record_tool_event(self, session_id: str, tc: ToolCallRequest, result: ToolResult) -> None:
        """Record tool execution in ContextManager, tracking files, decisions, and errors."""
        if not self.context_manager:
            return
        meta = {"name": tc.name, "ok": result.ok, "arguments": tc.arguments}
        output_snippet = result.output[:500] if result.ok else (result.error or "")[:500]
        content = f"Tool {tc.name} executed: {output_snippet}"

        if tc.name in ("file_write", "file_edit", "patch") and result.ok:
            path = tc.arguments.get("path") or tc.arguments.get("file_path") or tc.arguments.get("target")
            if path:
                meta["path"] = str(path)

        ev_type = tc.name if result.ok else "error"
        try:
            await self.context_manager.record_event(
                session_id=session_id,
                event_type=ev_type,
                content=content,
                role="tool",
                metadata=meta,
            )
        except Exception as exc:
            logger.debug("agent.record_tool_event_failed", error=str(exc))

    async def _auto_recall(self, user_message: str) -> list[str]:
        """Search vector memory for context relevant to the user's message.
        Returns a list of relevant fact strings, or empty list."""
        if not self.vector_memory:
            return []
        try:
            results = await self.vector_memory.search(user_message, limit=5)
            if not results:
                return []
            facts = []
            for r in results:
                sim = r.get("similarity", 0)
                if sim < 0.3:  # skip low-relevance matches
                    continue
                content = r.get("content", "")
                # Clean up the stored format
                if content.startswith("User said: "):
                    content = content[11:]  # strip prefix
                facts.append(content)
            return facts
        except Exception as exc:
            logger.debug("agent.auto_recall_failed", error=str(exc))
            return []

    async def _auto_save(self, session_id: str, user_message: str, assistant_text: str) -> None:
        """Extract and persist important facts from the conversation.
        Runs best-effort after each turn — never blocks the response."""
        if not self.vector_memory or not assistant_text:
            return
        try:
            # Save user's key statements (preferences, personal info, requests)
            user_lower = user_message.lower().strip()

            # Don't save questions — only save statements
            is_question = user_lower.startswith(("do you", "can you", "what", "how", "why", "where",
                                                  "when", "who", "which", "is there", "are there",
                                                  "does", "did", "will", "would", "could", "should"))

            save_triggers = [
                "my name is", "i am ", "i'm ", "i like", "i prefer", "i want",
                "i need", "i live", "i work", "don't forget", "please remember",
                "call me", "my favorite", "i use", "i have", "my email",
                "my phone", "my address", "i study", "my age",
                "remember that", "remember this", "note that",
            ]
            should_save = not is_question and any(trigger in user_lower for trigger in save_triggers)

            if should_save:
                # Determine category
                if any(t in user_lower for t in ["my name", "call me", "i am", "i'm", "my age", "i live", "i work", "i study"]):
                    category = "user_info"
                elif any(t in user_lower for t in ["i like", "i prefer", "my favorite", "i use"]):
                    category = "user_preference"
                else:
                    category = "user_request"

                await self.vector_memory.store(
                    f"User said: {user_message}",
                    category=category,
                    metadata={"session_id": session_id, "type": "auto_saved"},
                )
                logger.info("agent.auto_saved_memory", category=category, preview=user_message[:80])

                # Also persist to USER.md for durable cross-session context
                try:
                    self.identity_files.append_user_facts([user_message.strip()])
                except Exception:
                    pass

            # Every 5 turns, save a conversation summary
            self._turn_count += 1
            if self._turn_count % 5 == 0 and assistant_text:
                summary = f"Conversation context (turn {self._turn_count}): User asked about '{user_message[:100]}'. Agent responded about '{assistant_text[:100]}'"
                await self.vector_memory.store(summary, category="conversation", metadata={"session_id": session_id})

            # Auto-index solution in RAG if assistant provided actionable code/guidance
            if self.rag_engine is not None and assistant_text and len(assistant_text) > 40:
                try:
                    await self.rag_engine.index_solution(
                        goal=user_message[:100],
                        solution_summary=assistant_text[:600],
                        session_id=session_id,
                    )
                except Exception:
                    pass

        except Exception as exc:
            logger.debug("agent.auto_save_failed", error=str(exc))

    async def _auto_reflect(self, session_id: str, user_message: str) -> None:
        """Run the reflection engine when triggered by keyword or turn count.
        
        This enables two paths for skill auto-generation:
        1. Explicit: User says "reflect" in chat -> immediate reflection
        2. Automatic: Every `trigger_every_n_turns` turns -> background reflection
        
        Both paths feed into SkillGrowthEngine.generate_draft_skill().
        """
        import asyncio

        if not self.skill_growth_engine:
            return

        msg_lower = user_message.lower()
        explicit_trigger = any(kw in msg_lower for kw in ("reflect", "reflection", "what patterns"))
        
        self._turns_since_reflection += 1
        periodic_trigger = False
        if self.reflection_config and self.reflection_config.enabled:
            if self._turns_since_reflection >= self.reflection_config.trigger_every_n_turns:
                periodic_trigger = True

        if not explicit_trigger and not periodic_trigger:
            return

        # Give local model servers (Ollama) time to finish the previous
        # response before sending the reflection request. Ollama can only
        # handle one concurrent request per model.
        await asyncio.sleep(3)

        try:
            result = await run_reflection(
                profile=self.profile,
                memory_store=self.memory_store,
                identity_files=self.identity_files,
                skill_growth_engine=self.skill_growth_engine,
                transport=self.transport,
                n_sessions=5,  # keep transcript small for local models
            )
            self._turns_since_reflection = 0
            logger.info(
                "agent.auto_reflect_completed",
                trigger="explicit" if explicit_trigger else "periodic",
                sessions_reviewed=result.sessions_reviewed,
                facts_saved=len(result.facts_saved),
                user_facts_saved=len(result.user_facts_saved),
                procedures_found=len(result.procedures_handed_to_skill_growth),
                drafts_created=len(result.draft_skills_created),
            )
            # Reload the skill registry so newly created skills are visible immediately
            if result.draft_skills_created:
                self.skill_registry.load()
                logger.info("agent.skills_reloaded", new_skills=result.draft_skills_created)
        except Exception as exc:
            logger.warning("agent.auto_reflect_failed", error=str(exc))

    async def run_turn(self, session_id: str, user_message: str, stream: bool = False) -> AgentTurnResult:
        await self.memory_store.a_add_message(session_id, "user", user_message)

        # Context manager event & task state initialization
        task_state = None
        if self.context_manager is not None:
            try:
                task_state = self.context_manager.initialize_task_from_prompt(session_id, user_message)
                await self.context_manager.record_event(
                    session_id=session_id,
                    event_type="user_message",
                    content=user_message,
                    role="user",
                )
            except Exception as exc:
                logger.debug("agent.context_manager_init_failed", error=str(exc))

        history_rows = await self.memory_store.a_get_session_messages(session_id, include_compressed_away=False)
        messages = rows_to_canonical_messages(history_rows)

        recent_summary = await self._build_recent_summary(session_id)

        # Hybrid RAG: retrieve relevant skills, workspace code, and past solutions
        rag_context_block = ""
        if self.rag_engine is not None:
            try:
                rag_results = await self.rag_engine.query(user_message, limit=3)
                if rag_results:
                    rag_context_block = self.rag_engine.format_context_block(rag_results)
                    logger.info("agent.rag_retrieved", count=len(rag_results))
            except Exception as exc:
                logger.debug("agent.rag_query_failed", error=str(exc))

        system_prompt = self.identity_files.assemble_system_prompt(
            recent_summary=recent_summary,
            skills_compact=self.skill_registry.compact_listing()
        )
        if rag_context_block:
            system_prompt = f"{system_prompt}\n\n{rag_context_block}"

        # Budgeted context construction or fallback to raw recalled facts injection
        if self.context_manager is not None:
            try:
                messages = await self.context_manager.build_budgeted_context(
                    session_id=session_id,
                    user_message=user_message,
                    system_prompt=system_prompt,
                    all_messages=messages,
                    model_config=self.model_config,
                )
            except Exception as exc:
                logger.warning("agent.budgeted_context_failed_fallback", error=str(exc))
        else:
            recalled_facts = await self._auto_recall(user_message)
            if recalled_facts and messages:
                facts_text = "\n".join(f"- {f}" for f in recalled_facts)
                augmented_content = (
                    f"{user_message}\n\n"
                    f"[Your memory recalls these relevant facts about the user. "
                    f"USE them in your response:]\n{facts_text}"
                )
                if messages[-1].get("role") == "user":
                    messages[-1] = {"role": "user", "content": augmented_content}
                logger.info("agent.memory_recalled", facts_count=len(recalled_facts))

        all_tools = self.tool_dispatcher.specs()
        tools = select_tools_for_query(all_tools, user_message)

        compressed = False
        if self.context_manager is not None:
            if self.context_manager.should_compress_context(messages, system_prompt, self.model_config):
                _summary, continuation_msgs = await self.context_manager.compress_and_create_continuation(
                    session_id=session_id,
                    working_messages=messages,
                )
                messages = continuation_msgs
                compressed = True
                logger.info("agent.context_compressed_by_manager", session_id=session_id)
        elif self.compressor is not None:
            token_estimate = approx_token_count(messages, system_prompt)
            if self.compressor.should_compress(self.model_config, token_estimate):
                comp_result = await self.compressor.compress(
                    transport=self.transport,
                    profile=self.profile,
                    session_id=session_id,
                    messages=messages,
                    message_rows=history_rows,
                    model_config=self.model_config,
                )
                session_id = comp_result.new_session_id
                messages = comp_result.new_messages
                compressed = True

        final_text = ""
        final_stop = "end_turn"
        total_usage = Usage()
        tool_records: list[ToolCallRecord] = []

        iteration = 0
        consecutive_identical_calls = 0
        last_signature: Optional[tuple] = None

        while True:
            # If an explicit positive limit is set, stop when reached.
            # 0 or None means unlimited tool iterations.
            if self.max_tool_iterations and self.max_tool_iterations > 0 and iteration >= self.max_tool_iterations:
                logger.warning("agent.max_tool_iterations_reached", session_id=session_id, limit=self.max_tool_iterations)
                final_stop = "max_tool_iterations"
                if tool_records and not final_text:
                    parts = []
                    for tr in tool_records:
                        if tr.result.ok and tr.result.output:
                            parts.append(f"[{tr.name}]: {tr.result.output[:500]}")
                    if parts:
                        final_text = "Here are the results from the tools I used:\n\n" + "\n\n".join(parts)
                    else:
                        final_text = "I used several tools but couldn't produce a final answer. Please try rephrasing your question."
                break

            # Stream response deltas when requested
            use_stream = stream

            # Retry up to 2 times if model returns completely empty
            response = None
            for retry in range(3):
                try:
                    resp_candidate, _used_model_cfg = await self._send_with_fallback(
                        messages, tools, system_prompt, stream=(use_stream and retry == 0),
                    )
                except TransportError as exc:
                    if tool_records and iteration > 0:
                        logger.warning("agent.transport_error_after_tools", iteration=iteration, error=str(exc))
                        summary_parts = []
                        for rec in tool_records:
                            status = "✓" if rec.result.ok else "✗"
                            output = rec.result.output[:300] if rec.result.output else (rec.result.error or "")[:300]
                            summary_parts.append(f"{status} **{rec.name}**: {output}")
                        final_text = (
                            "I executed the requested action(s), but the model timed out while generating the final message:\n\n"
                            + "\n\n".join(summary_parts)
                        )
                        final_stop = "timeout_after_tools"
                        await self.memory_store.a_add_message(session_id, "assistant", final_text)
                        return AgentTurnResult(
                            session_id=session_id,
                            text=final_text,
                            tool_calls_made=tool_records,
                            stop_reason=final_stop,
                            usage=total_usage,
                            compressed=compressed,
                        )
                    raise
                total_usage = add_usage(total_usage, resp_candidate.usage)

                if resp_candidate.text.strip() or resp_candidate.tool_calls:
                    response = resp_candidate
                    break

                # Don't retry on max_tokens — the context is too full, retrying won't help
                if resp_candidate.stop_reason == "max_tokens":
                    logger.warning("agent.max_tokens_hit", iteration=iteration)
                    if self.context_manager is not None:
                        _summary, continuation_msgs = await self.context_manager.compress_and_create_continuation(
                            session_id=session_id,
                            working_messages=messages,
                        )
                        messages = continuation_msgs
                        compressed = True
                        logger.info("agent.auto_compressed_on_max_tokens", session_id=session_id)
                        continue
                    # If we have tool results from previous iterations, summarize them
                    if tool_records:
                        summary_parts = []
                        for rec in tool_records:
                            status = "✓" if rec.result.ok else "✗"
                            output = rec.result.output[:200] if rec.result.output else (rec.result.error or "")[:200]
                            summary_parts.append(f"{status} {rec.name}: {output}")
                        response = resp_candidate
                        response = dataclasses.replace(response,
                            text="Here are the results from the tools I used:\n\n" + "\n".join(summary_parts),
                            stop_reason="end_turn")
                    else:
                        if len(messages) > 2:
                            response = dataclasses.replace(resp_candidate,
                                text="The conversation history in this session has filled the local model's context window. Please start a **New Session** (using the **+** button in the top left sidebar) to run this task with a clean, full context window.",
                                stop_reason="end_turn")
                        else:
                            response = dataclasses.replace(resp_candidate,
                                text="I ran into a context length limit. Could you try a shorter request, or switch to a cloud model with a larger context window?",
                                stop_reason="end_turn")
                    break

                logger.warning("agent.empty_response_retry", retry=retry + 1,
                               iteration=iteration, stop_reason=resp_candidate.stop_reason)

            if response is None:
                # All retries returned empty. If this is the first iteration
                # (no tools used yet), try to produce a helpful fallback.
                logger.warning("agent.all_retries_empty", iteration=iteration)
                final_text = (
                    "I'm having trouble processing that request right now. "
                    "Could you try rephrasing it or breaking it into simpler steps?"
                )
                final_stop = "empty_response"
                await self.memory_store.a_add_message(session_id, "assistant", final_text)
                break

            if response.tool_calls:
                # Detect runaway identical tool loops (e.g. calling exact same tool with identical args)
                call_sig = tuple((tc.name, json.dumps(tc.arguments, sort_keys=True)) for tc in response.tool_calls)
                loop_steering_note = ""
                if call_sig and call_sig == last_signature:
                    consecutive_identical_calls += 1
                    if consecutive_identical_calls >= 3:
                        logger.warning("agent.stuck_in_identical_tool_loop", count=consecutive_identical_calls + 1, tool=call_sig[0][0])
                        final_text = (
                            f"Halting: The model executed the identical tool `{call_sig[0][0]}` "
                            f"{consecutive_identical_calls + 1} times in a row without making progress or modifying arguments."
                        )
                        final_stop = "loop_detected"
                        await self.memory_store.a_add_message(session_id, "assistant", final_text)
                        break
                    else:
                        logger.warning("agent.identical_tool_call_detected", count=consecutive_identical_calls + 1, tool=call_sig[0][0])
                        loop_steering_note = (
                            f"[CRITICAL LOOP DETECTED - Attempt {consecutive_identical_calls + 1}]:\n"
                            f"You have invoked `{call_sig[0][0]}` with identical arguments {consecutive_identical_calls + 1} times in a row.\n"
                            "DO NOT repeat this identical call again. You MUST modify your arguments, use a different tool, "
                            "or explain the situation directly to the user."
                        )
                else:
                    consecutive_identical_calls = 0
                    last_signature = call_sig

                assistant_blocks = assistant_content_from_response(response)
                messages.append({"role": "assistant", "content": assistant_blocks})
                await self.memory_store.a_add_message(
                    session_id, "assistant", response.text,
                    tool_calls=[dataclasses.asdict(tc) for tc in response.tool_calls],
                )

                result_blocks = []

                # Parallel execution when multiple tool calls arrive
                if len(response.tool_calls) > 1:
                    try:
                        from hermclaw.brain.parallel_exec import execute_parallel
                        par_result = await execute_parallel(
                            self.tool_dispatcher,
                            [{"name": tc.name, "arguments": tc.arguments, "id": tc.id} for tc in response.tool_calls],
                            max_concurrent=5,
                        )
                        for tc, pr in zip(response.tool_calls, par_result.results):
                            result = pr["result"]
                            tool_records.append(ToolCallRecord(name=tc.name, arguments=tc.arguments, result=result))
                            result_blocks.append(tool_result_block(tc.id, result, extra_note=loop_steering_note))
                            self._audit_tool_call(session_id, tc.name, result)
                            if self.context_manager:
                                await self._record_tool_event(session_id, tc, result)
                        if par_result.speedup > 1.2:
                            logger.info("agent.parallel_speedup", speedup=par_result.speedup,
                                        parallel_s=par_result.total_time_s, sequential_s=par_result.sequential_time_s)
                    except ImportError:
                        # Fallback to sequential
                        for tc in response.tool_calls:
                            result = await self.tool_dispatcher.dispatch(tc.name, tc.arguments)
                            tool_records.append(ToolCallRecord(name=tc.name, arguments=tc.arguments, result=result))
                            result_blocks.append(tool_result_block(tc.id, result, extra_note=loop_steering_note))
                            self._audit_tool_call(session_id, tc.name, result)
                            if self.context_manager:
                                await self._record_tool_event(session_id, tc, result)
                else:
                    for tc in response.tool_calls:
                        result = await self.tool_dispatcher.dispatch(tc.name, tc.arguments)
                        tool_records.append(ToolCallRecord(name=tc.name, arguments=tc.arguments, result=result))
                        result_blocks.append(tool_result_block(tc.id, result, extra_note=loop_steering_note))
                        self._audit_tool_call(session_id, tc.name, result)
                        if self.context_manager:
                            await self._record_tool_event(session_id, tc, result)

                messages.append({"role": "user", "content": result_blocks})
                await self.memory_store.a_add_message(session_id, "tool", json.dumps(result_blocks))
                iteration += 1
                continue

            # Model produced a text response (possibly alongside tool calls on some providers)
            final_text = response.text
            final_stop = response.stop_reason

            # Fallback: if model returned empty text but we have tool results,
            # synthesize a useful response from the tool outputs. Small models
            # (gemma4, etc.) sometimes return empty content after tool use.
            if not final_text.strip() and tool_records:
                parts = []
                for tr in tool_records:
                    if tr.result.ok and tr.result.output:
                        parts.append(tr.result.output[:2000])
                    elif tr.result.error:
                        parts.append(f"Error from {tr.name}: {tr.result.error}")
                if parts:
                    final_text = "Here's what I found:\n\n" + "\n\n".join(parts)
                else:
                    final_text = "I ran the tools but they didn't produce output. Could you try rephrasing?"
                logger.info("agent.synthesized_response", reason="empty_model_text", tools_used=[tr.name for tr in tool_records])

            await self.memory_store.a_add_message(session_id, "assistant", final_text)
            break

        await self.memory_store.a_update_session_usage(session_id, token_delta=total_usage.total_tokens)

        # Auto-save: persist important facts from this turn to long-term memory
        await self._auto_save(session_id, user_message, final_text)

        # Context manager event & checkpointing
        if self.context_manager is not None:
            try:
                await self.context_manager.record_event(
                    session_id=session_id,
                    event_type="assistant_response",
                    content=final_text,
                    role="assistant",
                )
                state = self.context_manager.get_task_state(session_id)
                if state:
                    self.context_manager.save_task_state(state)
                    chk_freq = getattr(self.context_manager.config, "checkpoint_frequency", 1)
                    if chk_freq > 0 and (self._turn_count % chk_freq == 0):
                        self.context_manager.save_checkpoint(
                            session_id=session_id,
                            milestone=f"turn_{self._turn_count}",
                            working_memory=messages,
                            metadata={"final_stop": final_stop, "tools_used": [t.name for t in tool_records]},
                        )
            except Exception as exc:
                logger.debug("agent.context_manager_post_turn_failed", error=str(exc))

        # Auto-reflect: run the reflection engine periodically or on-demand
        await self._auto_reflect(session_id, user_message)

        return AgentTurnResult(
            session_id=session_id, text=final_text, tool_calls_made=tool_records,
            stop_reason=final_stop, usage=total_usage, compressed=compressed,
        )
