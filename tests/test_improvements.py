from __future__ import annotations

import asyncio
import datetime
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from hermclaw.body.channels.base import ChannelAdapter
from hermclaw.body.channels.messaging_extras import (
    DingTalkAdapter,
    FeishuLarkAdapter,
    GenericWebhookAdapter as ExtrasGenericWebhookAdapter,
    GoogleChatAdapter,
    MattermostAdapter,
    MatrixAdapter,
    QQBotAdapter,
    TwilioSMSAdapter,
    WeChatAdapter,
    WhatsAppWebBridge,
    YuanbaoAdapter,
)
from hermclaw.body.channels.signal import SignalAdapter
from hermclaw.body.channels.teams import GenericWebhookAdapter, IMESSAGEAdapter, TeamsAdapter
from hermclaw.body.channels.web import WebChannel
from hermclaw.brain.agent_loop import select_tools_for_query
from hermclaw.brain.crystallizer import SkillCrystallizer
from hermclaw.brain.memory.context_manager import compact_ui_observation, normalize_messages
from hermclaw.brain.moa import run_mixture_of_agents
from hermclaw.brain.self_healing import SelfHealingEngine
from hermclaw.brain.transports.fake import FakeTransport, text_response
from hermclaw.brain.transports.openai_compat import ChatCompletionsTransport
from hermclaw.config import HermclawConfig, ModelConfig, load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.runtime import build_agent_runtime
from hermclaw.tools.base import ToolSpec


def test_example_yaml_validates() -> None:
    data = yaml.safe_load(Path("hermclaw.example.yaml").read_text(encoding="utf-8"))
    cfg = HermclawConfig.model_validate(data)
    assert cfg.agent.name == "hermclaw"


async def test_all_channel_adapters_instantiate_and_stop() -> None:
    adapters: list[ChannelAdapter] = [
        WebChannel(),
        TeamsAdapter(webhook_url="https://example.com/hook"),
        IMESSAGEAdapter(),
        GenericWebhookAdapter(url="https://example.com/hook"),
        SignalAdapter(phone="+15550001111"),
        WeChatAdapter(),
        QQBotAdapter(),
        YuanbaoAdapter(api_url="https://example.com"),
        DingTalkAdapter(webhook_url="https://example.com/hook"),
        WhatsAppWebBridge(),
        MatrixAdapter(),
        GoogleChatAdapter(),
        FeishuLarkAdapter(),
        MattermostAdapter(),
        TwilioSMSAdapter(),
        ExtrasGenericWebhookAdapter(),
    ]
    for ad in adapters:
        await ad.start()
        assert ad.health() is not None
        await ad.stop()


def test_compact_ui_and_normalize_preserve_tool_blocks() -> None:
    tool_blocks = [
        {"type": "tool_result", "tool_use_id": "call_1", "content": "ok"},
        {"type": "text", "text": "And check line 2"},
    ]
    compacted = compact_ui_observation(tool_blocks)
    assert isinstance(compacted, list)
    assert compacted[0]["type"] == "tool_result"

    merged = normalize_messages([
        {"role": "user", "content": "First context"},
        {"role": "user", "content": compacted},
    ])
    assert len(merged) == 1
    assert isinstance(merged[0]["content"], list)

    openai_msgs = ChatCompletionsTransport._to_openai_messages(merged, system="")
    roles = [m["role"] for m in openai_msgs]
    assert "tool" in roles
    assert any(m["role"] == "user" and "First context" in m["content"] and "And check line 2" in m["content"] for m in openai_msgs)


def test_select_tools_reaches_vision_rag_crystallize() -> None:
    empty_params = {"type": "object", "properties": {}}
    specs = [
        ToolSpec(name="shell", description="shell", parameters=empty_params),
        ToolSpec(name="file_read", description="read", parameters=empty_params),
        ToolSpec(name="file_write", description="write", parameters=empty_params),
        ToolSpec(name="web_search", description="web", parameters=empty_params),
        ToolSpec(name="browser_vision", description="Inspect page with Set-of-Mark visual grounding", parameters=empty_params),
        ToolSpec(name="rag_search", description="Search indexed codebase and docs with RAG", parameters=empty_params),
        ToolSpec(name="skill_crystallize", description="Crystallize multi-step workflow into SKILL.md", parameters=empty_params),
    ]
    assert any(s.name == "browser_vision" for s in select_tools_for_query(specs, "inspect page som"))
    assert any(s.name == "rag_search" for s in select_tools_for_query(specs, "rag search codebase"))
    assert any(s.name == "skill_crystallize" for s in select_tools_for_query(specs, "crystallize workflow into skill"))


async def test_crystallizer_never_overwrites_existing_skill(tmp_path: Path) -> None:
    existing_dir = tmp_path / "my-skill"
    existing_dir.mkdir(parents=True)
    orig = "---\nname: my-skill\ndescription: Hand crafted.\n---\nHand-crafted body.\n"
    (existing_dir / "SKILL.md").write_text(orig, encoding="utf-8")

    cryst = SkillCrystallizer(tmp_path)
    res = await cryst.crystallize(name="my-skill", description="Auto skill", steps=["Step 1"])
    assert res.skill_path != existing_dir / "SKILL.md"
    assert (existing_dir / "SKILL.md").read_text(encoding="utf-8") == orig


def test_self_healing_records_iso_timestamp() -> None:
    engine = SelfHealingEngine()
    engine._record_event("shell", "diagnosed", "detail")
    ts = engine.healing_history[-1]["timestamp"]
    # Should parse cleanly as ISO-8601 datetime rather than CWD path
    parsed = datetime.datetime.fromisoformat(ts)
    assert parsed.tzinfo is not None


