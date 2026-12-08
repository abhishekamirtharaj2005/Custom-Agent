"""Playbook Tool: create, validate, run, resume, and inspect persistent multi-step workflows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from hermclaw.brain.playbooks import (
    BUILTIN_TEMPLATES,
    PlaybookDefinition,
    PlaybookRunner,
    PlaybookStore,
    validate_playbook,
)
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec


def _parse_json_or_obj(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        return json.loads(raw)
    return default


class PlaybookTool(ToolABC):
    """Manage and execute reusable multi-step workflow playbooks."""

    def __init__(
        self,
        playbooks_dir: Path,
        dispatcher: Any = None,
        agent_executor: Any = None,
    ) -> None:
        self.store = PlaybookStore(playbooks_dir)
        self._dispatcher = dispatcher
        self._agent_executor = agent_executor

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="playbook",
            description=(
                "Create, inspect, validate, run, resume, and delete persistent multi-step workflow "
                "playbooks combining direct tool steps, parallel fan-out stages, conditions, retries, "
                "and AI agent steps. Actions: create, list, show, validate, run, history, delete."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "show", "validate", "run", "history", "delete"],
                        "description": "Playbook action to perform.",
                    },
                    "name": {"type": "string", "description": "Playbook name (e.g. 'repo-health-check')."},
                    "description": {"type": "string", "description": "Short summary (for create)."},
                    "template": {
                        "type": "string",
                        "description": f"Built-in starter template ({', '.join(BUILTIN_TEMPLATES.keys())}).",
                    },
                    "steps": {
                        "type": ["array", "string"],
                        "description": "Ordered step definitions (array or JSON string) for create.",
                    },
                    "variables": {
                        "type": ["object", "string"],
                        "description": "Default or runtime template variables dict/JSON for create/run.",
                    },
                    "tags": {
                        "type": ["array", "string"],
                        "description": "Optional tags list/CSV for create.",
                    },
                    "resume_run_id": {
                        "type": "string",
                        "description": "Prior failed run_id to resume from (for run).",
                    },
                    "limit": {"type": "integer", "description": "Max run records returned by history."},
                },
                "required": ["action"],
            },
            requires_approval_gate=False,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = str(args.get("action") or "").strip().lower()
        try:
            if action == "list":
                return self._handle_list()
            if action == "show":
                return self._handle_show(str(args.get("name") or ""))
            if action == "create":
                return self._handle_create(args)
            if action == "validate":
                return await self._handle_validate(args)
            if action == "run":
                return await self._handle_run(args)
            if action == "history":
                return self._handle_history(
                    name=(str(args["name"]) if args.get("name") else None),
                    limit=int(args.get("limit") or 10),
                )
            if action == "delete":
                return self._handle_delete(str(args.get("name") or ""))
            return ToolResult(ok=False, output="", error=f"Unknown playbook action: {action!r}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=str(exc))

    def _handle_list(self) -> ToolResult:
        saved = self.store.list_playbooks()
        lines = [f"Saved Playbooks ({len(saved)}):"]
        for pb in saved:
            lines.append(f"- {pb.name} ({len(pb.steps)} steps): {pb.description or '(no description)'}")
        lines.append("\nBuilt-in Starter Templates: " + ", ".join(sorted(BUILTIN_TEMPLATES.keys())))
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            metadata={"count": len(saved), "templates": sorted(BUILTIN_TEMPLATES.keys())},
        )

    def _handle_show(self, name: str) -> ToolResult:
        pb = self.store.load(name)
        return ToolResult(ok=True, output=json.dumps(pb.to_dict(), indent=2), metadata={"name": pb.name})

    def _handle_create(self, args: dict[str, Any]) -> ToolResult:
        template_name = str(args.get("template") or "").strip()
        name = str(args.get("name") or template_name).strip()
        if not name:
            return ToolResult(ok=False, output="", error="'name' (or 'template') is required for create.")

        if template_name:
            if template_name not in BUILTIN_TEMPLATES:
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"Unknown template {template_name!r}. Available: {', '.join(BUILTIN_TEMPLATES.keys())}",
                )
            raw_def = json.loads(json.dumps(BUILTIN_TEMPLATES[template_name]))
            raw_def["name"] = name
            if args.get("description"):
                raw_def["description"] = str(args["description"])
            extra_vars = _parse_json_or_obj(args.get("variables"), {})
            if isinstance(extra_vars, dict):
                raw_def["variables"].update(extra_vars)
        else:
            steps = _parse_json_or_obj(args.get("steps"), [])
            variables = _parse_json_or_obj(args.get("variables"), {})
            raw_tags = args.get("tags")
            if isinstance(raw_tags, str):
                tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
            elif isinstance(raw_tags, list):
                tags = [str(t) for t in raw_tags]
            else:
                tags = []
            raw_def = {
                "name": name,
                "description": str(args.get("description") or ""),
                "variables": variables if isinstance(variables, dict) else {},
                "steps": steps if isinstance(steps, list) else [],
                "tags": tags,
            }

        pb = PlaybookDefinition.from_dict(raw_def)
        avail = {s.name for s in self._dispatcher.specs()} if self._dispatcher and hasattr(self._dispatcher, "specs") else None
        errs = validate_playbook(pb, available_tools=avail)
        if errs:
            return ToolResult(ok=False, output="", error="Playbook validation failed: " + "; ".join(errs))

        saved_path = self.store.save(pb)
        return ToolResult(
            ok=True,
            output=f"Playbook '{pb.name}' saved ({len(pb.steps)} steps) at {saved_path}.",
            metadata={"name": pb.name, "path": str(saved_path)},
        )

    async def _handle_validate(self, args: dict[str, Any]) -> ToolResult:
        name = str(args.get("name") or "").strip()
        if not name:
            return ToolResult(ok=False, output="", error="'name' is required for validate.")
        pb = self.store.load(name)
        variables = _parse_json_or_obj(args.get("variables"), {})
        runner = PlaybookRunner(self._dispatcher, agent_executor=self._agent_executor, store=self.store)
        preview = await runner.run(pb, variables=variables if isinstance(variables, dict) else {}, dry_run=True)
        return ToolResult(
            ok=bool(preview["valid"]),
            output=json.dumps(preview, indent=2),
            error=("; ".join(preview["validation_errors"]) if not preview["valid"] else None),
            metadata=preview,
        )

    async def _handle_run(self, args: dict[str, Any]) -> ToolResult:
        name = str(args.get("name") or "").strip()
        if not name:
            return ToolResult(ok=False, output="", error="'name' is required for run.")
        if self._dispatcher is None:
            return ToolResult(ok=False, output="", error="No ToolDispatcher attached to PlaybookTool.")

        pb = self.store.load(name)
        variables = _parse_json_or_obj(args.get("variables"), {})
        resume_id = str(args.get("resume_run_id") or "").strip() or None
        runner = PlaybookRunner(self._dispatcher, agent_executor=self._agent_executor, store=self.store)
        run_rec = await runner.run(
            pb,
            variables=variables if isinstance(variables, dict) else {},
            resume_run_id=resume_id,
        )

        ok = run_rec["status"] == "completed"
        lines = [
            f"Playbook '{pb.name}' run `{run_rec['run_id']}`: {run_rec['status'].upper()} ({run_rec['elapsed_s']}s)",
        ]
        for s in run_rec["steps"]:
            icon = "OK" if s["status"] == "completed" else ("SKIP" if s["status"] == "skipped" else "FAIL")
            lines.append(f"- [{icon}] {s['step_id']} ({s['kind']}, {s['elapsed_ms']}ms)")
        if run_rec.get("final_output"):
            lines.append("\nFinal Output:\n" + str(run_rec["final_output"])[:2000])

        err_msg = None if ok else f"Failed at step '{run_rec.get('failed_step_id')}'."
        return ToolResult(ok=ok, output="\n".join(lines), error=err_msg, metadata=run_rec)

    def _handle_history(self, name: Optional[str], limit: int) -> ToolResult:
        runs = self.store.list_runs(playbook_name=name, limit=limit)
        if not runs:
            return ToolResult(ok=True, output="No playbook runs recorded yet.", metadata={"runs": []})
        lines = [f"Playbook Runs ({len(runs)}):"]
        for r in runs:
            lines.append(
                f"- {r['run_id']} | {r['playbook']} | {r['status']} | {r.get('elapsed_s', 0)}s | {r.get('started_at', '')}"
            )
        return ToolResult(ok=True, output="\n".join(lines), metadata={"runs": runs})

    def _handle_delete(self, name: str) -> ToolResult:
        removed = self.store.delete(name)
        if not removed:
            return ToolResult(ok=False, output="", error=f"Playbook {name!r} not found.")
        return ToolResult(ok=True, output=f"Deleted playbook '{name}'.")
