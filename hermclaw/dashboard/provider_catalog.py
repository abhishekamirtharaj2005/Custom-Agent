"""Static catalog of supported cloud LLM providers for the Web Dashboard."""

from __future__ import annotations

from typing import Any

CLOUD_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "openai",
        "name": "OpenAI",
        "env_var": "OPENAI_API_KEY",
        "placeholder": "sk-proj-...",
        "models": [
            {"id": "gpt-4o", "name": "GPT-4o (Omni Flagship)", "context": "128k"},
            {"id": "gpt-4o-mini", "name": "GPT-4o Mini (Fast & Cheap)", "context": "128k"},
            {"id": "o1", "name": "o1 (Deep Reasoning)", "context": "200k"},
            {"id": "o3-mini", "name": "o3-mini (STEM & Code)", "context": "200k"},
            {"id": "gpt-4-turbo", "name": "GPT-4 Turbo", "context": "128k"},
        ],
    },
    {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "env_var": "ANTHROPIC_API_KEY",
        "placeholder": "sk-ant-api03-...",
        "models": [
            {"id": "claude-3-7-sonnet-latest", "name": "Claude 3.7 Sonnet (Hybrid Reasoning)", "context": "200k"},
            {"id": "claude-3-5-sonnet-latest", "name": "Claude 3.5 Sonnet", "context": "200k"},
            {"id": "claude-3-5-haiku-latest", "name": "Claude 3.5 Haiku (Ultra-Fast)", "context": "200k"},
            {"id": "claude-sonnet-4-20250514", "name": "Claude Sonnet 4", "context": "200k"},
        ],
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "env_var": "GEMINI_API_KEY",
        "alt_env_var": "GOOGLE_API_KEY",
        "placeholder": "AIzaSy...",
        "models": [
            {"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash (Fast & Active)", "context": "1M"},
            {"id": "gemini-3.5-flash", "name": "Gemini 3.5 Flash", "context": "1M"},
            {"id": "gemini-3-flash-preview", "name": "Gemini 3 Flash Preview", "context": "1M"},
            {"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro (Reasoning & Coding)", "context": "1M"},
            {"id": "gemini-flash-latest", "name": "Gemini Flash Latest", "context": "1M"},
            {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash", "context": "1M"},
            {"id": "gemini-1.5-pro", "name": "Gemini 1.5 Pro", "context": "2M"},
        ],
    },
    {
        "id": "groq",
        "name": "Groq",
        "env_var": "GROQ_API_KEY",
        "placeholder": "gsk_...",
        "models": [
            {"id": "llama-3.3-70b-versatile", "name": "Groq Llama 3.3 70B (High Speed)", "context": "128k"},
        ],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "env_var": "DEEPSEEK_API_KEY",
        "placeholder": "sk-...",
        "models": [
            {"id": "deepseek-chat", "name": "DeepSeek V3 (Chat & Coding)", "context": "64k"},
            {"id": "deepseek-reasoner", "name": "DeepSeek R1 (Reasoner)", "context": "64k"},
        ],
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "env_var": "OPENROUTER_API_KEY",
        "placeholder": "sk-or-v1-...",
        "models": [
            {"id": "openrouter/auto", "name": "OpenRouter Auto-Routing", "context": "128k"},
        ],
    },
    {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "env_var": "NVIDIA_API_KEY",
        "alt_env_var": "NVAPI_KEY",
        "placeholder": "nvapi-...",
        "models": [
            {"id": "meta/llama-3.2-11b-vision-instruct", "name": "Llama 3.2 11B Vision Instruct (Ultra-Fast 0.5s • Recommended)", "context": "128k"},
            {"id": "openai/gpt-oss-20b", "name": "GPT-OSS 20B (High Speed 1.2s • Recommended)", "context": "128k"},
            {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "name": "Nemotron 3 Nano Omni 30B (Fast Reasoning)", "context": "128k"},
            {"id": "meta/llama-3.2-90b-vision-instruct", "name": "Llama 3.2 90B Vision Instruct", "context": "128k"},
            {"id": "z-ai/glm-5.3-flash", "name": "GLM-5.3 Flash 320B (NIM Queue Overloaded / High Latency)", "context": "128k"},
            {"id": "z-ai/glm-5.3", "name": "GLM-5.3 MoE 753B (NIM Queue Overloaded / High Latency)", "context": "128k"},
        ],
    },
]
