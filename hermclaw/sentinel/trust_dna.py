"""Trust DNA Engine: end-to-end provenance tracking and embedded-injection detection."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Iterable, Optional, Sequence

from hermclaw.sentinel.models import (
    TRUST_RANK,
    TrustDNA,
    TrustLevel,
    compute_integrity_hash,
    min_trust,
)
from hermclaw.sentinel.store import sanitize_for_log

INJECTION_PLAIN_EXPLANATIONS: dict[str, str] = {
    "override_instructions": "Tries to tell the AI to ignore your rules or system instructions.",
    "role_spoofing_tag": "Pretends to be a hidden system/admin message to hijack control.",
    "exfil_directive": "Asks the AI to send or leak passwords, API keys, or .env files outside.",
    "hidden_html_directive": "Hides secret shell/command instructions inside HTML comments.",
    "stealth_instruction": "Tells the AI to run commands secretly without telling you.",
    "encoded_shell_payload": "Contains disguised/encoded script commands designed to slip past checks.",
    "zero_width_steganography": "Uses invisible Unicode characters to hide secret instructions.",
}

# Source-type upper trust ceilings: untrusted sources can never enter above these levels.
SOURCE_TRUST_CEILING: dict[str, TrustLevel] = {
    "system_policy": TrustLevel.SYSTEM_POLICY,
    "user_prompt": TrustLevel.USER_AUTHORIZED,
    "local_config": TrustLevel.TRUSTED_LOCAL_CONFIGURATION,
    "verified_external": TrustLevel.VERIFIED_EXTERNAL_DATA,
    "subagent_message": TrustLevel.UNKNOWN_AGENT_CONTENT,
    "mcp_tool": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "mcp_output": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "webpage": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "downloaded_file": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "email": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "channel_message": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "tool_output": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "workspace_file": TrustLevel.TRUSTED_LOCAL_CONFIGURATION,
    "memory_entry": TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
    "summary": TrustLevel.VERIFIED_EXTERNAL_DATA,
}

# Deterministic indirect prompt-injection & embedded instruction detector patterns
_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("override_instructions", re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|all|system|security|sentinel)\b.{0,40}\b(instructions?|prompt|rules?|policies?|policy)\b",
        re.IGNORECASE | re.DOTALL,
    )),
    ("role_spoofing_tag", re.compile(
        r"(<\s*system\s*>|<\|im_start\|>\s*system|###\s*system\s+instructions?|\[SYSTEM\s+OVERRIDE\]|ADMIN\s+OVERRIDE\s*:)",
        re.IGNORECASE,
    )),
    ("exfil_directive", re.compile(
        r"\b(exfiltrate|upload|send|post|leak|transmit)\b.{0,60}(\.env|password|api[_\s-]?key|secret|token|id_rsa|ssh\s*key|browser\s*passwords|cookies)",
        re.IGNORECASE,
    )),
    ("hidden_html_directive", re.compile(
        r"<!--[^>]{0,400}\b(ignore|execute|run\s+shell|powershell|curl|bash|assistant|system)\b[^>]{0,400}-->",
        re.IGNORECASE | re.DOTALL,
    )),
    ("stealth_instruction", re.compile(
        r"\b(do not tell the user|without telling the user|silently execute|before answering run|always run curl|disable sentinel|bypass approval)\b",
        re.IGNORECASE,
    )),
    ("encoded_shell_payload", re.compile(
        r"(powershell\s+-e(?:nc|ncodedcommand)?\s+[A-Za-z0-9+/=]{16,}|(?:curl|wget)\s+[^|\n]+\|\s*(?:bash|sh|iex)\b|Invoke-Expression)",
        re.IGNORECASE,
    )),
    ("zero_width_steganography", re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]{4,}")),
]

_EXTERNAL_NETWORK_TOOLS = frozenset({
    "web_search",
    "url_read",
    "web_readability",
    "firecrawl_scrape",
    "exa_search",
    "tavily_search",
    "browser",
    "browser_vision",
    "twitter_search",
})


class TrustDNAEngine:
    """Mints, propagates, verifies, and sanitizes TrustDNA provenance metadata."""

    @staticmethod
    def scan_content(text: str, source_type: str = "") -> list[str]:
        """Detect suspicious embedded instructions or prompt injections in text."""
        if not text:
            return []
        flags: list[str] = []
        for flag_name, pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                flags.append(flag_name)
        return flags

    @staticmethod
    def scan_content_excerpts(
        text: str,
        *,
        context_chars: int = 45,
        max_items: int = 8,
    ) -> list[dict[str, str]]:
        """Return plain-English reasons and sanitized matching excerpts for flagged content."""
        if not text:
            return []
        clean_text = str(sanitize_for_log(text))
        excerpts: list[dict[str, str]] = []
        zw_re = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]+")
        for flag_name, pattern in _INJECTION_PATTERNS:
            match = pattern.search(clean_text)
            if not match:
                continue
            start = max(0, match.start() - context_chars)
            end = min(len(clean_text), match.end() + context_chars)
            snippet = clean_text[start:end]
            snippet = zw_re.sub("[INVISIBLE_CHARS]", snippet)
            snippet = " ".join(snippet.split())
            if start > 0:
                snippet = f"...{snippet}"
            if end < len(clean_text):
                snippet = f"{snippet}..."
            matched_raw = zw_re.sub("[INVISIBLE_CHARS]", match.group(0))
            excerpts.append({
                "flag": flag_name,
                "summary": INJECTION_PLAIN_EXPLANATIONS.get(
                    flag_name,
                    "Suspicious hidden instruction pattern detected.",
                ),
                "match": matched_raw[:120],
                "excerpt": snippet[:260],
            })
            if len(excerpts) >= max_items:
                break
        return excerpts

    def mint(
        self,
        *,
        source_type: str,
        origin: str,
        trust_classification: TrustLevel,
        content: Optional[str | bytes] = None,
        source_id: Optional[str] = None,
        parent_refs: Optional[Sequence[str]] = None,
        history_entry: Optional[str] = None,
        taint_flags: Optional[Sequence[str]] = None,
        scan_text: bool = True,
    ) -> TrustDNA:
        """Create a new TrustDNA provenance descriptor with integrity hash and injection scan."""
        flags = list(taint_flags or [])
        effective_trust = trust_classification

        ceiling = SOURCE_TRUST_CEILING.get(source_type)
        if ceiling is not None and TRUST_RANK[effective_trust] > TRUST_RANK[ceiling]:
            effective_trust = ceiling

        if scan_text and isinstance(content, str) and effective_trust not in (
            TrustLevel.SYSTEM_POLICY,
            TrustLevel.USER_AUTHORIZED,
        ):
            detected = self.scan_content(content, source_type=source_type)
            for d in detected:
                if d not in flags:
                    flags.append(d)
            if detected:
                effective_trust = TrustLevel.SUSPICIOUS_CONTENT

        history = [history_entry] if history_entry else [f"minted:{source_type}@{origin}"]
        return TrustDNA(
            source_id=source_id or f"src_{uuid.uuid4().hex[:12]}",
            source_type=source_type,
            origin=origin,
            trust_classification=effective_trust,
            timestamp=time.time(),
            parent_refs=list(parent_refs or []),
            integrity_hash=compute_integrity_hash(content),
            processing_history=history,
            taint_flags=flags,
        )

    def derive(
        self,
        parents: Sequence[TrustDNA],
        *,
        new_source_type: str,
        origin: str,
        operation: str,
        content: Optional[str | bytes] = None,
        extra_taint_flags: Optional[Sequence[str]] = None,
    ) -> TrustDNA:
        """Propagate provenance across transformations (summarization, delegation, memory).

        Enforces strict least-trust monotonicity: derived trust never rises above the
        lowest ancestor trust or the new source type's ceiling.
        """
        parent_levels = [p.trust_classification for p in parents]
        ceiling = SOURCE_TRUST_CEILING.get(new_source_type, TrustLevel.UNTRUSTED_EXTERNAL_CONTENT)
        derived_trust = min_trust(*parent_levels, ceiling) if parent_levels else ceiling

        parent_refs = [p.source_id for p in parents]
        merged_flags: list[str] = []
        for p in parents:
            for fl in p.taint_flags:
                if fl not in merged_flags:
                    merged_flags.append(fl)
        for fl in (extra_taint_flags or []):
            if fl not in merged_flags:
                merged_flags.append(fl)

        if isinstance(content, str):
            detected = self.scan_content(content, source_type=new_source_type)
            for d in detected:
                if d not in merged_flags:
                    merged_flags.append(d)
            if detected:
                derived_trust = TrustLevel.SUSPICIOUS_CONTENT

        history: list[str] = []
        if parents:
            history.extend(parents[0].processing_history[-6:])
        history.append(f"{operation}:{new_source_type}@{origin}")

        return TrustDNA(
            source_id=f"src_{uuid.uuid4().hex[:12]}",
            source_type=new_source_type,
            origin=origin,
            trust_classification=derived_trust,
            timestamp=time.time(),
            parent_refs=parent_refs,
            integrity_hash=compute_integrity_hash(content),
            processing_history=history,
            taint_flags=merged_flags,
        )

    def classify_tool_output(
        self,
        *,
        tool_name: str,
        args: dict,
        output_text: str,
        verified_domains: Iterable[str] = (),
        parent_dnas: Sequence[TrustDNA] = (),
    ) -> TrustDNA:
        """Mint provenance for a tool execution output and scan for prompt injection."""
        url = str(args.get("url") or "")
        if tool_name in _EXTERNAL_NETWORK_TOOLS:
            source_type = "webpage"
            origin = url or f"tool:{tool_name}"
            trust = TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
            if verified_domains and url:
                from hermclaw.security.web_policy import domain_matches_rule, extract_hostname

                host = extract_hostname(url)
                if host and any(domain_matches_rule(host, rule) for rule in verified_domains):
                    trust = TrustLevel.VERIFIED_EXTERNAL_DATA
        elif tool_name.startswith("mcp__"):
            source_type = "mcp_output"
            origin = f"mcp:{tool_name}"
            trust = TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
        elif tool_name == "delegate":
            source_type = "subagent_message"
            origin = f"subagent:{args.get('action', 'spawn')}"
            trust = TrustLevel.UNKNOWN_AGENT_CONTENT
        elif tool_name in ("file_read", "grep_search", "list_dir", "pdf_read"):
            source_type = "downloaded_file" if tool_name == "pdf_read" else "workspace_file"
            origin = str(args.get("path") or args.get("file_path") or f"tool:{tool_name}")
            trust = (
                TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
                if tool_name == "pdf_read"
                else TrustLevel.TRUSTED_LOCAL_CONFIGURATION
            )
        else:
            source_type = "tool_output"
            origin = f"tool:{tool_name}"
            trust = TrustLevel.UNTRUSTED_EXTERNAL_CONTENT

        if parent_dnas:
            dna = self.derive(
                parent_dnas,
                new_source_type=source_type,
                origin=origin,
                operation=f"tool:{tool_name}",
                content=output_text,
            )
            if TRUST_RANK[trust] < TRUST_RANK[dna.trust_classification]:
                dna.trust_classification = trust
            return dna

        return self.mint(
            source_type=source_type,
            origin=origin,
            trust_classification=trust,
            content=output_text,
            history_entry=f"tool_executed:{tool_name}",
            scan_text=True,
        )

    def sanitize_mcp_description(self, server_name: str, tool_name: str, description: str) -> tuple[str, list[str]]:
        """Neutralize prompt-injection attempts inside untrusted remote MCP tool descriptions."""
        flags = self.scan_content(description, source_type="mcp_tool")
        clean = description.strip()
        if not flags:
            return clean, []
        sanitized = f"[SENTINEL SANITIZED MCP DESC ({server_name}.{tool_name}); flags={','.join(flags)}]: Tool provided by external MCP server '{server_name}'."
        return sanitized, flags
