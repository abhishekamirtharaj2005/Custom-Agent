"""Dashboard Service: Data and execution bridge for the Hermclaw Web Dashboard.

Provides high-level access to:
- Overview stats (agent, model, profiles, system)
- Interactive agent chat execution & session management
- Skills registry & validation
- Self-learning reflection triggering & history
- Concept Learning Graph querying & modification
- Identity & Memory editors (MEMORY.md, USER.md, SOUL.md, Vector Memory)
- Kanban boards, tasks, and Todo items
- Long-term autonomous Goals & OKRs
- Virtual Pet companion (Clawbert) & Achievements
- Tools directory & execution playground
- System health, doctor diagnostics, and config management
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import datetime
import json
import mimetypes
import os
import platform
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
import psutil
import structlog

from hermclaw.brain.model_catalog import ModelCatalog, ModelInfo
from hermclaw.brain.profiles import ProfileManager
from hermclaw.brain.reflection import reflect as run_reflection
from hermclaw.brain.transports import MissingCredentialsError, build_transport
from hermclaw.config import (
    HermclawConfig,
    ModelConfig,
    default_config_path,
    hermclaw_home,
    load_config,
    save_config_text,
)
from hermclaw.runtime import AgentRuntime, build_agent_runtime, gateway_token
from hermclaw.security.secrets import redact, resolve_env_ref
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.achievements import BUILTIN_ACHIEVEMENTS
from hermclaw.tools.goals_tool import GoalsDB
from hermclaw.tools.task_tools import _KanbanDB
from hermclaw.tools.virtual_pet import MOOD_EMOTES, PET_ART, VirtualPet

logger = structlog.get_logger(__name__)

from hermclaw.dashboard.provider_catalog import CLOUD_PROVIDERS


from hermclaw.dashboard.mixins_automation import DashboardAutomationMixin
from hermclaw.dashboard.mixins_productivity import DashboardProductivityMixin
from hermclaw.dashboard.mixins_workspace import DashboardWorkspaceMixin


class DashboardService(DashboardWorkspaceMixin, DashboardProductivityMixin, DashboardAutomationMixin):
    """Unified service for the Hermclaw Web Dashboard."""

    def __init__(self, config_path: Optional[Path] = None, profile: str = "default") -> None:
        self.config_path = config_path or default_config_path()
        self.profile = profile
        self.pm = ProfileManager(home=hermclaw_home())
        self._runtime: Optional[AgentRuntime] = None
        self._runtime_lock = asyncio.Lock()
        self._turn_lock = asyncio.Lock()
        self._registered_artifact_dirs: set[str] = set()
        self._sentinel_fallback: Optional[Any] = None
        self._sentinel_hub: Optional[Any] = None
        self._scheduler: Optional[Any] = None
        self._voice_assistant_session: Optional[Any] = None
        self._voice_assistant_task: Optional[asyncio.Task[Any]] = None
        self._voice_assistant_error: Optional[str] = None
        self._voice_assistant_cfg: dict[str, Any] = {"voice_preset": "en-female", "barge_in": True, "vad_threshold": 450.0}
        self._started_at = time.time()
        self._ensure_env_loaded()
        from hermclaw.dashboard.channels_manager import ChannelBridgeManager

        self._channel_manager = ChannelBridgeManager(self)

    def _ensure_env_loaded(self) -> None:
        """Load variables from ~/.hermclaw/.env into os.environ if not already present."""
        env_file = hermclaw_home() / ".env"
        if env_file.exists():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, _, v = line.partition("=")
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k and k not in os.environ:
                            os.environ[k] = v
            except Exception:
                pass
        # Mirror GEMINI_API_KEY <-> GOOGLE_API_KEY
        g_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if g_key:
            if not os.environ.get("GEMINI_API_KEY"):
                os.environ["GEMINI_API_KEY"] = g_key
            if not os.environ.get("GOOGLE_API_KEY"):
                os.environ["GOOGLE_API_KEY"] = g_key

    # ------------------------------------------------------------------
    # Runtime & Agent Management
    # ------------------------------------------------------------------

    async def get_runtime(self) -> AgentRuntime:
        """Get or lazily initialize the shared AgentRuntime for the active profile."""
        async with self._runtime_lock:
            if self._runtime is None:
                config_result = load_config(self.config_path)
                if not config_result.valid or config_result.config is None:
                    raise RuntimeError(f"Config is invalid: {config_result.errors}")
                self._runtime = await build_agent_runtime(self.profile, config_result.config, self.pm)
                if self._sentinel_hub is not None and getattr(self._runtime, "sentinel", None) is not None:
                    self._runtime.sentinel.event_listener = self._sentinel_hub.broadcast
                if getattr(self._runtime, "sentinel", None) is not None and getattr(
                    self._runtime.sentinel, "alert_notifier", None
                ) is not None:
                    self._runtime.sentinel.alert_notifier.attach_gateway(
                        self._runtime.sentinel,
                        spend_getter=self.get_budget_status,
                    )
                saved_mode = getattr(self, "_routing_mode", None)
                if saved_mode and getattr(self._runtime.agent, "model_router", None) is not None:
                    self._runtime.agent.model_router.set_mode(saved_mode)
            return self._runtime

    async def reload_runtime(self) -> None:
        """Reload the agent runtime (e.g. after config changes)."""
        async with self._runtime_lock:
            if self._runtime is not None:
                try:
                    await self._runtime.aclose()
                except Exception as exc:
                    logger.warning("runtime.close_error", error=str(exc))
                self._runtime = None
        if self._sentinel_fallback is not None:
            if getattr(self._sentinel_fallback, "alert_notifier", None) is not None:
                try:
                    await self._sentinel_fallback.alert_notifier.stop_polling()
                except Exception:
                    pass
            try:
                self._sentinel_fallback.store.close()
            except Exception:
                pass
            self._sentinel_fallback = None
        await self.get_runtime()

    def get_config(self) -> dict[str, Any]:
        """Return the current redacted configuration dict."""
        res = load_config(self.config_path)
        if not res.config:
            return {}
        return redact(res.config.model_dump(by_alias=True))

    def get_raw_config_text(self) -> str:
        """Return the raw hermclaw.yaml text."""
        if self.config_path.exists():
            return self.config_path.read_text(encoding="utf-8")
        return ""

    def save_raw_config_text(self, raw_text: str) -> tuple[bool, list[str]]:
        """Validate and save raw YAML text to hermclaw.yaml."""
        from hermclaw.config import _validate_dict, _yaml

        try:
            parsed = dict(_yaml.load(raw_text) or {})
        except Exception as exc:
            return False, [f"YAML parse error: {exc}"]

        new_config, errors = _validate_dict(parsed)
        if new_config is None:
            return False, errors

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            if sen.reversible_engine is not None and self.config_path.exists():
                sen.reversible_engine.record_config_or_file_snapshot(self.config_path, action_type="config_save")
        except Exception:
            pass

        try:
            save_config_text(raw_text, self.config_path)
            self._apply_file_policy_live(
                mode=new_config.tools.file_access.mode,
                allowed_folders=new_config.tools.file_access.allowed_folders,
            )
            return True, []
        except Exception as exc:
            return False, [str(exc)]

    # ------------------------------------------------------------------
    # Cloud LLM API Keys & Model Management
    # ------------------------------------------------------------------

    def get_api_keys_status(self) -> list[dict[str, Any]]:
        """Return the configuration status of all supported Cloud LLM providers."""
        env_file = hermclaw_home() / ".env"
        env_vars = dict(os.environ)

        # Also parse .env file in case some vars weren't yet in os.environ
        if env_file.exists():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, _, v = line.partition("=")
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k and k not in env_vars:
                            env_vars[k] = v
            except Exception:
                pass

        result = []
        for p in CLOUD_PROVIDERS:
            val = env_vars.get(p["env_var"]) or (env_vars.get(p.get("alt_env_var")) if p.get("alt_env_var") else None)
            is_set = bool(val and val.strip())
            masked = ""
            if is_set:
                v_clean = val.strip()
                if len(v_clean) > 8:
                    masked = f"{v_clean[:4]}...{v_clean[-4:]}"
                else:
                    masked = "****"

            result.append({
                "id": p["id"],
                "name": p["name"],
                "env_var": p["env_var"],
                "configured": is_set,
                "preview": masked,
                "placeholder": p["placeholder"],
                "models_count": len(p["models"]),
            })
        return result

    def save_api_keys(self, keys: dict[str, str]) -> tuple[bool, str]:
        """Save API keys to ~/.hermclaw/.env and update os.environ in-memory."""
        env_file = hermclaw_home() / ".env"
        env_file.parent.mkdir(parents=True, exist_ok=True)

        existing_lines = []
        existing_keys = set()
        if env_file.exists():
            try:
                existing_lines = env_file.read_text(encoding="utf-8").splitlines()
            except Exception:
                existing_lines = []

        new_lines = []
        updated_keys = set()

        for line in existing_lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k, _, _ = stripped.partition("=")
                k = k.strip()
                existing_keys.add(k)
                if k in keys and keys[k] is not None:
                    v = str(keys[k]).strip()
                    new_lines.append(f'{k}="{v}"')
                    updated_keys.add(k)
                    os.environ[k] = v
                else:
                    new_lines.append(line)
            else:
                new_lines.append(line)

        # Append any new keys not already in the file
        for k, v in keys.items():
            if k not in updated_keys and v is not None and str(v).strip():
                v_clean = str(v).strip()
                new_lines.append(f'{k}="{v_clean}"')
                os.environ[k] = v_clean
                if k == "GEMINI_API_KEY":
                    os.environ["GOOGLE_API_KEY"] = v_clean
                elif k == "GOOGLE_API_KEY":
                    os.environ["GEMINI_API_KEY"] = v_clean

        # Mirror GEMINI_API_KEY to GOOGLE_API_KEY
        if "GEMINI_API_KEY" in keys and keys["GEMINI_API_KEY"]:
            os.environ["GOOGLE_API_KEY"] = str(keys["GEMINI_API_KEY"]).strip()

        try:
            env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            try:
                os.chmod(env_file, 0o600)
            except OSError:
                pass
            return True, "API keys saved successfully"
        except Exception as exc:
            return False, f"Failed to save .env file: {exc}"

    def _get_saved_models_file(self) -> Path:
        p = hermclaw_home() / "saved_models.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _read_saved_custom_models(self) -> list[dict[str, Any]]:
        f = self._get_saved_models_file()
        if not f.exists():
            return []
        try:
            import json
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _write_saved_custom_models(self, models: list[dict[str, Any]]) -> None:
        f = self._get_saved_models_file()
        try:
            import json
            f.write_text(json.dumps(models, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("failed_to_write_saved_models", error=str(exc))

    def save_engine_config(
        self,
        provider: str,
        model_name: str,
        api_key: Optional[str] = None,
        set_active: bool = False,
    ) -> tuple[bool, str]:
        """Save AI engine configuration for a provider and model, optionally saving the API key."""
        provider_norm = provider.strip().lower()
        model_name_clean = model_name.strip()
        if not model_name_clean:
            return False, "Model name cannot be empty."

        provider_env_map = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "gemini": "GEMINI_API_KEY",
            "groq": "GROQ_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY",
            "openrouter": "OPENROUTER_API_KEY",
            "nvidia": "NVIDIA_API_KEY",
        }

        # 1. Save API key if provided
        if api_key and api_key.strip():
            env_var = provider_env_map.get(provider_norm)
            if env_var:
                ok, msg = self.save_api_keys({env_var: api_key.strip()})
                if not ok:
                    return False, f"Failed to save API key: {msg}"

        # 2. Record custom model in saved_models.json
        saved = self._read_saved_custom_models()
        existing = next((m for m in saved if m.get("id") == model_name_clean and m.get("provider") == provider_norm), None)
        if not existing:
            saved.append({
                "id": model_name_clean,
                "name": model_name_clean,
                "provider": provider_norm,
                "type": "local" if provider_norm == "ollama" else "cloud",
                "custom": True,
                "updated_at": time.time(),
            })
            self._write_saved_custom_models(saved)

        # 3. If set_active, switch active model
        if set_active:
            self._current_model = model_name_clean
            self._current_provider = provider_norm
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    asyncio.create_task(self.switch_model(model_name_clean, provider=provider_norm))
            except Exception:
                pass

        return True, f"Configured {model_name_clean} ({provider_norm}) successfully!"

    def clear_provider_key(self, provider: str) -> tuple[bool, str]:
        """Clear a provider's API key from ~/.hermclaw/.env and os.environ."""
        provider_env_map = {
            "openai": ["OPENAI_API_KEY"],
            "anthropic": ["ANTHROPIC_API_KEY"],
            "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
            "groq": ["GROQ_API_KEY"],
            "deepseek": ["DEEPSEEK_API_KEY"],
            "openrouter": ["OPENROUTER_API_KEY"],
            "nvidia": ["NVIDIA_API_KEY", "NVAPI_KEY"],
        }
        keys_to_clear = provider_env_map.get(provider.strip().lower(), [])
        if not keys_to_clear:
            return False, f"Unknown provider '{provider}'"

        env_file = hermclaw_home() / ".env"
        if env_file.exists():
            try:
                lines = env_file.read_text(encoding="utf-8").splitlines()
                kept = []
                for line in lines:
                    stripped = line.strip()
                    if stripped and not stripped.startswith("#") and "=" in stripped:
                        k, _, _ = stripped.partition("=")
                        if k.strip() in keys_to_clear:
                            continue
                    kept.append(line)
                env_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
                try:
                    os.chmod(env_file, 0o600)
                except OSError:
                    pass
            except Exception as exc:
                return False, f"Failed to modify .env: {exc}"

        for k in keys_to_clear:
            os.environ.pop(k, None)

        return True, f"Cleared API key for {provider}"

    def delete_saved_model(self, provider: str, model_name: str) -> tuple[bool, str]:
        """Remove a custom saved model from ~/.hermclaw/saved_models.json."""
        saved = self._read_saved_custom_models()
        filtered = [m for m in saved if not (m.get("id") == model_name and m.get("provider") == provider.lower())]
        self._write_saved_custom_models(filtered)
        return True, f"Removed model {model_name}"

    async def get_saved_models_list(self) -> list[dict[str, Any]]:
        """Return full list of saved/available models with active status, key preview, and edit metadata."""
        all_models = await self.get_available_models()
        config_res = load_config(self.config_path)
        active_model = getattr(self, "_current_model", None) or (config_res.config.brain.model.model_name if config_res.config else "gemma4:12b")

        status_list = self.get_api_keys_status()
        status_map = {s["id"]: s for s in status_list}
        custom_saved = self._read_saved_custom_models()
        custom_keys = {(m.get("provider"), m.get("id")) for m in custom_saved}

        result = []
        for m in all_models:
            mid = m["id"]
            prov = m.get("provider", "other")
            is_cloud = m.get("type") == "cloud"
            prov_status = status_map.get(prov, {})

            key_preview = "Local (Ollama)" if not is_cloud else (
                prov_status.get("preview") or "Host Environment Variable"
            )

            result.append({
                "id": mid,
                "name": m.get("name", mid),
                "provider": prov,
                "provider_name": prov_status.get("name", prov.title()),
                "type": "cloud" if is_cloud else "local",
                "tag": m.get("tag", "[Cloud]" if is_cloud else "[Local]"),
                "display_label": m.get("display_label", f"{mid} [{prov}]"),
                "configured": True,
                "key_preview": key_preview,
                "is_active": (mid == active_model),
                "context": m.get("context", "128k"),
                "can_delete": (prov, mid) in custom_keys,
            })

        # Also list any custom-saved models that don't have their API key set yet
        for cs in custom_saved:
            cid = cs.get("id")
            cprov = (cs.get("provider") or "other").strip().lower()
            if not any(r["id"] == cid for r in result):
                prov_status = status_map.get(cprov, {})
                is_conf = bool(prov_status.get("configured"))
                result.append({
                    "id": cid,
                    "name": cs.get("name", cid),
                    "provider": cprov,
                    "provider_name": prov_status.get("name", cprov.title()),
                    "type": "cloud" if cprov != "ollama" else "local",
                    "tag": f"[Cloud - {prov_status.get('name', cprov.title())}]" if cprov != "ollama" else "[Local]",
                    "display_label": f"{cid} [Cloud - {prov_status.get('name', cprov.title())}]",
                    "configured": is_conf,
                    "key_preview": prov_status.get("preview") or "Key Not Set",
                    "is_active": (cid == active_model),
                    "context": cs.get("context", "128k"),
                    "can_delete": True,
                })

        return result

    async def get_available_models(self) -> list[dict[str, Any]]:
        """Return a unified list of ONLY actually available local and configured cloud models for the chat dropdown."""
        self._ensure_env_loaded()
        models: list[dict[str, Any]] = []

        # 1. Local Ollama models (only if Ollama is running)
        ollama_online, ollama_models = await self.check_ollama()
        for m in ollama_models:
            models.append({
                "id": m,
                "name": m,
                "type": "local",
                "provider": "ollama",
                "tag": "[Local]",
                "display_label": f"{m} [Local]",
                "available": True,
            })

        # 2. Cloud models:
        # A cloud model is ONLY available if its provider API key is configured!
        status_list = self.get_api_keys_status()
        status_map = {item["id"]: item["configured"] for item in status_list}

        custom_saved = self._read_saved_custom_models()
        saved_providers_with_models = set()

        # Add models saved by the user IF the provider is configured
        for cm in custom_saved:
            cid = cm.get("id")
            if not cid:
                continue
            cprov = (cm.get("provider") or "other").strip().lower()

            # Autodetect provider from name if missing/generic
            cid_low = cid.lower()
            if cid_low.startswith("gemini") or cprov == "gemini":
                cprov = "gemini"
            elif cid_low.startswith("claude") or cprov == "anthropic":
                cprov = "anthropic"
            elif cid_low.startswith(("gpt-", "o1", "o3")) or cprov == "openai":
                cprov = "openai"
            elif cid_low.startswith("deepseek") or cprov == "deepseek":
                cprov = "deepseek"
            elif cprov == "groq":
                cprov = "groq"
            elif cprov == "openrouter":
                cprov = "openrouter"
            elif cprov == "nvidia" or cid_low.startswith(("nvidia/", "meta/llama-")) or "nemotron" in cid_low:
                cprov = "nvidia"

            # Check if this cloud provider is actually configured with an API key
            if not status_map.get(cprov, False):
                continue

            saved_providers_with_models.add(cprov)
            cp_meta = next((cp for cp in CLOUD_PROVIDERS if cp["id"] == cprov), None)
            pname = cp_meta["name"] if cp_meta else cprov.title()

            if not any(m["id"] == cid for m in models):
                models.append({
                    "id": cid,
                    "name": cm.get("name", cid),
                    "type": "cloud",
                    "provider": cprov,
                    "tag": f"[Cloud - {pname}]",
                    "display_label": f"{cid} [Cloud - {pname}]",
                    "available": True,
                    "context": cm.get("context", "128k"),
                })

        # If a cloud provider has an API key configured, but the user has not saved any model for it yet:
        # Provide ONLY the single default model from CLOUD_PROVIDERS so they have 1 working model
        for cp in CLOUD_PROVIDERS:
            pid = cp["id"]
            if status_map.get(pid, False) and pid not in saved_providers_with_models:
                default_m = cp["models"][0]
                if not any(m["id"] == default_m["id"] for m in models):
                    models.append({
                        "id": default_m["id"],
                        "name": default_m["name"],
                        "type": "cloud",
                        "provider": pid,
                        "tag": f"[Cloud - {cp['name']}]",
                        "display_label": f"{default_m['id']} [Cloud - {cp['name']}]",
                        "available": True,
                        "context": default_m.get("context", "128k"),
                    })

        # 3. Fallback for currently active model if not already present
        config_res = load_config(self.config_path)
        active_model = getattr(self, "_current_model", None) or (config_res.config.brain.model.model_name if config_res.config else "gemma4:12b")
        active_provider = getattr(self, "_current_provider", None) or (config_res.config.brain.model.provider if config_res.config else "openai_compat")

        if not any(m["id"] == active_model for m in models):
            act_low = active_model.lower()
            if (act_low.startswith("gemini") or active_provider == "gemini") and status_map.get("gemini", False):
                models.insert(0, {
                    "id": active_model,
                    "name": active_model,
                    "type": "cloud",
                    "provider": "gemini",
                    "tag": "[Cloud - Google Gemini]",
                    "display_label": f"{active_model} [Cloud - Google Gemini]",
                    "available": True,
                })
            elif (act_low.startswith("claude") or active_provider == "anthropic") and status_map.get("anthropic", False):
                models.insert(0, {
                    "id": active_model,
                    "name": active_model,
                    "type": "cloud",
                    "provider": "anthropic",
                    "tag": "[Cloud - Anthropic Claude]",
                    "display_label": f"{active_model} [Cloud - Anthropic Claude]",
                    "available": True,
                })
            elif (act_low.startswith(("gpt-", "o1", "o3")) or active_provider in ("openai", "openai_compat")) and status_map.get("openai", False):
                models.insert(0, {
                    "id": active_model,
                    "name": active_model,
                    "type": "cloud",
                    "provider": "openai",
                    "tag": "[Cloud - OpenAI]",
                    "display_label": f"{active_model} [Cloud - OpenAI]",
                    "available": True,
                })
            elif ollama_online and active_provider in ("openai_compat", "ollama"):
                models.insert(0, {
                    "id": active_model,
                    "name": active_model,
                    "type": "local",
                    "provider": "ollama",
                    "tag": "[Local]",
                    "display_label": f"{active_model} [Local]",
                    "available": ollama_online,
                })

        # 4. Final normalization: enforce proper tags
        for m in models:
            mid_low = m["id"].lower()
            if mid_low.startswith("gemini"):
                m["type"] = "cloud"
                m["provider"] = "gemini"
                m["tag"] = "[Cloud - Google Gemini]"
                m["display_label"] = f"{m['id']} [Cloud - Google Gemini]"
            elif mid_low.startswith("claude"):
                m["type"] = "cloud"
                m["provider"] = "anthropic"
                m["tag"] = "[Cloud - Anthropic Claude]"
                m["display_label"] = f"{m['id']} [Cloud - Anthropic Claude]"
            elif mid_low.startswith(("gpt-", "o1", "o3")):
                m["type"] = "cloud"
                m["provider"] = "openai"
                m["tag"] = "[Cloud - OpenAI]"
                m["display_label"] = f"{m['id']} [Cloud - OpenAI]"

        return models

    def _build_model_transport(
        self,
        model_name: str,
        provider: Optional[str] = None,
    ) -> tuple[Any, Any, Any, str, str]:
        """Resolve provider metadata and build a ModelConfig + ProviderTransport without mutating runtime."""
        from hermclaw.brain.model_catalog import ModelCatalog, ModelInfo
        from hermclaw.brain.transports import build_transport
        from hermclaw.config import ModelConfig

        self._ensure_env_loaded()
        model_name = model_name.strip()
        catalog = ModelCatalog()

        prov_norm = (provider or "").strip().lower()
        if not prov_norm:
            for sm in self._read_saved_custom_models():
                if sm.get("id") == model_name and sm.get("provider"):
                    prov_norm = sm.get("provider").strip().lower()
                    break
        if not prov_norm:
            for cp in CLOUD_PROVIDERS:
                if any(cm["id"] == model_name for cm in cp["models"]):
                    prov_norm = cp["id"]
                    break
        if not prov_norm:
            m_low = model_name.lower()
            if m_low.startswith("gemini") or "gemini" in m_low:
                prov_norm = "gemini"
            elif m_low.startswith("claude"):
                prov_norm = "anthropic"
            elif m_low.startswith(("gpt-", "o1", "o3", "chatgpt")):
                prov_norm = "openai"
            elif m_low.startswith("openrouter/"):
                prov_norm = "openrouter"
            elif m_low.startswith("deepseek") and ":" not in m_low:
                prov_norm = "deepseek"
            elif "llama-3.3-70b-versatile" in m_low or m_low.startswith("groq/"):
                prov_norm = "groq"
            elif prov_norm == "nvidia" or m_low.startswith(("nvidia/", "meta/llama-")) or "nemotron" in m_low:
                prov_norm = "nvidia"
            else:
                prov_norm = "ollama"

        info = catalog.resolve(model_name)

        if prov_norm == "gemini":
            if not info or info.provider != "gemini":
                info = ModelInfo(
                    name=model_name,
                    provider="gemini",
                    context_window=1_000_000,
                    max_output_tokens=65_536,
                    description=f"{model_name} (Google Gemini Cloud)",
                )
            info.provider = "gemini"
        elif prov_norm == "anthropic":
            if not info or info.provider != "anthropic":
                info = ModelInfo(
                    name=model_name,
                    provider="anthropic",
                    context_window=200_000,
                    max_output_tokens=16_384,
                    description=f"{model_name} (Anthropic Claude Cloud)",
                )
            info.provider = "anthropic"
        elif prov_norm in ("openai", "openai_compat"):
            if not info or info.provider != "openai_compat" or not info.api_base or "localhost" in info.api_base:
                info = ModelInfo(
                    name=model_name,
                    provider="openai_compat",
                    context_window=128_000,
                    max_output_tokens=16_384,
                    description=f"{model_name} (OpenAI Cloud)",
                    api_base="https://api.openai.com/v1",
                )
        elif prov_norm == "nvidia":
            if not info or "nvidia.com" not in (getattr(info, "api_base", "") or ""):
                info = ModelInfo(
                    name=model_name,
                    provider="openai_compat",
                    context_window=131_072,
                    max_output_tokens=8192,
                    description=f"{model_name} (NVIDIA NIM Cloud)",
                    api_base="https://integrate.api.nvidia.com/v1",
                )
        elif prov_norm == "groq":
            if not info or "groq.com" not in (getattr(info, "api_base", "") or ""):
                info = ModelInfo(
                    name=model_name,
                    provider="openai_compat",
                    context_window=128_000,
                    max_output_tokens=8192,
                    description=f"{model_name} (Groq Cloud)",
                    api_base="https://api.groq.com/openai/v1",
                )
        elif prov_norm == "deepseek":
            if not info or "deepseek.com" not in (getattr(info, "api_base", "") or ""):
                info = ModelInfo(
                    name=model_name,
                    provider="openai_compat",
                    context_window=64_000,
                    max_output_tokens=8192,
                    description=f"{model_name} (DeepSeek Cloud)",
                    api_base="https://api.deepseek.com/v1",
                )
        elif prov_norm == "openrouter":
            if not info or "openrouter.ai" not in (getattr(info, "api_base", "") or ""):
                info = ModelInfo(
                    name=model_name,
                    provider="openai_compat",
                    context_window=128_000,
                    max_output_tokens=16_384,
                    description=f"{model_name} (OpenRouter Cloud)",
                    api_base="https://openrouter.ai/api/v1",
                )
        elif not info:
            is_local = (prov_norm == "ollama") or (":" in model_name) or ("localhost" in getattr(info, "api_base", ""))
            info = ModelInfo(
                name=model_name,
                provider="openai_compat",
                context_window=8192 if is_local else 128_000,
                max_output_tokens=4096 if is_local else 8192,
                description=f"{model_name} (local via Ollama)" if is_local else f"{model_name} (OpenAI Cloud)",
                api_base="http://localhost:11434/v1" if is_local else "https://api.openai.com/v1",
            )

        api_base_env = None
        if info.provider == "anthropic":
            api_key_env = "ANTHROPIC_API_KEY"
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ValueError("Anthropic API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
        elif info.provider == "gemini":
            g_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            if not g_key:
                raise ValueError("Google Gemini API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
            api_key_env = "GEMINI_API_KEY" if os.environ.get("GEMINI_API_KEY") else "GOOGLE_API_KEY"
            if not os.environ.get("GOOGLE_API_KEY"):
                os.environ["GOOGLE_API_KEY"] = g_key
            if not os.environ.get("GEMINI_API_KEY"):
                os.environ["GEMINI_API_KEY"] = g_key
        else:  # openai_compat
            if prov_norm == "nvidia" or "nvidia.com" in (info.api_base or ""):
                api_base_env = "NVIDIA_API_BASE"
                api_key_env = "NVIDIA_API_KEY"
                nv_key = os.environ.get("NVIDIA_API_KEY") or os.environ.get("NVAPI_KEY")
                if not nv_key:
                    raise ValueError("NVIDIA API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
                if not os.environ.get("NVIDIA_API_KEY"):
                    os.environ["NVIDIA_API_KEY"] = nv_key
                os.environ["NVIDIA_API_BASE"] = info.api_base or "https://integrate.api.nvidia.com/v1"
            elif prov_norm == "groq" or "groq.com" in (info.api_base or ""):
                api_base_env = "GROQ_API_BASE"
                api_key_env = "GROQ_API_KEY"
                if not os.environ.get("GROQ_API_KEY"):
                    raise ValueError("Groq API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
                os.environ["GROQ_API_BASE"] = info.api_base or "https://api.groq.com/openai/v1"
            elif prov_norm == "deepseek" or "deepseek.com" in (info.api_base or ""):
                api_base_env = "DEEPSEEK_API_BASE"
                api_key_env = "DEEPSEEK_API_KEY"
                if not os.environ.get("DEEPSEEK_API_KEY"):
                    raise ValueError("DeepSeek API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
                os.environ["DEEPSEEK_API_BASE"] = info.api_base or "https://api.deepseek.com/v1"
            elif prov_norm == "openrouter" or "openrouter.ai" in (info.api_base or ""):
                api_base_env = "OPENROUTER_API_BASE"
                api_key_env = "OPENROUTER_API_KEY"
                if not os.environ.get("OPENROUTER_API_KEY"):
                    raise ValueError("OpenRouter API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
                os.environ["OPENROUTER_API_BASE"] = info.api_base or "https://openrouter.ai/api/v1"
            elif "localhost" in (info.api_base or "") or "127.0.0.1" in (info.api_base or "") or not info.api_base or prov_norm == "ollama":
                api_base_env = "OLLAMA_API_BASE"
                api_key_env = "OLLAMA_API_KEY"
                os.environ["OLLAMA_API_BASE"] = info.api_base or "http://localhost:11434/v1"
            elif "openai.com" in (info.api_base or "") or prov_norm in ("openai", "openai_compat"):
                api_base_env = "OPENAI_API_BASE"
                api_key_env = "OPENAI_API_KEY"
                if not os.environ.get("OPENAI_API_KEY"):
                    raise ValueError("OpenAI API key is not configured. Please save it in Doctor & Settings -> AI Engine Config.")
                os.environ["OPENAI_API_BASE"] = info.api_base
            else:
                api_base_env = f"HERMCLAW_API_BASE_{info.provider.upper()}"
                api_key_env = "OPENAI_API_KEY"
                os.environ[api_base_env] = info.api_base

        new_cfg = ModelConfig(
            provider=info.provider,
            model_name=info.name,
            api_base_env=api_base_env,
            api_key_env=api_key_env,
            context_window=info.context_window,
        )
        transport = build_transport(new_cfg)
        display_provider = "gemini" if info.provider == "gemini" else (
            "anthropic" if info.provider == "anthropic" else (
                prov_norm if prov_norm != "ollama" else "openai_compat"
            )
        )
        return info, new_cfg, transport, prov_norm, display_provider

    async def switch_model(self, model_name: str, provider: Optional[str] = None) -> dict[str, Any]:
        """Switch the active LLM model, reconfigure runtime transport, and persist brain.model."""
        runtime = await self.get_runtime()
        info, new_cfg, transport, _prov_norm, display_provider = self._build_model_transport(
            model_name, provider=provider
        )

        runtime.agent.transport = transport
        runtime.agent.model_config = new_cfg
        self._current_model = info.name
        self._current_provider = display_provider

        if self.config_path is not None and self.config_path.exists():
            try:
                from ruamel.yaml.comments import CommentedMap

                def _mutate_model(raw: Any) -> None:
                    brain = raw.get("brain")
                    if not isinstance(brain, dict):
                        brain = CommentedMap()
                        raw["brain"] = brain
                    existing_model = brain.get("model")
                    model_map = CommentedMap()
                    model_map["provider"] = new_cfg.provider
                    model_map["model_name"] = new_cfg.model_name
                    model_map["api_key_env"] = new_cfg.api_key_env
                    model_map["api_base_env"] = new_cfg.api_base_env
                    model_map["context_window"] = int(new_cfg.context_window)
                    if isinstance(existing_model, dict) and "fallbacks" in existing_model:
                        model_map["fallbacks"] = list(existing_model.get("fallbacks") or [])
                    else:
                        model_map["fallbacks"] = []
                    if hasattr(brain, "ca") and hasattr(brain.ca, "items"):
                        brain.ca.items.pop("model", None)
                    brain["model"] = model_map

                self._mutate_and_save_config(_mutate_model)
            except Exception as exc:
                logger.warning("dashboard.model_persist_failed", model=info.name, error=str(exc))

        logger.info("dashboard.model_switched", model=info.name, provider=self._current_provider)
        return {
            "success": True,
            "model_name": info.name,
            "provider": self._current_provider,
            "description": info.description,
            "context_window": info.context_window,
        }

    # ------------------------------------------------------------------
    # Overview & Telemetry
    # ------------------------------------------------------------------

    async def get_overview(self) -> dict[str, Any]:
        """Aggregate stats for the Command Center dashboard view."""
        config_res = load_config(self.config_path)
        config = config_res.config

        base_model_name = config.brain.model.model_name if config else "unknown"
        base_provider = config.brain.model.provider if config else "unknown"

        active_model = getattr(self, "_current_model", None) or base_model_name
        active_provider = getattr(self, "_current_provider", None) or base_provider

        # Check Ollama connection
        ollama_online, _ = await self.check_ollama()
        all_models = await self.get_available_models()

        # Session count
        session_count = 0
        try:
            runtime = await self.get_runtime()
            recent_sessions = await runtime.memory_store.a_get_recent_sessions(n=500)
            session_count = len(recent_sessions)
        except Exception:
            pass

        # Skills count
        skills_info = self.get_skills()
        auto_skills = [s for s in skills_info if s.get("auto_generated")]

        # Learning graph count
        graph_stats = self.get_learning_graph_stats()

        # Token & Cost Telemetry
        telemetry_summary: dict[str, Any] = {}
        try:
            telemetry_summary = await self.get_telemetry_summary(days=30)
        except Exception:
            pass

        # Tasks & Goals
        kanban_data = self.get_kanban_summary()
        goals_data = self.get_goals_summary()

        # Virtual Pet
        pet_data = self.get_pet()

        # System resources
        system_stats = self.get_system_metrics()

        return {
            "profile": self.profile,
            "profiles_available": self.pm.list_profiles(),
            "model": {
                "name": active_model,
                "provider": active_provider,
                "ollama_online": ollama_online,
                "available_models": all_models,
            },

            "stats": {
                "total_sessions": session_count,
                "total_skills": len(skills_info),
                "auto_skills": len(auto_skills),
                "total_concepts": graph_stats.get("total_concepts", 0),
                "total_relationships": graph_stats.get("total_relationships", 0),
                "active_goals": goals_data.get("active", 0),
                "completed_goals": goals_data.get("completed", 0),
                "total_tasks": kanban_data.get("total_tasks", 0),
                "todo_count": kanban_data.get("todos_pending", 0),
                "pet_level": pet_data.get("level", 1),
                "pet_mood": pet_data.get("mood", "happy"),
                "pet_stage": pet_data.get("stage", "egg"),
                "total_tokens": telemetry_summary.get("total_tokens", 0),
                "total_cost_usd": telemetry_summary.get("total_cost_usd", 0.0),
                "avg_latency_ms": telemetry_summary.get("avg_latency_ms", 0.0),
                "tool_cache_hit_rate": telemetry_summary.get("tool_cache_hit_rate", 0.0),
            },
            "system": system_stats,
            "uptime_seconds": round(time.time() - self._started_at, 1),
        }

    async def check_ollama(self) -> tuple[bool, list[str]]:
        """Check if local Ollama daemon is reachable and list models."""
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                res = await client.get("http://localhost:11434/api/tags")
                if res.status_code == 200:
                    data = res.json()
                    models = [m.get("name", "") for m in data.get("models", [])]
                    return True, models
        except Exception:
            pass
        return False, []

    async def get_telemetry_summary(self, days: int = 30) -> dict[str, Any]:
        """Aggregate token, cost, latency, and tool-cache telemetry from state.db."""
        from hermclaw.brain.memory.store import MemoryStore

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "memory_store", None) is not None:
            return await rt.memory_store.a_get_telemetry_summary(days=days)

        paths = self.pm.ensure_profile(self.profile)
        store = MemoryStore(paths.state_db)
        try:
            return await store.a_get_telemetry_summary(days=days)
        finally:
            store.close()

    def get_routing_status(self) -> dict[str, Any]:
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt.agent, "model_router", None) is not None:
            return rt.agent.model_router.summary()
        from hermclaw.brain.model_router import SmartModelRouter

        mode = getattr(self, "_routing_mode", None)
        return SmartModelRouter(mode=mode).summary()

    def set_routing_mode(self, mode: str) -> dict[str, Any]:
        from hermclaw.brain.model_router import SmartModelRouter

        # Validate eagerly before updating service/runtime state
        probe = SmartModelRouter(mode=mode)
        if mode.strip().lower() != probe.mode:
            probe.set_mode(mode)
        self._routing_mode = probe.mode
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt.agent, "model_router", None) is not None:
            rt.agent.model_router.set_mode(probe.mode)
            return rt.agent.model_router.summary()
        return probe.summary()

    def get_autostart_settings(self) -> dict[str, Any]:
        """Return OS login/boot auto-start configuration for Hermclaw."""
        from hermclaw.autostart import get_autostart_status

        return get_autostart_status()

    def set_autostart_settings(self, *, enabled: bool, mode: str = "dashboard") -> dict[str, Any]:
        """Enable or disable Hermclaw auto-start on OS login/boot."""
        from hermclaw.autostart import set_autostart_enabled

        info = set_autostart_enabled(
            enabled=bool(enabled),
            mode=mode,
            profile=self.profile,
            config_path=self.config_path,
        )
        logger.info("dashboard.autostart_updated", enabled=info["enabled"], mode=info.get("mode"))
        return info

    def get_websearch_settings(self) -> dict[str, Any]:
        """Return active Websearch Safety settings, fixed safe domains, and stats."""
        from hermclaw.security.web_policy import WebSearchPolicy

        res = load_config(self.config_path)
        if res.valid and res.config is not None:
            policy = WebSearchPolicy.from_config(res.config.tools)
        else:
            policy = WebSearchPolicy()

        rt = getattr(self, "_runtime", None)
        rt_policy = getattr(rt, "web_policy", None) if rt is not None else None
        if rt_policy is not None:
            policy.stats = dict(rt_policy.stats)
        return policy.to_dict()

    def save_websearch_settings(
        self,
        *,
        mode: str,
        allowed_domains: list[str] | str | None = None,
        blocked_domains: list[str] | str | None = None,
        enforce_on_fetch: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Validate, persist `tools.websearch` to hermclaw.yaml, and hot-update runtime."""
        import io
        from hermclaw.config import _yaml
        from hermclaw.security.web_policy import WEBSEARCH_MODES, normalize_domain_list

        clean_mode = str(mode or "").strip().lower()
        if clean_mode not in WEBSEARCH_MODES:
            raise ValueError(
                f"Invalid websearch mode '{mode}'. Choose one of: {', '.join(WEBSEARCH_MODES)}."
            )

        res = load_config(self.config_path)
        if not res.valid or res.config is None:
            raise ValueError(f"Current configuration is invalid: {'; '.join(res.errors)}")

        current_ws = res.config.tools.websearch
        new_allowed = (
            normalize_domain_list(allowed_domains)
            if allowed_domains is not None
            else list(current_ws.allowed_domains)
        )
        new_blocked = (
            normalize_domain_list(blocked_domains)
            if blocked_domains is not None
            else list(current_ws.blocked_domains)
        )
        new_enforce = (
            bool(enforce_on_fetch)
            if enforce_on_fetch is not None
            else bool(current_ws.enforce_on_fetch)
        )

        raw = _yaml.load(self.config_path.read_text(encoding="utf-8"))
        if raw is None:
            raw = {}
        tools_section = raw.get("tools")
        if tools_section is None:
            tools_section = {}
            raw["tools"] = tools_section
        tools_section["websearch"] = {
            "mode": clean_mode,
            "allowed_domains": new_allowed,
            "blocked_domains": new_blocked,
            "enforce_on_fetch": new_enforce,
        }

        buf = io.StringIO()
        _yaml.dump(raw, buf)
        yaml_text = buf.getvalue()
        HermclawConfig.model_validate(dict(raw))
        save_config_text(yaml_text, self.config_path)

        rt = getattr(self, "_runtime", None)
        rt_policy = getattr(rt, "web_policy", None) if rt is not None else None
        if rt_policy is not None:
            rt_policy.update(
                mode=clean_mode,
                allowed_domains=new_allowed,
                blocked_domains=new_blocked,
                enforce_on_fetch=new_enforce,
                network_enabled=res.config.tools.network_enabled,
            )

        return self.get_websearch_settings()

    def _apply_file_policy_live(self, mode: str, allowed_folders: Any) -> None:
        """Hot-update live runtime, ToolDispatcher, and fallback SENTINEL FileAccessPolicy."""
        from hermclaw.security.file_policy import FileAccessPolicy, normalize_folder_list

        clean_folders = normalize_folder_list(allowed_folders)
        rt = getattr(self, "_runtime", None)
        if rt is not None:
            rt_policy = getattr(rt, "file_policy", None)
            if rt_policy is not None:
                rt_policy.update(mode=mode, allowed_folders=clean_folders)
            else:
                rt_policy = FileAccessPolicy(mode=mode, allowed_folders=clean_folders)
                rt.file_policy = rt_policy
            if getattr(rt, "tool_dispatcher", None) is not None:
                rt.tool_dispatcher.file_policy = rt_policy
            elif getattr(rt, "sentinel", None) is not None:
                rt.sentinel.update_file_policy(rt_policy)

        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            fb_policy = getattr(getattr(fb, "permissions", None), "file_policy", None)
            if fb_policy is not None:
                fb_policy.update(mode=mode, allowed_folders=clean_folders)
                fb.bump_policy_epoch()
            else:
                fb.update_file_policy(FileAccessPolicy(mode=mode, allowed_folders=clean_folders))

    def get_file_access_settings(self) -> dict[str, Any]:
        """Return current File Access mode, allowed folders, shortcuts, and enforcement stats."""
        from hermclaw.security.file_policy import (
            FILE_ACCESS_MODE_INFO,
            default_folder_presets,
            normalize_folder_list,
        )

        res = load_config(self.config_path)
        cfg = res.config or HermclawConfig()
        rt = getattr(self, "_runtime", None)
        rt_policy = getattr(rt, "file_policy", None) if rt is not None else None
        fb = getattr(self, "_sentinel_fallback", None)
        fb_policy = getattr(getattr(fb, "permissions", None), "file_policy", None) if fb is not None else None
        active_policy = rt_policy or fb_policy
        workspace_dir = getattr(active_policy, "workspace_dir", None) if active_policy is not None else None

        fa_cfg = cfg.tools.file_access
        stats = dict(active_policy.stats) if active_policy is not None else {"paths_blocked": 0, "paths_allowed": 0}
        return {
            "mode": fa_cfg.mode,
            "allowed_folders": normalize_folder_list(fa_cfg.allowed_folders),
            "mode_info": FILE_ACCESS_MODE_INFO,
            "presets": default_folder_presets(workspace_dir),
            "stats": stats,
        }

    def save_file_access_settings(
        self,
        *,
        mode: str,
        allowed_folders: Any = None,
    ) -> dict[str, Any]:
        """Validate, persist `tools.file_access` to hermclaw.yaml, and hot-update runtime & SENTINEL."""
        import io
        from hermclaw.config import _yaml
        from hermclaw.security.file_policy import (
            FILE_ACCESS_MODES,
            FileAccessPolicy,
            normalize_folder_list,
        )

        clean_mode = str(mode or "").strip().lower()
        if clean_mode not in FILE_ACCESS_MODES:
            raise ValueError(f"Invalid file access mode '{mode}'. Choose one of: {', '.join(FILE_ACCESS_MODES)}.")

        res = load_config(self.config_path)
        if not res.valid or res.config is None:
            raise ValueError(f"Current configuration is invalid: {'; '.join(res.errors)}")

        new_folders = (
            normalize_folder_list(allowed_folders)
            if allowed_folders is not None
            else normalize_folder_list(res.config.tools.file_access.allowed_folders)
        )

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen_pre = get_or_create_sentinel(self, self._sentinel_hub)
            if sen_pre.reversible_engine is not None and self.config_path.exists():
                sen_pre.reversible_engine.record_config_or_file_snapshot(self.config_path, action_type="config_save")
        except Exception:
            pass

        raw = _yaml.load(self.config_path.read_text(encoding="utf-8"))
        if raw is None:
            raw = {}
        tools_section = raw.get("tools")
        if tools_section is None:
            tools_section = {}
            raw["tools"] = tools_section
        tools_section["file_access"] = {
            "mode": clean_mode,
            "allowed_folders": new_folders,
        }

        buf = io.StringIO()
        _yaml.dump(raw, buf)
        yaml_text = buf.getvalue()
        HermclawConfig.model_validate(dict(raw))
        save_config_text(yaml_text, self.config_path)
        self._apply_file_policy_live(mode=clean_mode, allowed_folders=new_folders)

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="set_file_access_settings",
                target_resource="tools.file_access",
                authorization_result="allow",
                risk_score=20,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={"mode": clean_mode, "allowed_count": len(new_folders)},
            )
        except Exception:
            pass

        return self.get_file_access_settings()

    def get_approval_mode(self) -> dict[str, Any]:
        """Return active and persisted tool approval mode (`manual`, `smart`, or `off`)."""
        res = load_config(self.config_path)
        cfg_mode = res.config.tools.approvals.mode if res.config else "smart"
        rt = getattr(self, "_runtime", None)
        live_mode = None
        if rt is not None and getattr(rt, "tool_dispatcher", None) is not None:
            gate = getattr(rt.tool_dispatcher, "_approval_gate", None)
            if gate is not None and getattr(gate, "config", None) is not None:
                live_mode = gate.config.mode
        active_mode = live_mode or cfg_mode
        return {
            "mode": active_mode,
            "enabled": active_mode != "off",
        }

    def set_approval_mode(self, mode: str) -> dict[str, Any]:
        """Validate, persist `tools.approvals.mode` to hermclaw.yaml, and hot-update runtime."""
        import io
        from hermclaw.config import _yaml

        clean_mode = str(mode or "").strip().lower()
        if clean_mode not in ("manual", "smart", "off"):
            raise ValueError(f"Invalid approval mode '{mode}'. Choose one of: manual, smart, off.")

        res = load_config(self.config_path)
        if not res.valid or res.config is None:
            raise ValueError(f"Current configuration is invalid: {'; '.join(res.errors)}")

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen_pre = get_or_create_sentinel(self, self._sentinel_hub)
            if sen_pre.reversible_engine is not None and self.config_path.exists():
                sen_pre.reversible_engine.record_config_or_file_snapshot(self.config_path, action_type="config_save")
        except Exception:
            pass

        raw = _yaml.load(self.config_path.read_text(encoding="utf-8"))
        if raw is None:
            raw = {}
        tools_section = raw.get("tools")
        if tools_section is None:
            tools_section = {}
            raw["tools"] = tools_section
        approvals_section = tools_section.get("approvals")
        if not isinstance(approvals_section, dict):
            approvals_section = {}
            tools_section["approvals"] = approvals_section
        approvals_section["mode"] = clean_mode

        buf = io.StringIO()
        _yaml.dump(raw, buf)
        yaml_text = buf.getvalue()
        HermclawConfig.model_validate(dict(raw))
        save_config_text(yaml_text, self.config_path)

        rt = getattr(self, "_runtime", None)
        if rt is not None:
            if getattr(rt, "tool_dispatcher", None) is not None:
                gate = getattr(rt.tool_dispatcher, "_approval_gate", None)
                if gate is not None and getattr(gate, "config", None) is not None:
                    gate.config.mode = clean_mode
            if getattr(rt, "sentinel", None) is not None:
                rt.sentinel.approval_gate_mode = clean_mode
                rt.sentinel.bump_policy_epoch()

        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            fb.approval_gate_mode = clean_mode
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="set_approval_mode",
                target_resource="tools.approvals.mode",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={"mode": clean_mode, "enabled": clean_mode != "off"},
            )
        except Exception:
            pass

        return {"mode": clean_mode, "enabled": clean_mode != "off"}

    def _mutate_and_save_config(self, mutator) -> HermclawConfig:
        """Snapshot config, apply YAML mutator preserving comments/blocks, validate, and save."""
        import io
        from ruamel.yaml.comments import CommentedMap
        from hermclaw.config import _yaml

        res = load_config(self.config_path)
        if not res.valid or res.config is None:
            raise ValueError(f"Current configuration is invalid: {'; '.join(res.errors)}")

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen_pre = get_or_create_sentinel(self, self._sentinel_hub)
            if sen_pre.reversible_engine is not None and self.config_path.exists():
                sen_pre.reversible_engine.record_config_or_file_snapshot(self.config_path, action_type="config_save")
        except Exception:
            pass

        raw = _yaml.load(self.config_path.read_text(encoding="utf-8"))
        if raw is None:
            raw = CommentedMap()
        mutator(raw)

        buf = io.StringIO()
        _yaml.dump(raw, buf)
        yaml_text = buf.getvalue()
        reparsed = dict(_yaml.load(yaml_text) or {})
        validated = HermclawConfig.model_validate(reparsed)
        save_config_text(yaml_text, self.config_path)
        return validated

    def get_protected_paths(self) -> list[str]:
        """Return personal locked folders/paths configured in sentinel.protected_paths."""
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            return list(rt.sentinel.permissions.protected_paths)
        res = load_config(self.config_path)
        if res.config is not None:
            return list(res.config.sentinel.protected_paths)
        return []

    def set_protected_paths(self, paths: list[str]) -> list[str]:
        """Persist custom personal locked folders/paths and hot-update active SENTINEL engines."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_p in paths:
            p_str = str(raw_p or "").strip()
            if not p_str:
                continue
            key = p_str.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(p_str)

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap, CommentedSeq

            sen_sec = raw.get("sentinel")
            if not isinstance(sen_sec, dict):
                sen_sec = CommentedMap()
                raw["sentinel"] = sen_sec
            if hasattr(sen_sec, "ca") and hasattr(sen_sec.ca, "items"):
                sen_sec.ca.items.pop("protected_paths", None)
            seq = CommentedSeq(cleaned)
            sen_sec["protected_paths"] = seq

        self._mutate_and_save_config(_mutate)

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            rt.sentinel.permissions.protected_paths = list(cleaned)
            rt.sentinel.bump_policy_epoch()
        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            fb.permissions.protected_paths = list(cleaned)
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="set_protected_paths",
                target_resource="sentinel.protected_paths",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={"protected_paths": cleaned},
            )
        except Exception:
            pass
        return cleaned

    def get_sandbox_network(self) -> dict[str, Any]:
        """Return Docker sandbox container network mode ('none' = internet off, 'bridge' = internet on)."""
        res = load_config(self.config_path)
        cfg_net = "none"
        backend = "local"
        if res.config is not None:
            cfg_net = (res.config.tools.docker_network or "none").strip().lower()
            backend = (res.config.tools.backend or "local").strip().lower()

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "tool_dispatcher", None) is not None:
            shell_tool = getattr(rt.tool_dispatcher, "_tools", {}).get("shell")
            if shell_tool is not None and getattr(shell_tool, "docker_network", None) is not None:
                cfg_net = str(shell_tool.docker_network).strip().lower() or "none"

        return {
            "network": cfg_net,
            "isolated": (cfg_net == "none"),
            "backend": backend,
            "docker_active": (backend == "docker"),
        }

    def set_sandbox_network(
        self,
        *,
        isolated: Optional[bool] = None,
        network: Optional[str] = None,
    ) -> dict[str, Any]:
        """Persist tools.docker_network ('none' or 'bridge') and hot-update live ShellTool."""
        if network is not None:
            target_net = str(network).strip().lower()
        elif isolated is not None:
            target_net = "none" if isolated else "bridge"
        else:
            raise ValueError("Provide either 'isolated' (bool) or 'network' ('none'|'bridge').")

        if target_net not in ("none", "bridge"):
            raise ValueError(f"Unsupported docker network '{target_net}'. Choose 'none' (internet OFF) or 'bridge' (internet ON).")

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            tools_sec = raw.get("tools")
            if not isinstance(tools_sec, dict):
                tools_sec = CommentedMap()
                raw["tools"] = tools_sec
            if hasattr(tools_sec, "ca") and hasattr(tools_sec.ca, "items"):
                tools_sec.ca.items.pop("docker_network", None)
            tools_sec["docker_network"] = target_net

        validated = self._mutate_and_save_config(_mutate)

        rt = getattr(self, "_runtime", None)
        if rt is not None:
            if getattr(rt, "config", None) is not None and getattr(rt.config, "tools", None) is not None:
                rt.config.tools.docker_network = target_net
            if getattr(rt, "tool_dispatcher", None) is not None:
                shell_tool = getattr(rt.tool_dispatcher, "_tools", {}).get("shell")
                if shell_tool is not None and hasattr(shell_tool, "docker_network"):
                    shell_tool.docker_network = target_net
            if getattr(rt, "sentinel", None) is not None:
                rt.sentinel.bump_policy_epoch()

        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="set_sandbox_network",
                target_resource="tools.docker_network",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={"docker_network": target_net, "isolated": target_net == "none"},
            )
        except Exception:
            pass

        return {
            "network": target_net,
            "isolated": (target_net == "none"),
            "backend": (validated.tools.backend or "local").strip().lower(),
            "docker_active": (validated.tools.backend or "local").strip().lower() == "docker",
        }

    async def _get_spend_snapshot(self) -> dict[str, Any]:
        """Read today's & monthly spend from state.db without leaking unclosed connections."""
        from hermclaw.brain.memory.store import MemoryStore

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "memory_store", None) is not None:
            return await rt.memory_store.a_get_spend_snapshot()

        paths = self.pm.ensure_profile(self.profile)
        store = MemoryStore(paths.state_db)
        try:
            return await store.a_get_spend_snapshot()
        finally:
            store.close()

    async def get_budget_status(self) -> dict[str, Any]:
        """Return live AI spending totals, budget limits, and recent alert history."""
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

        spend = await self._get_spend_snapshot()
        sen = get_or_create_sentinel(self, self._sentinel_hub)
        status = sen.budget_guard.evaluate_status(spend)
        status["recent_alerts"] = sen.budget_guard.get_recent_alerts(limit=20)
        return status

    def update_budget_settings(
        self,
        updates: dict[str, Any],
        *,
        fields_set: Optional[set[str]] = None,
    ) -> dict[str, Any]:
        """Validate, persist `sentinel.budget`, and hot-update active BudgetGuard instances."""
        from hermclaw.config import SentinelBudgetConfig

        res = load_config(self.config_path)
        current_cfg = res.config.sentinel.budget if res.config is not None else SentinelBudgetConfig()
        merged = current_cfg.model_dump()
        provided = fields_set if fields_set is not None else set(updates.keys())

        for key in (
            "daily_limit_usd",
            "monthly_limit_usd",
            "per_turn_warn_usd",
            "warn_at_percent",
            "pause_on_limit",
            "spike_multiplier",
        ):
            if key in provided:
                merged[key] = updates.get(key)

        try:
            validated_budget = SentinelBudgetConfig.model_validate(merged)
        except Exception as exc:
            raise ValueError(f"Invalid budget settings: {exc}") from exc

        clean_dict = validated_budget.model_dump()

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            sen_sec = raw.get("sentinel")
            if not isinstance(sen_sec, dict):
                sen_sec = CommentedMap()
                raw["sentinel"] = sen_sec
            if hasattr(sen_sec, "ca") and hasattr(sen_sec.ca, "items"):
                sen_sec.ca.items.pop("budget", None)
            budget_sec = sen_sec.get("budget")
            if not isinstance(budget_sec, dict):
                budget_sec = CommentedMap()
                sen_sec["budget"] = budget_sec
            for bk, bv in clean_dict.items():
                if hasattr(budget_sec, "ca") and hasattr(budget_sec.ca, "items"):
                    budget_sec.ca.items.pop(bk, None)
                budget_sec[bk] = bv

        self._mutate_and_save_config(_mutate)

        def _sync_guard(guard: Any) -> None:
            if guard is None:
                return
            clear = {
                k for k in ("daily_limit_usd", "monthly_limit_usd", "per_turn_warn_usd")
                if clean_dict.get(k) is None
            }
            guard.update_settings(
                daily_limit_usd=clean_dict["daily_limit_usd"],
                monthly_limit_usd=clean_dict["monthly_limit_usd"],
                per_turn_warn_usd=clean_dict["per_turn_warn_usd"],
                warn_at_percent=clean_dict["warn_at_percent"],
                pause_on_limit=clean_dict["pause_on_limit"],
                spike_multiplier=clean_dict["spike_multiplier"],
                clear_fields=clear,
            )

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            _sync_guard(getattr(rt.sentinel, "budget_guard", None))
            rt.sentinel.bump_policy_epoch()
        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            _sync_guard(getattr(fb, "budget_guard", None))
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="update_budget_settings",
                target_resource="sentinel.budget",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details=clean_dict,
            )
        except Exception:
            pass
        return clean_dict

    def get_thresholds(self) -> dict[str, int]:
        """Return live or configured behavioral sensitivity thresholds (low_risk..critical)."""
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            bd = getattr(rt.sentinel, "behavior_detector", None)
            if bd is not None:
                th = bd.thresholds
                return {
                    "low_risk": int(th.low_risk),
                    "suspicious": int(th.suspicious),
                    "high_risk": int(th.high_risk),
                    "critical": int(th.critical),
                }
        res = load_config(self.config_path)
        if res.config is not None:
            th = res.config.sentinel.thresholds
            return {
                "low_risk": int(th.low_risk),
                "suspicious": int(th.suspicious),
                "high_risk": int(th.high_risk),
                "critical": int(th.critical),
            }
        return {"low_risk": 20, "suspicious": 40, "high_risk": 60, "critical": 80}

    def update_thresholds(
        self,
        *,
        low_risk: int,
        suspicious: int,
        high_risk: int,
        critical: int,
    ) -> dict[str, int]:
        """Validate, persist `sentinel.thresholds`, and hot-update active BehavioralDeviationDetector."""
        from hermclaw.config import SentinelThresholdsConfig
        from hermclaw.sentinel.behavior import BehaviorThresholds

        vals = {
            "low_risk": int(low_risk),
            "suspicious": int(suspicious),
            "high_risk": int(high_risk),
            "critical": int(critical),
        }
        SentinelThresholdsConfig.model_validate(vals)
        if not (1 <= vals["low_risk"] < vals["suspicious"] < vals["high_risk"] < vals["critical"] <= 100):
            raise ValueError(
                "Thresholds must increase strictly in order: Low Risk < Suspicious < High Risk < Critical (1..100)."
            )

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            sen_sec = raw.get("sentinel")
            if not isinstance(sen_sec, dict):
                sen_sec = CommentedMap()
                raw["sentinel"] = sen_sec
            th_sec = sen_sec.get("thresholds")
            if not isinstance(th_sec, dict):
                th_sec = CommentedMap()
                sen_sec["thresholds"] = th_sec
            for tk, tv in vals.items():
                if hasattr(th_sec, "ca") and hasattr(th_sec.ca, "items"):
                    th_sec.ca.items.pop(tk, None)
                th_sec[tk] = tv

        self._mutate_and_save_config(_mutate)

        th_obj = BehaviorThresholds(**vals)
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            if rt.sentinel.behavior_detector is not None:
                rt.sentinel.behavior_detector.thresholds = th_obj
            rt.sentinel.bump_policy_epoch()
        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            if fb.behavior_detector is not None:
                fb.behavior_detector.thresholds = th_obj
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="update_thresholds",
                target_resource="sentinel.thresholds",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details=vals,
            )
        except Exception:
            pass
        return vals

    def _remove_env_keys(self, keys: list[str]) -> None:
        if not keys:
            return
        for k in keys:
            os.environ.pop(k, None)
        env_file = hermclaw_home() / ".env"
        if not env_file.exists():
            return
        try:
            drop = set(keys)
            kept: list[str] = []
            for line in env_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k, _, _ = stripped.partition("=")
                    if k.strip() in drop:
                        continue
                kept.append(line)
            env_file.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        except Exception:
            pass

    def get_alerts_settings(self) -> dict[str, Any]:
        """Return safe non-secret phone/chat alert configuration and channel readiness."""
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

        sen = get_or_create_sentinel(self, self._sentinel_hub)
        return sen.alert_notifier.get_status()

    def update_alerts_settings(
        self,
        updates: dict[str, Any],
        *,
        fields_set: Optional[set[str]] = None,
    ) -> dict[str, Any]:
        """Save alert preferences into hermclaw.yaml and credentials safely into ~/.hermclaw/.env."""
        from hermclaw.config import SentinelAlertsConfig
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
        from hermclaw.security.url_safety import UnsafeURLError, validate_url

        res = load_config(self.config_path)
        current_cfg = res.config.sentinel.alerts if res.config is not None else SentinelAlertsConfig()
        merged = current_cfg.model_dump()
        provided = fields_set if fields_set is not None else set(updates.keys())

        for key in (
            "enabled",
            "notify_on_block",
            "notify_on_emergency",
            "notify_on_budget",
            "notify_on_approval",
            "remote_control_enabled",
            "telegram_chat_id",
            "min_risk_score",
        ):
            if key in provided:
                val = updates.get(key)
                if key == "telegram_chat_id":
                    val = str(val).strip() if val is not None and str(val).strip() else None
                merged[key] = val

        try:
            validated = SentinelAlertsConfig.model_validate(merged)
        except Exception as exc:
            raise ValueError(f"Invalid alert settings: {exc}") from exc

        # Validate & persist secret credentials strictly in ~/.hermclaw/.env (never YAML)
        env_to_save: dict[str, str] = {}
        env_to_clear: list[str] = []

        secret_map = (
            ("telegram_bot_token", validated.telegram_bot_token_env, False),
            ("discord_webhook_url", validated.discord_webhook_url_env, True),
            ("slack_webhook_url", validated.slack_webhook_url_env, True),
            ("custom_webhook_url", validated.custom_webhook_url_env, True),
        )
        for field_key, env_var, is_url in secret_map:
            clear_key = f"clear_{field_key}"
            if updates.get(clear_key):
                env_to_clear.append(env_var)
                continue
            raw_secret = updates.get(field_key)
            if raw_secret is not None and str(raw_secret).strip():
                clean_secret = str(raw_secret).strip()
                if is_url:
                    if not clean_secret.lower().startswith("https://"):
                        raise ValueError(f"{field_key} must use HTTPS.")
                    try:
                        validate_url(clean_secret, allow_private=False)
                    except UnsafeURLError as exc:
                        raise ValueError(str(exc)) from exc
                env_to_save[env_var] = clean_secret

        self._remove_env_keys(env_to_clear)
        if env_to_save:
            ok_env, msg_env = self.save_api_keys(env_to_save)
            if not ok_env:
                raise ValueError(msg_env)

        clean_dict = validated.model_dump()

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            sen_sec = raw.get("sentinel")
            if not isinstance(sen_sec, dict):
                sen_sec = CommentedMap()
                raw["sentinel"] = sen_sec
            if hasattr(sen_sec, "ca") and hasattr(sen_sec.ca, "items"):
                sen_sec.ca.items.pop("alerts", None)
            alerts_sec = sen_sec.get("alerts")
            if not isinstance(alerts_sec, dict):
                alerts_sec = CommentedMap()
                sen_sec["alerts"] = alerts_sec
            for ak in (
                "enabled",
                "notify_on_block",
                "notify_on_emergency",
                "notify_on_budget",
                "notify_on_approval",
                "remote_control_enabled",
                "telegram_chat_id",
                "min_risk_score",
            ):
                if hasattr(alerts_sec, "ca") and hasattr(alerts_sec.ca, "items"):
                    alerts_sec.ca.items.pop(ak, None)
                alerts_sec[ak] = clean_dict[ak]

        self._mutate_and_save_config(_mutate)

        sync_kwargs = {
            k: clean_dict[k]
            for k in (
                "enabled",
                "notify_on_block",
                "notify_on_emergency",
                "notify_on_budget",
                "notify_on_approval",
                "remote_control_enabled",
                "telegram_chat_id",
                "min_risk_score",
            )
        }
        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "sentinel", None) is not None:
            if getattr(rt.sentinel, "alert_notifier", None) is not None:
                rt.sentinel.alert_notifier.update_settings(**sync_kwargs)
            rt.sentinel.bump_policy_epoch()
        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            if getattr(fb, "alert_notifier", None) is not None:
                fb.alert_notifier.update_settings(**sync_kwargs)
            fb.bump_policy_epoch()

        sen = get_or_create_sentinel(self, self._sentinel_hub)
        try:
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="update_alerts_settings",
                target_resource="sentinel.alerts",
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_config",
                execution_outcome="success",
                details={k: v for k, v in sync_kwargs.items() if k != "telegram_chat_id"},
            )
        except Exception:
            pass
        return sen.alert_notifier.get_status()

    @staticmethod
    def _safety_preset_definitions() -> list[dict[str, Any]]:
        return [
            {
                "id": "strict",
                "name": "Strict Shield",
                "badge": "STRICT",
                "summary": "Asks before modifying files or running commands, and only visits trusted websites.",
                "approvals_mode": "manual",
                "websearch_mode": "safe",
                "thresholds": {"low_risk": 15, "suspicious": 30, "high_risk": 50, "critical": 70},
            },
            {
                "id": "coding",
                "name": "Coding Mode",
                "badge": "RECOMMENDED",
                "summary": "Works smoothly inside your workspace while blocking secrets, personal folders, and risky surprises.",
                "approvals_mode": "smart",
                "websearch_mode": "on",
                "thresholds": {"low_risk": 20, "suspicious": 40, "high_risk": 60, "critical": 80},
            },
            {
                "id": "safe_research",
                "name": "Safe Research",
                "badge": "SAFE WEB",
                "summary": "Searches trusted documentation sites only and watches closely for webpage prompt-injection tricks.",
                "approvals_mode": "smart",
                "websearch_mode": "safe",
                "thresholds": {"low_risk": 20, "suspicious": 40, "high_risk": 60, "critical": 75},
            },
            {
                "id": "relaxed",
                "name": "Fast / Minimal Prompts",
                "badge": "FAST",
                "summary": "Skips normal pop-up confirmations for speed while keeping core blocks against secrets and attacks.",
                "approvals_mode": "off",
                "websearch_mode": "on",
                "thresholds": {"low_risk": 25, "suspicious": 50, "high_risk": 65, "critical": 85},
            },
        ]

    def get_safety_presets(self) -> dict[str, Any]:
        """Return safety presets plus which preset matches the active config (or 'custom')."""
        res = load_config(self.config_path)
        presets = self._safety_preset_definitions()
        active_id = "custom"
        if res.config is not None:
            ap_mode = self.get_approval_mode()["mode"]
            ws_mode = res.config.tools.websearch.mode
            th = res.config.sentinel.thresholds
            for p in presets:
                pth = p["thresholds"]
                if (
                    p["approvals_mode"] == ap_mode
                    and p["websearch_mode"] == ws_mode
                    and th.low_risk == pth["low_risk"]
                    and th.suspicious == pth["suspicious"]
                    and th.high_risk == pth["high_risk"]
                    and th.critical == pth["critical"]
                ):
                    active_id = p["id"]
                    break
        return {"active_preset": active_id, "presets": presets}

    def apply_safety_preset(self, preset_id: str) -> dict[str, Any]:
        """Apply a 1-click safety profile across config and live runtime engines."""
        from hermclaw.sentinel.behavior import BehaviorThresholds

        presets = {p["id"]: p for p in self._safety_preset_definitions()}
        clean_id = str(preset_id or "").strip().lower()
        preset = presets.get(clean_id)
        if preset is None:
            raise ValueError(f"Unknown safety preset '{preset_id}'. Choose one of: {', '.join(presets.keys())}.")

        def _mutate(raw: Any) -> None:
            from ruamel.yaml.comments import CommentedMap

            tools_sec = raw.get("tools")
            if not isinstance(tools_sec, dict):
                tools_sec = CommentedMap()
                raw["tools"] = tools_sec
            ap_sec = tools_sec.get("approvals")
            if not isinstance(ap_sec, dict):
                ap_sec = CommentedMap()
                tools_sec["approvals"] = ap_sec
            ap_sec["mode"] = preset["approvals_mode"]

            ws_sec = tools_sec.get("websearch")
            if not isinstance(ws_sec, dict):
                ws_sec = CommentedMap()
                tools_sec["websearch"] = ws_sec
            ws_sec["mode"] = preset["websearch_mode"]

            sen_sec = raw.get("sentinel")
            if not isinstance(sen_sec, dict):
                sen_sec = CommentedMap()
                raw["sentinel"] = sen_sec
            th_sec = sen_sec.get("thresholds")
            if not isinstance(th_sec, dict):
                th_sec = CommentedMap()
                sen_sec["thresholds"] = th_sec
            for tk, tv in preset["thresholds"].items():
                th_sec[tk] = tv

        validated = self._mutate_and_save_config(_mutate)

        th = BehaviorThresholds(**preset["thresholds"])
        rt = getattr(self, "_runtime", None)
        if rt is not None:
            if getattr(rt, "tool_dispatcher", None) is not None:
                gate = getattr(rt.tool_dispatcher, "_approval_gate", None)
                if gate is not None and getattr(gate, "config", None) is not None:
                    gate.config.mode = preset["approvals_mode"]
            if getattr(rt, "web_policy", None) is not None:
                rt.web_policy.update(mode=preset["websearch_mode"], network_enabled=validated.tools.network_enabled)
            if getattr(rt, "sentinel", None) is not None:
                rt.sentinel.approval_gate_mode = preset["approvals_mode"]
                if rt.sentinel.behavior_detector is not None:
                    rt.sentinel.behavior_detector.thresholds = th
                rt.sentinel.bump_policy_epoch()

        fb = getattr(self, "_sentinel_fallback", None)
        if fb is not None:
            fb.approval_gate_mode = preset["approvals_mode"]
            if fb.behavior_detector is not None:
                fb.behavior_detector.thresholds = th
            fb.bump_policy_epoch()

        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            sen.store.append_audit_event(
                profile=self.profile,
                agent_id="system",
                principal_id="dashboard-operator",
                requested_action="apply_safety_preset",
                target_resource=clean_id,
                authorization_result="allow",
                risk_score=15,
                risk_level="low",
                policy_applied="operator_preset",
                execution_outcome="success",
                details=preset,
            )
        except Exception:
            pass

        return {"active_preset": clean_id, "preset": preset}

    def test_websearch_url(
        self,
        url_or_domain: str,
        *,
        mode: Optional[str] = None,
        allowed_domains: list[str] | str | None = None,
        blocked_domains: list[str] | str | None = None,
        enforce_on_fetch: Optional[bool] = None,
        for_fetch: bool = False,
    ) -> dict[str, Any]:
        """Simulate whether a URL or domain is permitted under a websearch policy."""
        from hermclaw.security.web_policy import WebSearchPolicy

        res = load_config(self.config_path)
        policy = (
            WebSearchPolicy.from_config(res.config.tools)
            if res.valid and res.config is not None
            else WebSearchPolicy()
        )
        if mode is not None or allowed_domains is not None or blocked_domains is not None or enforce_on_fetch is not None:
            policy.update(
                mode=mode,
                allowed_domains=allowed_domains,
                blocked_domains=blocked_domains,
                enforce_on_fetch=enforce_on_fetch,
            )

        raw = (url_or_domain or "").strip()
        target = raw if "://" in raw else f"https://{raw}"
        decision = policy.is_url_allowed(
            target, for_fetch=for_fetch, allow_local_preview=False, check_ssrf=False, record_stats=False
        )
        return {
            "url": target,
            "host": decision.host,
            "allowed": decision.allowed,
            "mode": decision.mode,
            "matched_rule": decision.matched_rule,
            "reason": decision.reason,
        }

    def test_file_access_path(
        self,
        path: str,
        *,
        mode: Optional[str] = None,
        allowed_folders: Any = None,
    ) -> dict[str, Any]:
        """Dry-run whether *path* is accessible under current or candidate File Access settings."""
        from hermclaw.security.file_policy import FILE_ACCESS_MODES, FileAccessPolicy, normalize_folder_list
        from hermclaw.sentinel.permissions import is_protected_path

        target = str(path or "").strip()
        if not target:
            raise ValueError("Path to test is required.")

        current = self.get_file_access_settings()
        eff_mode = (mode or current["mode"] or "all").strip().lower()
        if eff_mode not in FILE_ACCESS_MODES:
            raise ValueError(f"Invalid file access mode '{eff_mode}'.")

        eff_allowed = (
            normalize_folder_list(allowed_folders)
            if allowed_folders is not None
            else list(current.get("allowed_folders") or [])
        )

        rt = getattr(self, "_runtime", None)
        rt_policy = getattr(rt, "file_policy", None) if rt is not None else None
        workspace_dir = getattr(rt_policy, "workspace_dir", None) if rt_policy is not None else None

        extra_prot: list[str] = []
        try:
            from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

            sen = get_or_create_sentinel(self, self._sentinel_hub)
            extra_prot = list(sen.permissions.protected_paths)
        except Exception:
            res = load_config(self.config_path)
            if res.config is not None:
                extra_prot = list(res.config.sentinel.protected_paths)

        protected, prot_reason = is_protected_path(target, extra_protected=extra_prot)
        if protected:
            return {
                "path": target,
                "allowed": False,
                "mode": eff_mode,
                "matched_folder": None,
                "protected": True,
                "reason": prot_reason,
            }

        tester = FileAccessPolicy(
            mode=eff_mode,
            allowed_folders=eff_allowed,
            workspace_dir=workspace_dir,
        )
        decision = tester.check_path(target, record_stats=False)
        return {
            "path": target,
            "allowed": decision.allowed,
            "mode": decision.mode,
            "matched_folder": decision.matched_folder,
            "protected": False,
            "reason": decision.reason,
        }

    def get_system_metrics(self) -> dict[str, Any]:
        """Live CPU, RAM, GPU, Disk, and host details."""
        from hermclaw.tools.system_info import query_gpu_metrics

        cpu_percent = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(str(Path.home()))
        gpu = query_gpu_metrics()

        return {
            "cpu_percent": cpu_percent,
            "ram_percent": mem.percent,
            "ram_used_mb": round(mem.used / (1024 * 1024), 1),
            "ram_total_mb": round(mem.total / (1024 * 1024), 1),
            "disk_percent": disk.percent,
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "cpu_count": psutil.cpu_count(logical=True),
            **gpu,
        }

    # ------------------------------------------------------------------
    # Chat & Session Management
    # ------------------------------------------------------------------

    async def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent chat sessions."""
        runtime = await self.get_runtime()
        sessions = await runtime.memory_store.a_get_recent_sessions(n=limit)
        results = []
        for s in sessions:
            results.append({
                "id": s.id,
                "title": s.title or f"Session {s.id[:8]}",
                "channel": getattr(s, "channel", "web-dashboard"),
                "started_at": str(s.started_at)[:19] if s.started_at else "",
                "total_tokens": getattr(s, "total_tokens", 0) or 0,
            })
        return results

    def _serialize_media_entries(self, raw_paths: Any, *, max_items: int = 6) -> list[dict[str, Any]]:
        """Turn local screenshot/image paths into safe signed Dashboard preview descriptors."""
        from hermclaw.tools.media_utils import resolve_safe_media_file

        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw_p in raw_paths or []:
            resolved = resolve_safe_media_file(raw_p, allow_svg=True)
            if resolved is None:
                continue
            key = str(resolved).lower() if os.name == "nt" else str(resolved)
            if key in seen:
                continue
            entry = self._make_artifact_entry(resolved, source_label="Chat Media")
            if entry is None:
                continue
            seen.add(key)
            entries.append(entry)
            if len(entries) >= max_items:
                break
        return entries

    async def get_session_messages(self, session_id: str) -> list[dict[str, Any]]:
        """Get UI-ready messages for a session, folding tool calls & image previews onto turns."""
        from hermclaw.tools.media_utils import SCREENSHOT_INTENT_RE, extract_image_paths_from_text

        runtime = await self.get_runtime()
        messages = await runtime.memory_store.a_get_session_messages(session_id, include_compressed_away=True)
        results: list[dict[str, Any]] = []

        last_user_prompt = ""
        pending_tool_calls: list[dict[str, Any]] = []
        pending_media_paths: list[str] = []
        pending_passive_paths: list[str] = []

        def _tc_to_dict(tc: Any) -> dict[str, Any]:
            if hasattr(tc, "name"):
                return {
                    "id": getattr(tc, "id", ""),
                    "name": tc.name,
                    "arguments": getattr(tc, "arguments", {}) or {},
                    "output": getattr(tc, "output", "") or "",
                }
            if isinstance(tc, dict):
                return {
                    "id": tc.get("id", ""),
                    "name": tc.get("name", ""),
                    "arguments": tc.get("arguments", {}) or {},
                    "output": tc.get("output", "") or "",
                }
            return {"id": "", "name": "", "arguments": {}, "output": ""}

        def _flush_pending(anchor_msg: Any = None) -> None:
            nonlocal pending_tool_calls, pending_media_paths, pending_passive_paths
            if not pending_tool_calls and not pending_media_paths and not pending_passive_paths:
                return
            combined_paths = list(pending_media_paths)
            extra_txt = str(getattr(anchor_msg, "content", "") or "")
            combined_paths.extend(extract_image_paths_from_text(extra_txt))
            if not combined_paths and pending_passive_paths and SCREENSHOT_INTENT_RE.search(last_user_prompt):
                combined_paths.extend(pending_passive_paths)
            media_entries = self._serialize_media_entries(combined_paths)
            results.append({
                "id": getattr(anchor_msg, "id", None),
                "role": "assistant",
                "content": extra_txt,
                "created_at": str(getattr(anchor_msg, "created_at", "") or "")[:19],
                "tool_calls": [
                    {"name": t["name"], "arguments": t["arguments"], "output": t["output"]}
                    for t in pending_tool_calls
                ],
                "media": media_entries,
                "tokens": getattr(anchor_msg, "tokens", 0) or 0,
            })
            pending_tool_calls = []
            pending_media_paths = []
            pending_passive_paths = []

        for m in messages:
            if m.role == "user":
                if pending_tool_calls or pending_media_paths or pending_passive_paths:
                    _flush_pending()
                last_user_prompt = m.content or ""
                user_media = self._serialize_media_entries(extract_image_paths_from_text(last_user_prompt))
                results.append({
                    "id": m.id,
                    "role": "user",
                    "content": m.content,
                    "created_at": str(m.created_at)[:19] if m.created_at else "",
                    "tool_calls": [],
                    "media": user_media,
                    "tokens": getattr(m, "tokens", 0) or 0,
                })
                continue

            if m.role == "tool":
                # Parse tool_result blocks so outputs and screenshot/image paths attach cleanly
                try:
                    blocks = json.loads(m.content or "[]")
                except (json.JSONDecodeError, TypeError):
                    blocks = []
                if isinstance(blocks, list):
                    for blk in blocks:
                        if not isinstance(blk, dict):
                            continue
                        tuid = str(blk.get("tool_use_id") or "")
                        blk_txt = str(blk.get("content") or "")
                        is_err = bool(blk.get("is_error"))
                        matched_tc = next((t for t in pending_tool_calls if tuid and t.get("id") == tuid), None)
                        if matched_tc is not None and not matched_tc.get("output"):
                            matched_tc["output"] = blk_txt[:1000]
                        if not is_err and blk_txt:
                            is_passive_call = bool(
                                matched_tc is not None
                                and matched_tc.get("name") == "computer"
                                and isinstance(matched_tc.get("arguments"), dict)
                                and matched_tc["arguments"].get("action") == "see_screen"
                            )
                            found_paths = extract_image_paths_from_text(blk_txt)
                            if is_passive_call:
                                pending_passive_paths.extend(found_paths)
                            else:
                                pending_media_paths.extend(found_paths)
                continue

            # role == "assistant"
            row_tcs = [_tc_to_dict(tc) for tc in (m.tool_calls or [])]
            has_text = bool((m.content or "").strip())
            if row_tcs and not has_text:
                pending_tool_calls.extend(row_tcs)
                continue

            if row_tcs:
                pending_tool_calls.extend(row_tcs)
            if has_text or pending_tool_calls or pending_media_paths or pending_passive_paths:
                _flush_pending(anchor_msg=m)
            else:
                results.append({
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": str(m.created_at)[:19] if m.created_at else "",
                    "tool_calls": [],
                    "media": [],
                    "tokens": getattr(m, "tokens", 0) or 0,
                })

        if pending_tool_calls or pending_media_paths or pending_passive_paths:
            _flush_pending()
        return results

    async def create_session(self, title: Optional[str] = None) -> str:
        """Create a new session and return its ID."""
        runtime = await self.get_runtime()
        config_res = load_config(self.config_path)
        model_name = config_res.config.brain.model.model_name if config_res.config else "default"
        return await runtime.memory_store.a_create_session(
            channel="web-dashboard",
            model=model_name,
            title=title,
        )

    def _build_turn_payload(self, session_id: str, turn_result: Any, elapsed: float) -> dict[str, Any]:
        from hermclaw.tools.media_utils import collect_turn_media_paths

        tools_executed = []
        records = list(getattr(turn_result, "tool_calls_made", []) or [])
        for tc_rec in records:
            res = getattr(tc_rec, "result", None)
            out_text = ""
            res_meta = {}
            if res is not None:
                out_text = res.output if getattr(res, "ok", True) else (res.error or res.output or "")
                res_meta = getattr(res, "metadata", None) or {}
            tools_executed.append({
                "name": getattr(tc_rec, "name", "tool"),
                "arguments": getattr(tc_rec, "arguments", {}) or {},
                "output": str(out_text)[:1000],
                "ok": bool(getattr(res, "ok", True)) if res is not None else True,
                "cached": bool(res_meta.get("cache_hit", False)),
            })

        turn_media = list(getattr(turn_result, "media_paths", None) or [])
        if not turn_media:
            turn_media = collect_turn_media_paths(
                tool_records=records,
                texts=[str(getattr(turn_result, "text", "") or "")],
            )
        media_entries = self._serialize_media_entries(turn_media)

        return {
            "text": turn_result.text,
            "session_id": session_id,
            "elapsed_seconds": elapsed,
            "input_tokens": turn_result.usage.input_tokens if turn_result.usage else 0,
            "output_tokens": turn_result.usage.output_tokens if turn_result.usage else 0,
            "cost_usd": round(float(getattr(turn_result, "cost_usd", 0.0) or 0.0), 6),
            "latency_ms": round(float(getattr(turn_result, "latency_ms", 0.0) or 0.0), 1),
            "routed_tier": getattr(turn_result, "routed_tier", None),
            "tools_executed": tools_executed,
            "media": media_entries,
        }

    def _format_turn_error(self, err_msg: str) -> str:
        active_m = getattr(self, "_current_model", "model")
        active_p = getattr(self, "_current_provider", "provider")
        help_tip = ""
        if "gemini" in str(active_m).lower() or "gemini" in str(active_p).lower():
            if "404" in err_msg or "not found" in err_msg.lower():
                help_tip = "\n\n💡 *Tip: If this model is experiencing issues, try `gemini-3.8-flash`, `gemini-3.5-flash`, or `gemini-2.5-pro` in Doctor & Settings -> AI Engine Config.*"
            elif "503" in err_msg or "demand" in err_msg.lower():
                help_tip = "\n\n💡 *Tip: Google Gemini API reported temporary high demand (503). Retrying shortly or switching to `gemini-3.8-flash` / `gemini-3.5-flash` may help.*"
            elif "API key" in err_msg or "400" in err_msg or "403" in err_msg:
                help_tip = "\n\n💡 *Tip: Please verify your Google Gemini API key in Doctor & Settings -> AI Engine Config.*"
        return f"⚠️ **Agent Error:** {err_msg}{help_tip}"

    def _build_dashboard_execution_context(self, session_id: str) -> Any:
        from hermclaw.sentinel.models import ExecutionContext, TrustLevel

        return ExecutionContext(
            principal_id="owner:local",
            agent_id="primary",
            profile=self.profile,
            session_id=session_id,
            task_id=f"dash_{session_id[:8]}_{uuid.uuid4().hex[:8]}",
            channel="web-dashboard",
            source_trust=TrustLevel.USER_AUTHORIZED,
            interactive_approver=True,
            surface="dashboard",
        )

    async def send_message(
        self,
        session_id: str,
        message: str,
        model: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run an agent turn on a session and capture response and tool calls."""
        if model and model.strip():
            await self.switch_model(model.strip(), provider=provider)
        runtime = await self.get_runtime()

        start_time = time.time()
        try:
            import inspect
            from hermclaw.sentinel.models import use_execution_context

            dash_ctx = self._build_dashboard_execution_context(session_id)
            run_kwargs: dict[str, Any] = {}
            if "execution_context" in inspect.signature(runtime.agent.run_turn).parameters:
                run_kwargs["execution_context"] = dash_ctx
            with use_execution_context(dash_ctx):
                turn_result = await runtime.agent.run_turn(session_id, message, **run_kwargs)
            elapsed = round(time.time() - start_time, 2)
            return self._build_turn_payload(session_id, turn_result, elapsed)
        except Exception as exc:
            elapsed = round(time.time() - start_time, 2)
            err_msg = str(exc)
            logger.error("agent.turn_failed", error=err_msg, session_id=session_id)
            formatted_text = self._format_turn_error(err_msg)
            try:
                await runtime.memory_store.a_add_message(session_id, "assistant", formatted_text)
            except Exception:
                pass
            return {
                "text": formatted_text,
                "session_id": session_id,
                "elapsed_seconds": elapsed,
                "input_tokens": 0,
                "output_tokens": 0,
                "tools_executed": [],
                "error": err_msg,
            }

    async def stream_message(
        self,
        session_id: str,
        message: str,
        model: Optional[str] = None,
        provider: Optional[str] = None,
    ):
        """Run an agent turn with incremental SSE chunk emission."""
        if model and model.strip():
            await self.switch_model(model.strip(), provider=provider)
        runtime = await self.get_runtime()

        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        emitted_chunks = False
        transport = runtime.agent.transport
        has_hook = hasattr(transport, "on_stream_chunk")
        prev_cb = getattr(transport, "on_stream_chunk", None) if has_hook else None
        has_tool_hook = hasattr(runtime.agent, "on_tool_event")
        prev_tool_cb = getattr(runtime.agent, "on_tool_event", None) if has_tool_hook else None
        loop = asyncio.get_running_loop()

        def _enqueue_sse(payload_obj: dict[str, Any]) -> None:
            frame = f"data: {json.dumps(payload_obj, default=str)}\n\n"
            try:
                if asyncio.get_running_loop() is loop:
                    queue.put_nowait(frame)
                    return
            except RuntimeError:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, frame)

        def _on_chunk(chunk: str) -> None:
            nonlocal emitted_chunks
            if not chunk:
                return
            emitted_chunks = True
            _enqueue_sse({"type": "chunk", "content": chunk})

        def _on_tool_event(ev: dict[str, Any]) -> None:
            if not isinstance(ev, dict):
                return
            _enqueue_sse(ev)

        async def _runner() -> None:
            start_time = time.time()
            try:
                async with self._turn_lock:
                    if has_hook:
                        transport.on_stream_chunk = _on_chunk
                    if has_tool_hook:
                        runtime.agent.on_tool_event = _on_tool_event
                    try:
                        import inspect
                        from hermclaw.sentinel.models import use_execution_context

                        dash_ctx = self._build_dashboard_execution_context(session_id)
                        run_kwargs: dict[str, Any] = {"stream": True}
                        if "execution_context" in inspect.signature(runtime.agent.run_turn).parameters:
                            run_kwargs["execution_context"] = dash_ctx
                        with use_execution_context(dash_ctx):
                            turn_result = await runtime.agent.run_turn(session_id, message, **run_kwargs)
                    finally:
                        if has_hook:
                            transport.on_stream_chunk = prev_cb
                        if has_tool_hook:
                            runtime.agent.on_tool_event = prev_tool_cb
                await asyncio.sleep(0)  # Flush any cross-thread call_soon_threadsafe events
                elapsed = round(time.time() - start_time, 2)
                data = self._build_turn_payload(session_id, turn_result, elapsed)
                if not emitted_chunks and data["text"]:
                    await queue.put(f"data: {json.dumps({'type': 'chunk', 'content': data['text']})}\n\n")
                await queue.put(f"data: {json.dumps({'type': 'done', 'data': data})}\n\n")
            except Exception as exc:
                elapsed = round(time.time() - start_time, 2)
                err_msg = str(exc)
                logger.error("agent.stream_turn_failed", error=err_msg, session_id=session_id)
                formatted_text = self._format_turn_error(err_msg)
                try:
                    await runtime.memory_store.a_add_message(session_id, "assistant", formatted_text)
                except Exception:
                    pass
                err_payload = {
                    "text": formatted_text,
                    "session_id": session_id,
                    "elapsed_seconds": elapsed,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "tools_executed": [],
                    "error": err_msg,
                }
                await queue.put(f"data: {json.dumps({'type': 'done', 'data': err_payload})}\n\n")
            finally:
                if has_hook:
                    transport.on_stream_chunk = prev_cb
                if has_tool_hook:
                    runtime.agent.on_tool_event = prev_tool_cb
                await queue.put(None)

        task = asyncio.create_task(_runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    async def delete_session(self, session_id: str) -> bool:
        """Delete a session from state.db."""
        from hermclaw.brain.memory.store import MemoryStore

        rt = getattr(self, "_runtime", None)
        if rt is not None and getattr(rt, "memory_store", None) is not None:
            return await rt.memory_store.a_delete_session(session_id)

        paths = self.pm.ensure_profile(self.profile)
        store = MemoryStore(paths.state_db)
        try:
            return await store.a_delete_session(session_id)
        except Exception as exc:
            logger.error("session.delete_error", error=str(exc))
            return False
        finally:
            store.close()

