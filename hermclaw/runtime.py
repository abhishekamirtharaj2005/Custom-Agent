"""Builds a fully-wired HermclawAgent for one profile from a validated
HermclawConfig. Used by both body/gateway.py (channels + scheduler) and
cli.py (`hermclaw chat` / `hermclaw reflect`), so the two entry points
can never wire a profile up differently by accident.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Optional

import structlog

from hermclaw.body.mcp_client import McpClientManager
from hermclaw.brain.agent_loop import FallbackEntry, HermclawAgent
from hermclaw.brain.memory.compressor import ContextCompressor
from hermclaw.brain.memory.context_manager import ContextManager
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.memory.vector_memory import MemoryManageTool, VectorMemory
from hermclaw.brain.profiles import IdentityFiles, ProfileManager, ProfilePaths
from hermclaw.brain.skill_growth import SkillGrowthEngine
from hermclaw.brain.transports import MissingCredentialsError, build_transport
from hermclaw.config import HermclawConfig
from hermclaw.security.secrets import resolve_env_ref
from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.approvals import build_approval_gate
from hermclaw.tools.base import ToolDispatcher
from hermclaw.tools.browser_tool import BrowserTool
from hermclaw.tools.delegate_tool import DelegateTool
from hermclaw.tools.file_tools import (
    FileEditTool,
    FileReadTool,
    FileWriteTool,
    GrepSearchTool,
    ListDirTool,
)
from hermclaw.tools.achievements import AchievementsTool
from hermclaw.tools.app_launcher import AppLauncherTool
from hermclaw.tools.clipboard_tool import ClipboardTool
from hermclaw.tools.git_tool import GitTool
from hermclaw.tools.goals_tool import GoalsTool
from hermclaw.tools.media_tools import ImageGenerateTool, VisionTool
from hermclaw.tools.memory_search import SessionSearchTool
from hermclaw.tools.notify_tool import NotifyTool
from hermclaw.tools.pdf_tool import PDFTool
from hermclaw.tools.scheduler_tool import SchedulerTool
from hermclaw.tools.shell import ShellTool
from hermclaw.tools.system_info import SystemInfoTool
from hermclaw.tools.task_tools import KanbanTool, TodoTool
from hermclaw.tools.tts_tool import TTSTool, TranscriptionTool
from hermclaw.tools.patch_tool import PatchTool
from hermclaw.tools.code_exec import CodeSandboxTool, ProcessManagerTool, ComputerUseTool
from hermclaw.tools.lsp_tool import LSPTool
from hermclaw.tools.media_extra import (
    VideoGenerateTool, ElevenLabsTTS, ExaSearchTool, TavilySearchTool, MusicGenerateTool,
)
from hermclaw.tools.virtual_pet import VirtualPetTool
from hermclaw.tools.web_tools import UrlReadTool, WebSearchTool, WebReadabilityTool, FirecrawlScrapeTool
from hermclaw.tools.protocol_tools import (
    TwitterSearchTool, SpotifyTool, HomeAssistantTool, PhilipsHueTool, SonosTool, BluetoothTool,
)
from hermclaw.tools.model_catalog_tool import ModelCatalogTool

logger = structlog.get_logger(__name__)


@dataclasses.dataclass
class AgentRuntime:
    profile: str
    paths: ProfilePaths
    memory_store: MemoryStore
    identity_files: IdentityFiles
    skill_registry: SkillRegistry
    skill_growth_engine: SkillGrowthEngine
    tool_dispatcher: ToolDispatcher
    agent: HermclawAgent
    mcp_manager: Optional[McpClientManager] = None
    vector_memory: Optional[VectorMemory] = None
    context_manager: Optional[ContextManager] = None
    rag_engine: Optional[Any] = None
    crystallizer: Optional[Any] = None
    learning_graph: Optional[Any] = None
    web_policy: Optional[WebSearchPolicy] = None

    async def aclose(self) -> None:
        if self.mcp_manager is not None:
            await self.mcp_manager.close()
        if self.vector_memory is not None:
            self.vector_memory.close()
        if self.rag_engine is not None:
            self.rag_engine.close()
        if self.context_manager is not None:
            self.context_manager.close()
        if self.learning_graph is not None:
            self.learning_graph.close()
        self.memory_store.close()


async def build_agent_runtime(
    profile: str,
    config: HermclawConfig,
    profile_manager: Optional[ProfileManager] = None,
) -> AgentRuntime:
    pm = profile_manager or ProfileManager()
    paths = pm.ensure_profile(profile)

    memory_store = MemoryStore(paths.state_db)
    identity_files = IdentityFiles(
        paths, memory_char_limit=config.brain.memory.memory_char_limit, user_char_limit=config.brain.memory.user_char_limit,
    )
    skill_registry = SkillRegistry(
        directory=paths.skills_dir, extra_directories=[d for d in config.skills.extra_directories],
    )
    skill_registry.load()
    skill_growth_engine = SkillGrowthEngine(pm)

    web_policy = WebSearchPolicy.from_config(config.tools)
    gate = build_approval_gate(mode=config.tools.approvals.mode)
    dispatcher = ToolDispatcher(gate, web_policy=web_policy)

    workspace = str(paths.workspace_dir)

    if config.tools.shell_enabled:
        dispatcher.register(
            ShellTool(
                backend=config.tools.backend,
                docker_image=config.tools.docker_image,
                docker_network=config.tools.docker_network,
                ssh_host=config.tools.ssh_host,
                ssh_user=config.tools.ssh_user,
                ssh_identity_file=config.tools.ssh_identity_file,
                filesystem_scope=workspace,
            )
        )

    # File tools -- structured file manipulation
    dispatcher.register(FileReadTool())
    dispatcher.register(FileWriteTool())
    dispatcher.register(FileEditTool())
    dispatcher.register(ListDirTool())
    dispatcher.register(GrepSearchTool())

    # Web tools -- search and URL reading (all bound to shared WebSearchPolicy)
    dispatcher.register(WebSearchTool(web_policy=web_policy))
    dispatcher.register(UrlReadTool(web_policy=web_policy))

    # Browser automation & Visual Grounding (Playwright)
    from hermclaw.tools.browser_vision import BrowserVisionTool
    browser_tool_instance = BrowserTool(web_policy=web_policy)
    dispatcher.register(browser_tool_instance)
    dispatcher.register(BrowserVisionTool(browser_tool=browser_tool_instance))

    # Media tools -- image generation and vision
    dispatcher.register(ImageGenerateTool())
    dispatcher.register(VisionTool())

    # Task management -- kanban and todos
    dispatcher.register(KanbanTool())
    dispatcher.register(TodoTool())

    # Multi-agent delegation & Worktree isolation (factory wired below)
    from hermclaw.tools.worktree import WorktreeManager
    worktree_manager = WorktreeManager(paths.root / "worktrees")
    delegate_tool = DelegateTool(worktree_manager=worktree_manager, default_repo_path=workspace)
    dispatcher.register(delegate_tool)

    # Plan / Edit / Verify workflow tool
    from hermclaw.brain.plan_verify import PlanVerifyEngine
    from hermclaw.tools.plan_verify_tool import PlanVerifyTool
    plan_verify_engine = PlanVerifyEngine()
    plan_verify_tool = PlanVerifyTool(
        engine=plan_verify_engine,
        default_workspace=workspace,
        worktree_manager=worktree_manager,
        tool_dispatcher=dispatcher,
    )
    dispatcher.register(plan_verify_tool)

    # Persistent Workflow Playbooks tool
    from hermclaw.tools.playbook_tool import PlaybookTool
    playbook_tool = PlaybookTool(playbooks_dir=paths.root / "playbooks", dispatcher=dispatcher)
    dispatcher.register(playbook_tool)

    # Vector memory -- semantic search
    vector_db_path = paths.state_db.parent / "vector_memory.db"
    vector_memory = VectorMemory(vector_db_path, chat_model_name=config.brain.model.model_name)
    dispatcher.register(MemoryManageTool(vector_memory))

    # Hybrid RAG & Dynamic Skill Crystallization
    from hermclaw.brain.rag_engine import HybridRAGEngine
    from hermclaw.brain.crystallizer import SkillCrystallizer
    from hermclaw.tools.skill_crystallize import SkillCrystallizeTool
    from hermclaw.tools.rag_search import RAGSearchTool

    rag_db_path = paths.state_db.parent / "rag_index.db"
    rag_engine = HybridRAGEngine(rag_db_path, vector_memory=vector_memory)
    crystallizer = SkillCrystallizer(paths.skills_dir, skill_registry=skill_registry, rag_engine=rag_engine)
    dispatcher.register(SkillCrystallizeTool(crystallizer))
    dispatcher.register(RAGSearchTool(rag_engine))

    # Goals system
    dispatcher.register(GoalsTool())

    # System tools
    dispatcher.register(AppLauncherTool())
    dispatcher.register(ClipboardTool())
    dispatcher.register(NotifyTool())
    dispatcher.register(SystemInfoTool())

    # Scheduler -- recurring tasks and cron
    dispatcher.register(SchedulerTool())

    # Voice -- TTS & transcription
    dispatcher.register(TTSTool())
    dispatcher.register(TranscriptionTool())

    # Patch/diff tool
    dispatcher.register(PatchTool(filesystem_scope=workspace))

    # Git checkpoint management
    dispatcher.register(GitTool())

    # PDF extraction
    dispatcher.register(PDFTool())

    # Learning graph (isolated per profile)
    from hermclaw.brain.learning_graph import LearningGraph, LearningGraphTool
    learning_graph = LearningGraph(paths.state_db.parent / "learning_graph.db")
    dispatcher.register(LearningGraphTool(learning_graph))

    # Fun / gamification
    dispatcher.register(VirtualPetTool())
    dispatcher.register(AchievementsTool())

    # Code sandbox & process management
    dispatcher.register(CodeSandboxTool())
    dispatcher.register(ProcessManagerTool())
    dispatcher.register(ComputerUseTool())

    # Screen vision, UI element grounding & macro automation
    from hermclaw.tools.screen_vision import ScreenVisionTool
    dispatcher.register(ScreenVisionTool())

    # Proactive secretary & executive briefing
    from hermclaw.tools.briefing_tool import BriefingTool
    dispatcher.register(BriefingTool())

    # Second Brain & Knowledge Vault (Obsidian sync)
    from hermclaw.tools.vault_tool import KnowledgeVaultTool
    dispatcher.register(KnowledgeVaultTool())

    # Video & additional media
    dispatcher.register(VideoGenerateTool())
    dispatcher.register(ElevenLabsTTS())
    dispatcher.register(MusicGenerateTool())

    # Additional search & web scraping
    dispatcher.register(ExaSearchTool(web_policy=web_policy))
    dispatcher.register(TavilySearchTool(web_policy=web_policy))
    dispatcher.register(WebReadabilityTool(web_policy=web_policy))
    dispatcher.register(FirecrawlScrapeTool(web_policy=web_policy))

    # Code intelligence
    dispatcher.register(LSPTool())

    # Protocol & smart home integrations
    dispatcher.register(TwitterSearchTool())
    dispatcher.register(SpotifyTool())
    dispatcher.register(HomeAssistantTool())
    dispatcher.register(PhilipsHueTool())
    dispatcher.register(SonosTool())
    dispatcher.register(BluetoothTool())

    # Session search -- the agent's episodic recall tool.
    dispatcher.register(SessionSearchTool(memory_store))

    # Model catalog -- lets the agent list/inspect models and report costs
    model_tool = ModelCatalogTool()
    model_tool.set_current_model(config.brain.model.model_name)
    dispatcher.register(model_tool)

    # Load plugins and register their tools
    try:
        from hermclaw.plugins import PluginManager
        plugin_mgr = PluginManager()
        for plugin_instance in plugin_mgr.load_all():
            for tool in plugin_instance.tools:
                dispatcher.register(tool)
                logger.info("runtime.plugin_tool_registered", plugin=plugin_instance.manifest.name, tool=tool.spec().name)
    except Exception as exc:
        logger.warning("runtime.plugin_load_error", error=str(exc))

    mcp_manager: Optional[McpClientManager] = None
    if config.skills.mcp_servers:
        mcp_manager = McpClientManager(config.skills.mcp_servers)
        for tool in await mcp_manager.connect_all():
            dispatcher.register(tool)

    try:
        transport = build_transport(config.brain.model)
    except MissingCredentialsError:
        raise

    fallbacks = []
    for fb in config.brain.model.fallbacks:
        try:
            fallbacks.append(FallbackEntry(transport=build_transport(fb), model_config=fb))
        except MissingCredentialsError as exc:
            logger.warning("runtime.fallback_unavailable", provider=fb.provider, error=str(exc))

    compressor = ContextCompressor(
        memory_store, identity_files,
        compression_threshold=config.brain.memory.compression_threshold,
        keep_recent_exchanges=config.brain.memory.keep_recent_exchanges,
    )

    context_db_path = config.brain.memory.memory_db_path
    if not context_db_path:
        context_db_path = paths.state_db.parent / "context_memory.db"
    else:
        from pathlib import Path
        context_db_path = Path(context_db_path)

    context_manager = ContextManager(
        db_path=context_db_path,
        config=config.brain.memory,
        vector_memory=vector_memory,
    )

    agent = HermclawAgent(
        profile=profile, memory_store=memory_store, identity_files=identity_files,
        skill_registry=skill_registry, tool_dispatcher=dispatcher, transport=transport,
        model_config=config.brain.model, fallbacks=fallbacks, compressor=compressor,
        vector_memory=vector_memory, context_manager=context_manager,
        rag_engine=rag_engine, crystallizer=crystallizer,
    )
    # Wire skill growth & reflection into the agent loop so it can auto-generate
    # skills from repeated procedures without requiring the CLI `hermclaw reflect`.
    agent.skill_growth_engine = skill_growth_engine
    agent.reflection_config = config.brain.reflection

    async def _subagent_factory(
        sub_prompt: str,
        preferred_tools: Optional[list[str]] = None,
        working_dir: Optional[str] = None,
    ) -> str:
        child_dispatcher = ToolDispatcher(
            gate,
            self_healing_engine=dispatcher.self_healing,
            web_policy=web_policy,
        )
        allowed = set(preferred_tools) if preferred_tools else None

        # If isolated in a git worktree / custom working_dir, bind workspace tools strictly to working_dir
        scoped_overrides: dict[str, Any] = {}
        if working_dir:
            scoped_overrides = {
                "file_read": FileReadTool(filesystem_scope=working_dir, working_dir=working_dir),
                "file_write": FileWriteTool(filesystem_scope=working_dir, working_dir=working_dir),
                "file_edit": FileEditTool(filesystem_scope=working_dir, working_dir=working_dir),
                "list_dir": ListDirTool(filesystem_scope=working_dir, working_dir=working_dir),
                "grep_search": GrepSearchTool(filesystem_scope=working_dir, working_dir=working_dir),
                "patch": PatchTool(filesystem_scope=working_dir, working_dir=working_dir),
                "git": GitTool(default_cwd=working_dir),
            }
            if config.tools.shell_enabled:
                scoped_overrides["shell"] = ShellTool(
                    backend=config.tools.backend,
                    docker_image=config.tools.docker_image,
                    docker_network=config.tools.docker_network,
                    ssh_host=config.tools.ssh_host,
                    ssh_user=config.tools.ssh_user,
                    ssh_identity_file=config.tools.ssh_identity_file,
                    filesystem_scope=working_dir,
                )

        for tool_name, tool_obj in dispatcher._tools.items():
            if tool_name in ("delegate", "plan_verify", "playbook"):
                continue
            if allowed is not None and tool_name not in allowed and tool_name not in ("file_read", "list_dir", "grep_search", "memory", "file_write", "file_edit", "patch", "shell", "git"):
                continue
            child_dispatcher.register(scoped_overrides.get(tool_name, tool_obj))

        child_agent = HermclawAgent(
            profile=profile,
            memory_store=memory_store,
            identity_files=identity_files,
            skill_registry=skill_registry,
            tool_dispatcher=child_dispatcher,
            transport=agent.transport,
            model_config=agent.model_config,
            fallbacks=agent.fallbacks,
            max_tool_iterations=10,
            vector_memory=vector_memory,
            rag_engine=rag_engine,
        )
        child_sid = await memory_store.a_create_session(
            channel="delegate",
            model=agent.model_config.model_name,
            title=f"Subagent: {sub_prompt[:50]}",
        )
        effective_prompt = (
            f"[Workspace Directory: {working_dir} — use paths inside this directory]\n\n{sub_prompt}"
            if working_dir
            else sub_prompt
        )
        sub_result = await child_agent.run_turn(child_sid, effective_prompt)
        return sub_result.text

    delegate_tool._agent_factory = _subagent_factory
    plan_verify_tool._agent_executor = _subagent_factory
    plan_verify_tool._transport = agent.transport
    plan_verify_tool._context_manager = context_manager
    playbook_tool._agent_executor = _subagent_factory

    return AgentRuntime(
        profile=profile, paths=paths, memory_store=memory_store, identity_files=identity_files,
        skill_registry=skill_registry, skill_growth_engine=skill_growth_engine,
        tool_dispatcher=dispatcher, agent=agent, mcp_manager=mcp_manager,
        vector_memory=vector_memory, context_manager=context_manager,
        rag_engine=rag_engine, crystallizer=crystallizer,
        learning_graph=learning_graph, web_policy=web_policy,
    )


def gateway_token(config: HermclawConfig) -> Optional[str]:
    return resolve_env_ref(config.body.gateway.auth.token_env)

