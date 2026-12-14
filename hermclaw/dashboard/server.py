"""FastAPI Dashboard Application for Hermclaw.

Exposes the REST API and serves the Single-Page Application (SPA) frontend.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import mimetypes
import os
from pathlib import Path
import sys
from typing import Any, Optional

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from hermclaw.dashboard.sentinel_api import (
    SentinelHub,
    attach_sentinel_routes,
    authorize_http_request,
    authorize_websocket,
    ensure_dashboard_token,
    get_or_create_sentinel,
    resolve_dashboard_home,
    verify_preview_dir,
)
from hermclaw.dashboard.service import DashboardService
from hermclaw.sentinel.permissions import is_protected_path


class ResolveArtifactRequest(BaseModel):
    path: str


class ChatRequest(BaseModel):
    session_id: str
    message: str
    model: Optional[str] = None
    provider: Optional[str] = None


class PreviewRequest(BaseModel):
    message: str
    model: Optional[str] = None
    provider: Optional[str] = None
    use_ai: bool = True


class CouncilRequest(BaseModel):
    message: str
    models: Optional[list[dict[str, Any]]] = None
    session_id: Optional[str] = None
    merge_instruction: Optional[str] = None


class SwitchModelRequest(BaseModel):
    model: str
    provider: Optional[str] = None


class ApiKeysSaveRequest(BaseModel):
    keys: dict[str, str]


class EngineConfigSaveRequest(BaseModel):
    provider: str
    model_name: str
    api_key: Optional[str] = None
    set_active: bool = False


class DeleteModelRequest(BaseModel):
    provider: str
    model_name: str


class ClearKeyRequest(BaseModel):
    provider: str


class CreateSessionRequest(BaseModel):
    title: Optional[str] = None


class ConfigSaveRequest(BaseModel):
    yaml_content: str


class WebSearchSettingsSaveRequest(BaseModel):
    mode: str
    allowed_domains: list[str] | str | None = None
    blocked_domains: list[str] | str | None = None
    enforce_on_fetch: Optional[bool] = None


class FileAccessSettingsSaveRequest(BaseModel):
    mode: str
    allowed_folders: list[str] | str | None = None


class FileAccessTestRequest(BaseModel):
    path: str
    mode: Optional[str] = None
    allowed_folders: list[str] | str | None = None


class AutoStartSaveRequest(BaseModel):
    enabled: bool
    mode: Optional[str] = "dashboard"


class WebSearchTestRequest(BaseModel):
    url: str
    mode: Optional[str] = None
    allowed_domains: list[str] | str | None = None
    blocked_domains: list[str] | str | None = None
    enforce_on_fetch: Optional[bool] = None
    for_fetch: bool = False


class AddConceptRequest(BaseModel):
    name: str
    category: str = "general"
    description: str = ""
    confidence: float = 0.5


class AddRelationshipRequest(BaseModel):
    source_name: str
    target_name: str
    relation_type: str = "related_to"
    strength: float = 0.5


class MemorySaveRequest(BaseModel):
    content: str


class AddKanbanTaskRequest(BaseModel):
    board_id: str
    column_name: str = "Backlog"
    title: str
    description: str = ""
    priority: str = "medium"


class MoveKanbanTaskRequest(BaseModel):
    task_id: str
    column_name: str


class AddTodoRequest(BaseModel):
    text: str
    priority: str = "medium"


class ToggleTodoRequest(BaseModel):
    done: bool


class CreateGoalRequest(BaseModel):
    title: str
    description: str = ""
    priority: str = "medium"


class UpdateGoalProgressRequest(BaseModel):
    progress: int
    log_entry: str = ""


class PetActionRequest(BaseModel):
    action: str  # feed, play, rest


class SynthesizeSpeechRequest(BaseModel):
    text: str
    voice: str = "en-female"
    rate: str = "+0%"


class ToolExecuteRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = {}


def create_dashboard_app(
    config_path: Optional[Path] = None,
    profile: str = "default",
    service: Optional[DashboardService] = None,
) -> FastAPI:
    """Create and configure the FastAPI dashboard application."""
    svc = service or DashboardService(config_path=config_path, profile=profile)
    hub = SentinelHub()
    svc._sentinel_hub = hub

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if sys.platform == "win32":
            try:
                loop = asyncio.get_running_loop()
                orig_handler = loop.get_exception_handler()

                def _win_proactor_filter(lp: asyncio.AbstractEventLoop, ctx: dict[str, Any]) -> None:
                    exc = ctx.get("exception")
                    msg = str(ctx.get("message") or "")
                    if (
                        isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
                        and "_call_connection_lost" in msg
                    ):
                        return
                    if orig_handler is not None:
                        orig_handler(lp, ctx)
                    else:
                        lp.default_exception_handler(ctx)

                loop.set_exception_handler(_win_proactor_filter)
            except Exception:
                pass
        application.state.sentinel_lifespan_active = True
        try:
            sen = get_or_create_sentinel(svc, hub)
            if getattr(sen, "alert_notifier", None) is not None:
                await sen.alert_notifier.sync_polling(active=True)
        except Exception:
            pass
        try:
            cfg_res = svc._channel_manager and __import__("hermclaw.config", fromlist=["load_config"]).load_config(svc.config_path)
            if cfg_res and cfg_res.config is not None:
                await svc._channel_manager.start_enabled_in_background(cfg_res.config)
                if cfg_res.config.body.scheduler.jobs:
                    await svc.sync_scheduler(require_existing_runtime=False)
        except Exception:
            pass
        try:
            yield
        finally:
            application.state.sentinel_lifespan_active = False
            try:
                svc.stop_scheduler()
            except Exception:
                pass
            try:
                await svc.stop_voice_assistant_session()
            except Exception:
                pass
            try:
                await svc._channel_manager.stop_all()
            except Exception:
                pass
            for candidate in (
                getattr(getattr(svc, "_runtime", None), "sentinel", None),
                getattr(svc, "_sentinel_fallback", None),
            ):
                notifier = getattr(candidate, "alert_notifier", None) if candidate is not None else None
                if notifier is not None:
                    try:
                        await notifier.stop_polling()
                    except Exception:
                        pass

    app = FastAPI(title="Hermclaw Web Dashboard", version="1.0.0", lifespan=lifespan)

    def _expected_token() -> str:
        return ensure_dashboard_token(resolve_dashboard_home(svc))

    app.state.token_getter = _expected_token

    # Strictly restrict CORS origins to loopback hosts (no wildcard origin)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:18790",
            "http://localhost:18790",
            "http://127.0.0.1",
            "http://localhost",
        ],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Requested-With"],
    )

    @app.middleware("http")
    async def add_security_and_cache_headers(request: Request, call_next):
        path = request.url.path
        public_paths = {"/", "/favicon.ico", "/api/auth/status", "/api/auth/session", "/api/auth/logout"}
        if (
            request.method != "OPTIONS"
            and path.startswith("/api/")
            and path not in public_paths
        ):
            if not authorize_http_request(request, _expected_token()):
                return JSONResponse(
                    {"detail": "Unauthorized: valid dashboard Bearer token or session required."},
                    status_code=401,
                )

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    static_dir = Path(__file__).parent / "static"

    # ------------------------------------------------------------------
    # Overview & Diagnostics API
    # ------------------------------------------------------------------

    @app.get("/api/overview")
    async def get_overview() -> dict[str, Any]:
        return await svc.get_overview()

    @app.get("/api/system")
    async def get_system() -> dict[str, Any]:
        return svc.get_system_metrics()

    @app.get("/api/telemetry")
    async def get_telemetry(days: int = 30) -> dict[str, Any]:
        return await svc.get_telemetry_summary(days=days)

    @app.get("/api/routing")
    async def get_routing_status() -> dict[str, Any]:
        return svc.get_routing_status()

    @app.post("/api/routing")
    async def set_routing_mode(payload: dict[str, Any]) -> dict[str, Any]:
        mode = str(payload.get("mode") or "").strip()
        if not mode:
            raise HTTPException(status_code=400, detail="Field 'mode' is required.")
        try:
            return svc.set_routing_mode(mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/routing/classify")
    async def classify_prompt_api(payload: dict[str, Any]) -> dict[str, Any]:
        import dataclasses
        from hermclaw.brain.model_router import classify_prompt_complexity

        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Field 'prompt' is required.")
        res = classify_prompt_complexity(
            prompt,
            tools_count=int(payload.get("tools_count") or 0),
            context_tokens=int(payload.get("context_tokens") or 0),
            message_count=int(payload.get("message_count") or 1),
        )
        return dataclasses.asdict(res)

    @app.get("/api/doctor")
    async def get_doctor() -> dict[str, Any]:
        return await svc.run_diagnostics()

    @app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        return {
            "redacted": svc.get_config(),
            "raw_yaml": svc.get_raw_config_text(),
        }

    @app.post("/api/config")
    async def post_config(req: ConfigSaveRequest) -> dict[str, Any]:
        ok, errors = svc.save_raw_config_text(req.yaml_content)
        if not ok:
            return {"accepted": False, "errors": errors}
        # Reload runtime
        await svc.reload_runtime()
        return {"accepted": True, "errors": []}

    # ------------------------------------------------------------------
    # Cloud LLM API Keys & Provider Settings
    # ------------------------------------------------------------------

    @app.get("/api/settings/keys")
    async def get_settings_keys() -> list[dict[str, Any]]:
        return svc.get_api_keys_status()

    @app.post("/api/settings/keys")
    async def save_settings_keys(req: ApiKeysSaveRequest) -> dict[str, Any]:
        ok, msg = svc.save_api_keys(req.keys)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg}

    @app.get("/api/settings/websearch")
    async def get_websearch_settings() -> dict[str, Any]:
        return svc.get_websearch_settings()

    @app.get("/api/settings/file-access")
    async def get_file_access_settings() -> dict[str, Any]:
        return svc.get_file_access_settings()

    @app.post("/api/settings/file-access")
    async def save_file_access_settings(req: FileAccessSettingsSaveRequest) -> dict[str, Any]:
        try:
            return svc.save_file_access_settings(
                mode=req.mode,
                allowed_folders=req.allowed_folders,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/settings/file-access/test")
    async def test_file_access_path(req: FileAccessTestRequest) -> dict[str, Any]:
        try:
            return svc.test_file_access_path(
                req.path,
                mode=req.mode,
                allowed_folders=req.allowed_folders,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/settings/autostart")
    async def get_autostart_settings() -> dict[str, Any]:
        return svc.get_autostart_settings()

    @app.post("/api/settings/autostart")
    async def save_autostart_settings(req: AutoStartSaveRequest) -> dict[str, Any]:
        try:
            return svc.set_autostart_settings(enabled=req.enabled, mode=req.mode or "dashboard")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Messaging Channels & Connectors API (Telegram, WhatsApp, Discord, Slack...)
    # ------------------------------------------------------------------

    @app.get("/api/channels")
    async def list_channels_api() -> dict[str, Any]:
        channels = svc.get_channels_status()
        return {"channels": channels}

    @app.post("/api/channels/{channel_id}")
    async def update_channel_api(channel_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            return await svc.save_and_connect_channel(channel_id, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/channels/{channel_id}/connect")
    async def connect_channel_api(channel_id: str) -> dict[str, Any]:
        try:
            return await svc.connect_channel_live(channel_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/channels/{channel_id}/disconnect")
    async def disconnect_channel_api(channel_id: str) -> dict[str, Any]:
        return await svc.disconnect_channel_live(channel_id)

    @app.post("/api/channels/{channel_id}/verify")
    async def verify_channel_api(channel_id: str, payload: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
        try:
            return await svc.verify_channel_live(channel_id, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/channels/whatsapp/install-sidecar")
    async def install_whatsapp_sidecar_api() -> dict[str, Any]:
        try:
            return await svc.install_whatsapp_sidecar_deps()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/websearch")
    async def save_websearch_settings(req: WebSearchSettingsSaveRequest) -> dict[str, Any]:
        try:
            return svc.save_websearch_settings(
                mode=req.mode,
                allowed_domains=req.allowed_domains,
                blocked_domains=req.blocked_domains,
                enforce_on_fetch=req.enforce_on_fetch,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/settings/execution-backend")
    async def get_execution_backend_api() -> dict[str, Any]:
        return svc.get_execution_backend_settings()

    @app.post("/api/settings/execution-backend")
    async def save_execution_backend_api(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            return svc.save_execution_backend_settings(
                backend=str(payload.get("backend") or "local"),
                docker_image=payload.get("docker_image"),
                docker_network=payload.get("docker_network"),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/websearch/test")
    async def test_websearch_url(req: WebSearchTestRequest) -> dict[str, Any]:
        try:
            return svc.test_websearch_url(
                req.url,
                mode=req.mode,
                allowed_domains=req.allowed_domains,
                blocked_domains=req.blocked_domains,
                enforce_on_fetch=req.enforce_on_fetch,
                for_fetch=req.for_fetch,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/models")
    async def get_models() -> list[dict[str, Any]]:
        return await svc.get_available_models()

    @app.post("/api/chat/switch-model")
    async def switch_model(req: SwitchModelRequest) -> dict[str, Any]:
        try:
            return await svc.switch_model(req.model, provider=req.provider)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/engine/save")
    async def save_engine_config(req: EngineConfigSaveRequest) -> dict[str, Any]:
        ok, msg = svc.save_engine_config(
            provider=req.provider,
            model_name=req.model_name,
            api_key=req.api_key,
            set_active=req.set_active,
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg}

    @app.get("/api/engine/saved-models")
    async def get_engine_saved_models() -> list[dict[str, Any]]:
        return await svc.get_saved_models_list()

    @app.post("/api/engine/clear-key")
    async def clear_engine_key(req: ClearKeyRequest) -> dict[str, Any]:
        ok, msg = svc.clear_provider_key(req.provider)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg}

    @app.post("/api/engine/delete-model")
    async def delete_engine_model(req: DeleteModelRequest) -> dict[str, Any]:
        ok, msg = svc.delete_saved_model(req.provider, req.model_name)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg}

    # ------------------------------------------------------------------
    # Chat & Sessions API
    # ------------------------------------------------------------------

    @app.get("/api/sessions")
    async def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
        return await svc.list_sessions(limit=limit)

    @app.post("/api/sessions")
    async def create_session(req: CreateSessionRequest) -> dict[str, str]:
        sid = await svc.create_session(title=req.title)
        return {"session_id": sid}

    @app.get("/api/sessions/{session_id}")
    async def get_session_messages(session_id: str) -> list[dict[str, Any]]:
        return await svc.get_session_messages(session_id)

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, bool]:
        ok = await svc.delete_session(session_id)
        return {"deleted": ok}

    @app.post("/api/chat/preview")
    async def post_chat_preview(req: PreviewRequest) -> dict[str, Any]:
        try:
            return await svc.preview_task_dry_run(
                req.message,
                model=req.model,
                provider=req.provider,
                use_ai=req.use_ai,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/chat/council")
    async def post_chat_council(req: CouncilRequest) -> dict[str, Any]:
        try:
            return await svc.run_chat_council(
                req.message,
                models=req.models,
                session_id=req.session_id,
                merge_instruction=req.merge_instruction,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/chat")
    async def post_chat(req: ChatRequest) -> dict[str, Any]:
        try:
            return await svc.send_message(
                req.session_id, req.message, model=req.model, provider=req.provider
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/chat/stream")
    async def post_chat_stream(req: ChatRequest) -> StreamingResponse:
        return StreamingResponse(
            svc.stream_message(
                req.session_id, req.message, model=req.model, provider=req.provider
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )


    # ------------------------------------------------------------------
    # Skills & Reflection API
    # ------------------------------------------------------------------

    @app.get("/api/skills")
    async def list_skills() -> list[dict[str, Any]]:
        return svc.get_skills()

    @app.post("/api/skills/validate")
    async def validate_skills() -> list[dict[str, Any]]:
        return svc.validate_skills()

    @app.post("/api/reflect")
    async def trigger_reflection() -> dict[str, Any]:
        return await svc.trigger_reflection()

    # ------------------------------------------------------------------
    # Learning Graph API
    # ------------------------------------------------------------------

    @app.get("/api/learning-graph")
    async def get_learning_graph() -> dict[str, Any]:
        return svc.get_learning_graph_data()

    @app.post("/api/learning-graph/concept")
    async def add_concept(req: AddConceptRequest) -> dict[str, Any]:
        cid = svc.add_learning_concept(req.name, req.category, req.description, req.confidence)
        return {"id": cid, "name": req.name}

    @app.post("/api/learning-graph/relationship")
    async def add_relationship(req: AddRelationshipRequest) -> dict[str, Any]:
        rid = svc.add_learning_relationship(req.source_name, req.target_name, req.relation_type, req.strength)
        return {"id": rid}

    # ------------------------------------------------------------------
    # Memory & Identity API
    # ------------------------------------------------------------------

    @app.get("/api/memory/{file_type}")
    async def get_memory_file(file_type: str) -> dict[str, str]:
        content = svc.get_identity_file(file_type)
        return {"file_type": file_type, "content": content}

    @app.post("/api/memory/{file_type}")
    async def save_memory_file(file_type: str, req: MemorySaveRequest) -> dict[str, bool]:
        ok = svc.save_identity_file(file_type, req.content)
        return {"saved": ok}

    @app.get("/api/vector-memory/search")
    async def search_vector_memory(q: str = "", limit: int = 10) -> list[dict[str, Any]]:
        if not q:
            return []
        return await svc.search_vector_memory(q, limit=limit)

    # ------------------------------------------------------------------
    # Tasks & Goals API
    # ------------------------------------------------------------------

    @app.get("/api/kanban")
    async def get_kanban(board_id: Optional[str] = None) -> dict[str, Any]:
        return svc.get_kanban_board(board_id)

    @app.post("/api/kanban/tasks")
    async def add_kanban_task(req: AddKanbanTaskRequest) -> dict[str, str]:
        tid = svc.add_kanban_task(req.board_id, req.column_name, req.title, req.description, req.priority)
        return {"task_id": tid}

    @app.post("/api/kanban/move")
    async def move_kanban_task(req: MoveKanbanTaskRequest) -> dict[str, bool]:
        ok = svc.move_kanban_task(req.task_id, req.column_name)
        return {"moved": ok}

    @app.delete("/api/kanban/tasks/{task_id}")
    async def delete_kanban_task(task_id: str) -> dict[str, bool]:
        ok = svc.delete_kanban_task(task_id)
        return {"deleted": ok}

    @app.get("/api/todos")
    async def get_todos(show_done: bool = True) -> list[dict[str, Any]]:
        return svc.get_todos(show_done=show_done)

    @app.post("/api/todos")
    async def add_todo(req: AddTodoRequest) -> dict[str, str]:
        tid = svc.add_todo(req.text, req.priority)
        return {"todo_id": tid}

    @app.post("/api/todos/{todo_id}/toggle")
    async def toggle_todo(todo_id: str, req: ToggleTodoRequest) -> dict[str, bool]:
        ok = svc.toggle_todo(todo_id, req.done)
        return {"updated": ok}

    @app.delete("/api/todos/{todo_id}")
    async def delete_todo(todo_id: str) -> dict[str, bool]:
        ok = svc.delete_todo(todo_id)
        return {"deleted": ok}

    @app.get("/api/goals")
    async def list_goals(status: str = "all") -> list[dict[str, Any]]:
        return svc.list_goals(status=status)

    @app.post("/api/goals")
    async def create_goal(req: CreateGoalRequest) -> dict[str, str]:
        gid = svc.create_goal(req.title, req.description, req.priority)
        return {"goal_id": gid}

    @app.post("/api/goals/{goal_id}/progress")
    async def update_goal_progress(goal_id: str, req: UpdateGoalProgressRequest) -> dict[str, bool]:
        ok = svc.update_goal_progress(goal_id, req.progress, req.log_entry)
        return {"updated": ok}

    @app.delete("/api/goals/{goal_id}")
    async def delete_goal(goal_id: str) -> dict[str, bool]:
        ok = svc.delete_goal(goal_id)
        return {"deleted": ok}

    # ------------------------------------------------------------------
    # Pet & Achievements API
    # ------------------------------------------------------------------

    @app.get("/api/pet")
    async def get_pet() -> dict[str, Any]:
        return svc.get_pet()

    @app.post("/api/pet/action")
    async def pet_action(req: PetActionRequest) -> dict[str, Any]:
        return svc.pet_action(req.action)

    @app.get("/api/achievements")
    async def get_achievements() -> list[dict[str, Any]]:
        return svc.get_achievements()

    # ------------------------------------------------------------------
    # Tools Catalog & Playground API
    # ------------------------------------------------------------------

    @app.get("/api/tools")
    async def get_tools() -> list[dict[str, Any]]:
        return await svc.get_tools_catalog()

    @app.post("/api/tools/execute")
    async def execute_tool(req: ToolExecuteRequest) -> dict[str, Any]:
        return await svc.execute_tool_playground(req.tool_name, req.arguments)

    # ------------------------------------------------------------------
    # Artifacts & Live Web Preview API
    # ------------------------------------------------------------------

    @app.get("/api/artifacts")
    async def list_artifacts() -> list[dict[str, Any]]:
        return svc.scan_artifacts()

    @app.get("/api/artifacts/content")
    async def get_artifact_content(path: str) -> dict[str, Any]:
        try:
            return svc.get_artifact_content(path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/artifacts/resolve")
    async def resolve_artifact(req: ResolveArtifactRequest) -> dict[str, Any]:
        try:
            entry = svc._make_artifact_entry(Path(req.path))
            if not entry:
                raise HTTPException(status_code=404, detail="File not found or is not a regular file")
            return entry
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/preview/{dir_token}/{file_path:path}")
    async def serve_preview_file(dir_token: str, file_path: str) -> Response:
        """Serve sandboxed static files for live in-dashboard web previews."""
        try:
            try:
                base_dir = verify_preview_dir(dir_token, resolve_dashboard_home(svc))
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc))

            target = (base_dir / file_path).resolve()

            # Guard against path traversal outside the signed artifact folder or into protected files
            try:
                in_scope = target.is_relative_to(base_dir)
            except AttributeError:
                in_scope = False
            if not in_scope:
                raise HTTPException(status_code=403, detail="Access denied")
            protected, reason = is_protected_path(str(target))
            if protected or target.name.lower() in {".env", ".sentinel_key", "sentinel.db"}:
                raise HTTPException(status_code=403, detail=reason or "Protected resource")

            if not target.is_file():
                raise HTTPException(status_code=404, detail=f"File not found: {file_path}")

            mime, _ = mimetypes.guess_type(str(target))
            sfx = target.suffix.lower()
            if sfx == ".js":
                mime = "application/javascript"
            elif sfx == ".css":
                mime = "text/css"
            elif sfx in (".html", ".htm"):
                mime = "text/html; charset=utf-8"
            elif sfx == ".svg":
                mime = "image/svg+xml"
            elif sfx == ".json":
                mime = "application/json"
            elif not mime:
                mime = "text/plain"

            return FileResponse(
                target,
                media_type=mime,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "X-Frame-Options": "SAMEORIGIN",
                },
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/self-healing/stats")
    async def get_self_healing_stats() -> dict[str, Any]:
        return svc.get_self_healing_stats()

    @app.get("/api/skills/crystallize/stats")
    async def get_crystallize_stats() -> dict[str, Any]:
        return svc.get_crystallize_stats()

    @app.post("/api/skills/crystallize")
    async def post_crystallize_skill(payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name", "")).strip()
        description = str(payload.get("description", "")).strip()
        steps = payload.get("steps") or []
        commands = payload.get("commands") or []
        tips = payload.get("tips") or []
        tags = payload.get("tags") or []
        if not name or not description:
            raise HTTPException(status_code=400, detail="Fields 'name' and 'description' are required.")
        return await svc.crystallize_skill(
            name=name,
            description=description,
            steps=steps,
            commands=commands,
            tips=tips,
            tags=tags,
        )

    @app.post("/api/rag/query")
    async def post_rag_query(payload: dict[str, Any]) -> dict[str, Any]:
        query = str(payload.get("query", "")).strip()
        if not query:
            raise HTTPException(status_code=400, detail="Field 'query' is required.")
        sources = payload.get("sources")
        limit = int(payload.get("limit") or 5)
        results = await svc.query_rag(query=query, sources=sources, limit=limit)
        return {"query": query, "results": results, "count": len(results)}

    @app.get("/api/vault/documents")
    async def list_vault_documents() -> dict[str, Any]:
        return svc.list_vault_documents()

    @app.post("/api/vault/upload")
    async def upload_vault_document(
        file: UploadFile = File(...),
        tags: str = Form(default=""),
    ) -> dict[str, Any]:
        from hermclaw.brain.knowledge_vault import MAX_VAULT_FILE_BYTES

        raw_bytes = await file.read(MAX_VAULT_FILE_BYTES + 1)
        if len(raw_bytes) > MAX_VAULT_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds {MAX_VAULT_FILE_BYTES // (1024 * 1024)} MB safety limit.",
            )
        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        try:
            doc = await svc.upload_vault_document(
                filename=file.filename or "document.txt",
                raw_bytes=raw_bytes,
                tags=tag_list,
            )
            return {"ok": True, "document": doc}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/vault/import-folder")
    async def import_vault_folder(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        folder_path = str(payload.get("folder_path", "")).strip()
        try:
            res = await svc.import_vault_folder(folder_path)
            return {"ok": True, **res}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/vault/documents/{doc_id}")
    async def delete_vault_document(doc_id: str) -> dict[str, Any]:
        ok = svc.delete_vault_document(doc_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Vault document '{doc_id}' not found.")
        return {"ok": True, "doc_id": doc_id}

    @app.post("/api/vault/ask")
    async def ask_vault(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        query = str(payload.get("query", "")).strip()
        limit = int(payload.get("limit") or 5)
        use_ai = bool(payload.get("use_ai", True))
        try:
            return await svc.ask_vault(query, limit=limit, use_ai=use_ai)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Voice Pipeline (Status, STT, TTS, Streaming WebSocket)
    # ------------------------------------------------------------------

    @app.get("/api/voice/status")
    async def get_voice_status() -> dict[str, Any]:
        from hermclaw.body.voice_pipeline import detect_voice_capabilities

        return detect_voice_capabilities()

    @app.get("/api/voice/assistant/status")
    async def get_voice_assistant_status_api() -> dict[str, Any]:
        return svc.get_voice_assistant_status()

    @app.post("/api/voice/assistant/start")
    async def start_voice_assistant_api(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        return await svc.start_voice_assistant_session(
            voice_preset=str(payload.get("voice_preset") or "en-female"),
            use_mic=bool(payload.get("use_mic", True)),
            barge_in=bool(payload.get("barge_in", True)),
            vad_threshold=float(payload.get("vad_threshold") or 450.0),
        )

    @app.post("/api/voice/assistant/stop")
    async def stop_voice_assistant_api() -> dict[str, Any]:
        return await svc.stop_voice_assistant_session()

    @app.post("/api/voice/transcribe")
    async def post_voice_transcribe(
        file: UploadFile = File(...),
        language: str = Form(default=""),
    ) -> dict[str, Any]:
        from hermclaw.body.voice_pipeline import AudioTranscriber

        audio_bytes = await file.read()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Empty audio upload.")

        transcriber = AudioTranscriber()
        res = await transcriber.transcribe_bytes(
            audio_bytes,
            filename=file.filename or "audio.wav",
            language=language.strip() or None,
        )
        if not res.ok:
            raise HTTPException(status_code=422, detail=res.error or "Transcription failed.")
        return {"ok": True, "text": res.text, "backend": res.backend}

    @app.post("/api/voice/synthesize")
    async def post_voice_synthesize(req: SynthesizeSpeechRequest) -> Response:
        from hermclaw.body.voice_pipeline import synthesize_speech_bytes

        if not req.text.strip():
            raise HTTPException(status_code=400, detail="Field 'text' is required.")
        try:
            audio_bytes, media_type = await synthesize_speech_bytes(
                req.text,
                voice=req.voice,
                rate=req.rate,
            )
        except (RuntimeError, ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(content=audio_bytes, media_type=media_type)

    @app.websocket("/ws/voice")
    async def ws_voice(websocket: WebSocket) -> None:
        import asyncio
        import base64
        from hermclaw.body.voice_pipeline import AudioTranscriber, synthesize_speech_bytes

        ok, reason = authorize_websocket(websocket, _expected_token())
        if not ok:
            await websocket.close(code=4401, reason=reason[:120])
            return
        await websocket.accept()
        active_task: asyncio.Task[None] | None = None

        async def _run_turn(msg: dict[str, Any]) -> None:
            msg_type = str(msg.get("type") or "")
            try:
                if msg_type == "audio_b64":
                    raw_b64 = str(msg.get("data") or "")
                    try:
                        audio_bytes = base64.b64decode(raw_b64)
                    except Exception:
                        await websocket.send_json({"type": "error", "error": "Invalid base64 audio payload."})
                        return
                    if not audio_bytes:
                        await websocket.send_json({"type": "error", "error": "Empty audio payload."})
                        return
                    transcriber = AudioTranscriber()
                    res = await transcriber.transcribe_bytes(
                        audio_bytes,
                        filename=str(msg.get("filename") or "audio.wav"),
                        language=str(msg.get("language") or "").strip() or None,
                    )
                    if not res.ok:
                        await websocket.send_json({"type": "error", "error": res.error or "Transcription failed."})
                        return
                    await websocket.send_json(
                        {"type": "transcript", "text": res.text, "backend": res.backend}
                    )
                    user_text = res.text.strip()
                else:
                    user_text = str(msg.get("text") or "").strip()

                if not user_text:
                    await websocket.send_json({"type": "error", "error": "No speech or text detected."})
                    return

                session_id = str(msg.get("session_id") or "").strip()
                if not session_id:
                    session_id = await svc.create_session(title=user_text[:30] or "Voice Session")

                result = await svc.send_message(
                    session_id=session_id,
                    message=user_text,
                    model=msg.get("model"),
                    provider=msg.get("provider"),
                )
                reply_text = str(result.get("text") or "")
                out: dict[str, Any] = {
                    "type": "response",
                    "session_id": session_id,
                    "text": reply_text,
                    "elapsed_seconds": result.get("elapsed_seconds", 0),
                    "output_tokens": result.get("output_tokens", 0),
                }
                if msg.get("speak") and reply_text.strip():
                    try:
                        tts_bytes, media_type = await synthesize_speech_bytes(
                            reply_text,
                            voice=str(msg.get("voice") or "en-female"),
                            rate=str(msg.get("rate") or "+0%"),
                        )
                        out["audio_b64"] = base64.b64encode(tts_bytes).decode("ascii")
                        out["media_type"] = media_type
                    except (RuntimeError, ValueError, OSError) as exc:
                        out["tts_error"] = str(exc)

                await websocket.send_json(out)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                try:
                    await websocket.send_json({"type": "error", "error": str(exc)})
                except Exception:
                    pass

        try:
            while True:
                try:
                    payload = await websocket.receive_json()
                except WebSocketDisconnect:
                    break
                except Exception:
                    await websocket.send_json({"type": "error", "error": "Invalid JSON frame."})
                    continue

                if not isinstance(payload, dict):
                    await websocket.send_json({"type": "error", "error": "Expected JSON object frame."})
                    continue

                msg_type = str(payload.get("type") or "")
                if msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg_type == "barge_in":
                    if active_task is not None and not active_task.done():
                        active_task.cancel()
                    await websocket.send_json({"type": "barge_in_ack"})
                elif msg_type in ("audio_b64", "text"):
                    if active_task is not None and not active_task.done():
                        active_task.cancel()
                    active_task = asyncio.create_task(_run_turn(payload))
                else:
                    await websocket.send_json({"type": "error", "error": f"Unknown message type: {msg_type}"})
        finally:
            if active_task is not None and not active_task.done():
                active_task.cancel()

    # ------------------------------------------------------------------
    # Persistent Workflow Playbooks API
    # ------------------------------------------------------------------

    def _playbook_store():
        from hermclaw.brain.playbooks import PlaybookStore

        paths = svc.pm.ensure_profile(svc.profile)
        return PlaybookStore(paths.root / "playbooks")

    @app.get("/api/playbooks")
    async def list_playbooks_api() -> dict[str, Any]:
        from hermclaw.brain.playbooks import BUILTIN_TEMPLATES

        store = _playbook_store()
        saved = [p.to_dict() for p in store.list_playbooks()]
        runs = store.list_runs(limit=15)
        return {
            "playbooks": saved,
            "templates": list(BUILTIN_TEMPLATES.values()),
            "recent_runs": runs,
        }

    @app.post("/api/playbooks")
    async def save_playbook_api(payload: dict[str, Any]) -> dict[str, Any]:
        import copy
        from hermclaw.brain.playbooks import BUILTIN_TEMPLATES, PlaybookDefinition, validate_playbook

        store = _playbook_store()
        template_name = str(payload.get("template") or "").strip()
        if template_name:
            if template_name not in BUILTIN_TEMPLATES:
                raise HTTPException(status_code=404, detail=f"Unknown template: {template_name}")
            raw_def = copy.deepcopy(BUILTIN_TEMPLATES[template_name])
            if payload.get("name"):
                raw_def["name"] = str(payload["name"])
            if isinstance(payload.get("variables"), dict):
                raw_def["variables"].update(payload["variables"])
        else:
            raw_def = dict(payload)

        try:
            pb = PlaybookDefinition.from_dict(raw_def)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        errs = validate_playbook(pb)
        if errs:
            raise HTTPException(status_code=422, detail="; ".join(errs))

        store.save(pb)
        return {"ok": True, "playbook": pb.to_dict()}

    @app.get("/api/playbooks/{name}/history")
    async def playbook_history_api(name: str, limit: int = 20) -> dict[str, Any]:
        store = _playbook_store()
        return {"playbook": name, "runs": store.list_runs(playbook_name=name, limit=limit)}

    @app.post("/api/playbooks/{name}/run")
    async def run_playbook_api(name: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        from hermclaw.brain.playbooks import PlaybookRunner

        store = _playbook_store()
        try:
            pb = store.load(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        runtime = await svc.get_runtime()
        pb_tool = runtime.tool_dispatcher._tools.get("playbook")
        agent_exec = getattr(pb_tool, "_agent_executor", None) if pb_tool else None
        runner = PlaybookRunner(runtime.tool_dispatcher, agent_executor=agent_exec, store=store)

        variables = payload.get("variables") if isinstance(payload.get("variables"), dict) else {}
        dry_run = bool(payload.get("dry_run", False))
        resume_run_id = str(payload.get("resume_run_id") or "").strip() or None

        try:
            return await runner.run(pb, variables=variables, dry_run=dry_run, resume_run_id=resume_run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/playbooks/{name}")
    async def delete_playbook_api(name: str) -> dict[str, Any]:
        store = _playbook_store()
        try:
            deleted = store.delete(name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Playbook {name!r} not found.")
        return {"ok": True, "deleted": name}

    # ------------------------------------------------------------------
    # Multi-Agent Swarm & Isolated Worktrees API
    # ------------------------------------------------------------------

    @app.get("/api/swarm/roles")
    async def get_swarm_roles() -> dict[str, Any]:
        from hermclaw.brain.swarm import SwarmOrchestrator

        return {"roles": SwarmOrchestrator().list_roles()}

    @app.post("/api/swarm/run")
    async def post_swarm_run(payload: dict[str, Any]) -> dict[str, Any]:
        prompt = str(payload.get("prompt") or "").strip()
        subtasks = payload.get("subtasks")
        if not prompt and not subtasks:
            raise HTTPException(status_code=400, detail="Field 'prompt' (or 'subtasks') is required.")

        mode = str(payload.get("mode") or "pipeline").strip().lower()
        roles = payload.get("roles")
        if isinstance(roles, list):
            roles_str = ",".join(str(r) for r in roles if r)
        else:
            roles_str = str(roles or "")

        delegate_args: dict[str, Any] = {
            "action": "map_reduce" if mode == "map_reduce" else "swarm",
            "prompt": prompt,
            "mode": mode if mode != "map_reduce" else "parallel",
            "isolate_worktree": bool(payload.get("isolate_worktree", False)),
            "auto_merge": bool(payload.get("auto_merge", False)),
        }
        if roles_str:
            delegate_args["roles"] = roles_str
        if subtasks:
            delegate_args["subtasks"] = subtasks
        if payload.get("rounds") is not None:
            delegate_args["rounds"] = int(payload["rounds"])
        if payload.get("repo_path"):
            delegate_args["repo_path"] = str(payload["repo_path"])

        runtime = await svc.get_runtime()
        res = await runtime.tool_dispatcher.dispatch("delegate", delegate_args)
        if not res.ok:
            raise HTTPException(status_code=422, detail=res.error or res.output or "Swarm execution failed.")
        return {
            "ok": True,
            "output": res.output,
            "metadata": res.metadata or {},
        }

    def _get_delegate_tool_if_loaded():
        rt = getattr(svc, "_runtime", None)
        if rt is not None and getattr(rt, "tool_dispatcher", None) is not None:
            return rt.tool_dispatcher._tools.get("delegate")
        return None

    @app.get("/api/worktrees")
    async def list_worktrees_api() -> dict[str, Any]:
        from hermclaw.tools.delegate_tool import _registry

        sessions_out: list[dict[str, Any]] = []
        dtool = _get_delegate_tool_if_loaded()
        if dtool is not None and getattr(dtool, "_worktree_manager", None) is not None:
            mgr = dtool._worktree_manager
            for s in mgr.list_sessions():
                try:
                    changed, _ = mgr.status_and_diff(s)
                except Exception:
                    changed = []
                sessions_out.append({
                    "task_id": s.task_id,
                    "branch_name": s.branch_name,
                    "worktree_path": str(s.worktree_path),
                    "repo_root": str(s.repo_root),
                    "base_sha": s.base_sha,
                    "changed_files": changed,
                })

        tasks_out = [
            {
                "id": t.id,
                "prompt": t.prompt,
                "status": t.status,
                "worktree_path": t.worktree_path,
                "branch_name": t.branch_name,
                "result_preview": (t.result or t.error or "")[:200],
            }
            for t in _registry.all_tasks()
        ]
        return {"worktrees": sessions_out, "tasks": tasks_out}

    @app.get("/api/worktrees/{task_id}/diff")
    async def diff_worktree_api(task_id: str) -> dict[str, Any]:
        runtime = await svc.get_runtime()
        res = await runtime.tool_dispatcher.dispatch("delegate", {"action": "diff", "task_id": task_id})
        if not res.ok:
            raise HTTPException(status_code=404, detail=res.error or f"Worktree {task_id!r} not found.")
        return {"task_id": task_id, "output": res.output, "changed_files": (res.metadata or {}).get("changed_files", [])}

    @app.post("/api/worktrees/{task_id}/merge")
    async def merge_worktree_api(task_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        runtime = await svc.get_runtime()
        args: dict[str, Any] = {"action": "merge", "task_id": task_id}
        if payload.get("commit_message"):
            args["commit_message"] = str(payload["commit_message"])
        res = await runtime.tool_dispatcher.dispatch("delegate", args)
        if not res.ok:
            raise HTTPException(status_code=409, detail=res.error or res.output or "Merge failed.")
        return {"ok": True, "output": res.output, "metadata": res.metadata or {}}

    @app.delete("/api/worktrees/{task_id}")
    async def discard_worktree_api(task_id: str) -> dict[str, Any]:
        runtime = await svc.get_runtime()
        res = await runtime.tool_dispatcher.dispatch("delegate", {"action": "discard", "task_id": task_id})
        if not res.ok:
            raise HTTPException(status_code=404, detail=res.error or f"Worktree {task_id!r} not found.")
        return {"ok": True, "output": res.output}

    # ------------------------------------------------------------------
    # Automations & Schedule Studio API
    # ------------------------------------------------------------------

    @app.get("/api/schedules")
    async def get_schedules_api() -> dict[str, Any]:
        return svc.get_schedules_overview()

    @app.post("/api/schedules/validate-cron")
    async def validate_cron_api(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        from hermclaw.dashboard.schedule_studio import validate_and_describe_cron

        expr = str(payload.get("cron") or "")
        try:
            return validate_and_describe_cron(expr)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/schedules/heartbeat")
    async def update_heartbeat_api(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            overview = svc.update_heartbeat_settings(payload)
            await svc.sync_scheduler(require_existing_runtime=True)
            return {"ok": True, **overview}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/schedules/jobs")
    async def save_schedule_job_api(payload: dict[str, Any] = Body(...)):
        try:
            overview = svc.save_cron_job(payload)
            await svc.sync_scheduler(require_existing_runtime=True)
            return {"ok": True, **overview}
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc), "requires_pin": True}, status_code=403)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/schedules/jobs/{job_id}")
    async def delete_schedule_job_api(job_id: str) -> dict[str, Any]:
        try:
            overview = svc.delete_cron_job(job_id)
            await svc.sync_scheduler(require_existing_runtime=True)
            return {"ok": True, **overview}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/schedules/jobs/{job_id}/run")
    async def run_schedule_job_now_api(job_id: str) -> dict[str, Any]:
        try:
            return await svc.run_cron_job_now(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/schedules/timers/{task_id}/{action}")
    async def manage_quick_timer_api(task_id: str, action: str) -> dict[str, Any]:
        try:
            return svc.manage_quick_timer(task_id, action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # SENTINEL Auth & Security Control Plane API
    # ------------------------------------------------------------------
    attach_sentinel_routes(app, svc, hub, _expected_token)

    # ------------------------------------------------------------------
    # Frontend SPA Serving
    # ------------------------------------------------------------------

    if static_dir.exists():
        @app.get("/static/js/dashboard.js")
        async def serve_modular_dashboard_js() -> Response:
            mod_dir = static_dir / "js" / "modules"
            if mod_dir.is_dir():
                parts = [
                    p.read_text(encoding="utf-8")
                    for p in sorted(mod_dir.glob("*.js"))
                ]
                return Response(
                    content="\n".join(parts),
                    media_type="application/javascript",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate, max-age=0"},
                )
            fallback_js = static_dir / "js" / "dashboard.js"
            if fallback_js.is_file():
                return FileResponse(fallback_js, media_type="application/javascript")
            return Response(content="", media_type="application/javascript", status_code=404)

        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        index_file = static_dir / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Hermclaw Dashboard: index.html not found</h1>", status_code=404)
        return FileResponse(
            index_file,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    return app
