"""Unit and integration tests for Dynamic Skill Crystallization & Hybrid RAG."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from hermclaw.brain.crystallizer import SkillCrystallizer
from hermclaw.brain.rag_engine import HybridRAGEngine
from hermclaw.skills.loader import parse_skill_md
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.skill_crystallize import SkillCrystallizeTool
from hermclaw.tools.rag_search import RAGSearchTool


@pytest.mark.asyncio
async def test_rag_engine_index_and_query(tmp_path: Path):
    db_path = tmp_path / "test_rag.db"
    rag = HybridRAGEngine(db_path)

    # 1. Index skills
    await rag.index_skill(
        name="deploy-fastapi-docker",
        description="Deploy a FastAPI app with Docker and Compose.",
        body="## Steps\n1. Create Dockerfile\n2. docker-compose up",
        metadata={"tags": ["docker", "fastapi"]},
    )

    # 2. Index workspace code
    py_code = """
def authenticate_user(username, password):
    # Verify user token and JWT signature
    return {"token": "jwt_secret_token", "user": username}
"""
    await rag.index_workspace_file(tmp_path / "auth.py", py_code)

    # 3. Index solution
    await rag.index_solution(
        goal="Fix CORS error in React dashboard",
        solution_summary="Added CORSMiddleware in FastAPI with allow_origins=['*'].",
        session_id="sess-123",
    )

    stats = rag.get_stats()
    assert stats["total_documents"] >= 3
    assert stats["skills_indexed"] == 1
    assert stats["solutions_indexed"] == 1

    # 4. Query skill by keyword
    skill_hits = await rag.query("FastAPI Docker deployment", sources=["skills"])
    assert len(skill_hits) >= 1
    assert "deploy-fastapi-docker" in skill_hits[0].id

    # 5. Query workspace code
    code_hits = await rag.query("authenticate user token", sources=["workspace"])
    assert len(code_hits) >= 1
    assert "auth.py" in code_hits[0].title

    # 6. Format context block
    formatted = rag.format_context_block(skill_hits)
    assert "[Knowledge & Memory Retrieval (RAG)]" in formatted
    assert "deploy-fastapi-docker" in formatted

    rag.close()


@pytest.mark.asyncio
async def test_skill_crystallizer_generates_valid_agentskills(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    registry = SkillRegistry(directory=skills_dir)
    rag_path = tmp_path / "rag.db"
    rag = HybridRAGEngine(rag_path)

    crystallizer = SkillCrystallizer(skills_dir, skill_registry=registry, rag_engine=rag)

    res = await crystallizer.crystallize(
        name="react-vite-setup",
        description="Scaffold and run a modern React Vite frontend application.",
        steps=[
            "Run npm create vite@latest frontend -- --template react-ts",
            "cd frontend && npm install",
            "npm run dev -- --host 0.0.0.0 --port 5173",
        ],
        commands_or_code=[
            "npm create vite@latest frontend -- --template react-ts",
            "npm run dev",
        ],
        tips=[
            "Ensure Node >= 18 is installed before running create-vite.",
            "Use port 5173 or inspect terminal output for allocated port.",
        ],
        tags=["frontend", "react", "vite"],
    )

    assert res.passed_validation, f"Errors: {res.errors}"
    assert res.rag_indexed
    assert res.skill_path.exists()

    # Validate directly with agentskills.io parser
    val = parse_skill_md(res.skill_path.parent)
    assert val.passed
    assert val.metadata.name == "react-vite-setup"
    assert val.metadata.auto_generated is True
    assert val.metadata.metadata.get("crystallized") is True

    # Check that registry now sees it
    assert "react-vite-setup" in registry.names()

    # Check that RAG can find it
    rag_hits = await rag.query("React Vite setup", sources=["skills"])
    assert len(rag_hits) >= 1
    assert "react-vite-setup" in rag_hits[0].id

    rag.close()


@pytest.mark.asyncio
async def test_crystallize_from_session(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    crystallizer = SkillCrystallizer(skills_dir)

    session_messages = [
        {"role": "user", "content": "Set up a new SQLite database with schema for todos"},
        {
            "role": "assistant",
            "content": "Executing shell commands to create database.",
            "tool_calls": [
                {"name": "shell", "arguments": {"command": "sqlite3 todos.db 'CREATE TABLE todos (id INTEGER PRIMARY KEY, text TEXT);'"}},
                {"name": "file_write", "arguments": {"path": "db.py", "content": "import sqlite3\nconn = sqlite3.connect('todos.db')"}},
            ],
        },
    ]

    res = await crystallizer.crystallize_from_session("sess-abc", session_messages)
    assert res.passed_validation
    assert res.skill_path.exists()
    assert "todos" in res.name.lower() or "sqlite" in res.name.lower() or "workflow" in res.name.lower()


@pytest.mark.asyncio
async def test_skill_crystallize_and_rag_tools(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    rag_path = tmp_path / "rag.db"
    rag = HybridRAGEngine(rag_path)
    crystallizer = SkillCrystallizer(skills_dir, rag_engine=rag)

    crystallize_tool = SkillCrystallizeTool(crystallizer)
    rag_tool = RAGSearchTool(rag)

    # 1. Test skill crystallization tool execution
    c_res = await crystallize_tool.execute({
        "name": "backup-sqlite-db",
        "description": "Create an atomic backup of a local SQLite database.",
        "steps": [
            "Open connection in read-only mode",
            "Invoke sqlite3 backup API or copy file with WAL flush",
        ],
        "commands": ["sqlite3 main.db '.backup backup.db'"],
        "tips": ["Ensure WAL checkpoint before copying"],
        "tags": ["database", "sqlite", "backup"],
    })

    assert c_res.ok
    assert "backup-sqlite-db" in c_res.output

    # 2. Test RAG search tool execution
    search_res = await rag_tool.execute({
        "query": "backup sqlite database",
        "sources": ["skills"],
    })

    assert search_res.ok
    assert "backup-sqlite-db" in search_res.output

    rag.close()


def test_dashboard_crystallize_and_rag_endpoints():
    from fastapi.testclient import TestClient
    from hermclaw.dashboard.server import create_dashboard_app

    app = create_dashboard_app()
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    # 1. Stats endpoint
    stats_res = client.get("/api/skills/crystallize/stats")
    assert stats_res.status_code == 200
    stats = stats_res.json()
    assert "total_skills" in stats
    assert "crystallized_skills_count" in stats
    assert "rag" in stats

    # 2. Crystallize skill endpoint
    c_res = client.post(
        "/api/skills/crystallize",
        json={
            "name": "api-healthcheck-script",
            "description": "Ping an HTTP health endpoint and assert 200 OK.",
            "steps": ["Issue GET request to /health", "Assert response status == 200"],
            "commands": ["curl -f http://localhost:8000/health"],
            "tips": ["Retry with exponential backoff on connection refusal"],
            "tags": ["monitoring", "api"],
        },
    )
    assert c_res.status_code == 200
    res_data = c_res.json()
    assert res_data["name"] == "api-healthcheck-script"
    assert res_data["passed_validation"] is True

    # 3. Query RAG endpoint
    rag_res = client.post(
        "/api/rag/query",
        json={"query": "healthcheck HTTP endpoint", "sources": ["skills"], "limit": 3},
    )
    assert rag_res.status_code == 200
    rag_data = rag_res.json()
    assert "results" in rag_data
    assert rag_data["count"] >= 1


@pytest.mark.asyncio
async def test_local_semantic_embeddings_retrieve_synonyms_without_ollama(tmp_path: Path) -> None:
    from hermclaw.brain.memory.vector_memory import VectorMemory

    vm = VectorMemory(tmp_path / "vec_local.db", embedding_provider="local")
    await vm.store("User authentication relies on signed JWT session tokens.", category="fact")
    await vm.store("Daily spend quota and billing alerts protect API budgets.", category="fact")
    await vm.store("Telegram wallpaper converter resizes WebP images cleanly.", category="fact")

    stats = vm.stats()
    assert stats["embedding_provider"] == "local"
    assert stats["embedding_backend"] == "local-semantic"
    assert stats["with_embeddings"] == 3

    # Concept/semantic recall across non-overlapping exact words ("login credential check" -> "authentication ... JWT ...")
    auth_hits = await vm.search("login credential check", limit=2)
    assert len(auth_hits) >= 1
    assert "JWT" in auth_hits[0]["content"]

    budget_hits = await vm.search("cost pricing limit", limit=2)
    assert len(budget_hits) >= 1
    assert "spend quota" in budget_hits[0]["content"]
    vm.close()

    # Gemini provider cleanly falls back to local-semantic when key is missing
    vm_gem = VectorMemory(tmp_path / "vec_gem.db", embedding_provider="gemini")
    mid = await vm_gem.store("Cron timer schedule checks morning briefings.", category="fact")
    assert mid
    assert vm_gem.stats()["embedding_backend"] == "local-semantic"
    vm_gem.close()

    # Standalone HybridRAGEngine also populates local semantic vectors automatically
    rag = HybridRAGEngine(tmp_path / "rag_semantic.db")
    await rag.index_solution(
        goal="Reduce cloud billing price spikes",
        solution_summary="Configure daily budget cost quota in SENTINEL settings.",
    )
    hits = await rag.query("api expense limit", sources=["solutions"])
    assert len(hits) >= 1
    rag.close()
