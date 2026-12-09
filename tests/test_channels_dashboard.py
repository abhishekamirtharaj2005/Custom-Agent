"""Tests for Dashboard Channels & Messaging Connectors UI/API."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hermclaw.body.channels.base import ChannelHealth
from hermclaw.config import load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


def test_dashboard_channels_list_secret_isolation_and_lifecycle(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.dashboard.channels_manager.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    # Fake Telegram adapter lifecycle
    class _FakeTgAdapter:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False
            self.on_receive = None

        async def start(self) -> None:
            self.started = True

        async def stop(self) -> None:
            self.stopped = True

        def health(self) -> ChannelHealth:
            return ChannelHealth(connected=self.started and not self.stopped, detail="polling")

    fake_tg = _FakeTgAdapter()

    async def _fake_verify(_tok: str):
        return {"ok": True, "bot_username": "hermclaw_demo_bot"}

    monkeypatch.setattr(svc._channel_manager, "verify_telegram_token", _fake_verify)
    monkeypatch.setattr(
        "hermclaw.dashboard.channels_manager.build_enabled_channels",
        lambda _cfg, _resolver: {"telegram": fake_tg},
    )

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # 1. List channels returns popular + more connectors with clear setup instructions
        listed = client.get("/api/channels")
        assert listed.status_code == 200
        channels = listed.json()["channels"]
        ids = {c["id"] for c in channels}
        assert {"telegram", "whatsapp", "discord", "slack", "teams", "signal", "matrix", "webhook"}.issubset(ids)
        assert all(isinstance(c.get("setup_steps"), list) and len(c["setup_steps"]) >= 2 for c in channels)

        # 2. Reject unsafe private webhook URL
        bad = client.post(
            "/api/channels/telegram",
            json={"enabled": True, "mode": "webhook", "webhook_url": "http://127.0.0.1/hook"},
        )
        assert bad.status_code == 400

        # 3. Save token in .env + connect Telegram live cleanly without exposing token in YAML or API
        save_res = client.post(
            "/api/channels/telegram",
            json={
                "enabled": True,
                "connect": True,
                "mode": "polling",
                "secrets": {"bot_token": "99887766:secret-tg-token-abc"},
            },
        )
        assert save_res.status_code == 200
        body = save_res.json()
        assert body["ok"] is True
        assert fake_tg.started is True
        assert body["channel"]["live_status"] == "connected"
        assert body["channel"]["meta"]["bot_username"] == "hermclaw_demo_bot"

        # Secret must NEVER appear in API JSON or hermclaw.yaml
        assert "secret-tg-token-abc" not in str(body)
        assert "secret-tg-token-abc" not in cfg_path.read_text(encoding="utf-8")
        assert "99887766:secret-tg-token-abc" in (tmp_path / ".env").read_text(encoding="utf-8")

        # 4. Verify endpoint confirms bot username cleanly
        ver = client.post("/api/channels/telegram/verify")
        assert ver.status_code == 200
        assert ver.json()["ok"] is True
        assert ver.json()["bot_username"] == "hermclaw_demo_bot"

        # 5. Disconnect stops live adapter cleanly & updates hermclaw.yaml
        disc = client.post(
            "/api/channels/telegram",
            json={"enabled": False, "connect": False},
        )
        assert disc.status_code == 200
        assert fake_tg.stopped is True
        assert disc.json()["channel"]["live_status"] == "stopped"

        # 6. Conflict check when SENTINEL 2-Way Phone Control poller is active on the same bot token
        from hermclaw.dashboard.sentinel_api import get_or_create_sentinel

        sen = get_or_create_sentinel(svc, svc._sentinel_hub)
        monkeypatch.setattr(
            sen.alert_notifier,
            "get_status",
            lambda: {"polling_active": True},
        )
        conf_res = client.post(
            "/api/channels/telegram",
            json={"enabled": True, "connect": True},
        )
        assert conf_res.status_code == 200
        assert conf_res.json()["ok"] is False
        assert "polling" in conf_res.json()["error"].lower()


async def test_telegram_network_helpers_proxy_and_sticky_failover(monkeypatch) -> None:
    import httpx

    from hermclaw.body.channels.telegram_network import (
        TelegramFallbackTransport,
        chunk_telegram_message,
        normalize_telegram_chat_id,
        resolve_telegram_proxy_url,
    )

    for key in (
        "TELEGRAM_PROXY",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(key, raising=False)

    assert normalize_telegram_chat_id("555") == 555
    assert normalize_telegram_chat_id("-100999888") == -100999888
    assert normalize_telegram_chat_id("@hermclaw_bot") == "@hermclaw_bot"

    chunks = chunk_telegram_message(("hello world\n" * 500).strip(), max_len=4096)
    assert len(chunks) >= 2
    assert all(len(c) <= 4096 for c in chunks)

    monkeypatch.setenv("HTTPS_PROXY", "127.0.0.1:8080")
    assert resolve_telegram_proxy_url() == "http://127.0.0.1:8080"
    monkeypatch.setenv("NO_PROXY", "api.telegram.org")
    assert resolve_telegram_proxy_url() is None

    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)

    transport = TelegramFallbackTransport(["149.154.167.220"])
    primary_calls: list[str] = []
    fallback_seen: list[tuple[str, str | None, str | None]] = []

    class _FailPrimary:
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            primary_calls.append(request.url.host)
            raise httpx.ConnectError("simulated connect failure", request=request)

        async def aclose(self) -> None:
            pass

    class _OkFallback:
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            fallback_seen.append((
                request.url.host,
                request.headers.get("host"),
                request.extensions.get("sni_hostname"),
            ))
            return httpx.Response(200, json={"ok": True})

        async def aclose(self) -> None:
            pass

    transport._primary = _FailPrimary()
    transport._fallbacks = {"149.154.167.220": _OkFallback()}

    req = httpx.Request("GET", "https://api.telegram.org/bot123:abc/getMe")
    resp1 = await transport.handle_async_request(req)
    assert resp1.status_code == 200
    assert primary_calls == ["api.telegram.org"]
    assert fallback_seen == [("149.154.167.220", "api.telegram.org", "api.telegram.org")]
    assert transport._sticky_ip == "149.154.167.220"

    # Second request uses sticky fallback IP directly without hitting _primary
    resp2 = await transport.handle_async_request(req)
    assert resp2.status_code == 200
    assert len(primary_calls) == 1
    assert len(fallback_seen) == 2
    await transport.aclose()


async def test_channel_bridge_typing_commands_and_error_reply(tmp_path: Path, monkeypatch) -> None:
    from hermclaw.body.channels.base import IncomingMessage, OutgoingMessage
    from hermclaw.config import ModelConfig

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.dashboard.channels_manager.hermclaw_home", lambda: tmp_path)

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")

    class _FakeMemoryStore:
        async def a_get_session(self, sid: str):
            return {"session_id": sid}

        async def a_create_session(self, channel: str, model: str) -> str:
            return f"sess_{channel}"

    class _FakeAgent:
        def __init__(self) -> None:
            self.model_config = ModelConfig(provider="openai_compat", model_name="gemma4:12b")
            self.fail_turn = True

        async def run_turn(self, session_id: str, text: str, execution_context=None):
            if self.fail_turn:
                raise RuntimeError("All configured transports failed: Connection error to http://localhost:11434")

            class _Res:
                text = "Hello back from Hermclaw!"
                stop_reason = "stop"

            return _Res()

    class _FakeRuntime:
        def __init__(self) -> None:
            self.memory_store = _FakeMemoryStore()
            self.agent = _FakeAgent()

    fake_rt = _FakeRuntime()
    svc._runtime = fake_rt

    class _FakeAdapter:
        def __init__(self) -> None:
            self.sent: list[OutgoingMessage] = []
            self.typing: list[str] = []

        async def send_typing(self, chat_id: str) -> None:
            self.typing.append(str(chat_id))

        async def send(self, msg: OutgoingMessage) -> None:
            self.sent.append(msg)

    adapter = _FakeAdapter()
    mgr = svc._channel_manager
    mgr._adapters["telegram"] = adapter
    on_receive = mgr._make_on_receive("telegram")

    await on_receive(IncomingMessage(text="/status", channel="telegram", external_user_id="777"))
    assert "gemma4:12b" in adapter.sent[-1].text

    await on_receive(IncomingMessage(text="/help", channel="telegram", external_user_id="777"))
    assert "/new" in adapter.sent[-1].text

    await on_receive(IncomingMessage(text="hello?", channel="telegram", external_user_id="777"))
    assert "777" in adapter.typing
    assert "⚠️" in adapter.sent[-1].text
    assert "gemma4:12b" in adapter.sent[-1].text
    assert "telegram" in mgr._errors

    await on_receive(IncomingMessage(text="/new", channel="telegram", external_user_id="777"))
    assert "fresh" in adapter.sent[-1].text.lower()
    assert "telegram" not in mgr._errors

    fake_rt.agent.fail_turn = False
    await on_receive(IncomingMessage(text="hi again", channel="telegram", external_user_id="777"))
    assert adapter.sent[-1].text == "Hello back from Hermclaw!"
    assert len(adapter.typing) >= 2


async def test_switch_model_persists_brain_model_to_yaml(tmp_path: Path, monkeypatch) -> None:
    from hermclaw.config import ModelConfig

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key-123")

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")

    class _StubRuntime:
        class agent:
            transport = None
            model_config = ModelConfig(provider="openai_compat", model_name="gemma4:12b")

    svc._runtime = _StubRuntime()
    res = await svc.switch_model("openrouter/auto", provider="openrouter")
    assert res["success"] is True

    reloaded = load_config(cfg_path)
    assert reloaded.valid is True
    assert reloaded.config is not None
    assert reloaded.config.brain.model.model_name == "openrouter/auto"
    assert reloaded.config.brain.model.api_key_env == "OPENROUTER_API_KEY"
    assert reloaded.config.brain.model.api_base_env == "OPENROUTER_API_BASE"
