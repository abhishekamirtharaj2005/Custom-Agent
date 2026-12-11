"""End-to-end tests for screenshot/image capture and delivery to Telegram & Dashboard Chat."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from hermclaw.body.channels.base import IncomingMessage, OutgoingMessage
from hermclaw.body.channels.telegram import TelegramChannel
from hermclaw.brain.agent_loop import HermclawAgent, ToolCallRecord
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.fake import FakeTransport, text_response, tool_call_response
from hermclaw.config import ModelConfig, load_config
from hermclaw.dashboard.channels_manager import ChannelBridgeManager
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.sentinel.gateway import SentinelGateway
from hermclaw.sentinel.store import SentinelStore
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher, ToolResult
from hermclaw.tools.code_exec import ComputerUseTool
from hermclaw.tools.media_utils import collect_turn_media_paths, extract_image_paths_from_text
from hermclaw.tools.screen_vision import ScreenVisionTool


def _make_sample_png(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color=(0, 180, 255))
    img.save(path, format="PNG")
    return path.read_bytes()


def test_media_utils_extract_and_filter_safe_images(tmp_path: Path) -> None:
    shot = tmp_path / "shot.png"
    _make_sample_png(shot)
    passive = tmp_path / "last_screen.png"
    _make_sample_png(passive)

    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    secret_img = ssh_dir / "leak.png"
    _make_sample_png(secret_img)

    extracted = extract_image_paths_from_text(
        f"Screenshot saved: {shot}\nIgnored missing: {tmp_path / 'nope.png'}\nSecret: {secret_img}"
    )
    assert extracted == [str(shot.resolve())]

    # Passive `see_screen` snapshot is only attached when user asked for screen/screenshot/display
    passive_rec = ToolCallRecord(
        name="computer",
        arguments={"action": "see_screen"},
        result=ToolResult(
            ok=True,
            output=f"Visual snapshot saved to: {passive}",
            metadata={"screenshot_path": str(passive), "passive_screenshot": True},
        ),
    )
    assert collect_turn_media_paths(user_message="click ok button", tool_records=[passive_rec]) == []
    assert collect_turn_media_paths(
        user_message="take a screenshot of the display and send it to chat",
        tool_records=[passive_rec],
    ) == [str(passive.resolve())]


@pytest.mark.asyncio
async def test_computer_and_screen_vision_emit_screenshot_metadata(tmp_path: Path) -> None:
    comp_shot = tmp_path / "comp_display.png"
    sv_shot = tmp_path / "sv_display.png"
    fake_img = Image.new("RGB", (80, 60), color=(20, 40, 80))

    fake_pg = SimpleNamespace(
        FAILSAFE=True,
        screenshot=lambda *a, **kw: fake_img.copy(),
    )
    comp = ComputerUseTool()
    with patch.dict("sys.modules", {"pyautogui": fake_pg}):
        res_comp = await comp.execute({"action": "screenshot", "output_path": str(comp_shot)})

    assert res_comp.ok is True
    assert comp_shot.is_file()
    assert res_comp.metadata.get("media_paths") == [str(comp_shot)]

    sv = ScreenVisionTool()
    with patch.object(sv, "_capture_screen", return_value=(fake_img.copy(), 0, 0)), patch.object(
        sv, "_active_window_title", return_value="Desktop"
    ):
        res_sv = await sv.execute({"action": "screenshot", "output_path": str(sv_shot)})

    assert res_sv.ok is True
    assert sv_shot.is_file()
    assert res_sv.metadata.get("media_paths") == [str(sv_shot)]


@pytest.mark.asyncio
async def test_telegram_channel_uploads_screenshot_photo_and_fallbacks(tmp_path: Path) -> None:
    shot = tmp_path / "display.png"
    png_bytes = _make_sample_png(shot)

    class _FakeMediaBot:
        def __init__(self, *, fail_photo: bool = False) -> None:
            self.fail_photo = fail_photo
            self.messages: list[tuple[int | str, str]] = []
            self.photos: list[dict[str, object]] = []
            self.documents: list[dict[str, object]] = []
            self.actions: list[tuple[int | str, str]] = []

        async def send_chat_action(self, chat_id, action):
            self.actions.append((chat_id, action))

        async def send_message(self, chat_id, text):
            self.messages.append((chat_id, text))

        async def send_photo(self, chat_id, photo, filename=None, caption=None):
            if self.fail_photo:
                raise RuntimeError("Photo dimensions invalid")
            self.photos.append({"chat_id": chat_id, "photo": photo, "filename": filename, "caption": caption})

        async def send_document(self, chat_id, document, filename=None, caption=None):
            self.documents.append({"chat_id": chat_id, "document": document, "filename": filename, "caption": caption})

    class _FakeApp:
        def __init__(self, bot):
            self.bot = bot

    # 1. Short caption -> sent cleanly as send_photo with caption
    bot1 = _FakeMediaBot()
    ch1 = TelegramChannel(bot_token="tok", application=_FakeApp(bot1))
    await ch1.send(OutgoingMessage(text="Here is your display.", reply_to="555", media_paths=[str(shot)]))
    assert len(bot1.photos) == 1
    assert bot1.photos[0]["chat_id"] == 555
    assert bot1.photos[0]["photo"] == png_bytes
    assert bot1.photos[0]["caption"] == "Here is your display."
    assert bot1.messages == []

    # 2. Long message (>1024 chars) -> sends chunked text messages + photo cleanly
    bot2 = _FakeMediaBot()
    ch2 = TelegramChannel(bot_token="tok", application=_FakeApp(bot2))
    long_caption = "Screen details:\n" + ("X" * 1200)
    await ch2.send(OutgoingMessage(text=long_caption, reply_to="555", media_paths=[str(shot)]))
    assert len(bot2.messages) == 1
    assert len(bot2.photos) == 1 and bot2.photos[0]["caption"] is None

    # 3. Photo upload failure -> falls back to send_document
    bot3 = _FakeMediaBot(fail_photo=True)
    ch3 = TelegramChannel(bot_token="tok", application=_FakeApp(bot3))
    await ch3.send(OutgoingMessage(text="Fallback test", reply_to="555", media_paths=[str(shot)]))
    assert len(bot3.documents) == 1
    assert bot3.documents[0]["document"] == png_bytes
    assert bot3.documents[0]["caption"] == "Fallback test"


@pytest.mark.asyncio
async def test_agent_turn_telegram_bridge_and_dashboard_render_screenshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)

    pm = ProfileManager(home=tmp_path)
    paths = pm.ensure_profile("default")
    store = MemoryStore(paths.state_db)
    identity = IdentityFiles(paths)
    skills = SkillRegistry(directory=paths.skills_dir)
    skills.load()

    shot = tmp_path / "screenshots" / "screen_live.png"
    fake_img = Image.new("RGB", (100, 80), color=(255, 60, 120))
    fake_pg = SimpleNamespace(FAILSAFE=True, screenshot=lambda *a, **kw: fake_img.copy())

    sen_store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    sen_store.set_security_pin("2468")
    sen_store.add_trusted_channel_owner("telegram", "777")
    gw = SentinelGateway(store=sen_store, approval_gate_mode="off", approval_timeout_seconds=5.0)
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), sentinel=gw)
    disp.register(ComputerUseTool())

    transport = FakeTransport(
        responses=[
            tool_call_response("computer", {"action": "screenshot", "output_path": str(shot)}),
            text_response("Captured your display screenshot and sent it to chat."),
        ]
    )
    agent = HermclawAgent(
        profile="default",
        memory_store=store,
        identity_files=identity,
        skill_registry=skills,
        tool_dispatcher=disp,
        transport=transport,
        model_config=ModelConfig(provider="anthropic", model_name="fake", api_key_env="ANTHROPIC_API_KEY"),
    )

    class _FakeTelegramAdapter:
        def __init__(self) -> None:
            self.sent: list[OutgoingMessage] = []
            self.typing: list[str] = []

        async def send_typing(self, target: str) -> None:
            self.typing.append(target)

        async def send(self, msg: OutgoingMessage) -> None:
            self.sent.append(msg)

    class _FakeHub:
        def __init__(self) -> None:
            self.events: list[dict] = []

        async def broadcast(self, event: dict) -> None:
            self.events.append(event)

    fake_rt = SimpleNamespace(
        paths=paths,
        agent=agent,
        memory_store=store,
        sentinel=gw,
        tool_dispatcher=disp,
        file_policy=None,
        web_policy=None,
    )
    svc = DashboardService(config_path=cfg_path)
    svc._runtime = fake_rt
    hub = _FakeHub()
    svc._sentinel_hub = hub

    adapter = _FakeTelegramAdapter()
    mgr = ChannelBridgeManager(svc)
    mgr._adapters["telegram"] = adapter
    on_receive = mgr._make_on_receive("telegram")

    with patch.dict("sys.modules", {"pyautogui": fake_pg}):
        await on_receive(IncomingMessage(channel="telegram", external_user_id="777", text="Take screenshot of display"))

    # 1. Telegram received BOTH reply text and the captured display PNG path!
    assert len(adapter.sent) == 1
    assert adapter.sent[0].reply_to == "777"
    assert adapter.sent[0].media_paths == [str(shot.resolve())]
    assert any(ev.get("type") == "chat_session_updated" for ev in hub.events)

    # 2. Opening that Telegram session inside Dashboard Chat returns the signed preview media entry!
    sessions = await svc.list_sessions()
    assert len(sessions) == 1 and sessions[0]["channel"] == "telegram"
    sid = sessions[0]["id"]

    app = create_dashboard_app(config_path=cfg_path, service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    msgs_res = client.get(f"/api/sessions/{sid}")
    assert msgs_res.status_code == 200
    ui_msgs = msgs_res.json()
    # Internal role='tool' raw JSON rows are folded away cleanly into the assistant bubble
    assert all(m["role"] in ("user", "assistant") for m in ui_msgs)
    assistant_msgs = [m for m in ui_msgs if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    media_list = assistant_msgs[0]["media"]
    assert len(media_list) == 1
    preview_url = media_list[0]["preview_url"]
    assert preview_url.startswith("/api/preview/")

    # 3. Preview endpoint actually serves the captured PNG image bytes cleanly
    img_res = client.get(preview_url)
    assert img_res.status_code == 200
    assert img_res.headers.get("content-type", "").startswith("image/png")
    assert img_res.content.startswith(b"\x89PNG")

    # 4. Dashboard JS & CSS include image gallery & live channel update wiring
    js = client.get("/static/js/dashboard.js").text
    assert "renderChatMediaHtml" in js
    assert "onExternalChatSessionUpdated" in js
    css = client.get("/static/css/dashboard.css").text
    assert ".chat-media-gallery" in css

    sen_store.close()
    store.close()
