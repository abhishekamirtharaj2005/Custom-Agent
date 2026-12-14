"""Extracted domain mixin (DashboardProductivityMixin) for DashboardService."""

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
from hermclaw.runtime import gateway_token
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.achievements import BUILTIN_ACHIEVEMENTS
from hermclaw.tools.goals_tool import GoalsDB
from hermclaw.tools.task_tools import _KanbanDB
from hermclaw.tools.virtual_pet import MOOD_EMOTES, PET_ART, VirtualPet

logger = structlog.get_logger(__name__)


def _svc():
    import hermclaw.dashboard.service as svc_mod
    return svc_mod


class DashboardProductivityMixin:
    def _get_kanban_db(self) -> _KanbanDB:
        db_path = _svc().hermclaw_home() / "kanban.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return _KanbanDB(db_path)

    def get_kanban_summary(self) -> dict[str, int]:
        db = self._get_kanban_db()
        try:
            boards = db.list_boards()
            total_tasks = 0
            if boards:
                board_data = db.get_board(boards[0]["id"])
                if board_data:
                    for col in board_data.get("columns", []):
                        total_tasks += len(col.get("tasks", []))
            todos = db.list_todos(show_done=False)
            return {"total_tasks": total_tasks, "todos_pending": len(todos)}
        finally:
            db.close()

    def get_kanban_board(self, board_id: Optional[str] = None) -> dict[str, Any]:
        """Fetch Kanban board with columns and tasks."""
        db = self._get_kanban_db()
        try:
            boards = db.list_boards()
            if not boards:
                # Initialize default project board
                bid = db.create_board("Default Project")
                boards = db.list_boards()

            target_id = board_id or boards[0]["id"]
            board = db.get_board(target_id)
            return {
                "boards": boards,
                "current_board": board or {"columns": []},
            }
        finally:
            db.close()

    def add_kanban_task(self, board_id: str, column_name: str, title: str, description: str = "", priority: str = "medium") -> str:
        db = self._get_kanban_db()
        try:
            return db.add_task(board_id=board_id, title=title, description=description, priority=priority, column_name=column_name)
        finally:
            db.close()

    def move_kanban_task(self, task_id: str, column_name: str) -> bool:
        db = self._get_kanban_db()
        try:
            return db.move_task(task_id, column_name)
        finally:
            db.close()

    def delete_kanban_task(self, task_id: str) -> bool:
        db_path = _svc().hermclaw_home() / "kanban.db"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("DELETE FROM kb_tasks WHERE id = ?", (task_id,))
            conn.commit()
            return True
        finally:
            conn.close()

    def get_todos(self, show_done: bool = True) -> list[dict[str, Any]]:
        db = self._get_kanban_db()
        try:
            return db.list_todos(show_done=show_done)
        finally:
            db.close()

    def add_todo(self, text: str, priority: str = "medium") -> str:
        db = self._get_kanban_db()
        try:
            return db.add_todo(text, priority)
        finally:
            db.close()

    def toggle_todo(self, todo_id: str, done: bool) -> bool:
        db_path = _svc().hermclaw_home() / "kanban.db"
        conn = sqlite3.connect(str(db_path))
        try:
            now = time.time() if done else None
            conn.execute("UPDATE todos SET done = ?, completed_at = ? WHERE id = ?", (1 if done else 0, now, todo_id))
            conn.commit()
            return True
        finally:
            conn.close()

    def delete_todo(self, todo_id: str) -> bool:
        db_path = _svc().hermclaw_home() / "kanban.db"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
            conn.commit()
            return True
        finally:
            conn.close()

    def _get_goals_db(self) -> GoalsDB:
        db_path = _svc().hermclaw_home() / "goals.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return GoalsDB(db_path)

    def get_goals_summary(self) -> dict[str, int]:
        db = self._get_goals_db()
        try:
            active = len(db.list_active())
            all_goals = db.list_all()
            completed = len([g for g in all_goals if g.get("status") == "completed"])
            return {"active": active, "completed": completed}
        finally:
            db.close()

    def list_goals(self, status: str = "all") -> list[dict[str, Any]]:
        db = self._get_goals_db()
        try:
            if status == "active":
                return db.list_active()
            all_goals = db.list_all()
            if status == "all":
                return all_goals
            return [g for g in all_goals if g.get("status") == status]
        finally:
            db.close()

    def create_goal(self, title: str, description: str = "", priority: str = "medium") -> str:
        db = self._get_goals_db()
        try:
            return db.create(title, description, priority)
        finally:
            db.close()

    def update_goal_progress(self, goal_id: str, progress: int, entry: str = "") -> bool:
        db = self._get_goals_db()
        try:
            ok = db.update_progress(goal_id, progress, entry)
            if progress >= 100:
                db.complete(goal_id)
            return ok
        finally:
            db.close()

    def delete_goal(self, goal_id: str) -> bool:
        db_path = _svc().hermclaw_home() / "goals.db"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("DELETE FROM goal_logs WHERE goal_id = ?", (goal_id,))
            conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            conn.commit()
            return True
        finally:
            conn.close()

    def get_pet(self) -> dict[str, Any]:
        pet = VirtualPet()
        try:
            status = pet.status()
            if "error" in status:
                pet.adopt("Clawbert", "hermit_crab")
                status = pet.status()
            stage = status.get("stage", "egg")
            mood = status.get("mood", "curious")
            art = PET_ART.get(stage, PET_ART["egg"])
            emote = MOOD_EMOTES.get(mood, "(^_^)")
            status["art"] = art
            status["emote"] = emote
            return status
        finally:
            pet.close()

    def pet_action(self, action: str) -> dict[str, Any]:
        """Perform feed, play, or rest action on Clawbert."""
        pet = VirtualPet()
        try:
            status = pet.status()
            if "error" in status:
                pet.adopt("Clawbert", "hermit_crab")

            if action == "feed":
                result = pet.feed()
            elif action == "play":
                result = pet.play()
            elif action == "rest":
                result = pet.rest()
            else:
                result = {"error": f"Unknown action {action}"}
            new_status = pet.status()
            stage = new_status.get("stage", "egg")
            new_status["art"] = PET_ART.get(stage, PET_ART["egg"])
            new_status["emote"] = MOOD_EMOTES.get(new_status.get("mood", "happy"), "(^_^)")
            new_status["action_result"] = result
            return new_status
        finally:
            pet.close()

    def get_achievements(self) -> list[dict[str, Any]]:
        """Fetch all achievements and unlock status."""
        db_path = _svc().hermclaw_home() / "achievements.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            # Check if table exists
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='achievements'"
            ).fetchone()
            if not exists:
                from hermclaw.tools.achievements import AchievementsTool
                tool = AchievementsTool()
                return tool.get_all()

            rows = conn.execute("SELECT * FROM achievements ORDER BY unlocked DESC, id ASC").fetchall()
            if not rows:
                from hermclaw.tools.achievements import AchievementsTool
                tool = AchievementsTool()
                return tool.get_all()

            return [dict(r) for r in rows]
        finally:
            conn.close()

    async def get_tools_catalog(self) -> list[dict[str, Any]]:
        """List all 40+ tools registered in the runtime tool dispatcher."""
        runtime = await self.get_runtime()
        tools_list = []
        for tool in runtime.tool_dispatcher._tools.values():
            spec = tool.spec()
            tools_list.append({
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
                "read_only": getattr(spec, "read_only", False),
            })
        tools_list.sort(key=lambda t: t["name"])
        return tools_list

    async def execute_tool_playground(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Execute a tool directly via the ToolDispatcher playground under SENTINEL operator context."""
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel, use_execution_context

        runtime = await self.get_runtime()
        tool = runtime.tool_dispatcher._tools.get(tool_name)
        if not tool:
            return {"ok": False, "output": "", "error": f"Tool '{tool_name}' not found."}

        ws_scope = None
        if getattr(runtime, "sentinel", None) is not None:
            ws_scope = runtime.sentinel.permissions.filesystem_scope
        ctx = ExecutionContext(
            agent_id="dashboard_operator",
            principal_id="owner:local",
            channel="dashboard_playground",
            source_trust=TrustLevel.USER_AUTHORIZED,
            interactive_approver=True,
            workspace_scope=ws_scope,
            surface="dashboard",
        )

        start = time.time()
        try:
            with use_execution_context(ctx):
                res = await runtime.tool_dispatcher.dispatch(tool_name, arguments)
            return {
                "ok": res.ok,
                "output": res.output,
                "error": res.error,
                "elapsed_seconds": round(time.time() - start, 3),
            }
        except Exception as exc:
            return {
                "ok": False,
                "output": "",
                "error": str(exc),
                "elapsed_seconds": round(time.time() - start, 3),
            }

    async def run_diagnostics(self) -> dict[str, Any]:
        """Run full health check suite equivalent to `hermclaw doctor`."""
        checks: list[dict[str, Any]] = []

        # Config validity
        res = _svc().load_config(self.config_path)
        checks.append({
            "name": "Config Validity",
            "passed": res.valid,
            "detail": f"Loaded from {self.config_path}" if res.valid else "; ".join(res.errors),
        })

        # Profile state.db
        paths = self.pm.ensure_profile(self.profile)
        db_exists = paths.state_db.exists()
        checks.append({
            "name": f"Profile '{self.profile}' SQLite State DB",
            "passed": db_exists,
            "detail": str(paths.state_db) if db_exists else "Missing (auto-created on first use)",
        })

        # Identity files
        mem_ok = paths.memory_md.exists()
        user_ok = paths.user_md.exists()
        soul_ok = paths.soul_md.exists()
        checks.append({
            "name": "Identity Files (MEMORY.md, USER.md, SOUL.md)",
            "passed": mem_ok and user_ok and soul_ok,
            "detail": f"Memory: {'OK' if mem_ok else 'No'}, User: {'OK' if user_ok else 'No'}, Soul: {'OK' if soul_ok else 'No'}",
        })

        # Gateway auth token & Websearch safety check
        if res.config:
            token = gateway_token(res.config)
            checks.append({
                "name": "Gateway Auth Token",
                "passed": bool(token),
                "detail": "Configured" if token else "Not set (gateway running in open/local mode)",
            })
            ws = res.config.tools.websearch
            if ws.mode == "selected" and not ws.allowed_domains:
                ws_ok = False
                ws_detail = "Mode 'selected' has 0 allowed websites configured — add domains in Settings"
            elif ws.mode == "safe":
                from hermclaw.security.web_policy import SAFE_WEBSEARCH_DOMAINS
                ws_ok = True
                ws_detail = f"Mode: safe ({len(SAFE_WEBSEARCH_DOMAINS)} trusted websites, strict SafeSearch)"
            elif ws.mode == "selected":
                ws_ok = True
                ws_detail = f"Mode: selected ({len(ws.allowed_domains)} website(s): {', '.join(ws.allowed_domains[:4])})"
            elif ws.mode == "off":
                ws_ok = True
                ws_detail = "Mode: off (agent web search disabled)"
            else:
                ws_ok = True
                ws_detail = "Mode: on (any public website allowed; SSRF guard active)"
            checks.append({
                "name": "Websearch Safety Policy",
                "passed": ws_ok,
                "detail": ws_detail,
            })

        try:
            fa = self.get_file_access_settings()
            fa_mode = fa.get("mode", "all")
            fa_folders = fa.get("allowed_folders") or []
            if fa_mode == "none":
                fa_ok = True
                fa_detail = "Mode: 'none' (No Folders — all file and folder access blocked)"
            elif fa_mode == "selected":
                fa_ok = len(fa_folders) > 0
                fa_detail = (
                    f"Mode: 'selected' ({len(fa_folders)} allowed folder(s))"
                    if fa_ok
                    else "Mode: 'selected' (0 allowed folders configured — add folders to enable file access)"
                )
            else:
                fa_ok = True
                fa_detail = "Mode: 'all' (All non-protected folders allowed; SENTINEL locked paths stay protected)"
            checks.append({
                "name": "File Access Policy",
                "passed": fa_ok,
                "detail": fa_detail,
            })
        except Exception as exc:
            checks.append({
                "name": "File Access Policy",
                "passed": False,
                "detail": f"Unable to inspect file access policy: {exc}",
            })

        # Ollama connection
        ollama_ok, models = await self.check_ollama()
        checks.append({
            "name": "Ollama Local Service (11434)",
            "passed": ollama_ok,
            "detail": f"Online with {len(models)} model(s): {', '.join(models[:4])}" if ollama_ok else "Offline or unreachable at http://localhost:11434",
        })

        # Skills validation
        skill_validations = self.validate_skills()
        all_skills_passed = all(v["passed"] for v in skill_validations) if skill_validations else True
        checks.append({
            "name": f"Skill Validations ({len(skill_validations)} skills)",
            "passed": all_skills_passed,
            "detail": "All skills passed schema check" if all_skills_passed else f"{sum(1 for v in skill_validations if not v['passed'])} skills have errors",
        })

        return {
            "all_passed": all(c["passed"] for c in checks),
            "checks": checks,
            "config_path": str(self.config_path),
            "timestamp": datetime.datetime.now().isoformat(),
        }

