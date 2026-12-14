<h1 align="center">
  🦀 HermClaw
</h1>

<p align="center">
  <strong>A unified, self-improving personal AI agent with 56 tools, a multi-channel gateway, Web Dashboard, live screen vision, and self-learning.</strong>
</p>

<p align="center">
  <a href="#what-is-hermclaw">Overview</a> •
  <a href="#install">Install & Setup</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#built-in-tools-56-registered">56 Tools</a> •
  <a href="#messaging-channels">14 Channels</a> •
  <a href="#commands">Commands</a> •
  <a href="#configuration">Configuration</a>
</p>

---

## What is HermClaw?

HermClaw merges the autonomous tool-calling cognitive engine of **Hermes ☤** with the multi-channel gateway and scheduler of **OpenClaw 🦞** into one local-first personal AI agent:

- **Body** (`hermclaw/body`): FastAPI gateway (`127.0.0.1:18789`), 14 channel adapters (with live progress updates & multimodal attachments), APScheduler cron & tiered heartbeats, MCP client/server, native Windows/desktop tray (`hermclaw tray`), and hands-free voice loop.
- **Brain** (`hermclaw/brain`): ReAct tool-calling loop, SQLite WAL + FTS5 persistent session store, zero-server local semantic + vector memory, 5-stage Context Manager, Hybrid RAG, learning graph, reflection & trace-backed auto-skill evolution, dynamic OS/package self-healing recovery, and sub-agent/swarm delegation.
- **Dashboard** (`hermclaw/dashboard`): Modularized FastAPI + SPA control center (`127.0.0.1:18790`) with streaming chat, Jarvis voice toggle, Execution Backend switcher, skills, learning graph, memory editor, Kanban/todos/goals, tool runner, artifact preview, virtual pet, and SENTINEL security controls.

### Key Capabilities

- **Desktop & Browser Automation:** Live screen inspection (`screen_vision`), native mouse/keyboard/wallpaper macros (`computer`), application launching (`app_launcher`), and Playwright browser + Set-of-Mark visual grounding (`browser`, `browser_vision`).
- **Self-Learning & Second Brain:** Periodic reflection (`hermclaw reflect`), concept graph (`learning_graph`), automatic skill drafting with semantic dedup (`skill_growth`, `skill_crystallize`), Hybrid RAG (`rag_search`), and Markdown/Obsidian sync (`knowledge_vault`).
- **56 Built-in Tools:** File/patch/git/LSP coding tools, DuckDuckGo/Exa/Tavily/Firecrawl/Readability web research, TTS/transcription/media, Kanban/todos/goals/briefings, and Home Assistant / Spotify / Hue / Sonos / Bluetooth integrations. *(Note: `openhue` without a bridge, `sonos`, and non-paired `blucli` control actions run in clearly marked `[SIMULATED]` fallback mode until real hardware bridges are configured; `music_generate` falls back to procedural local WAV synthesis if cloud keys are absent.)*
- **Multi-Provider LLM Support:** Runs locally with Ollama or connects to Anthropic Claude, Google Gemini, OpenAI, Groq, DeepSeek, OpenRouter, NVIDIA NIM, or AWS Bedrock.

---

## Prerequisites

| Requirement | How to check |
|---|---|
| **Python 3.11+** | `python --version` |
| **Git** | `git --version` |
| **Ollama** (optional, for local models) | `ollama --version` |

---

## Install

```bash
git clone https://github.com/abhishekamirtharaj2005/Custom-Agent.git
cd Custom-Agent
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows: .venv\Scripts\activate
pip install -e .
```

Optional feature bundles in `pyproject.toml`:

```bash
pip install -e ".[dev]"                  # pytest, pytest-asyncio, ruff
pip install -e ".[all]"                  # all providers, channels, browser, voice, pdf, mcp
pip install -e ".[anthropic,openai,mcp]" # pick individual extras
```

Or run the interactive setup wizard:

```bash
python install.py
# or after pip install:
hermclaw setup
```

For quick initialization without the interactive wizard:

```bash
hermclaw doctor --init
```

---

## Quick Start

| Task | Command |
|---|---|
| **Terminal Chat** | `hermclaw chat` |
| **Web Dashboard (`:18790`)** | `hermclaw dashboard` |
| **Gateway + Channels + Scheduler (`:18789`)** | `hermclaw serve` |
| **One-Shot Execution** | `hermclaw run "Inspect git status and summarize changes"` |
| **Hands-Free Voice Mode** | `hermclaw voice` |
| **Morning / Evening Briefing** | `hermclaw briefing` / `hermclaw briefing --debrief` |
| **MCP Stdio Tool Server** | `hermclaw mcp-server` |

