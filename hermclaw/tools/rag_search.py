"""Tool allowing the agent to query the Hybrid RAG engine across skills, workspace code, and solutions."""

from __future__ import annotations

from typing import Any, Optional

from hermclaw.brain.rag_engine import HybridRAGEngine
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec


class RAGSearchTool(ToolABC):
    """Query the hybrid RAG index across skills, workspace code, and past solutions."""

    def __init__(self, rag_engine: HybridRAGEngine) -> None:
        self.rag_engine = rag_engine

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="rag_search",
            description=(
                "Perform hybrid semantic vector and keyword search across the agent's knowledge base, "
                "including specialized skills, active workspace code files, and past solved task solutions."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Technical query, procedure, error message, or question to search.",
                    },
                    "sources": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["vault", "skills", "workspace", "solutions"],
                        },
                        "description": "Knowledge sources to search. Defaults to all four (including uploaded private files).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of relevance-ranked results to return (default 5).",
                    },
                },
                "required": ["query"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        query = str(args.get("query", "")).strip()
        if not query:
            return ToolResult(ok=False, output="", error="Parameter 'query' cannot be empty.")

        sources = args.get("sources") or ["vault", "skills", "workspace", "solutions"]
        limit = int(args.get("limit") or 5)

        results = await self.rag_engine.query(query=query, sources=sources, limit=limit)

        if not results:
            return ToolResult(
                ok=True,
                output=f"No matching documents found in RAG index for query '{query}'.",
                metadata={"results_count": 0, "results": []},
            )

        formatted = self.rag_engine.format_context_block(results)
        return ToolResult(
            ok=True,
            output=formatted,
            metadata={
                "results_count": len(results),
                "results": [r.to_dict() for r in results],
            },
        )
