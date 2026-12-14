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
from hermclaw.security.file_policy import FileAccessPolicy
from hermclaw.security.secrets import resolve_env_ref
from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.approvals import build_approval_gate, build_llm_smart_classifier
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
    knowledge_vault: Optional[Any] = None
    crystallizer: Optional[Any] = None
    learning_graph: Optional[Any] = None
    web_policy: Optional[WebSearchPolicy] = None
    file_policy: Optional[FileAccessPolicy] = None
    sentinel: Optional[Any] = None

    async def aclose(self) -> None:
        if self.mcp_manager is not None:
            await self.mcp_manager.close()
        browser_tool = getattr(self.tool_dispatcher, "_tools", {}).get("browser")
        if browser_tool is not None and hasattr(browser_tool, "_cleanup"):
            try:
                await browser_tool._cleanup()
            except Exception:
                pass
        for tr in [
            getattr(self.agent, "transport", None),
            *(getattr(fb, "transport", None) for fb in getattr(self.agent, "fallbacks", [])),
        ]:
            if tr is not None and callable(getattr(tr, "aclose", None)):
                try:
                    await tr.aclose()
                except Exception:
                    pass
        if self.vector_memory is not None:
            self.vector_memory.close()
        if self.rag_engine is not None:
            self.rag_engine.close()
        if self.context_manager is not None:
            self.context_manager.close()
        if self.learning_graph is not None:
            self.learning_graph.close()
        if self.sentinel is not None and getattr(self.sentinel, "alert_notifier", None) is not None:
            try:
                await self.sentinel.alert_notifier.stop_polling()
            except Exception:
                pass
        if self.sentinel is not None and getattr(self.sentinel, "store", None) is not None:
            self.sentinel.store.close()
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

    workspace = str(paths.workspace_dir)
    web_policy = WebSearchPolicy.from_config(config.tools)
    file_policy = FileAccessPolicy.from_config(config.tools, workspace_dir=workspace)
    gate = build_approval_gate(mode=config.tools.approvals.mode)
    from hermclaw.sentinel.alerts import AlertSettings
    from hermclaw.sentinel.behavior import BehaviorThresholds
    from hermclaw.sentinel.budget import BudgetSettings
    from hermclaw.sentinel.gateway import SentinelGateway

    sentinel = SentinelGateway(
        web_policy=web_policy,
        file_policy=file_policy,
        filesystem_scope=config.tools.filesystem_scope,
        shell_enabled=config.tools.shell_enabled,
        network_enabled=config.tools.network_enabled,
        opa_url=config.sentinel.opa.url if config.sentinel.opa.enabled else None,
        opa_fail_closed=config.sentinel.opa.fail_closed,
        intent_lock_ttl_seconds=float(config.sentinel.intent_lock_ttl_seconds),
        approval_timeout_seconds=float(config.sentinel.approval_timeout_seconds),
        approval_gate_mode=config.tools.approvals.mode,
        protected_paths=list(config.sentinel.protected_paths),
        budget_settings=BudgetSettings(
            daily_limit_usd=config.sentinel.budget.daily_limit_usd,
            monthly_limit_usd=config.sentinel.budget.monthly_limit_usd,
            per_turn_warn_usd=config.sentinel.budget.per_turn_warn_usd,
            warn_at_percent=config.sentinel.budget.warn_at_percent,
            pause_on_limit=config.sentinel.budget.pause_on_limit,
            spike_multiplier=config.sentinel.budget.spike_multiplier,
        ),
        alert_settings=AlertSettings(
            enabled=config.sentinel.alerts.enabled,
            notify_on_block=config.sentinel.alerts.notify_on_block,
            notify_on_emergency=config.sentinel.alerts.notify_on_emergency,
            notify_on_budget=config.sentinel.alerts.notify_on_budget,
            notify_on_approval=config.sentinel.alerts.notify_on_approval,
            remote_control_enabled=config.sentinel.alerts.remote_control_enabled,
            telegram_chat_id=config.sentinel.alerts.telegram_chat_id,
            telegram_bot_token_env=config.sentinel.alerts.telegram_bot_token_env,
            discord_webhook_url_env=config.sentinel.alerts.discord_webhook_url_env,
            slack_webhook_url_env=config.sentinel.alerts.slack_webhook_url_env,
            custom_webhook_url_env=config.sentinel.alerts.custom_webhook_url_env,
            min_risk_score=config.sentinel.alerts.min_risk_score,
        ),
        thresholds=BehaviorThresholds(
            low_risk=config.sentinel.thresholds.low_risk,
            suspicious=config.sentinel.thresholds.suspicious,
            high_risk=config.sentinel.thresholds.high_risk,
            critical=config.sentinel.thresholds.critical,
        ),
        enable_behavior=config.sentinel.enabled,
        enable_memory_guard=config.sentinel.enabled and config.sentinel.memory_protection_enabled,
        enable_recovery=config.sentinel.enabled and config.sentinel.reversible_snapshots_enabled,
        enable_agent_isolation=config.sentinel.enabled and config.sentinel.strict_subagent_isolation,
    )
    if sentinel.memory_guard is not None:
        identity_files.memory_guard = sentinel.memory_guard
    dispatcher = ToolDispatcher(gate, web_policy=web_policy, file_policy=file_policy, sentinel=sentinel)

    fs_scope = config.tools.filesystem_scope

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

    # File tools -- structured file manipulation (enforced via FileAccessPolicy + SENTINEL)
    dispatcher.register(FileReadTool(filesystem_scope=None, working_dir=workspace))
    dispatcher.register(FileWriteTool(filesystem_scope=None, working_dir=workspace))
    dispatcher.register(FileEditTool(filesystem_scope=None, working_dir=workspace))
    dispatcher.register(ListDirTool(filesystem_scope=None, working_dir=workspace))
    dispatcher.register(GrepSearchTool(filesystem_scope=None, working_dir=workspace))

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
    vector_memory.profile = profile
    if sentinel.memory_guard is not None:
        vector_memory.memory_guard = sentinel.memory_guard
    dispatcher.register(MemoryManageTool(vector_memory))

    # Hybrid RAG, Private Knowledge Vault & Dynamic Skill Crystallization
    from hermclaw.brain.rag_engine import HybridRAGEngine
    from hermclaw.brain.knowledge_vault import KnowledgeVault
    from hermclaw.brain.crystallizer import SkillCrystallizer
    from hermclaw.tools.skill_crystallize import SkillCrystallizeTool
    from hermclaw.tools.rag_search import RAGSearchTool

    rag_db_path = paths.state_db.parent / "rag_index.db"
    rag_engine = HybridRAGEngine(rag_db_path, vector_memory=vector_memory)
    knowledge_vault = KnowledgeVault(paths.state_db.parent / "knowledge_vault", rag_engine=rag_engine)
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
    scheduler_tool = SchedulerTool()
    dispatcher.register(scheduler_tool)

    # Voice -- TTS & transcription
    dispatcher.register(TTSTool())
    dispatcher.register(TranscriptionTool())

    # Patch/diff tool
    dispatcher.register(PatchTool(filesystem_scope=None, working_dir=workspace))

    # Git checkpoint management
    dispatcher.register(GitTool(default_cwd=workspace))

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

    # Wire fast AI smart_classifier when approvals.mode == "smart" (skip test placeholder keys)
    if config.tools.approvals.mode == "smart" and getattr(gate, "_smart_classifier", None) is None:
        try:
            from hermclaw.brain.model_catalog import ModelCatalog
            from hermclaw.brain.model_router import score_model_capability

            catalog = ModelCatalog()
            candidates = [(transport, config.brain.model), *((fb.transport, fb.model_config) for fb in fallbacks)]
            clf_tr, clf_cfg = min(
                candidates,
                key=lambda item: score_model_capability(item[1].model_name, catalog),
            )
            key_val = (resolve_env_ref(clf_cfg.api_key_env) or "").strip() if clf_cfg.api_key_env else ""
            is_dummy_test_key = key_val.endswith("-test-only") or clf_cfg.model_name == "fake"
            if not is_dummy_test_key:
                smart_clf = build_llm_smart_classifier(clf_tr)
                gate._smart_classifier = smart_clf
                sentinel._legacy_smart_classifier = smart_clf
        except Exception as exc:
            logger.debug("runtime.smart_classifier_wire_skipped", error=str(exc))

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
    if sentinel.memory_guard is not None:
        context_manager.memory_guard = sentinel.memory_guard

    agent = HermclawAgent(
        profile=profile, memory_store=memory_store, identity_files=identity_files,
        skill_registry=skill_registry, tool_dispatcher=dispatcher, transport=transport,
        model_config=config.brain.model, fallbacks=fallbacks, compressor=compressor,
        vector_memory=vector_memory, context_manager=context_manager,
        rag_engine=rag_engine, crystallizer=crystallizer,
        max_recovery_nudges=config.brain.max_recovery_nudges,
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
            sentinel=sentinel,
        )
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel, get_current_context

        parent_ctx = get_current_context() or ExecutionContext(
            principal_id="owner:local",
            agent_id="primary",
            profile=profile,
            channel="direct",
            source_trust=TrustLevel.USER_AUTHORIZED,
        )
        child_sid = await memory_store.a_create_session(
            channel="delegate",
            model=agent.model_config.model_name,
            title=f"Subagent: {sub_prompt[:50]}",
        )

        # Determine strict attenuated persona & toolset via AgentIsolationManager
        allowed = set(preferred_tools) if preferred_tools else None
        persona_name = "worker"
        if allowed is not None:
            if "file_write" in allowed or "patch" in allowed or "shell" in allowed:
                persona_name = "coder"
            elif "lsp" in allowed:
                persona_name = "reviewer"
            elif "web_search" in allowed or "url_read" in allowed:
                persona_name = "researcher"

        if sentinel.agent_isolation is not None:
            sub_ctx, isolated_tools, _tok = sentinel.agent_isolation.issue_subagent_identity(
                parent_context=parent_ctx,
                role_persona=persona_name,
                parent_tools=list(dispatcher._tools.keys()),
                requested_tools=preferred_tools,
                working_dir=working_dir,
            )
            if not working_dir:
                # Preserve existing repo readability unless isolated worktree explicitly requested
                sub_ctx.workspace_scope = None
            sub_ctx.session_id = child_sid
        else:
            isolated_tools = {
                t for t in dispatcher._tools
                if t not in ("delegate", "plan_verify", "playbook")
                and (allowed is None or t in allowed)
            }
            sub_ctx = ExecutionContext(
                principal_id=parent_ctx.principal_id,
                agent_id=f"sub_{child_sid[:10]}",
                profile=profile,
                session_id=child_sid,
                task_id=f"subtask_{child_sid[:10]}",
                channel="delegate",
                source_trust=parent_ctx.source_trust,
                interactive_approver=parent_ctx.interactive_approver,
                parent_agent_id=parent_ctx.agent_id,
                workspace_scope=working_dir,
                is_background=parent_ctx.is_background,
                surface="delegate",
            )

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
            if tool_name not in isolated_tools:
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
        effective_prompt = (
            f"[Workspace Directory: {working_dir} — use paths inside this directory]\n\n{sub_prompt}"
            if working_dir
            else sub_prompt
        )
        sub_result = await child_agent.run_turn(child_sid, effective_prompt, execution_context=sub_ctx)
        return sub_result.text

    delegate_tool._agent_factory = _subagent_factory
    plan_verify_tool._agent_executor = _subagent_factory
    plan_verify_tool._transport = agent.transport
    plan_verify_tool._context_manager = context_manager
    playbook_tool._agent_executor = _subagent_factory

    async def _scheduled_task_executor(sched_task_id: str, sched_prompt: str) -> str:
        import uuid as _uuid
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel

        sched_sid = await memory_store.a_create_session(
            channel="scheduled_job",
            model=agent.model_config.model_name,
        )
        sched_ctx = ExecutionContext(
            principal_id="scheduler:authorized",
            agent_id="primary",
            profile=profile,
            session_id=sched_sid,
            task_id=f"timer_{sched_task_id}_{_uuid.uuid4().hex[:6]}",
            channel="scheduled_job",
            source_trust=TrustLevel.SYSTEM_POLICY,
            interactive_approver=False,
            is_background=True,
            surface="scheduler",
            scheduled_job_id=f"timer:{sched_task_id}",
            scheduled_job_prompt=sched_prompt,
        )
        res = await agent.run_turn(sched_sid, sched_prompt, execution_context=sched_ctx)
        return res.text

    scheduler_tool._task_executor = _scheduled_task_executor

    return AgentRuntime(
        profile=profile, paths=paths, memory_store=memory_store, identity_files=identity_files,
        skill_registry=skill_registry, skill_growth_engine=skill_growth_engine,
        tool_dispatcher=dispatcher, agent=agent, mcp_manager=mcp_manager,
        vector_memory=vector_memory, context_manager=context_manager,
        rag_engine=rag_engine, knowledge_vault=knowledge_vault, crystallizer=crystallizer,
        learning_graph=learning_graph, web_policy=web_policy, file_policy=file_policy, sentinel=sentinel,
    )


def gateway_token(config: HermclawConfig) -> Optional[str]:
    return resolve_env_ref(config.body.gateway.auth.token_env)