---

## Built-in Tools (56 Registered)

### File, Code & System (14 tools)
`file_read`, `file_write`, `file_edit`, `list_dir`, `grep_search`, `patch`, `shell`, `code_exec`, `process`, `git`, `lsp`, `system_info`, `app_launcher`, `clipboard`

### Web, Browser & Research (8 tools)
`web_search`, `url_read`, `web_readability`, `firecrawl_scrape`, `exa_search`, `tavily_search`, `browser`, `browser_vision`

### Memory, Knowledge & Self-Improvement (7 tools)
`memory`, `session_search`, `rag_search`, `learning_graph`, `skill_crystallize`, `knowledge_vault`, `model_catalog`

### Media, Voice & Vision (8 tools)
`vision`, `image_generate`, `video_generate`, `music_generate`, `tts`, `elevenlabs_tts`, `transcribe`, `pdf_read`

### Desktop, Productivity & Delegation (11 tools)
`computer`, `screen_vision`, `kanban`, `todo`, `goals`, `scheduler`, `briefing`, `notify`, `delegate`, `plan_verify`, `playbook`

### Protocols, Smart Home & Companion (8 tools)
`twitter_search`, `spotify`, `home_assistant`, `openhue` *(bridge or `[SIMULATED]`)*, `sonos` *(`[SIMULATED]`)*, `blucli` *(Win PnP inspect / `[SIMULATED]`)*, `pet`, `achievements`

*(56 tools registered with `shell_enabled: true`, or 55 with `shell_enabled: false`, dynamically routed by `select_tools_for_query`, plus any configured MCP server tools.)*

---

## Messaging Channels

Configure up to 14 channels under `body.channels` in `~/.hermclaw/hermclaw.yaml`:

| Channel | Implementation | Credentials / Setup |
|---|---|---|
| **CLI** | Built-in terminal REPL (`CliChannel`) | Enabled by default |
| **Web** | Built-in WebSocket widget (`WebChannel`) | `body.channels.web.enabled: true` |
| **Telegram** | `python-telegram-bot` polling/webhook | `TELEGRAM_BOT_TOKEN` |
| **Discord** | `discord.py` WebSocket gateway | `DISCORD_BOT_TOKEN` |
| **Slack** | `slack_bolt` Socket Mode | `SLACK_BOT_TOKEN` + `SLACK_APP_TOKEN` |
| **WhatsApp** | Node `@whiskeysockets/baileys` JSON-RPC sidecar | QR link via WhatsApp Linked Devices |
| **Microsoft Teams** | Incoming webhook Adaptive Cards (`TeamsAdapter`) | `TEAMS_WEBHOOK_URL` |
| **Signal** | `signal-cli-rest-api` (`SignalAdapter`) | `SIGNAL_API_URL` + `SIGNAL_NUMBER` |
| **Matrix** | Client-Server REST API (`MatrixAdapter`) | `MATRIX_HOMESERVER` + `MATRIX_ACCESS_TOKEN` + `MATRIX_ROOM_ID` |
| **Google Chat** | Webhook adapter (`GoogleChatAdapter`) | `GOOGLE_CHAT_WEBHOOK` |
| **Feishu / Lark** | Custom bot webhook (`FeishuLarkAdapter`) | `FEISHU_WEBHOOK` |
| **Mattermost** | Webhook / REST v4 (`MattermostAdapter`) | `MATTERMOST_URL` + `MATTERMOST_TOKEN` |
| **Twilio** | Programmable SMS REST API (`TwilioSMSAdapter`) | `TWILIO_ACCOUNT_SID` + `TWILIO_AUTH_TOKEN` + `TWILIO_FROM_NUMBER` |
| **Webhook** | Generic HMAC-SHA256 outbound webhook (`GenericWebhookAdapter`) | `WEBHOOK_URL` + `WEBHOOK_SECRET` |

---

## Commands

### CLI Commands

