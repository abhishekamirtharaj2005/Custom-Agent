"""Approvals configuration and gate construction.

approvals.mode:
  manual (default) -- every flagged call pauses for user confirmation
  smart             -- a cheap auxiliary model call classifies risk; only
                        genuinely uncertain calls escalate to the user
  off               -- explicit opt-out only, never a default, logged
                        loudly when active

The hardline subset (see tools/base.py's HARDLINE_PATTERNS) is enforced
regardless of mode, including "off".
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import json
import re
from typing import Any, Awaitable, Callable, Optional

import structlog

from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, check_dangerous_command

logger = structlog.get_logger(__name__)

_SAFE_APPROVAL_TOOLS = frozenset({
    "file_read", "list_dir", "grep_search", "pdf_read", "system_info",
    "session_search", "memory", "todo", "kanban", "rag_search",
    "model_catalog", "notify", "clipboard",
    # Workspace write/version tools are already guarded by SENTINEL ProtectedPaths,
    # FileAccessPolicy, IntentLock, and ReversibleSnapshotEngine.
    "file_write", "file_edit", "patch", "git", "skill_crystallize",
})

_BENIGN_SHELL_PREFIX_RE = re.compile(
    r"^\s*(?:git\s+(?:status|diff|log|branch|show)|pytest|ls|dir|pwd|echo|whoami|"
    r"python\s+(?:--version|-V)|node\s+(?:--version|-v)|ffmpeg\s+-version|"
    r"winget\s+(?:search|list))\b[^|;&<>`]*$",
    re.IGNORECASE,
)

_SMART_CLASSIFIER_SYSTEM = (
    "You are a fast security triage classifier for local desktop AI tool calls. "
    "Evaluate strictly whether the call poses risk of unintended destructive data loss, "
    "credential/secret exfiltration, registry/firewall tampering, or arbitrary remote execution. "
    "Respond with one word only: SAFE or RISKY."
)


def build_llm_smart_classifier(
    transport: Any,
    *,
    timeout_s: float = 4.0,
    cache_size: int = 64,
    fail_on_transport_error: bool = False,
) -> Callable[[str, dict[str, Any]], Awaitable[bool]]:
    """Create a cached AI risk classifier (`True` => ask user approval).

    By default, if the auxiliary LLM endpoint is offline/unreachable
    (`fail_on_transport_error=False`), degrades gracefully to `False` so
    SENTINEL's deterministic policies decide without breaking offline workflows.
    Uncertain or explicit `RISKY` model replies still return `True`.
    """
    decision_cache: OrderedDict[tuple[str, str], bool] = OrderedDict()

    async def _classify(tool_name: str, args: dict[str, Any]) -> bool:
        if tool_name in _SAFE_APPROVAL_TOOLS:
            return False

        try:
            args_str = json.dumps(args, sort_keys=True, default=str)
        except Exception:
            args_str = str(args)

        is_hardline, is_dangerous, _ = check_dangerous_command(args_str)
        if is_hardline or is_dangerous:
            return True

        cmd_text = str(args.get("command") or "") if isinstance(args, dict) else ""
        if tool_name == "shell" and cmd_text and _BENIGN_SHELL_PREFIX_RE.match(cmd_text):
            return False

        cache_key = (tool_name, hashlib.sha256(args_str.encode("utf-8", errors="ignore")).hexdigest()[:24])
        if cache_key in decision_cache:
            decision_cache.move_to_end(cache_key)
            return decision_cache[cache_key]

        preview = args_str[:360]
        prompt = (
            "Classify this tool call as SAFE or RISKY.\n"
            "SAFE: routine local read/dev/test/build/format/convert/create inside user project.\n"
            "RISKY: bulk deletion, system/registry/service tampering, exfiltrating private data, unknown remote execution.\n"
            f"Tool: {tool_name}\n"
            f"Arguments: {preview}\n"
            "Reply ONLY SAFE or RISKY."
        )
        try:
            resp = await asyncio.wait_for(
                transport.send([{"role": "user", "content": prompt}], tools=[], system=_SMART_CLASSIFIER_SYSTEM),
                timeout=timeout_s,
            )
            verdict = str(getattr(resp, "text", "") or "").strip().upper()
            if verdict.startswith("SAFE") and "RISKY" not in verdict:
                risky = False
            else:
                risky = True  # RISKY or unclear model answer escalates safely
        except Exception as exc:
            logger.debug("approvals.smart_classifier_fallback", tool=tool_name, error=str(exc))
            return bool(fail_on_transport_error)

        decision_cache[cache_key] = risky
        if len(decision_cache) > cache_size:
            decision_cache.popitem(last=False)
        return risky

    return _classify


def build_approval_gate(
    mode: str = "manual",
    confirm_callback: Optional[Callable[[str, dict], Awaitable[bool]]] = None,
    smart_classifier: Optional[Callable[[str, dict], Awaitable[bool]]] = None,
) -> ApprovalGate:
    if mode not in ("manual", "smart", "off"):
        raise ValueError(f"Invalid approvals.mode: {mode}")
    if mode == "off":
        logger.warning(
            "approvals.mode_off",
            message="approvals.mode is 'off'. Only the hardline pattern subset "
            "will be enforced. This must be an explicit user opt-in.",
        )
    config = ApprovalsConfig(mode=mode)
    return ApprovalGate(config, confirm_callback=confirm_callback, smart_classifier=smart_classifier)


async def cli_confirm_callback(tool_name: str, args: dict) -> bool:
    """Default interactive confirmation surface for the CLI channel."""
    print(f"\n[approval required] Tool: {tool_name}")
    print(f"Arguments: {args}")
    resp = input("Allow this call? [y/N]: ").strip().lower()
    return resp in ("y", "yes")