async def test_moa_matches_provider_transport_interface() -> None:
    t1 = FakeTransport(responses=[text_response("Answer A"), text_response("Merged A+B")])
    t2 = FakeTransport(responses=[text_response("Answer B")])
    cfgs = [ModelConfig(model_name="m1"), ModelConfig(model_name="m2")]
    res = await run_mixture_of_agents([t1, t2], cfgs, [{"role": "user", "content": "Compare"}])
    assert res.merged_response == "Merged A+B"
    assert res.models_used == ["m1", "m2"]


async def test_runtime_wires_delegate_and_scoped_learning_graph(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path))
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    cfg = load_config(tmp_path / "hermclaw.yaml").config
    assert cfg is not None

    rt = await build_agent_runtime("work", cfg)
    try:
        rt.agent.transport = FakeTransport(responses=[
            text_response("Subagent executed!"),
            text_response("Research phase"),
            text_response("Review synthesis"),
        ])
        delegate = rt.tool_dispatcher._tools["delegate"]
        assert delegate._agent_factory is not None

        spawn_res = await delegate.execute({"action": "spawn", "prompt": "Say hello"})
        assert spawn_res.ok
        tid = spawn_res.output.split("task ")[1].split(":")[0]
        from hermclaw.tools.delegate_tool import _registry
        if tid in _registry._running:
            await asyncio.wait_for(_registry._running[tid], timeout=5.0)
        coll_res = await delegate.execute({"action": "collect", "task_id": tid})
        assert coll_res.ok and "Subagent executed!" in coll_res.output

        swarm_res = await delegate.execute({"action": "swarm", "prompt": "Analyze", "roles": "researcher,reviewer"})
        assert swarm_res.ok and "Review synthesis" in swarm_res.output

        # Verify LearningGraphTool DB lives inside the profile directory
        lg_tool = rt.tool_dispatcher._tools["learning_graph"]
        await lg_tool.execute({"action": "learn", "concept": "HermClaw", "category": "ai"})
        assert (tmp_path / "profiles" / "work" / "learning_graph.db").exists()
        assert not (tmp_path / "learning_graph.db").exists()
    finally:
        await rt.aclose()


async def test_dashboard_service_fixes_and_streaming(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path))
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)

    svc = DashboardService(config_path=cfg_path, profile="default")
    rt = await svc.get_runtime()
    rt.agent.transport = FakeTransport(responses=[text_response("Streamed reply")])
    sid = await svc.create_session(title="Stream test")

    # Vector memory search uses VectorMemory.search without AttributeError
    vm_hits = await svc.search_vector_memory("nonexistent")
    assert isinstance(vm_hits, list)

    # Stream service yields chunk + done events
    events = [chunk async for chunk in svc.stream_message(sid, "hello")]
    joined = "".join(events)
    assert '"type": "chunk"' in joined
    assert "Streamed reply" in joined
    assert '"type": "done"' in joined

    # Verify /api/sessions route is live alongside /api/chat/stream route registered on app
    app = create_dashboard_app(config_path=cfg_path, profile="default")
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})
    r_sess = client.post("/api/sessions", json={"title": "HTTP Stream"})
    assert r_sess.status_code == 200
    route_paths = {r.path for r in app.routes}
    assert "/api/chat/stream" in route_paths
    await rt.aclose()


async def test_gateway_preserves_session_across_messages(tmp_path: Path, monkeypatch) -> None:
    from hermclaw.body.channels.base import ChannelAdapter, ChannelHealth, IncomingMessage, OutgoingMessage
    from hermclaw.body.gateway import Gateway

    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-only")
    load_config()
    cfg_path = tmp_path / "hermclaw.yaml"
    cfg_path.write_text(cfg_path.read_text().replace("cli:\n      enabled: true", "cli:\n      enabled: false"))

    class _StubChan(ChannelAdapter):
        def __init__(self):
            super().__init__()
            self.sent = []
        async def start(self): pass
        async def stop(self): pass
        async def send(self, msg: OutgoingMessage): self.sent.append(msg)
        def health(self): return ChannelHealth(connected=True)

    gw = Gateway()
    await gw.start()
    try:
        ch = _StubChan()
        ch.on_receive = gw._make_on_receive("stub")
        gw.channels["stub"] = ch
        gw.runtimes["default"].agent.transport = FakeTransport(
            responses=[text_response("First reply"), text_response("Second reply")]
        )
        await ch._emit(IncomingMessage(channel="stub", external_user_id="u1", text="turn one"))
        await ch._emit(IncomingMessage(channel="stub", external_user_id="u1", text="turn two"))
        assert len(ch.sent) == 2
        sessions = gw.runtimes["default"].memory_store.get_recent_sessions(10)
        stub_sessions = [s for s in sessions if s.channel == "stub"]
        assert len(stub_sessions) == 1
    finally:
        await gw.stop()


async def test_voice_assistant_run_turn_arguments() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from hermclaw.body.voice_assistant import VoiceAssistantSession

    fake_runtime = MagicMock()
    fake_runtime.memory_store.a_create_session = AsyncMock(return_value="voice_sess_1")
    fake_runtime.agent.model_config.model_name = "fake"
    fake_runtime.agent.run_turn = AsyncMock(return_value=MagicMock(text="Voice ok"))

    prompts = iter(["hermclaw hello there", "exit"])
    va = VoiceAssistantSession(fake_runtime)
    va.speak = AsyncMock()
    va._listen_for_input = AsyncMock(side_effect=lambda: next(prompts))
    await va.run_voice_loop()
    fake_runtime.agent.run_turn.assert_awaited_once_with("voice_sess_1", "hello there")
