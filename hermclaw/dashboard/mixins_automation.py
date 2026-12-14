"""Extracted domain mixin (DashboardAutomationMixin) for DashboardService."""

from __future__ import annotations

import asyncio
import datetime
import json
import mimetypes
import os
import platform
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.brain.reflection import reflect as run_reflection
from hermclaw.config import HermclawConfig
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.achievements import BUILTIN_ACHIEVEMENTS
from hermclaw.tools.goals_tool import GoalsDB
from hermclaw.tools.task_tools import _KanbanDB
from hermclaw.tools.virtual_pet import MOOD_EMOTES, PET_ART, VirtualPet

logger = structlog.get_logger(__name__)


def _svc():
    import hermclaw.dashboard.service as svc_mod
    return svc_mod


class DashboardAutomationMixin:
    def _schedule_db_path(self) -> Path:
        return _svc().hermclaw_home() / "schedules.db"

    def _list_quick_timers(self) -> list[dict[str, Any]]:
        db_path = self._schedule_db_path()
        if not db_path.exists():
            return []
        from hermclaw.tools.scheduler_tool import ScheduleDB

        db = ScheduleDB(db_path)
        try:
            return db.list_all()
        finally:
            db._db.close()

    def get_schedules_overview(self) -> dict[str, Any]:
        """Return heartbeat config, cron jobs with next run times, templates, timers, and history."""
        from hermclaw.config import SchedulerConfig
        from hermclaw.dashboard.schedule_studio import (
            STARTER_AUTOMATIONS,
            load_automation_history,
            validate_and_describe_cron,
        )

        res = _svc().load_config(self.config_path)
        sched_cfg = res.config.body.scheduler if res.config is not None else SchedulerConfig()
        jobs_out: list[dict[str, Any]] = []
        for idx, job in enumerate(sched_cfg.jobs):
            jid = job.id or f"job-{idx + 1}"
            try:
                info = validate_and_describe_cron(job.cron, next_count=2)
                jobs_out.append({
                    "id": jid,
                    "cron": info["cron"],
                    "prompt": job.prompt,
                    "description": info["description"],
                    "next_runs": info["next_runs"],
                    "valid": True,
                })
            except ValueError as exc:
                jobs_out.append({
                    "id": jid,
                    "cron": job.cron,
                    "prompt": job.prompt,
                    "description": str(exc),
                    "next_runs": [],
                    "valid": False,
                })

        return {
            "heartbeat": sched_cfg.heartbeat.model_dump(),
            "per_channel": {k: v.model_dump() for k, v in sched_cfg.per_channel.items()},
            "per_account": {k: v.model_dump() for k, v in sched_cfg.per_account.items()},
            "jobs": jobs_out,
            "templates": STARTER_AUTOMATIONS,
            "quick_timers": self._list_quick_timers(),
            "history": load_automation_history(_svc().hermclaw_home(), limit=15),
        }

    def update_heartbeat_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist body.scheduler.heartbeat into hermclaw.yaml."""
        from hermclaw.body.scheduler import parse_duration
        from hermclaw.config import HeartbeatConfig

        res = _svc().load_config(self.config_path)
        current = res.config.body.scheduler.heartbeat if res.config is not None else HeartbeatConfig()
        merged = current.model_dump()
        for k in ("enabled", "every", "show_ok", "show_alerts"):
            if k in updates and updates[k] is not None:
                merged[k] = updates[k]
        validated = HeartbeatConfig.model_validate(merged)
        parse_duration(validated.every)
        clean = validated.model_dump()

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            body_sec = raw.get("body")
            if not isinstance(body_sec, dict):
                body_sec = CommentedMap()
                raw["body"] = body_sec
            sched_sec = body_sec.get("scheduler")
            if not isinstance(sched_sec, dict):
                sched_sec = CommentedMap()
                body_sec["scheduler"] = sched_sec
            hb_sec = sched_sec.get("heartbeat")
            if not isinstance(hb_sec, dict):
                hb_sec = CommentedMap()
                sched_sec["heartbeat"] = hb_sec
            for hk, hv in clean.items():
                if hasattr(hb_sec, "ca") and hasattr(hb_sec.ca, "items"):
                    hb_sec.ca.items.pop(hk, None)
                hb_sec[hk] = hv
            for owner, k in ((sched_sec, "heartbeat"), (body_sec, "scheduler"), (raw, "brain")):
                if hasattr(owner, "ca") and hasattr(owner.ca, "items"):
                    owner.ca.items.pop(k, None)

        self._mutate_and_save_config(_mutate)
        return self.get_schedules_overview()

    def save_cron_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update a scheduled cron automation in body.scheduler.jobs."""
        from hermclaw.config import SchedulerJobConfig
        from hermclaw.dashboard.schedule_studio import slugify_job_id, validate_and_describe_cron
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

        cron_info = validate_and_describe_cron(str(payload.get("cron") or ""))
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("Automation instruction prompt cannot be empty.")

        raw_id = str(payload.get("id") or "").strip()
        job_id = slugify_job_id(raw_id) if raw_id else slugify_job_id(prompt[:24])
        validated = SchedulerJobConfig(id=job_id, cron=cron_info["cron"], prompt=prompt)

        sentinel = get_or_create_sentinel(self, self._sentinel_hub)
        has_pin = sentinel.store.has_security_pin()
        if has_pin and sentinel.store.is_pin_required_for_critical():
            locked, wait_s = sentinel._pin_tracker.check_locked("schedule_setup")
            if locked:
                raise PermissionError(f"Too many failed Security PIN attempts. Try again in {wait_s}s.")
            raw_pin = str(payload.get("pin") or "").strip()
            if not raw_pin:
                raise PermissionError(
                    "Security PIN required when setting up a scheduled task. "
                    "Once verified here, it will run automatically without asking for a PIN."
                )
            if not sentinel.store.verify_security_pin(raw_pin):
                rem, _ = sentinel._pin_tracker.record_failure("schedule_setup")
                raise PermissionError(f"Incorrect Security PIN ({rem} attempt(s) remaining).")
            sentinel._pin_tracker.reset("schedule_setup")

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap, CommentedSeq

            body_sec = raw.get("body")
            if not isinstance(body_sec, dict):
                body_sec = CommentedMap()
                raw["body"] = body_sec
            sched_sec = body_sec.get("scheduler")
            if not isinstance(sched_sec, dict):
                sched_sec = CommentedMap()
                body_sec["scheduler"] = sched_sec
            jobs_list = sched_sec.get("jobs")
            if not isinstance(jobs_list, list):
                jobs_list = []
            updated = CommentedSeq()
            replaced = False
            for existing in jobs_list:
                ex_id = existing.get("id") if isinstance(existing, dict) else None
                if ex_id == job_id:
                    updated.append(validated.model_dump())
                    replaced = True
                else:
                    updated.append(dict(existing) if isinstance(existing, dict) else existing)
            if not replaced:
                updated.append(validated.model_dump())
            for owner, k in ((sched_sec, "jobs"), (body_sec, "scheduler"), (raw, "body"), (raw, "brain")):
                if hasattr(owner, "ca") and hasattr(owner.ca, "items"):
                    owner.ca.items.pop(k, None)
            sched_sec["jobs"] = updated

        self._mutate_and_save_config(_mutate)
        sentinel.store.grant_schedule_authorization(
            job_key=validated.id,
            prompt=validated.prompt,
            schedule_spec=validated.cron,
            authorized_by="dashboard-operator",
            pin_verified=has_pin,
        )
        return self.get_schedules_overview()

    def delete_cron_job(self, job_id: str) -> dict[str, Any]:
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

        clean_id = str(job_id or "").strip()
        res = _svc().load_config(self.config_path)
        current_jobs = res.config.body.scheduler.jobs if res.config is not None else []
        if not any((j.id or f"job-{idx + 1}") == clean_id for idx, j in enumerate(current_jobs)):
            raise KeyError(f"Scheduled job '{clean_id}' not found.")

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedSeq

            body_sec = raw.get("body") or {}
            sched_sec = body_sec.get("scheduler") if isinstance(body_sec, dict) else {}
            jobs_list = sched_sec.get("jobs") if isinstance(sched_sec, dict) else []
            if isinstance(jobs_list, list):
                kept = CommentedSeq([
                    (dict(j) if isinstance(j, dict) else j)
                    for idx, j in enumerate(jobs_list)
                    if ((j.get("id") if isinstance(j, dict) else None) or f"job-{idx + 1}") != clean_id
                ])
                for owner, k in ((sched_sec, "jobs"), (body_sec, "scheduler"), (raw, "body"), (raw, "brain")):
                    if hasattr(owner, "ca") and hasattr(owner.ca, "items"):
                        owner.ca.items.pop(k, None)
                sched_sec["jobs"] = kept

        self._mutate_and_save_config(_mutate)
        try:
            get_or_create_sentinel(self, self._sentinel_hub).store.revoke_schedule_authorization(clean_id)
        except Exception:
            pass
        return self.get_schedules_overview()

    async def run_cron_job_now(self, job_id: str) -> dict[str, Any]:
        """Execute a saved cron automation immediately inside an isolated session."""
        import inspect
        import uuid
        from hermclaw.dashboard.schedule_studio import record_automation_run
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel

        clean_id = str(job_id or "").strip()
        res = _svc().load_config(self.config_path)
        jobs = res.config.body.scheduler.jobs if res.config is not None else []
        target = next(
            (j for idx, j in enumerate(jobs) if (j.id or f"job-{idx + 1}") == clean_id),
            None,
        )
        if target is None:
            raise KeyError(f"Scheduled job '{clean_id}' not found.")

        rt = await self.get_runtime()
        started = time.time()
        session_id = await rt.agent.memory_store.a_create_session(
            channel="scheduled_job",
            model=rt.agent.model_config.model_name,
        )
        ctx = ExecutionContext(
            profile=self.profile,
            agent_id="primary",
            principal_id="scheduler:authorized",
            session_id=session_id,
            task_id=f"sched_{clean_id}_{uuid.uuid4().hex[:8]}",
            channel="scheduled_job",
            source_trust=TrustLevel.SYSTEM_POLICY,
            interactive_approver=False,
            surface="scheduler",
            workspace_scope=str(rt.paths.workspace_dir),
            is_background=True,
            scheduled_job_id=clean_id,
            scheduled_job_prompt=target.prompt,
        )
        kwargs: dict[str, Any] = {}
        if "execution_context" in inspect.signature(rt.agent.run_turn).parameters:
            kwargs["execution_context"] = ctx
        turn_res = await rt.agent.run_turn(session_id, target.prompt, **kwargs)
        elapsed_s = round(time.time() - started, 2)
        output_text = str(getattr(turn_res, "text", "") or "").strip()
        entry = {
            "job_id": clean_id,
            "cron": target.cron,
            "session_id": session_id,
            "ok": bool(output_text),
            "elapsed_s": elapsed_s,
            "preview": output_text[:360],
            "ran_at": time.time(),
        }
        record_automation_run(_svc().hermclaw_home(), entry)
        return {"ok": True, "session_id": session_id, "output": output_text, "elapsed_s": elapsed_s}

    async def sync_scheduler(self, *, require_existing_runtime: bool = False) -> None:
        """Start or refresh the background APScheduler runner when cron jobs or heartbeat are active."""
        from hermclaw.body.scheduler import HermclawScheduler, ProfileRuntime

        res = _svc().load_config(self.config_path)
        if res.config is None:
            return
        sched_cfg = res.config.body.scheduler
        has_work = bool(
            sched_cfg.jobs
            or sched_cfg.heartbeat.enabled
            or any(hb.enabled for hb in sched_cfg.per_channel.values())
            or any(hb.enabled for hb in sched_cfg.per_account.values())
        )
        if not has_work:
            self.stop_scheduler()
            return
        if require_existing_runtime and self._runtime is None:
            return
        rt = await self.get_runtime()
        if getattr(rt, "agent", None) is None:
            return
        if getattr(self, "_scheduler", None) is None:
            self._scheduler = HermclawScheduler()
        adapters = dict(getattr(getattr(self, "_channel_manager", None), "_adapters", {}) or {})
        default_ch = next(iter(adapters.keys()), "cli") if adapters else "cli"
        prof_rt = ProfileRuntime(
            profile=self.profile,
            agent=rt.agent,
            channels=adapters,
            default_channel=default_ch,
            default_reply_to="",
        )
        chan_ovr = sched_cfg.per_channel.get(default_ch)
        acct_ovr = sched_cfg.per_account.get(self.profile)
        self._scheduler.register_profile(
            prof_rt,
            sched_cfg.heartbeat,
            sched_cfg.jobs,
            channel_override=chan_ovr,
            account_override=acct_ovr,
        )
        self._scheduler.start()

    def stop_scheduler(self) -> None:
        sched = getattr(self, "_scheduler", None)
        if sched is not None:
            try:
                sched.shutdown()
            except Exception:
                pass
            self._scheduler = None

    def manage_quick_timer(self, task_id: str, action: str) -> dict[str, Any]:
        db_path = self._schedule_db_path()
        if not db_path.exists():
            raise KeyError(f"Timer '{task_id}' not found.")
        from hermclaw.tools.scheduler_tool import ScheduleDB

        db = ScheduleDB(db_path)
        try:
            if action == "pause":
                ok = db.pause(task_id)
            elif action == "resume":
                ok = db.resume(task_id)
            elif action == "cancel":
                ok = db.cancel(task_id)
            else:
                raise ValueError(f"Unsupported timer action '{action}'.")
            if not ok:
                raise KeyError(f"Timer '{task_id}' could not be updated with action '{action}'.")
            return {"ok": True, "task_id": task_id, "action": action, "quick_timers": db.list_all()}
        finally:
            db._db.close()

    async def preview_task_dry_run(
        self,
        message: str,
        *,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        use_ai: bool = True,
    ) -> dict[str, Any]:
        """Simulate permissions, approval gates, cost range, and execution plan with ZERO side effects."""
        from hermclaw.brain.model_catalog import ModelCatalog
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
        from hermclaw.sentinel.intent_lock import IntentLockEngine, _PROHIBITED_DETECTORS
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel

        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("Enter a task or prompt to preview.")

        res_cfg = _svc().load_config(self.config_path)
        cfg = res_cfg.config if res_cfg.config is not None else HermclawConfig()
        sen = get_or_create_sentinel(self, self._sentinel_hub)
        emergency = sen.emergency_controller.get_state() if sen.emergency_controller else {"mode": "normal"}
        emergency_mode = str(emergency.get("mode") or "normal")

        rt = getattr(self, "_runtime", None)
        registered_tools = (
            list(getattr(getattr(rt, "tool_dispatcher", None), "_tools", {}).keys())
            if rt is not None
            else []
        )
        ctx = ExecutionContext(
            profile=self.profile,
            agent_id="primary",
            principal_id="dashboard-operator",
            source_trust=TrustLevel.USER_AUTHORIZED,
        )
        scope = IntentLockEngine.derive_scope(
            clean_msg,
            ctx,
            all_registered_tools=registered_tools,
        )
        flags = scope["flags"]
        operations = list(scope["permitted_operations"])
        priority_tools = (
            "shell", "code_exec", "file_write", "file_edit", "patch", "git",
            "web_search", "url_read", "browser", "delegate", "file_read", "grep_search", "rag_search",
        )
        raw_tools = list(scope["permitted_tools"])
        expected_tools = [t for t in priority_tools if t in raw_tools] + [
            t for t in raw_tools if t not in priority_tools
        ]

        # Highlight non-trivial tools vs always-safe read tools
        approval_mode = str(cfg.tools.approvals.mode or "smart").lower()
        approval_reasons: list[str] = []
        if approval_mode == "manual":
            approval_reasons.append("Manual mode is ON: any tool action will ask for your approval first.")
        elif approval_mode == "smart":
            if flags["has_shell"] or flags["is_coding"]:
                approval_reasons.append("Code/shell execution or file edits may ask for your 1-tap approval before modifying files.")
            if flags["has_desktop"] or flags["has_smart_home"]:
                approval_reasons.append("Desktop/device automation requires confirmation before interacting with apps.")

        blocked_warnings: list[str] = []
        if emergency_mode in ("kill_switch", "contained", "containment"):
            blocked_warnings.append(
                f"SENTINEL is currently in '{emergency_mode}' mode — mutations and tools are paused until resumed."
            )
        if flags["has_shell"] and not cfg.tools.shell_enabled:
            blocked_warnings.append("Shell commands are disabled in config (tools.shell_enabled: false).")
        for prohib in scope["prohibited_operations"]:
            pat = _PROHIBITED_DETECTORS.get(prohib)
            if pat and pat.search(clean_msg):
                blocked_warnings.append(
                    f"Prompt touches a SENTINEL restricted area ('{prohib}') and may require explicit override or be blocked."
                )

        # Cost & budget preview
        active_model = str(model or cfg.brain.model.model_name)
        active_provider = str(provider or cfg.brain.model.provider)
        catalog = ModelCatalog()
        min_usd = round(catalog.estimate_cost_usd(active_model, 1200, 400), 6)
        max_usd = round(catalog.estimate_cost_usd(active_model, 6000, 1800), 6)
        is_free = (max_usd == 0.0)

        budget = await self.get_budget_status()
        can_run = True if is_free else bool(budget.get("can_run_paid", True))
        if not can_run:
            blocked_warnings.append("Paid AI runs are currently paused by your SENTINEL spending limit.")

        # Deterministic planned steps
        steps: list[str] = []
        steps.append("Search memory and Private Knowledge Vault for existing context on this task.")
        if flags["is_research"] or "network" in operations:
            steps.append(f"Look up external info using web policy mode '{cfg.tools.websearch.mode}' (SSRF-guarded).")
        if flags["is_coding"] or flags["has_write"] or "write" in operations:
            steps.append(f"Read relevant workspace files inside scope ({cfg.tools.filesystem_scope or 'default'}) before planning edits.")
        if flags["has_shell"]:
            steps.append("Run verification commands or scripts inside sandboxed shell (subject to approval if gated).")
        if "delegate" in operations:
            steps.append("Delegate isolated subtasks if parallel verification is needed.")
        steps.append("Synthesize final verified result with zero unapproved changes left behind.")

        preview_mode = "policy_simulation"
        transport = getattr(getattr(rt, "agent", None), "transport", None) if rt is not None else None
        if use_ai and transport is not None and can_run:
            try:
                plan_prompt = (
                    "The user wants a DRY-RUN PREVIEW before executing anything. "
                    "Do NOT assume any tool has run yet. Output 3 to 5 concise numbered action steps "
                    "describing what you plan to inspect, change, or verify:\n\n"
                    f"Task: {clean_msg}"
                )
                resp = await transport.send(
                    messages=[{"role": "user", "content": plan_prompt}],
                    tools=[],
                    system="Provide a concise numbered dry-run execution preview (no code execution).",
                    stream=False,
                )
                raw_txt = str(getattr(resp, "text", "") or "").strip()
                if raw_txt and resp.stop_reason != "error":
                    parsed_lines = [
                        line.strip().lstrip("-*• ").strip()
                        for line in raw_txt.splitlines()
                        if line.strip()
                    ]
                    if parsed_lines:
                        steps = parsed_lines[:6]
                        preview_mode = "ai"
            except Exception as exc:
                logger.debug("preview.ai_fallback", error=type(exc).__name__)

        return {
            "prompt": clean_msg,
            "mode": preview_mode,
            "approval_mode": approval_mode,
            "emergency_mode": emergency_mode,
            "will_ask_approval": bool(approval_reasons),
            "approval_reasons": approval_reasons,
            "blocked_warnings": blocked_warnings,
            "expected_tools": expected_tools,
            "operations": operations,
            "safeguards": {
                "filesystem_scope": str(cfg.tools.filesystem_scope or "(profile workspace)"),
                "websearch_mode": str(cfg.tools.websearch.mode),
                "protected_paths_count": len(cfg.sentinel.protected_paths),
                "shell_enabled": bool(cfg.tools.shell_enabled),
            },
            "cost_estimate": {
                "provider": active_provider,
                "model": active_model,
                "is_free": is_free,
                "min_usd": min_usd,
                "max_usd": max_usd,
                "can_run": can_run,
                "banner": str(budget.get("banner_message") or ""),
            },
            "steps": steps,
        }

    async def run_chat_council(
        self,
        message: str,
        *,
        models: Optional[list[dict[str, Any]]] = None,
        session_id: Optional[str] = None,
        merge_instruction: Optional[str] = None,
        override_transports: Optional[list[tuple[Any, Any]]] = None,
    ) -> dict[str, Any]:
        """Query 1-4 AI models in parallel via Mixture-of-Agents and synthesize a consensus response."""
        from hermclaw.brain.moa import run_mixture_of_agents
        from hermclaw.brain.model_catalog import ModelCatalog

        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("Question cannot be empty for Council mode.")

        transports: list[Any] = []
        model_configs: list[Any] = []
        skipped: list[dict[str, str]] = []
        catalog = ModelCatalog()
        budget = await self.get_budget_status()
        can_run_paid = bool(budget.get("can_run_paid", True))

        if override_transports:
            for tr, mc in override_transports:
                transports.append(tr)
                model_configs.append(mc)
        else:
            candidates: list[tuple[str, Optional[str]]] = []
            for spec in (models or [])[:4]:
                mid = str(spec.get("id") or spec.get("model_name") or spec.get("model") or "").strip()
                prov = spec.get("provider")
                if mid:
                    candidates.append((mid, prov))

            if not candidates:
                saved = await self.get_saved_models_list()
                seen_ids: set[str] = set()
                # Prioritize active model + up to 2 diverse configured models
                ordered = sorted(saved, key=lambda m: (not bool(m.get("is_active")), m.get("provider", "")))
                for m in ordered:
                    if not m.get("configured", True):
                        continue
                    mid = str(m.get("id") or "").strip()
                    if mid and mid not in seen_ids:
                        seen_ids.add(mid)
                        candidates.append((mid, m.get("provider")))
                    if len(candidates) >= 3:
                        break

            for mid, prov in candidates:
                is_free = catalog.estimate_cost_usd(mid, 1000, 500) == 0.0
                if not can_run_paid and not is_free:
                    skipped.append({"model": mid, "reason": "Paused by SENTINEL spending cap"})
                    continue
                try:
                    _info, m_cfg, tr, _, _ = self._build_model_transport(mid, provider=prov)
                    transports.append(tr)
                    model_configs.append(m_cfg)
                except Exception as exc:
                    skipped.append({"model": mid, "reason": str(exc)})

        if not transports:
            reasons = "; ".join(f"{s['model']}: {s['reason']}" for s in skipped) or "No configured AI models found."
            raise ValueError(f"Could not start Multi-AI Council: {reasons}")

        vault_context = ""
        try:
            vault_res = await self.ask_vault(clean_msg, limit=3, use_ai=False)
            cites = vault_res.get("citations") or []
            if cites:
                vault_context = "\n\n[Private Knowledge Vault References]\n" + "\n".join(
                    f"- {c['filename']}" + (f" (Page {c['page']})" if c.get("page") else "") + f": {c['snippet'][:260]}"
                    for c in cites
                )
        except Exception:
            pass

        messages = [{"role": "user", "content": clean_msg + vault_context}]
        system_prompt = (
            "You are participating in Hermclaw's Multi-AI Council. Provide a clear, direct, "
            "and critical answer highlighting potential edge cases or tradeoffs."
        )
        synth_instruction = merge_instruction or (
            "Compare the independent AI responses below. Highlight where the models agree, "
            "point out any contradictions or blind spots caught by one model, and synthesize the single strongest final answer.\n\n"
        )

        result = await run_mixture_of_agents(
            transports=transports,
            model_configs=model_configs,
            messages=messages,
            system_prompt=system_prompt,
            merge_instruction=synth_instruction,
        )
        return {
            "ok": bool(result.models_used),
            "query": clean_msg,
            "session_id": session_id,
            "merged_response": result.merged_response,
            "models_used": result.models_used,
            "total_time_s": result.total_time_s,
            "individual_responses": result.individual_responses,
            "skipped_models": skipped,
        }

    def get_channels_status(self) -> list[dict[str, Any]]:
        from hermclaw.config import ChannelsConfig

        res = _svc().load_config(self.config_path)
        ch_cfg = res.config.body.channels if res.config is not None else ChannelsConfig()
        return self._channel_manager.get_channels_snapshot(ch_cfg)

    async def save_and_connect_channel(self, channel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        from hermclaw.config import ChannelsConfig
        from hermclaw.dashboard.channels_manager import SPEC_BY_ID
        from hermclaw.security.url_safety import UnsafeURLError, validate_url

        cid = str(channel_id or "").strip().lower()
        if cid not in SPEC_BY_ID:
            raise ValueError(f"Unsupported channel '{cid}'.")
        spec = SPEC_BY_ID[cid]

        res = _svc().load_config(self.config_path)
        current_channels = res.config.body.channels.model_dump() if res.config is not None else ChannelsConfig().model_dump()
        ch_dict = dict(current_channels.get(cid) or {})

        # 1. Non-secret config options persisted in hermclaw.yaml
        if "enabled" in payload and payload["enabled"] is not None:
            ch_dict["enabled"] = bool(payload["enabled"])
        for opt in spec.get("options", []):
            ok_key = opt["key"]
            if ok_key in payload:
                val = payload[ok_key]
                if opt.get("type") == "bool":
                    ch_dict[ok_key] = bool(val)
                else:
                    clean_v = str(val).strip() if val is not None and str(val).strip() else None
                    if ok_key == "webhook_url" and clean_v:
                        if not clean_v.lower().startswith("https://"):
                            raise ValueError("Channel webhook_url must start with https://.")
                        try:
                            validate_url(clean_v, allow_private=False)
                        except UnsafeURLError as exc:
                            raise ValueError(str(exc)) from exc
                    ch_dict[ok_key] = clean_v

        # Validate target section cleanly before persisting
        merged_all = dict(current_channels)
        merged_all[cid] = ch_dict
        validated_channels = ChannelsConfig.model_validate(merged_all)
        clean_ch = getattr(validated_channels, cid).model_dump()

        # 2. Save secrets / credentials strictly in ~/.hermclaw/.env (never YAML)
        secrets_payload = payload.get("secrets") if isinstance(payload.get("secrets"), dict) else {}
        clear_keys = set(payload.get("clear_secrets") or [])
        env_to_save: dict[str, str] = {}
        env_to_clear: list[str] = []

        for f in spec.get("secrets", []):
            fkey = f["key"]
            env_var = str(clean_ch.get(f["env_attr"]) or f["env_attr"].upper())
            if fkey in clear_keys or payload.get(f"clear_{fkey}"):
                env_to_clear.append(env_var)
                continue
            raw_val = secrets_payload.get(fkey, payload.get(fkey))
            if raw_val is not None and str(raw_val).strip():
                clean_secret = str(raw_val).strip()
                if fkey in ("webhook_url", "homeserver", "server_url") and clean_secret.lower().startswith("http://"):
                    if fkey == "webhook_url":
                        raise ValueError(f"{f['label']} must use https://.")
                env_to_save[env_var] = clean_secret

        self._remove_env_keys(env_to_clear)
        if env_to_save:
            ok_env, msg_env = self.save_api_keys(env_to_save)
            if not ok_env:
                raise ValueError(msg_env)

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            body_sec = raw.get("body")
            if not isinstance(body_sec, dict):
                body_sec = CommentedMap()
                raw["body"] = body_sec
            ch_sec = body_sec.get("channels")
            if not isinstance(ch_sec, dict):
                ch_sec = CommentedMap()
                body_sec["channels"] = ch_sec
            entry_sec = CommentedMap(clean_ch)
            for owner, k in ((ch_sec, cid), (body_sec, "channels"), (raw, "body")):
                if hasattr(owner, "ca") and hasattr(owner.ca, "items"):
                    owner.ca.items.pop(k, None)
            ch_sec[cid] = entry_sec

        validated_full = self._mutate_and_save_config(_mutate)

        connect_res: Optional[dict[str, Any]] = None
        should_connect = bool(payload.get("connect", False))
        if not clean_ch.get("enabled", False):
            await self._channel_manager.disconnect_channel(cid)
        elif should_connect:
            connect_res = await self._channel_manager.connect_channel(cid, validated_full)

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="update_channel_config",
                target_resource=f"body.channels.{cid}",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={"channel": cid, "enabled": clean_ch.get("enabled", False)},
            )
        except Exception:
            pass

        channels = self._channel_manager.get_channels_snapshot(validated_full.body.channels)
        target_ch = next((c for c in channels if c["id"] == cid), None)
        return {
            "ok": True if connect_res is None else bool(connect_res.get("ok")),
            "error": None if connect_res is None else connect_res.get("error"),
            "channel": target_ch,
            "channels": channels,
        }

    async def connect_channel_live(self, channel_id: str) -> dict[str, Any]:
        cid = str(channel_id or "").strip().lower()
        res = _svc().load_config(self.config_path)
        if res.config is None:
            raise ValueError("Configuration could not be loaded.")
        out = await self._channel_manager.connect_channel(cid, res.config)
        channels = self.get_channels_status()
        target_ch = next((c for c in channels if c["id"] == cid), None)
        return {**out, "channel": target_ch, "channels": channels}

    async def disconnect_channel_live(self, channel_id: str) -> dict[str, Any]:
        cid = str(channel_id or "").strip().lower()
        await self._channel_manager.disconnect_channel(cid)
        channels = self.get_channels_status()
        target_ch = next((c for c in channels if c["id"] == cid), None)
        return {"ok": True, "channel": target_ch, "channels": channels}

    async def verify_channel_live(self, channel_id: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        from hermclaw.dashboard.channels_manager import SPEC_BY_ID

        cid = str(channel_id or "").strip().lower()
        if cid not in SPEC_BY_ID:
            raise ValueError(f"Unknown channel '{cid}'.")
        body = payload or {}
        if cid == "telegram":
            tok = str(body.get("bot_token") or "").strip() or self._channel_manager._resolve_secret("TELEGRAM_BOT_TOKEN")
            if not tok:
                return {"ok": False, "error": "Enter your @BotFather Bot Token first."}
            return await self._channel_manager.verify_telegram_token(tok)
        channels = self.get_channels_status()
        ch = next((c for c in channels if c["id"] == cid), None)
        if ch and ch["deps_ok"] and ch["creds_ready"]:
            return {"ok": True, "message": f"{ch['name']} credentials and package look ready!"}
        missing = []
        if ch and not ch["deps_ok"]:
            missing.append(ch["deps_detail"])
        if ch and not ch["creds_ready"]:
            missing.append("Missing required credentials")
        return {"ok": False, "error": "; ".join(missing) or "Not ready"}

    async def install_whatsapp_sidecar_deps(self) -> dict[str, Any]:
        """Install npm packages inside hermclaw/body/channels/whatsapp_sidecar when explicitly requested."""
        npm_bin = shutil.which("npm")
        if not npm_bin:
            raise ValueError("Node.js / npm is not installed on PATH.")
        sidecar_dir = Path(_svc().__file__).resolve().parent.parent / "body" / "channels" / "whatsapp_sidecar"
        proc = await asyncio.create_subprocess_exec(
            npm_bin, "install", "--no-audit", "--no-fund",
            cwd=str(sidecar_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
        if proc.returncode != 0:
            err = (stderr or stdout).decode("utf-8", errors="replace").strip()[-400:]
            raise RuntimeError(f"npm install failed: {err}")
        return {"ok": True, "channels": self.get_channels_status()}

    def get_voice_assistant_status(self) -> dict[str, Any]:
        from hermclaw.body.voice_pipeline import detect_voice_capabilities

        task = getattr(self, "_voice_assistant_task", None)
        sess = getattr(self, "_voice_assistant_session", None)
        running = bool(task is not None and not task.done() and sess is not None and getattr(sess, "is_running", False))
        return {
            "ok": True,
            "running": running,
            "error": getattr(self, "_voice_assistant_error", None),
            "config": dict(getattr(self, "_voice_assistant_cfg", {})),
            "capabilities": detect_voice_capabilities(),
        }

    async def start_voice_assistant_session(
        self,
        *,
        voice_preset: str = "en-female",
        use_mic: bool = True,
        barge_in: bool = True,
        vad_threshold: float = 450.0,
        session_factory: Optional[Any] = None,
    ) -> dict[str, Any]:
        from hermclaw.body.voice_assistant import VoiceAssistantSession
        from hermclaw.body.voice_pipeline import detect_voice_capabilities

        current = self.get_voice_assistant_status()
        if current["running"]:
            return current

        caps = detect_voice_capabilities()
        if session_factory is None and use_mic and not (caps.get("has_live_mic") and caps.get("has_stt")):
            msg = (
                "Hands-free mic listening requires a microphone backend (sounddevice/pyaudio) and STT "
                "(faster-whisper or GROQ_API_KEY/OPENAI_API_KEY). Browser Push-to-Talk stays active."
            )
            self._voice_assistant_error = msg
            return {"ok": False, "running": False, "error": msg, "capabilities": caps}

        rt = await self.get_runtime()
        self._voice_assistant_error = None
        self._voice_assistant_cfg = {
            "voice_preset": voice_preset,
            "barge_in": barge_in,
            "vad_threshold": vad_threshold,
        }
        sess = (
            session_factory(rt)
            if session_factory is not None
            else VoiceAssistantSession(
                rt,
                voice_preset=voice_preset,
                use_mic=use_mic,
                barge_in=barge_in,
                vad_threshold=vad_threshold,
            )
        )
        self._voice_assistant_session = sess
        sess.is_running = True

        async def _runner() -> None:
            try:
                await sess.run_voice_loop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._voice_assistant_error = str(exc)
                logger.warning("dashboard.voice_assistant_failed", error=str(exc))
            finally:
                sess.is_running = False

        self._voice_assistant_task = asyncio.create_task(_runner())
        return {
            "ok": True,
            "running": True,
            "error": None,
            "config": dict(self._voice_assistant_cfg),
            "capabilities": caps,
        }

    async def stop_voice_assistant_session(self) -> dict[str, Any]:
        sess = getattr(self, "_voice_assistant_session", None)
        task = getattr(self, "_voice_assistant_task", None)
        if sess is not None:
            sess.is_running = False
            player = getattr(sess, "player", None)
            if player is not None and callable(getattr(player, "stop", None)):
                try:
                    await player.stop()
                except Exception:
                    pass
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._voice_assistant_task = None
        self._voice_assistant_session = None
        return self.get_voice_assistant_status()

    # ------------------------------------------------------------------
    # Execution Sandbox & Backend Settings
    # ------------------------------------------------------------------

    def get_execution_backend_settings(self) -> dict[str, Any]:
        """Return active tool execution backend, Docker readiness, and cloud credential status."""
        from hermclaw.config import ToolsConfig

        res = _svc().load_config(self.config_path)
        t_cfg = res.config.tools if res.config is not None else ToolsConfig()
        docker_exe = shutil.which("docker")
        docker_running = False
        if docker_exe:
            try:
                import subprocess

                p = subprocess.run(
                    [docker_exe, "info"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                    check=False,
                )
                docker_running = p.returncode == 0
            except Exception:
                docker_running = False

        local_sandbox = (
            "Windows Win32 Job Object (process-tree + 2GB cap)"
            if os.name == "nt"
            else "POSIX Session Group Isolation"
        )
        return {
            "backend": t_cfg.backend,
            "docker_image": t_cfg.docker_image,
            "docker_network": t_cfg.docker_network or "none",
            "docker_installed": bool(docker_exe),
            "docker_running": docker_running,
            "local_sandbox": local_sandbox,
            "singularity_ready": bool(shutil.which("apptainer") or shutil.which("singularity")),
            "modal_ready": bool(os.environ.get("MODAL_TOKEN_ID") and os.environ.get("MODAL_TOKEN_SECRET")),
            "daytona_ready": bool(os.environ.get("DAYTONA_API_KEY") and os.environ.get("DAYTONA_WORKSPACE_ID")),
            "supported_backends": ["local", "docker", "ssh", "singularity", "modal", "daytona"],
        }

    def save_execution_backend_settings(
        self,
        *,
        backend: str,
        docker_image: Optional[str] = None,
        docker_network: Optional[str] = None,
    ) -> dict[str, Any]:
        """Validate, persist, and hot-apply `tools.backend` / Docker sandbox settings."""
        from hermclaw.config import ToolsConfig

        clean_backend = str(backend or "").strip().lower()
        res = _svc().load_config(self.config_path)
        current = res.config.tools if res.config is not None else ToolsConfig()
        merged = current.model_dump()
        merged["backend"] = clean_backend
        if docker_image is not None and str(docker_image).strip():
            img = str(docker_image).strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}", img):
                raise ValueError(f"Invalid Docker image reference: {img!r}")
            merged["docker_image"] = img
        if docker_network is not None:
            net = str(docker_network).strip() or "none"
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", net):
                raise ValueError(f"Invalid Docker network: {net!r}")
            merged["docker_network"] = net

        validated = ToolsConfig.model_validate(merged)

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            t_sec = raw.get("tools")
            if not isinstance(t_sec, dict):
                t_sec = CommentedMap()
                raw["tools"] = t_sec
            for key in ("backend", "docker_image", "docker_network"):
                if hasattr(t_sec, "ca") and hasattr(t_sec.ca, "items"):
                    t_sec.ca.items.pop(key, None)
                t_sec[key] = getattr(validated, key)

        self._mutate_and_save_config(_mutate)

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "tool_dispatcher", None) is not None:
            shell_tool = rt.tool_dispatcher._tools.get("shell")
            if shell_tool is not None:
                shell_tool.backend = validated.backend
                shell_tool.docker_image = validated.docker_image
                shell_tool.docker_network = validated.docker_network

        return {"ok": True, **self.get_execution_backend_settings()}

