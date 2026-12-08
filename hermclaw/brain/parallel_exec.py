"""Parallel & Wave-Ordered Tool Execution Engine with Read-Only Result Caching.

Classifies tool calls into read-only vs. mutating operations:
- Consecutive read-only calls run concurrently in a parallel wave (deduplicating
  identical in-wave calls and serving cached results when available).
- Mutating / stateful calls execute sequentially as ordered write barriers and
  automatically invalidate affected cache entries.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import structlog

logger = structlog.get_logger(__name__)


# Always safe to run concurrently in a read wave
ALWAYS_READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "file_read",
    "list_dir",
    "grep_search",
    "web_search",
    "url_read",
    "web_readability",
    "exa_search",
    "tavily_search",
    "firecrawl_scrape",
    "pdf_read",
    "vision",
    "system_info",
    "session_search",
    "rag_search",
    "model_catalog",
    "twitter_search",
    "achievements",
})

# Read-only only when the invoked `action` does not mutate state
ACTION_READ_ONLY_TOOLS: dict[str, frozenset[str]] = {
    "git": frozenset({"status", "diff", "log", "show"}),
    "lsp": frozenset({"diagnostics", "definition", "hover", "completions", "symbols", "references"}),
    "kanban": frozenset({"list_boards", "view_board"}),
    "todo": frozenset({"list"}),
    "goals": frozenset({"list", "show"}),
    "memory": frozenset({"search", "list", "stats"}),
    "learning_graph": frozenset({"explore", "search", "visualize", "stats"}),
    "scheduler": frozenset({"list"}),
    "process": frozenset({"list"}),
    "clipboard": frozenset({"read"}),
    "knowledge_vault": frozenset({"query_vault", "list_notes"}),
    "pet": frozenset({"status", "show"}),
    "plan_verify": frozenset({"status"}),
    "playbook": frozenset({"list", "show", "history", "validate"}),
    "delegate": frozenset({"roles", "status", "list", "diff"}),
    "openhue": frozenset({"list_lights", "get_light", "list_scenes", "discover_bridge"}),
    "sonos": frozenset({"discover", "get_state", "get_queue"}),
    "blucli": frozenset({"list_devices", "device_info"}),
}

# Read-only tools whose outputs are deterministic/stable enough to cache across turns
CACHEABLE_READ_TOOLS: frozenset[str] = frozenset({
    "file_read",
    "list_dir",
    "grep_search",
    "pdf_read",
    "web_search",
    "url_read",
    "web_readability",
    "exa_search",
    "tavily_search",
    "firecrawl_scrape",
    "system_info",
    "model_catalog",
    "git",
    "lsp",
    "session_search",
    "rag_search",
    "memory",
    "learning_graph",
    "kanban",
    "todo",
    "goals",
    "knowledge_vault",
})

_DOMAIN_BY_TOOL: dict[str, str] = {
    "file_read": "fs",
    "list_dir": "fs",
    "grep_search": "fs",
    "pdf_read": "fs",
    "lsp": "fs",
    "git": "fs",
    "rag_search": "fs",
    "kanban": "tasks",
    "todo": "tasks",
    "goals": "tasks",
    "memory": "memory",
    "session_search": "memory",
    "learning_graph": "learning",
    "knowledge_vault": "vault",
    "web_search": "web",
    "url_read": "web",
    "web_readability": "web",
    "exa_search": "web",
    "tavily_search": "web",
    "firecrawl_scrape": "web",
    "system_info": "sys",
    "model_catalog": "sys",
}

_PATH_ARG_KEYS = (
    "path",
    "file_path",
    "target_file",
    "directory",
    "dir_path",
    "root",
    "folder",
    "destination",
    "src",
    "dest",
)


def _normalize_path_str(raw: Any) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while "//" in s:
        s = s.replace("//", "/")
    s = s.rstrip("/")
    return s.lower() if os.name == "nt" else s


def _extract_target_paths(args: dict[str, Any]) -> set[str]:
    paths: set[str] = set()
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            norm = _normalize_path_str(val)
            paths.add(norm)
            try:
                paths.add(_normalize_path_str(os.path.abspath(os.path.expanduser(val))))
            except Exception:
                pass
    return paths


def _canonical_args_json(args: dict[str, Any]) -> str:
    filtered = {k: v for k, v in args.items() if k not in ("no_cache", "refresh")}
    return json.dumps(filtered, sort_keys=True, default=str)


def is_call_read_only(
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    spec: Optional[Any] = None,
) -> bool:
    """Determine whether a single tool invocation is safely read-only."""
    if spec is not None and bool(getattr(spec, "read_only", False)):
        return True
    if tool_name in ALWAYS_READ_ONLY_TOOLS:
        return True

    args = arguments if isinstance(arguments, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    if tool_name in ACTION_READ_ONLY_TOOLS:
        if tool_name == "git" and action == "stash":
            return str(args.get("stash_action") or "").strip().lower() == "list"
        return action in ACTION_READ_ONLY_TOOLS[tool_name]

    return False


def is_cacheable_read_only(
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    spec: Optional[Any] = None,
) -> bool:
    """Return True if a read-only call should use/populate the ToolResultCache."""
    if not is_call_read_only(tool_name, arguments, spec):
        return False
    args = arguments if isinstance(arguments, dict) else {}
    if args.get("no_cache") or args.get("refresh"):
        return False
    if tool_name in CACHEABLE_READ_TOOLS:
        return True
    return spec is not None and bool(getattr(spec, "read_only", False))


@dataclass
class _CacheEntry:
    tool_name: str
    domain: str
    target_paths: set[str]
    result: Any
    created_at: float
    file_mtimes_ns: dict[str, int] = field(default_factory=dict)


def _snapshot_file_mtimes(args: dict[str, Any]) -> dict[str, int]:
    mtimes: dict[str, int] = {}
    for key in ("path", "file_path", "target_file"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            try:
                p = os.path.abspath(os.path.expanduser(val))
                st = os.stat(p)
                mtimes[p] = st.st_mtime_ns
            except OSError:
                pass
    return mtimes


class ToolResultCache:
    """Bounded TTL cache for idempotent read-only tool calls with mutation invalidation."""

    def __init__(self, ttl_seconds: float = 120.0, max_entries: int = 256) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self.hits: int = 0
        self.misses: int = 0
        self.invalidations: int = 0

    @staticmethod
    def make_key(tool_name: str, args: dict[str, Any]) -> str:
        return f"{tool_name}:{_canonical_args_json(args)}"

    def get(
        self,
        tool_name: str,
        args: Optional[dict[str, Any]] = None,
        spec: Optional[Any] = None,
    ) -> Optional[Any]:
        clean_args = args if isinstance(args, dict) else {}
        if not is_cacheable_read_only(tool_name, clean_args, spec):
            return None

        key = self.make_key(tool_name, clean_args)
        entry = self._entries.get(key)
        if entry is None:
            self.misses += 1
            return None

        if (time.monotonic() - entry.created_at) > self.ttl_seconds:
            self._entries.pop(key, None)
            self.misses += 1
            return None

        if entry.file_mtimes_ns:
            for fpath, saved_ns in entry.file_mtimes_ns.items():
                try:
                    if os.stat(fpath).st_mtime_ns != saved_ns:
                        self._entries.pop(key, None)
                        self.misses += 1
                        return None
                except OSError:
                    self._entries.pop(key, None)
                    self.misses += 1
                    return None

        self._entries.move_to_end(key)
        self.hits += 1

        from hermclaw.tools.base import ToolResult

        cached_meta = dict(getattr(entry.result, "metadata", None) or {})
        cached_meta["cache_hit"] = True
        return ToolResult(
            ok=bool(entry.result.ok),
            output=str(entry.result.output),
            error=entry.result.error,
            metadata=cached_meta,
        )

    def put(
        self,
        tool_name: str,
        args: Optional[dict[str, Any]],
        result: Any,
        spec: Optional[Any] = None,
    ) -> None:
        if result is None or not getattr(result, "ok", False):
            return
        clean_args = args if isinstance(args, dict) else {}
        if not is_cacheable_read_only(tool_name, clean_args, spec):
            return

        key = self.make_key(tool_name, clean_args)
        entry = _CacheEntry(
            tool_name=tool_name,
            domain=_DOMAIN_BY_TOOL.get(tool_name, "other"),
            target_paths=_extract_target_paths(clean_args),
            result=result,
            created_at=time.monotonic(),
            file_mtimes_ns=_snapshot_file_mtimes(clean_args) if tool_name in ("file_read", "pdf_read") else {},
        )
        self._entries[key] = entry
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def invalidate_for_mutation(
        self,
        tool_name: str,
        args: Optional[dict[str, Any]] = None,
    ) -> int:
        """Invalidate cached entries affected by a mutating tool execution."""
        clean_args = args if isinstance(args, dict) else {}
        if is_call_read_only(tool_name, clean_args):
            return 0

        keys_to_drop: list[str] = []
        mut_paths = _extract_target_paths(clean_args)

        if tool_name in ("file_write", "file_edit"):
            for k, entry in self._entries.items():
                if entry.tool_name in ("list_dir", "grep_search", "git", "rag_search"):
                    keys_to_drop.append(k)
                elif entry.domain == "fs":
                    if not mut_paths or not entry.target_paths or (entry.target_paths & mut_paths):
                        keys_to_drop.append(k)
        elif tool_name in ("patch", "git", "shell", "code_exec", "process", "plan_verify"):
            drop_domains = {"fs", "vault"}
            if tool_name in ("shell", "code_exec", "plan_verify"):
                drop_domains.update({"tasks", "sys"})
            for k, entry in self._entries.items():
                if entry.domain in drop_domains:
                    keys_to_drop.append(k)
        elif tool_name in ("kanban", "todo", "goals"):
            for k, entry in self._entries.items():
                if entry.domain == "tasks":
                    keys_to_drop.append(k)
        elif tool_name == "memory":
            for k, entry in self._entries.items():
                if entry.domain == "memory":
                    keys_to_drop.append(k)
        elif tool_name == "learning_graph":
            for k, entry in self._entries.items():
                if entry.domain == "learning":
                    keys_to_drop.append(k)
        elif tool_name == "knowledge_vault":
            for k, entry in self._entries.items():
                if entry.domain in ("vault", "fs"):
                    keys_to_drop.append(k)
        else:
            # Unknown/MCP mutating tool: invalidate filesystem/repo views conservatively
            for k, entry in self._entries.items():
                if entry.domain == "fs":
                    keys_to_drop.append(k)

        for k in keys_to_drop:
            self._entries.pop(k, None)
        self.invalidations += len(keys_to_drop)
        return len(keys_to_drop)

    def invalidate_domain(self, domain: str) -> int:
        """Invalidate all cached entries belonging to *domain* (e.g. 'web')."""
        keys_to_drop = [k for k, entry in self._entries.items() if entry.domain == domain]
        for k in keys_to_drop:
            self._entries.pop(k, None)
        self.invalidations += len(keys_to_drop)
        return len(keys_to_drop)

    def clear(self) -> None:
        self._entries.clear()

    def stats(self) -> dict[str, int]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "invalidations": self.invalidations,
            "entries": len(self._entries),
        }


@dataclass
class ParallelResult:
    """Result of a parallel / wave-ordered tool execution batch."""

    results: list[dict] = field(default_factory=list)
    total_time_s: float = 0.0
    sequential_time_s: float = 0.0
    speedup: float = 1.0
    waves: int = 0
    cache_hits: int = 0
    write_barriers: int = 0


def partition_tool_waves(
    dispatcher: Any,
    tool_calls: list[dict],
) -> list[tuple[bool, list[tuple[int, dict]]]]:
    """Group consecutive read-only calls into parallel waves and keep mutating calls serial."""
    get_spec = getattr(dispatcher, "get_spec", None)
    waves: list[tuple[bool, list[tuple[int, dict]]]] = []
    current_reads: list[tuple[int, dict]] = []

    for idx, tc in enumerate(tool_calls):
        name = str(tc.get("name", ""))
        args = tc.get("arguments") or {}
        spec = get_spec(name) if callable(get_spec) else None
        if is_call_read_only(name, args, spec):
            current_reads.append((idx, tc))
        else:
            if current_reads:
                waves.append((True, current_reads))
                current_reads = []
            waves.append((False, [(idx, tc)]))

    if current_reads:
        waves.append((True, current_reads))

    return waves


async def _emit_event(
    callback: Optional[Callable[[dict[str, Any]], Any]],
    payload: dict[str, Any],
) -> None:
    if callback is None:
        return
    try:
        res = callback(payload)
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


async def execute_tool_batch(
    dispatcher: Any,
    tool_calls: list[dict],
    *,
    cache: Optional[ToolResultCache] = None,
    max_concurrent: int = 5,
    on_event: Optional[Callable[[dict[str, Any]], Any]] = None,
) -> ParallelResult:
    """Execute a tool batch safely using Read-Parallel / Write-Serial waves and optional caching."""
    if not tool_calls:
        return ParallelResult()

    from hermclaw.tools.base import ToolResult

    start = time.monotonic()
    get_spec = getattr(dispatcher, "get_spec", None)
    waves = partition_tool_waves(dispatcher, tool_calls)
    ordered_outputs: dict[int, dict] = {}
    individual_times: list[float] = []
    cache_hits = 0
    write_barriers = 0
    semaphore = asyncio.Semaphore(max_concurrent)

    async def _dispatch_single(idx: int, tc: dict, mode: str) -> tuple[int, dict, float, bool]:
        name = str(tc.get("name", ""))
        args = tc.get("arguments") or {}
        tc_id = tc.get("id", "")
        spec = get_spec(name) if callable(get_spec) else None

        await _emit_event(
            on_event,
            {
                "type": "tool_start",
                "tool": name,
                "tool_call_id": tc_id,
                "mode": mode,
                "arguments": args,
            },
        )

        t0 = time.monotonic()
        cached_hit = False
        try:
            web_policy = getattr(dispatcher, "web_policy", None)
            if cache is not None and web_policy is not None:
                pol_ver = getattr(web_policy, "version", 0)
                if getattr(cache, "_web_policy_version", None) != pol_ver:
                    cache.invalidate_domain("web")
                    setattr(cache, "_web_policy_version", pol_ver)

            sentinel_gw = getattr(dispatcher, "sentinel", None)
            if cache is not None and sentinel_gw is not None:
                s_epoch = getattr(sentinel_gw, "policy_epoch", 0)
                if getattr(cache, "_sentinel_policy_epoch", None) != s_epoch:
                    cache.clear()
                    setattr(cache, "_sentinel_policy_epoch", s_epoch)

            if cache is not None and mode == "read_parallel":
                cached_res = cache.get(name, args, spec=spec)
                if cached_res is not None:
                    if sentinel_gw is not None:
                        cache_deny = sentinel_gw.precheck_cached_read(name, args)
                        if cache_deny:
                            cached_res = None
                    if cached_res is not None:
                        cached_hit = True
                        result = cached_res
                if cached_res is None:
                    async with semaphore:
                        result = await dispatcher.dispatch(name, args)
                    cache.put(name, args, result, spec=spec)
            elif mode == "read_parallel":
                async with semaphore:
                    result = await dispatcher.dispatch(name, args)
            else:
                result = await dispatcher.dispatch(name, args)
                if cache is not None:
                    cache.invalidate_for_mutation(name, args)
        except Exception as exc:
            result = ToolResult(ok=False, output="", error=str(exc))

        elapsed = time.monotonic() - t0
        preview_src = result.output if getattr(result, "ok", False) else (getattr(result, "error", None) or getattr(result, "output", ""))
        await _emit_event(
            on_event,
            {
                "type": "tool_end",
                "tool": name,
                "tool_call_id": tc_id,
                "mode": mode,
                "ok": bool(getattr(result, "ok", False)),
                "cached": cached_hit,
                "elapsed_ms": round(elapsed * 1000, 1),
                "preview": str(preview_src)[:300],
            },
        )
        return (
            idx,
            {
                "tool_call_id": tc_id,
                "name": name,
                "result": result,
                "time_s": elapsed,
                "cached": cached_hit,
                "mode": mode,
            },
            elapsed,
            cached_hit,
        )

    for is_read_wave, wave_items in waves:
        if is_read_wave:
            # Deduplicate identical uncached read calls within the same parallel wave
            inflight: dict[str, asyncio.Task[tuple[Any, float, bool]]] = {}

            async def _run_wave_item(idx: int, tc: dict) -> tuple[int, dict, float, bool]:
                name = str(tc.get("name", ""))
                args = tc.get("arguments") or {}
                spec = get_spec(name) if callable(get_spec) else None
                can_dedupe = is_cacheable_read_only(name, args, spec)
                if can_dedupe and len(wave_items) > 1:
                    dedupe_key = ToolResultCache.make_key(name, args)
                    existing_task = inflight.get(dedupe_key)
                    if existing_task is not None:
                        await _emit_event(
                            on_event,
                            {
                                "type": "tool_start",
                                "tool": name,
                                "tool_call_id": tc.get("id", ""),
                                "mode": "read_parallel",
                                "arguments": args,
                            },
                        )
                        base_res, base_elapsed, _ = await existing_task
                        dup_meta = dict(getattr(base_res, "metadata", None) or {})
                        dup_meta["cache_hit"] = True
                        sentinel_gw = getattr(dispatcher, "sentinel", None)
                        if sentinel_gw is not None and not getattr(base_res, "ok", True):
                            # Do not replay failed/blocked results blindly via dedupe without flag
                            pass
                        dup_res = ToolResult(
                            ok=bool(base_res.ok),
                            output=str(base_res.output),
                            error=base_res.error,
                            metadata=dup_meta,
                        )
                        await _emit_event(
                            on_event,
                            {
                                "type": "tool_end",
                                "tool": name,
                                "tool_call_id": tc.get("id", ""),
                                "mode": "read_parallel",
                                "ok": bool(dup_res.ok),
                                "cached": True,
                                "elapsed_ms": round(base_elapsed * 1000, 1),
                                "preview": str(dup_res.output)[:300],
                            },
                        )
                        return (
                            idx,
                            {
                                "tool_call_id": tc.get("id", ""),
                                "name": name,
                                "result": dup_res,
                                "time_s": base_elapsed,
                                "cached": True,
                                "mode": "read_parallel",
                            },
                            base_elapsed,
                            True,
                        )

                    async def _owner_wrapper() -> tuple[Any, float, bool]:
                        out = await _dispatch_single(idx, tc, "read_parallel")
                        return (out[1]["result"], out[2], out[3])

                    owner_task = asyncio.create_task(_owner_wrapper())
                    inflight[dedupe_key] = owner_task
                    res_val, elapsed, hit = await owner_task
                    # Primary call returned via _dispatch_single
                    return (
                        idx,
                        {
                            "tool_call_id": tc.get("id", ""),
                            "name": name,
                            "result": res_val,
                            "time_s": elapsed,
                            "cached": hit,
                            "mode": "read_parallel",
                        },
                        elapsed,
                        hit,
                    )

                return await _dispatch_single(idx, tc, "read_parallel")

            wave_done = await asyncio.gather(*(_run_wave_item(i, tc) for i, tc in wave_items))
            for idx, entry, elapsed, hit in wave_done:
                ordered_outputs[idx] = entry
                individual_times.append(elapsed)
                if hit:
                    cache_hits += 1
        else:
            write_barriers += 1
            idx, tc = wave_items[0]
            _, entry, elapsed, hit = await _dispatch_single(idx, tc, "write_serial")
            ordered_outputs[idx] = entry
            individual_times.append(elapsed)
            if hit:
                cache_hits += 1

    ordered_results = [ordered_outputs[i] for i in range(len(tool_calls))]
    total_time = time.monotonic() - start
    sequential_est = sum(individual_times)
    return ParallelResult(
        results=ordered_results,
        total_time_s=round(total_time, 3),
        sequential_time_s=round(sequential_est, 3),
        speedup=round(sequential_est / max(total_time, 0.001), 2),
        waves=len(waves),
        cache_hits=cache_hits,
        write_barriers=write_barriers,
    )


async def execute_parallel(
    dispatcher: Any,
    tool_calls: list[dict],
    max_concurrent: int = 5,
) -> ParallelResult:
    """Execute multiple tool calls concurrently (legacy unfiltered helper)."""
    if not tool_calls:
        return ParallelResult()

    start = time.monotonic()
    semaphore = asyncio.Semaphore(max_concurrent)

    async def _run_one(tc: dict, index: int) -> tuple[int, dict, float]:
        async with semaphore:
            t0 = time.monotonic()
            try:
                result = await dispatcher.dispatch(tc["name"], tc.get("arguments", {}))
                elapsed = time.monotonic() - t0
                return index, {
                    "tool_call_id": tc.get("id", ""),
                    "name": tc["name"],
                    "result": result,
                    "time_s": elapsed,
                }, elapsed
            except Exception as exc:
                elapsed = time.monotonic() - t0
                from hermclaw.tools.base import ToolResult
                return index, {
                    "tool_call_id": tc.get("id", ""),
                    "name": tc["name"],
                    "result": ToolResult(ok=False, output="", error=str(exc)),
                    "time_s": elapsed,
                }, elapsed

    tasks = [_run_one(tc, i) for i, tc in enumerate(tool_calls)]
    completed = await asyncio.gather(*tasks)

    completed_sorted = sorted(completed, key=lambda x: x[0])
    results = [item[1] for item in completed_sorted]
    times = [item[2] for item in completed_sorted]

    total_time = time.monotonic() - start
    sequential_est = sum(times)

    return ParallelResult(
        results=results,
        total_time_s=round(total_time, 3),
        sequential_time_s=round(sequential_est, 3),
        speedup=round(sequential_est / max(total_time, 0.001), 2),
        waves=1,
    )


@dataclass
class PipelineStage:
    """A single stage in a tool execution pipeline."""
    tool_name: str
    arguments: dict = field(default_factory=dict)
    condition: Optional[str] = None
    transform: Optional[str] = None


async def execute_pipeline(
    dispatcher: Any,
    stages: list[PipelineStage],
) -> list[dict]:
    """Execute a sequence of tool calls as a pipeline."""
    results = []
    prev_output = ""

    for i, stage in enumerate(stages):
        if stage.condition == "success" and results and not results[-1].get("ok"):
            results.append({"stage": i, "skipped": True, "reason": "Previous stage failed"})
            continue
        if stage.condition == "failure" and results and results[-1].get("ok"):
            results.append({"stage": i, "skipped": True, "reason": "Previous stage succeeded"})
            continue

        args = dict(stage.arguments)
        for key, val in args.items():
            if isinstance(val, str) and "{{prev}}" in val:
                args[key] = val.replace("{{prev}}", prev_output)

        try:
            result = await dispatcher.dispatch(stage.tool_name, args)
            results.append({
                "stage": i,
                "tool": stage.tool_name,
                "ok": result.ok,
                "output": result.output[:500],
                "error": result.error,
            })
            if result.ok:
                prev_output = result.output
        except Exception as exc:
            results.append({
                "stage": i,
                "tool": stage.tool_name,
                "ok": False,
                "error": str(exc),
            })

    return results
