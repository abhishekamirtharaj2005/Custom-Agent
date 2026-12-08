"""OpenAI-compatible /chat/completions transport.

Implemented directly over httpx rather than the `openai` SDK so any
OpenAI-compatible server -- vLLM, Ollama, LM Studio, OpenRouter, etc,
which is the whole point of this transport per the build spec -- works
without adding a second heavy SDK dependency alongside `anthropic`.

Supports both streaming (SSE) and non-streaming modes.
"""

from __future__ import annotations

import asyncio
import json
import random
import uuid
from typing import Any, AsyncIterator, Callable, Optional

import httpx
import structlog

from hermclaw.brain.transports.base import (
    AgentResponse,
    ProviderTransport,
    ToolCallRequest,
    TransportError,
    Usage,
)
from hermclaw.tools.base import ToolSpec

logger = structlog.get_logger(__name__)

_RETRYABLE_STATUS = {400, 408, 409, 429, 500, 502, 503, 504}


class ChatCompletionsTransport(ProviderTransport):
    def __init__(
        self,
        api_key: str | None,
        model_name: str,
        api_base: str,
        max_tokens: int = 4096,
        max_retries: int = 3,
        timeout_s: float = 300.0,
    ) -> None:
        self.model_name = model_name
        self.api_base = api_base.rstrip("/")
        self.max_tokens = max_tokens
        self.max_retries = max_retries
        self.timeout_s = timeout_s
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.AsyncClient(headers=headers, timeout=timeout_s)
        # Optional callback for streaming: called with each text chunk
        self.on_stream_chunk: Optional[Callable[[str], None]] = None

    @staticmethod
    def _to_openai_messages(messages: list[dict[str, Any]], system: str) -> list[dict[str, Any]]:
        """Converts Hermclaw's canonical (Anthropic-shaped) content blocks
        into OpenAI chat format."""
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})

        for m in messages:
            role, content = m["role"], m["content"]
            if isinstance(content, str):
                out.append({"role": role, "content": content})
                continue

            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            tool_results: list[dict[str, Any]] = []
            for block in content:
                btype = block.get("type")
                if btype == "text":
                    text_parts.append(block["text"])
                elif btype == "tool_use":
                    tool_calls.append({
                        "id": block["id"], "type": "function",
                        "function": {"name": block["name"], "arguments": json.dumps(block["input"])},
                    })
                elif btype == "tool_result":
                    tool_results.append(block)

            if tool_results:
                for tr in tool_results:
                    out.append({"role": "tool", "tool_call_id": tr["tool_use_id"], "content": tr["content"]})
                if not text_parts and not tool_calls:
                    continue

            msg: dict[str, Any] = {"role": role, "content": "\n".join(text_parts) if text_parts else ""}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            out.append(msg)

        return out

    @staticmethod
    def _to_openai_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
        return [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> AgentResponse:
        # Ollama sometimes returns {"error": "..."} with HTTP 200
        if "error" in data and "choices" not in data:
            logger.warning("transport.ollama_error_in_200", error=data["error"])
            return AgentResponse(text="", tool_calls=[], stop_reason="error",
                                 usage=Usage(), raw=data)

        choice = data["choices"][0]
        message = choice["message"]
        text = message.get("content") or ""
        reasoning = (
            message.get("reasoning")
            or message.get("reasoning_content")
            or message.get("thinking")
            or ""
        )
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc["function"]
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            tool_calls.append(ToolCallRequest(id=tc.get("id", ""), name=fn["name"], arguments=args))

        finish_reason = choice.get("finish_reason", "stop")
        stop_reason = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}.get(
            finish_reason, finish_reason
        )

        # Fallback: some models output function calls as raw JSON in message content
        if not tool_calls and text.strip().startswith("{"):
            try:
                raw_json = json.loads(text.strip())
                if isinstance(raw_json, dict) and "name" in raw_json and ("parameters" in raw_json or "arguments" in raw_json):
                    fn_name = raw_json["name"]
                    fn_args = raw_json.get("parameters") or raw_json.get("arguments") or {}
                    tool_calls.append(ToolCallRequest(id=f"call-{uuid.uuid4().hex[:8]}", name=fn_name, arguments=fn_args))
                    stop_reason = "tool_use"
                    text = ""
            except Exception:
                pass
        usage_raw = data.get("usage") or {}
        usage = Usage(
            input_tokens=usage_raw.get("prompt_tokens", 0),
            output_tokens=usage_raw.get("completion_tokens", 0),
        )
        raw_diag = dict(data)
        if reasoning:
            raw_diag["reasoning"] = reasoning
        raw_diag["finish_reason"] = finish_reason
        return AgentResponse(text=text, tool_calls=tool_calls, stop_reason=stop_reason, usage=usage, raw=raw_diag)

    # -----------------------------------------------------------------------
    # Streaming: parse SSE lines into an AgentResponse
    # -----------------------------------------------------------------------

    async def _stream_response(self, resp: httpx.Response) -> AgentResponse:
        """Parse a streaming SSE response into a complete AgentResponse,
        calling on_stream_chunk for each text delta."""
        full_text = ""
        reasoning_text = ""
        tool_calls_map: dict[int, dict[str, Any]] = {}  # index -> {id, name, arguments_str}
        finish_reason = "stop"
        stream_error: Any = None
        usage = Usage()

        async for line in resp.aiter_lines():
            line = line.strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if isinstance(chunk, dict) and "error" in chunk:
                stream_error = chunk["error"]

            chunk_usage = chunk.get("usage") if isinstance(chunk, dict) else None
            if isinstance(chunk_usage, dict):
                usage = Usage(
                    input_tokens=chunk_usage.get("prompt_tokens", usage.input_tokens) or 0,
                    output_tokens=chunk_usage.get("completion_tokens", usage.output_tokens) or 0,
                )

            choices = chunk.get("choices", [])
            if not choices:
                continue
            delta = choices[0].get("delta", {})
            fr = choices[0].get("finish_reason")
            if fr:
                finish_reason = fr

            # Text content vs reasoning/thinking tokens
            content = delta.get("content")
            if content:
                full_text += content
                if self.on_stream_chunk:
                    self.on_stream_chunk(content)

            r_chunk = (
                delta.get("reasoning")
                or delta.get("reasoning_content")
                or delta.get("thinking")
            )
            if r_chunk:
                reasoning_text += str(r_chunk)

            # Tool calls (streamed as deltas)
            for tc_delta in delta.get("tool_calls") or []:
                idx = tc_delta.get("index", 0)
                if idx not in tool_calls_map:
                    tool_calls_map[idx] = {
                        "id": tc_delta.get("id", ""),
                        "name": "",
                        "arguments_str": "",
                    }
                entry = tool_calls_map[idx]
                if tc_delta.get("id"):
                    entry["id"] = tc_delta["id"]
                fn = tc_delta.get("function", {})
                if fn.get("name"):
                    entry["name"] = fn["name"]
                if fn.get("arguments"):
                    entry["arguments_str"] += fn["arguments"]

        # Build final tool calls
        tool_calls = []
        for idx in sorted(tool_calls_map.keys()):
            entry = tool_calls_map[idx]
            try:
                args = json.loads(entry["arguments_str"] or "{}")
            except json.JSONDecodeError:
                args = {}
            tool_calls.append(ToolCallRequest(id=entry["id"], name=entry["name"], arguments=args))

        stop_reason = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}.get(
            finish_reason, finish_reason
        )
        if stream_error and not full_text and not tool_calls:
            stop_reason = "error"

        if not tool_calls and full_text.strip().startswith("{"):
            try:
                raw_json = json.loads(full_text.strip())
                if isinstance(raw_json, dict) and "name" in raw_json and ("parameters" in raw_json or "arguments" in raw_json):
                    fn_name = raw_json["name"]
                    fn_args = raw_json.get("parameters") or raw_json.get("arguments") or {}
                    tool_calls.append(ToolCallRequest(id=f"call-{uuid.uuid4().hex[:8]}", name=fn_name, arguments=fn_args))
                    stop_reason = "tool_use"
                    full_text = ""
            except Exception:
                pass

        raw_diag: dict[str, Any] = {"finish_reason": finish_reason, "streamed": True}
        if reasoning_text:
            raw_diag["reasoning"] = reasoning_text
        if stream_error:
            raw_diag["error"] = stream_error

        return AgentResponse(text=full_text, tool_calls=tool_calls, stop_reason=stop_reason, usage=usage, raw=raw_diag)

    # -----------------------------------------------------------------------
    # Main send (streaming + non-streaming)
    # -----------------------------------------------------------------------

    async def send(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        system: str = "",
        stream: bool = False,
    ) -> AgentResponse:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._to_openai_messages(messages, system),
        }
        # Don't send max_tokens to Ollama — it manages limits internally
        # via num_ctx. Sending max_tokens causes gemma4 to truncate mid-
        # response before completing multi-step tool chains.
        is_ollama = "localhost" in self.api_base or "127.0.0.1" in self.api_base
        if is_ollama:
            # Ollama pre-allocates num_ctx in VRAM. Keep 8192 for snappy normal turns,
            # and expand to 16384 when prompt input approaches 8K so reasoning models
            # retain room to finish thinking and output a reply.
            est_prompt_tokens = len(json.dumps(payload["messages"])) // 4
            target_ctx = 16384 if est_prompt_tokens > 6000 else 8192
            payload["max_tokens"] = target_ctx
            payload["options"] = {"num_ctx": target_ctx, "num_predict": -1}
        elif self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        if tools:
            payload["tools"] = self._to_openai_tools(tools)
        if stream:
            payload["stream"] = True

        url = f"{self.api_base}/chat/completions"
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            is_rate_or_capacity_limit = False
            try:
                if stream:
                    async with self._client.stream("POST", url, json=payload) as resp:
                        if resp.status_code in _RETRYABLE_STATUS:
                            is_rate_or_capacity_limit = resp.status_code in (429, 503)
                            body_bytes = await resp.aread()
                            body_snippet = body_bytes.decode(errors="replace")[:300]
                            if attempt < self.max_retries:
                                last_exc = TransportError(f"HTTP {resp.status_code}: {body_snippet}")
                            else:
                                if resp.status_code == 503:
                                    raise TransportError(
                                        f"Remote provider worker limit reached for '{self.model_name}' (HTTP 503: {body_snippet}). The server is temporarily busy. Please retry in a moment or switch to 'meta/llama-3.2-11b-vision-instruct'."
                                    )
                                raise TransportError(f"HTTP {resp.status_code} from {url}: {body_snippet}")
                        elif resp.status_code >= 400:
                            body = await resp.aread()
                            raise TransportError(f"HTTP {resp.status_code} from {url}: {body.decode()[:300]}")
                        else:
                            return await self._stream_response(resp)
                else:
                    resp = await self._client.post(url, json=payload)
                    if resp.status_code in _RETRYABLE_STATUS:
                        is_rate_or_capacity_limit = resp.status_code in (429, 503)
                        body_snippet = resp.text[:300]
                        if attempt < self.max_retries:
                            last_exc = TransportError(f"HTTP {resp.status_code}: {body_snippet}")
                        else:
                            if resp.status_code == 503:
                                raise TransportError(
                                    f"Remote provider worker limit reached for '{self.model_name}' (HTTP 503: {body_snippet}). The server is temporarily busy. Please retry in a moment or switch to 'meta/llama-3.2-11b-vision-instruct'."
                                )
                            raise TransportError(f"HTTP {resp.status_code} from {url}: {body_snippet}")
                    elif resp.status_code >= 400:
                        raise TransportError(f"HTTP {resp.status_code} from {url}: {resp.text[:300]}")
                    else:
                        return self._parse_response(resp.json())
            except httpx.TimeoutException as exc:
                last_exc = exc
                # For long read timeouts (>=30s), do not retry repeatedly:
                # each retry wastes 60s and locks up the agent turn for 4+ minutes.
                max_timeout_attempts = 1 if self.timeout_s < 30.0 else 0
                if attempt >= max_timeout_attempts:
                    raise TransportError(
                        f"Request to {url} timed out after {round(self.timeout_s)}s. The model '{self.model_name}' on {self.api_base} is unresponsive or experiencing extreme queueing delays. Please switch to a fast model like 'meta/llama-3.2-11b-vision-instruct' or 'openai/gpt-oss-20b'."
                    ) from exc
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt >= self.max_retries:
                    raise TransportError(f"Connection error to {url}: {exc}") from exc

            if is_rate_or_capacity_limit:
                backoff = 2.0 * (attempt + 1) + random.uniform(0.3, 1.0)
            else:
                backoff = min(2**attempt, 20) + random.uniform(0, 0.5)
            logger.warning("transport.retrying", provider="openai_compat", attempt=attempt, backoff_s=round(backoff, 2))
            await asyncio.sleep(backoff)
        raise TransportError(f"Request to {url} failed after retries: {last_exc}")

    async def aclose(self) -> None:
        await self._client.aclose()
