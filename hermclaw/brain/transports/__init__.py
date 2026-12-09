"""Transport factory: turns a validated ModelConfig into a live
ProviderTransport, resolving its *_env secret references at the point of
use (never eagerly, never persisted) -- see hermclaw/security/secrets.py.
"""

from __future__ import annotations

from hermclaw.brain.transports.base import ProviderTransport, TransportError
from hermclaw.security.secrets import resolve_env_ref

__all__ = ["ProviderTransport", "TransportError", "build_transport", "MissingCredentialsError"]

_DEFAULT_OPENAI_COMPAT_BASES: dict[str, str] = {
    "OPENROUTER_API_BASE": "https://openrouter.ai/api/v1",
    "NVIDIA_API_BASE": "https://integrate.api.nvidia.com/v1",
    "GROQ_API_BASE": "https://api.groq.com/openai/v1",
    "DEEPSEEK_API_BASE": "https://api.deepseek.com/v1",
    "OPENAI_API_BASE": "https://api.openai.com/v1",
}


class MissingCredentialsError(Exception):
    """Raised with an actionable message, never a bare stack trace --
    surfaced by the CLI as a clean error (see C.2.9's acceptance)."""


def build_transport(model_config) -> ProviderTransport:  # ModelConfig, kept untyped to avoid a config.py<->transports import cycle
    provider = model_config.provider

    if provider == "anthropic":
        api_key = resolve_env_ref(model_config.api_key_env)
        if not api_key:
            raise MissingCredentialsError(
                f"No API key found for provider 'anthropic'. "
                f"Set the {model_config.api_key_env} environment variable "
                f"(see brain.model.api_key_env in your config)."
            )
        from hermclaw.brain.transports.anthropic import AnthropicTransport

        api_base = resolve_env_ref(model_config.api_base_env) if model_config.api_base_env else None
        return AnthropicTransport(api_key=api_key, model_name=model_config.model_name, api_base=api_base)

    if provider == "openai_compat":
        api_key = resolve_env_ref(model_config.api_key_env)
        api_base = resolve_env_ref(model_config.api_base_env) if model_config.api_base_env else None
        if not api_base and model_config.api_base_env:
            api_base = _DEFAULT_OPENAI_COMPAT_BASES.get(model_config.api_base_env.strip().upper())
        if not api_base:
            # Default to local Ollama if no api_base is configured
            api_base = "http://localhost:11434/v1"
        from hermclaw.brain.transports.openai_compat import ChatCompletionsTransport

        is_cloud = "localhost" not in api_base and "127.0.0.1" not in api_base
        return ChatCompletionsTransport(
            api_key=api_key,
            model_name=model_config.model_name,
            api_base=api_base,
            max_tokens=16384,  # gemma4 uses internal reasoning tokens; 4096 is too small
            timeout_s=60.0 if is_cloud else 300.0,
            max_retries=3 if is_cloud else 2,
        )

    if provider == "bedrock":
        try:
            from hermclaw.brain.transports.bedrock import BedrockTransport
        except ImportError as exc:
            raise MissingCredentialsError(
                "provider 'bedrock' requires the optional 'bedrock' extra: pip install 'hermclaw[bedrock]'"
            ) from exc
        return BedrockTransport(model_name=model_config.model_name)

    if provider == "gemini":
        api_key = resolve_env_ref(model_config.api_key_env)
        if not api_key:
            raise MissingCredentialsError(
                f"No API key found for provider 'gemini'. "
                f"Set the {model_config.api_key_env or 'GOOGLE_API_KEY'} environment variable."
            )
        from hermclaw.brain.transports.gemini import GeminiTransport

        return GeminiTransport(api_key=api_key, model_name=model_config.model_name)

    raise TransportError(f"Unknown provider: {provider!r}")