| Command | Purpose |
|---|---|
| `hermclaw chat` | Interactive terminal chat for one profile |
| `hermclaw run "<prompt>"` | One-shot execution of a prompt |
| `hermclaw voice` | Hands-free voice assistant loop |
| `hermclaw briefing` | Morning briefing (`--debrief` for evening review) |
| `hermclaw serve` | Start gateway, enabled channels, scheduler, and `/health` + `/config` API (`:18789`) |
| `hermclaw dashboard` | Start FastAPI Web Dashboard (`:18790`) |
| `hermclaw tray` | Launch desktop system tray icon & hotkeys (`Alt+Shift+H` / `Alt+Shift+V`) |
| `hermclaw mcp-server` | Expose HermClaw tools over MCP stdio |
| `hermclaw install-cli` | Install global `hermclaw` shim onto user `PATH` |
| `hermclaw autostart` | Manage login auto-start (`enable`, `disable`, `status`) |
| `hermclaw doctor` | Health checks (`--init`, `--fix`, `--json`) |
| `hermclaw setup` | Launch interactive setup wizard |
| `hermclaw reflect` | Manually run session reflection and skill drafting |
| `hermclaw models` | Display model catalog & pricing |
| `hermclaw skills [list\|validate\|show]` | Manage skills for a profile |
| `hermclaw sessions [list\|show\|export]` | Inspect or export past sessions |
| `hermclaw plugins [list\|install\|uninstall\|create]` | Manage tool plugins |

### In-Chat Slash Commands

| Command | Action |
|---|---|
| `/models` | Print available models and pricing |
| `/model <name>` | Switch active model mid-session |
| `/cost` | Show session cost summary |
| `/exit` (`/quit`, `/q`) | Exit interactive chat |

---

## Configuration

Settings live at `~/.hermclaw/hermclaw.yaml` (validated strictly by Pydantic `HermclawConfig`; see [docs/CONFIG_REFERENCE.md](docs/CONFIG_REFERENCE.md) and [hermclaw.example.yaml](hermclaw.example.yaml)):

```yaml
agent:
  name: "hermclaw"
  default_profile: "default"
  list: []

body:
  gateway:
    bind: "loopback"
    host: "127.0.0.1"
    port: 18789
    auth:
      mode: "token"
      token_env: "HERMCLAW_GATEWAY_TOKEN"

brain:
  model:
    provider: "openai_compat"
    model_name: "gemma4:12b"
    api_key_env: "OLLAMA_API_KEY"
    api_base_env: "OLLAMA_API_BASE"
    context_window: 131072
  reflection:
    enabled: true
    trigger_every_n_turns: 10

tools:
  shell_enabled: true
  approvals:
    mode: "smart"
  backend: "local"
  filesystem_scope: "~"
```

---

## Project Architecture

```text
hermclaw/
├── hermclaw/
│   ├── brain/              # AgentLoop, ContextManager, HybridRAG, LocalEmbed, SelfHealing, SkillGrowth, Transports
│   ├── body/               # Gateway (:18789), 14 Channel adapters, Progress streaming, Scheduler, Tray, Voice
│   ├── dashboard/          # FastAPI Web Dashboard (:18790), DashboardService + mixins, modular JS SPA
│   ├── tools/              # 56 tools & execution backends (local+sandbox, docker, ssh, singularity, modal, daytona)
│   ├── sentinel/           # SENTINEL out-of-loop intent locks, TrustDNA, behavior containment, audit chain
│   ├── security/           # Approvals, audit, secret redaction, file policy, privacy guard, URL safety
│   ├── skills/             # SKILL.md loader & registry
│   ├── plugins/            # Plugin manager & manifest loader
│   ├── cli.py              # Typer CLI entrypoints
│   ├── config.py           # Pydantic schema & hot-reloading ConfigWatcher
│   └── runtime.py          # Profile runtime assembly
├── docs/                   # Configuration reference, SENTINEL guides & docs
├── research_paper/         # IEEE-style manuscript & reproducibility notes
├── scripts/                # Schema helpers & E1-E5 benchmark runner
├── tests/                  # Unit, contract, gateway, security, MCP & integration tests
├── Dockerfile & docker-compose.yml
├── hermclaw.example.yaml
└── install.py
```

See [ARCHITECTURE.md](ARCHITECTURE.md) and [MERGE_DECISIONS.md](MERGE_DECISIONS.md) for design background.

---

## Development, Testing & Docker

Run tests locally:

```bash
pip install -e ".[dev]"
pytest -q
```

Run via Docker Compose:

```bash
docker compose up --build
```

---

## License

MIT © HermClaw Contributors
