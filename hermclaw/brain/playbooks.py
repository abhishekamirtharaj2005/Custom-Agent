"""Persistent Multi-Step Workflow Playbooks Engine.

Allows HermClaw and users to define, validate, persist, run, and resume
deterministic or hybrid (tool + agent) multi-step pipelines featuring:
- Direct tool steps (zero LLM token overhead)
- Agent reasoning steps (`agent_executor`)
- Parallel fan-out stages (`kind="parallel"`)
- Template substitution (`{{prev}}`, `{{vars.key}}`, `{{steps.id.output}}`)
- Conditional branching (`when`), retries, timeouts, and error policies
- Persisted execution history & crash/failure resume (`resume_run_id`)
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import inspect
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import structlog

logger = structlog.get_logger(__name__)

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_TEMPLATE_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
_VALID_KINDS = {"tool", "agent", "parallel"}
_VALID_ON_ERROR = {"stop", "continue"}


def validate_playbook_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not _SAFE_NAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid playbook name {name!r}: must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,63}}$."
        )
    return cleaned


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@dataclasses.dataclass
class PlaybookStep:
    id: str
    kind: str = "tool"  # tool | agent | parallel
    tool: Optional[str] = None
    args: dict[str, Any] = dataclasses.field(default_factory=dict)
    prompt: str = ""
    preferred_tools: list[str] = dataclasses.field(default_factory=list)
    steps: list[PlaybookStep] = dataclasses.field(default_factory=list)
    when: Optional[str] = None
    on_error: str = "stop"  # stop | continue
    retries: int = 0
    timeout_s: float = 120.0

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
        }
        if self.tool:
            d["tool"] = self.tool
        if self.args:
            d["args"] = self.args
        if self.prompt:
            d["prompt"] = self.prompt
        if self.preferred_tools:
            d["preferred_tools"] = self.preferred_tools
        if self.steps:
            d["steps"] = [s.to_dict() for s in self.steps]
        if self.when:
            d["when"] = self.when
        if self.on_error != "stop":
            d["on_error"] = self.on_error
        if self.retries:
            d["retries"] = self.retries
        if self.timeout_s != 120.0:
            d["timeout_s"] = self.timeout_s
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any], index: int = 1) -> PlaybookStep:
        step_id = str(raw.get("id") or f"step_{index}").strip()
        kind = str(raw.get("kind") or ("parallel" if raw.get("steps") else ("agent" if raw.get("prompt") else "tool"))).strip().lower()
        child_raws = raw.get("steps") or []
        children = [
            s if isinstance(s, PlaybookStep) else cls.from_dict(s, i + 1)
            for i, s in enumerate(child_raws)
        ]
        return cls(
            id=step_id,
            kind=kind,
            tool=(str(raw["tool"]).strip() if raw.get("tool") else None),
            args=dict(raw.get("args") or raw.get("arguments") or {}),
            prompt=str(raw.get("prompt") or ""),
            preferred_tools=[str(t) for t in (raw.get("preferred_tools") or [])],
            steps=children,
            when=(str(raw["when"]).strip() if raw.get("when") else None),
            on_error=str(raw.get("on_error") or "stop").strip().lower(),
            retries=max(0, int(raw.get("retries") or 0)),
            timeout_s=max(0.05, float(raw.get("timeout_s") or 120.0)),
        )


@dataclasses.dataclass
class PlaybookDefinition:
    name: str
    description: str = ""
    variables: dict[str, Any] = dataclasses.field(default_factory=dict)
    steps: list[PlaybookStep] = dataclasses.field(default_factory=list)
    tags: list[str] = dataclasses.field(default_factory=list)
    created_at: str = dataclasses.field(default_factory=_now_iso)
    updated_at: str = dataclasses.field(default_factory=_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "variables": dict(self.variables),
            "steps": [s.to_dict() for s in self.steps],
            "tags": list(self.tags),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlaybookDefinition:
        name = validate_playbook_name(str(raw.get("name", "")))
        raw_steps = raw.get("steps") or []
        steps = [
            s if isinstance(s, PlaybookStep) else PlaybookStep.from_dict(s, i + 1)
            for i, s in enumerate(raw_steps)
        ]
        return cls(
            name=name,
            description=str(raw.get("description") or ""),
            variables=dict(raw.get("variables") or {}),
            steps=steps,
            tags=[str(t) for t in (raw.get("tags") or [])],
            created_at=str(raw.get("created_at") or _now_iso()),
            updated_at=str(raw.get("updated_at") or _now_iso()),
        )


BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "repo-health-check": {
        "name": "repo-health-check",
        "description": "Inspect git status/diff in parallel, then execute test command.",
        "variables": {"cwd": ".", "test_cmd": "pytest -q"},
        "tags": ["git", "testing", "ci"],
        "steps": [
            {
                "id": "git_inspect",
                "kind": "parallel",
                "steps": [
                    {"id": "git_status", "kind": "tool", "tool": "git", "args": {"action": "status", "cwd": "{{vars.cwd}}"}},
                    {"id": "git_diff", "kind": "tool", "tool": "git", "args": {"action": "diff", "cwd": "{{vars.cwd}}"}},
                ],
            },
            {
                "id": "run_tests",
                "kind": "tool",
                "tool": "shell",
                "args": {"command": "{{vars.test_cmd}}"},
                "when": "always",
            },
        ],
    },
    "workspace-briefing": {
        "name": "workspace-briefing",
        "description": "Collect system metrics, active todos, and goals in parallel, then summarize.",
        "variables": {},
        "tags": ["productivity", "daily"],
        "steps": [
            {
                "id": "collect_state",
                "kind": "parallel",
                "steps": [
                    {"id": "sys", "kind": "tool", "tool": "system_info", "args": {}},
                    {"id": "todos", "kind": "tool", "tool": "todo", "args": {"action": "list"}},
                    {"id": "goals", "kind": "tool", "tool": "goals", "args": {"action": "list"}},
                ],
            },
            {
                "id": "summarize",
                "kind": "agent",
                "prompt": "Summarize this workspace status, active todos, and goals concisely:\n\n{{prev}}",
                "when": "always",
            },
        ],
    },
    "research-and-save": {
        "name": "research-and-save",
        "description": "Search web for a topic and archive the findings as a Knowledge Vault note.",
        "variables": {"topic": "AI agents"},
        "tags": ["research", "vault"],
        "steps": [
            {"id": "web_lookup", "kind": "tool", "tool": "web_search", "args": {"query": "{{vars.topic}}"}},
            {
                "id": "save_vault",
                "kind": "tool",
                "tool": "knowledge_vault",
                "args": {"action": "create_note", "title": "{{vars.topic}}", "content": "{{prev}}"},
                "when": "prev.ok",
            },
        ],
    },
}


def validate_condition_syntax(when: Optional[str]) -> Optional[str]:
    """Validate `when` expression syntax; return error string or None."""
    if not when:
        return None
    w = when.strip()
    if w in ("always", "prev.ok", "prev.failed", "not_empty"):
        return None
    if w.startswith(("contains:", "icontains:", "var:", "not_var:")):
        return None
    if w.startswith("step:") and (w.endswith(".ok") or w.endswith(".failed")):
        return None
    return (
        f"Unsupported condition {when!r}. Valid forms: always, prev.ok, prev.failed, "
        "not_empty, contains:<text>, icontains:<text>, step:<id>.ok, step:<id>.failed, var:<k>, not_var:<k>."
    )


def validate_playbook(
    playbook: PlaybookDefinition,
    available_tools: Optional[set[str]] = None,
) -> list[str]:
    """Return a list of validation errors (empty list means valid)."""
    errors: list[str] = []
    try:
        validate_playbook_name(playbook.name)
    except ValueError as exc:
        errors.append(str(exc))

    if not playbook.steps:
        errors.append("Playbook must contain at least one step.")
        return errors

    seen_ids: set[str] = set()

    def _walk(steps: list[PlaybookStep], depth: int) -> None:
        if depth > 4:
            errors.append("Parallel step nesting exceeds maximum depth (4).")
            return
        for s in steps:
            if not s.id:
                errors.append("Every step must have a non-empty 'id'.")
            elif s.id in seen_ids:
                errors.append(f"Duplicate step id: {s.id!r}")
            else:
                seen_ids.add(s.id)

            if s.kind not in _VALID_KINDS:
                errors.append(f"Step {s.id!r} has invalid kind {s.kind!r} (expected tool|agent|parallel).")
            if s.on_error not in _VALID_ON_ERROR:
                errors.append(f"Step {s.id!r} has invalid on_error {s.on_error!r} (expected stop|continue).")
            cond_err = validate_condition_syntax(s.when)
            if cond_err:
                errors.append(f"Step {s.id!r}: {cond_err}")

            if s.kind == "tool":
                if not s.tool:
                    errors.append(f"Step {s.id!r} (kind='tool') requires 'tool' name.")
                elif available_tools is not None and s.tool not in available_tools:
                    errors.append(f"Step {s.id!r} references unknown tool {s.tool!r}.")
            elif s.kind == "agent":
                if not s.prompt.strip():
                    errors.append(f"Step {s.id!r} (kind='agent') requires non-empty 'prompt'.")
            elif s.kind == "parallel":
                if not s.steps:
                    errors.append(f"Step {s.id!r} (kind='parallel') requires child 'steps'.")
                else:
                    _walk(s.steps, depth + 1)

    _walk(playbook.steps, 1)
    return errors


def render_templates(
    value: Any,
    variables: dict[str, Any],
    step_outputs: dict[str, dict[str, Any]],
    prev_output: str,
) -> Any:
    """Recursively expand `{{prev}}`, `{{vars.k}}`, and `{{steps.id.output}}` placeholders."""
    if isinstance(value, str):
        def _sub(match: re.Match[str]) -> str:
            token = match.group(1)
            if token in ("prev", "prev.output"):
                return prev_output
            if token == "prev.ok":
                return str(step_outputs.get("__prev__", {}).get("ok", ""))
            if token == "prev.error":
                return str(step_outputs.get("__prev__", {}).get("error") or "")
            if token.startswith("vars."):
                vkey = token[5:]
                return str(variables.get(vkey, ""))
            if token.startswith("steps."):
                parts = token.split(".", 2)
                if len(parts) == 3:
                    sid, fld = parts[1], parts[2]
                    rec = step_outputs.get(sid, {})
                    val = rec.get(fld, "")
                    return "" if val is None else str(val)
                return ""
            if token in variables:
                return str(variables[token])
            return match.group(0)

        return _TEMPLATE_RE.sub(_sub, value)

    if isinstance(value, dict):
        return {k: render_templates(v, variables, step_outputs, prev_output) for k, v in value.items()}
    if isinstance(value, list):
        return [render_templates(item, variables, step_outputs, prev_output) for item in value]
    return value


def evaluate_condition(
    when: Optional[str],
    prev_record: Optional[dict[str, Any]],
    step_outputs: dict[str, dict[str, Any]],
    variables: dict[str, Any],
) -> bool:
    """Evaluate a step condition dynamically."""
    if not when:
        return True
    w = when.strip()
    if w == "always":
        return True
    if w == "prev.ok":
        return prev_record is None or bool(prev_record.get("ok"))
    if w == "prev.failed":
        return prev_record is not None and not bool(prev_record.get("ok"))
    if w == "not_empty":
        return bool(str((prev_record or {}).get("output") or "").strip())
    if w.startswith("contains:"):
        needle = w[len("contains:"):]
        return needle in str((prev_record or {}).get("output") or "")
    if w.startswith("icontains:"):
        needle = w[len("icontains:"):].lower()
        return needle in str((prev_record or {}).get("output") or "").lower()
    if w.startswith("step:"):
        rest = w[len("step:"):]
        if rest.endswith(".ok"):
            sid = rest[:-3]
            return bool(step_outputs.get(sid, {}).get("ok"))
        if rest.endswith(".failed"):
            sid = rest[:-7]
            return (sid in step_outputs) and not bool(step_outputs[sid].get("ok"))
    if w.startswith("var:"):
        return bool(variables.get(w[len("var:"):]))
    if w.startswith("not_var:"):
        return not bool(variables.get(w[len("not_var:"):]))
    raise ValueError(f"Unknown condition expression: {when!r}")


class PlaybookStore:
    """Filesystem-backed per-profile store for playbooks and run history."""

    def __init__(self, playbooks_dir: Path) -> None:
        self.root = Path(playbooks_dir)
        self.runs_dir = self.root / "_runs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, name: str) -> Path:
        clean = validate_playbook_name(name)
        return self.root / f"{clean}.json"

    def save(self, playbook: PlaybookDefinition) -> Path:
        playbook.updated_at = _now_iso()
        target = self._path_for(playbook.name)
        target.write_text(json.dumps(playbook.to_dict(), indent=2), encoding="utf-8")
        return target

    def load(self, name: str) -> PlaybookDefinition:
        clean = validate_playbook_name(name)
        for ext in (".json", ".yaml", ".yml"):
            cand = self.root / f"{clean}{ext}"
            if cand.exists():
                raw_text = cand.read_text(encoding="utf-8")
                if ext == ".json":
                    data = json.loads(raw_text)
                else:
                    import yaml
                    data = yaml.safe_load(raw_text) or {}
                if not isinstance(data, dict):
                    raise ValueError(f"Playbook file {cand.name} must define a mapping.")
                data.setdefault("name", clean)
                return PlaybookDefinition.from_dict(data)
        raise FileNotFoundError(f"Playbook {clean!r} not found in {self.root}")

    def list_playbooks(self) -> list[PlaybookDefinition]:
        items: list[PlaybookDefinition] = []
        seen: set[str] = set()
        for p in sorted(self.root.iterdir()):
            if p.is_dir() or p.name.startswith("_"):
                continue
            if p.suffix.lower() not in (".json", ".yaml", ".yml"):
                continue
            stem = p.stem
            if stem in seen:
                continue
            try:
                items.append(self.load(stem))
                seen.add(stem)
            except Exception as exc:
                logger.warning("playbook.load_skipped", file=str(p), error=str(exc))
        return items

    def delete(self, name: str) -> bool:
        clean = validate_playbook_name(name)
        deleted = False
        for ext in (".json", ".yaml", ".yml"):
            p = self.root / f"{clean}{ext}"
            if p.exists():
                p.unlink()
                deleted = True
        return deleted

    def save_run(self, run_record: dict[str, Any]) -> Path:
        run_id = str(run_record["run_id"])
        validate_playbook_name(run_id)
        out_path = self.runs_dir / f"{run_id}.json"
        out_path.write_text(json.dumps(run_record, indent=2), encoding="utf-8")
        return out_path

    def load_run(self, run_id: str) -> dict[str, Any]:
        clean = validate_playbook_name(run_id)
        path = self.runs_dir / f"{clean}.json"
        if not path.exists():
            raise FileNotFoundError(f"Playbook run {clean!r} not found.")
        return json.loads(path.read_text(encoding="utf-8"))

    def list_runs(self, playbook_name: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        files = sorted(self.runs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if playbook_name and rec.get("playbook") != playbook_name:
                continue
            records.append(rec)
            if len(records) >= limit:
                break
        return records


class PlaybookRunner:
    """Executes PlaybookDefinitions against a ToolDispatcher and optional agent executor."""

    def __init__(
        self,
        dispatcher: Any,
        agent_executor: Optional[Any] = None,
        store: Optional[PlaybookStore] = None,
        on_step_event: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.agent_executor = agent_executor
        self.store = store
        self.on_step_event = on_step_event

    def _available_tool_names(self) -> Optional[set[str]]:
        specs_fn = getattr(self.dispatcher, "specs", None)
        if callable(specs_fn):
            try:
                return {s.name for s in specs_fn()}
            except Exception:
                return None
        return None

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self.on_step_event is None:
            return
        try:
            res = self.on_step_event(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    async def _execute_leaf_once(
        self,
        step: PlaybookStep,
        variables: dict[str, Any],
        step_outputs: dict[str, dict[str, Any]],
        prev_output: str,
    ) -> tuple[bool, str, Optional[str]]:
        if step.kind == "tool":
            if not step.tool:
                return False, "", f"Step '{step.id}' missing tool name."
            rendered_args = render_templates(step.args, variables, step_outputs, prev_output)
            res = await self.dispatcher.dispatch(step.tool, rendered_args)
            if getattr(res, "ok", False):
                return True, str(getattr(res, "output", "")), None
            return False, str(getattr(res, "output", "")), str(getattr(res, "error", None) or "Tool execution failed.")

        if step.kind == "agent":
            if self.agent_executor is None:
                return False, "", f"Step '{step.id}' requires agent_executor, which is not configured."
            rendered_prompt = str(render_templates(step.prompt, variables, step_outputs, prev_output))
            supports_tools = False
            try:
                sig = inspect.signature(self.agent_executor)
                supports_tools = len(sig.parameters) >= 2
            except Exception:
                pass
            text = (
                await self.agent_executor(rendered_prompt, step.preferred_tools or None)
                if supports_tools
                else await self.agent_executor(rendered_prompt)
            )
            return True, str(text or ""), None

        return False, "", f"Unsupported leaf kind: {step.kind!r}"

    async def _execute_step(
        self,
        step: PlaybookStep,
        variables: dict[str, Any],
        step_outputs: dict[str, dict[str, Any]],
        prev_record: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        prev_output = str((prev_record or {}).get("output") or "")
        if not evaluate_condition(step.when, prev_record, step_outputs, variables):
            rec = {
                "step_id": step.id,
                "kind": step.kind,
                "status": "skipped",
                "ok": True,
                "output": "",
                "error": None,
                "attempts": 0,
                "elapsed_ms": 0.0,
            }
            step_outputs[step.id] = rec
            return rec

        t0 = time.monotonic()
        await self._emit({"type": "playbook_step_start", "step_id": step.id, "kind": step.kind})

        if step.kind == "parallel":
            # Child branches inherit pre-step prev_output consistently without racing mutating prev
            snapshot_outputs = dict(step_outputs)
            coros = [
                self._execute_step(child, variables, snapshot_outputs, prev_record)
                for child in step.steps
            ]
            children_recs = await asyncio.gather(*coros)
            step_outputs.update(snapshot_outputs)
            for cr in children_recs:
                step_outputs[cr["step_id"]] = cr

            failed_children = [c for c in children_recs if not c["ok"] and c["status"] != "skipped"]
            step_ok = len(failed_children) == 0
            combined_parts = [
                f"[{c['step_id']}]: {c['output']}" if c["output"] else f"[{c['step_id']}]: (no output)"
                for c in children_recs
                if c["status"] != "skipped"
            ]
            err_msg = (
                "; ".join(f"{c['step_id']}: {c['error']}" for c in failed_children if c.get("error"))
                if not step_ok
                else None
            )
            rec = {
                "step_id": step.id,
                "kind": "parallel",
                "status": "completed" if step_ok else "failed",
                "ok": step_ok,
                "output": "\n\n".join(combined_parts),
                "error": err_msg,
                "attempts": 1,
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 2),
                "children": list(children_recs),
            }
            step_outputs[step.id] = rec
            await self._emit({"type": "playbook_step_end", **rec})
            return rec

        attempts = 0
        ok = False
        output = ""
        error: Optional[str] = None
        max_attempts = 1 + max(0, step.retries)

        while attempts < max_attempts:
            attempts += 1
            try:
                ok, output, error = await asyncio.wait_for(
                    self._execute_leaf_once(step, variables, step_outputs, prev_output),
                    timeout=step.timeout_s,
                )
                if ok:
                    error = None
                    break
            except asyncio.TimeoutError:
                ok = False
                error = f"Step '{step.id}' timed out after {step.timeout_s}s."
            except Exception as exc:
                ok = False
                error = str(exc)

            if attempts < max_attempts:
                await asyncio.sleep(min(0.2 * attempts, 1.0))

        rec = {
            "step_id": step.id,
            "kind": step.kind,
            "status": "completed" if ok else "failed",
            "ok": ok,
            "output": output,
            "error": error,
            "attempts": attempts,
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 2),
        }
        step_outputs[step.id] = rec
        await self._emit({"type": "playbook_step_end", **rec})
        return rec

    async def run(
        self,
        playbook: PlaybookDefinition,
        variables: Optional[dict[str, Any]] = None,
        *,
        dry_run: bool = False,
        resume_run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run (or dry-run / resume) `playbook` and return structured execution record."""
        merged_vars = dict(playbook.variables)
        if variables:
            merged_vars.update(variables)

        val_errors = validate_playbook(playbook, available_tools=self._available_tool_names())
        if dry_run:
            return {
                "playbook": playbook.name,
                "dry_run": True,
                "valid": len(val_errors) == 0,
                "validation_errors": val_errors,
                "variables": merged_vars,
                "planned_steps": [s.to_dict() for s in playbook.steps],
            }

        if val_errors:
            raise ValueError("Invalid playbook: " + "; ".join(val_errors))

        step_outputs: dict[str, dict[str, Any]] = {}
        prev_record: Optional[dict[str, Any]] = None
        already_completed: dict[str, dict[str, Any]] = {}

        if resume_run_id and self.store is not None:
            prior = self.store.load_run(resume_run_id)
            merged_vars = {**(prior.get("variables") or {}), **merged_vars}
            for srec in prior.get("steps") or []:
                if srec.get("status") == "completed":
                    sid = str(srec["step_id"])
                    already_completed[sid] = dict(srec)
                    step_outputs[sid] = dict(srec)
                    for child in srec.get("children") or []:
                        step_outputs[str(child["step_id"])] = dict(child)

        run_id = f"run_{uuid.uuid4().hex[:10]}"
        started_at = _now_iso()
        t_start = time.monotonic()
        executed_steps: list[dict[str, Any]] = []
        failed_step_id: Optional[str] = None

        for step in playbook.steps:
            if step.id in already_completed:
                reused = dict(already_completed[step.id])
                reused["resumed_skip"] = True
                executed_steps.append(reused)
                prev_record = reused
                step_outputs["__prev__"] = reused
                continue

            rec = await self._execute_step(step, merged_vars, step_outputs, prev_record)
            executed_steps.append(rec)

            if rec["status"] != "skipped":
                prev_record = rec
                step_outputs["__prev__"] = rec

            if not rec["ok"] and rec["status"] == "failed" and step.on_error == "stop":
                failed_step_id = step.id
                break

        status = "failed" if failed_step_id is not None else "completed"
        final_output = ""
        for rec in reversed(executed_steps):
            if rec.get("output"):
                final_output = str(rec["output"])
                break

        run_record: dict[str, Any] = {
            "run_id": run_id,
            "playbook": playbook.name,
            "resumed_from": resume_run_id,
            "status": status,
            "started_at": started_at,
            "completed_at": _now_iso(),
            "elapsed_s": round(time.monotonic() - t_start, 3),
            "variables": merged_vars,
            "steps": executed_steps,
            "failed_step_id": failed_step_id,
            "final_output": final_output,
        }
        if self.store is not None:
            self.store.save_run(run_record)
        return run_record
