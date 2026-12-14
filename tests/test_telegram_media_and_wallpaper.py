"""End-to-end tests for inbound Telegram photos/documents and native wallpaper setting."""

from __future__ import annotations

import platform
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from hermclaw.body.channels.base import OutgoingMessage
from hermclaw.body.channels.telegram import TelegramChannel
from hermclaw.brain.agent_loop import HermclawAgent
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.fake import FakeTransport, text_response, tool_call_response
from hermclaw.config import ModelConfig, load_config
from hermclaw.dashboard.channels_manager import ChannelBridgeManager
from hermclaw.dashboard.service import DashboardService
from hermclaw.sentinel.gateway import SentinelGateway
from hermclaw.sentinel.store import SentinelStore
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher
from hermclaw.tools.code_exec import ComputerUseTool


def _png_bytes(color: tuple[int, int, int] = (30, 144, 255)) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _webp_bytes(color: tuple[int, int, int] = (255, 100, 30)) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=color).save(buf, format="WEBP")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_telegram_inbound_photo_and_image_document_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hermclaw.body.channels.telegram.hermclaw_home", lambda: tmp_path)

    photo_data = _png_bytes((12, 200, 140))
    webp_data = _webp_bytes((220, 80, 20))

    class _FakeTgFile:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        async def download_to_drive(self, custom_path: Path | str) -> Path:
            p = Path(custom_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(self.payload)
            return p

    class _FakePhotoSize:
        def __init__(self, file_size: int, payload: bytes) -> None:
            self.file_id = "photo_1"
            self.file_size = file_size
            self._payload = payload

        async def get_file(self) -> _FakeTgFile:
            return _FakeTgFile(self._payload)

    class _FakeDoc:
        def __init__(self, file_name: str, mime_type: str, payload: bytes) -> None:
            self.file_id = "doc_1"
            self.file_name = file_name
            self.mime_type = mime_type
            self.file_size = len(payload)
            self._payload = payload

        async def get_file(self) -> _FakeTgFile:
            return _FakeTgFile(self._payload)

    class _FakeApp:
        def __init__(self) -> None:
            self.handlers = []
            self.updater = SimpleNamespace(running=False, polling_started=False)
            self.running = True
            self.bot = SimpleNamespace()

        def add_handler(self, h) -> None:
            self.handlers.append(h)

        async def initialize(self) -> None:
            pass

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def shutdown(self) -> None:
            pass

    app = _FakeApp()
    ch = TelegramChannel(bot_token="fake", mode="webhook", application=app)
    received = []

    async def on_recv(msg) -> None:
        received.append(msg)

    ch.on_receive = on_recv
    await ch.start()
    # Must preserve single handler registration contract
    assert len(app.handlers) == 1

    # 1. Compressed photo WITH caption
    upd_photo = SimpleNamespace(
        effective_chat=SimpleNamespace(id=555),
        message=SimpleNamespace(
            text=None,
            caption="set it as wallpaper",
            photo=[_FakePhotoSize(100, b"thumb"), _FakePhotoSize(len(photo_data), photo_data)],
            document=None,
            chat=SimpleNamespace(id=555),
        ),
    )
    await ch._handle_update(upd_photo, None)
    assert len(received) == 1
    assert received[0].text == "set it as wallpaper"
    assert len(received[0].media_paths) == 1
    assert Path(received[0].media_paths[0]).read_bytes() == photo_data

    # 2. Image document WITHOUT caption (caption=None)
    upd_doc = SimpleNamespace(
        effective_chat=SimpleNamespace(id=555),
        message=SimpleNamespace(
            text=None,
            caption=None,
            photo=None,
            document=_FakeDoc("background.webp", "image/webp", webp_data),
            chat=SimpleNamespace(id=555),
        ),
    )
    await ch._handle_update(upd_doc, None)
    assert len(received) == 2
    assert received[1].text == ""
    assert len(received[1].media_paths) == 1
    assert received[1].media_paths[0].endswith(".webp")
    assert Path(received[1].media_paths[0]).read_bytes() == webp_data
    await ch.stop()


@pytest.mark.asyncio
async def test_computer_set_wallpaper_normalizes_webp_and_blocks_protected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hermclaw.config.hermclaw_home", lambda: tmp_path)
    webp_img = tmp_path / "tg_pic.webp"
    webp_img.write_bytes(_webp_bytes())

    comp = ComputerUseTool()
    calls: list[tuple[int, int, str, int]] = []

    fake_user32 = SimpleNamespace(
        SystemParametersInfoW=lambda action, uiParam, pvParam, fWinIni: (
            calls.append((action, uiParam, str(pvParam), fWinIni)) or 1
        )
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    with patch("ctypes.WinDLL", create=True, return_value=fake_user32):
        res = await comp.execute({"action": "set_wallpaper", "path": str(webp_img)})

    assert res.ok is True
    assert len(calls) == 1
    assert calls[0][0] == 20  # SPI_SETDESKWALLPAPER
    assert calls[0][3] == 3   # SPIF_UPDATEINIFILE | SPIF_SENDCHANGE
    converted_path = Path(calls[0][2])
    assert converted_path.suffix.lower() == ".png" and converted_path.is_file()

    # Protected file must be refused
    env_file = tmp_path / ".env"
    env_file.write_bytes(_png_bytes())
    res_prot = await comp.execute({"action": "set_wallpaper", "path": str(env_file)})
    assert res_prot.ok is False


@pytest.mark.asyncio
async def test_telegram_two_step_photo_then_set_wallpaper_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.config.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)

    inbox_img = tmp_path / "inbox" / "telegram" / "tg_777_abc.jpg"
    inbox_img.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (80, 60), color=(90, 120, 250)).save(inbox_img, format="JPEG")

    pm = ProfileManager(home=tmp_path)
    paths = pm.ensure_profile("default")
    store = MemoryStore(paths.state_db)
    identity = IdentityFiles(paths)
    skills = SkillRegistry(directory=paths.skills_dir)
    skills.load()

    sen_store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    sen_store.set_security_pin("2468")
    sen_store.add_trusted_channel_owner("telegram", "777")
    gw = SentinelGateway(store=sen_store, approval_gate_mode="off", approval_timeout_seconds=5.0)
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), sentinel=gw)
    disp.register(ComputerUseTool())

    transport = FakeTransport(
        responses=[
            tool_call_response("computer", {"action": "set_wallpaper", "path": str(inbox_img.resolve())}),
            text_response("Wallpaper updated using your Telegram picture!"),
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

    class _FakeAdapter:
        def __init__(self) -> None:
            self.sent: list[OutgoingMessage] = []

        async def send(self, msg: OutgoingMessage) -> None:
            self.sent.append(msg)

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
    adapter = _FakeAdapter()
    mgr = ChannelBridgeManager(svc)
    mgr._adapters["telegram"] = adapter
    on_receive = mgr._make_on_receive("telegram")

    from hermclaw.body.channels.base import IncomingMessage

    # Step 1: User sends image without caption -> bot acknowledges receipt and stores path
    await on_receive(
        IncomingMessage(channel="telegram", external_user_id="777", text="", media_paths=[str(inbox_img)])
    )
    assert len(adapter.sent) == 1
    assert "Received image" in adapter.sent[0].text

    # Step 2: Follow-up "set it as wallpaper" -> prompt automatically carries saved Telegram image path!
    win_calls: list[str] = []
    fake_user32 = SimpleNamespace(
        SystemParametersInfoW=lambda action, u, p, f: win_calls.append(str(p)) or 1
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    with patch("ctypes.WinDLL", create=True, return_value=fake_user32):
        await on_receive(
            IncomingMessage(channel="telegram", external_user_id="777", text="set it as wallpaper")
        )

    assert len(adapter.sent) == 2
    assert "Wallpaper updated" in adapter.sent[1].text
    assert len(win_calls) == 1 and Path(win_calls[0]) == inbox_img.resolve()
    assert str(inbox_img.resolve()) in str(transport.calls[0]["messages"][0]["content"])

    # Uploaded Telegram photo also attaches cleanly on user bubble in Dashboard Chat
    sessions = await svc.list_sessions()
    assert len(sessions) == 1
    ui_msgs = await svc.get_session_messages(sessions[0]["id"])
    user_msgs = [m for m in ui_msgs if m["role"] == "user"]
    assert len(user_msgs) == 1 and len(user_msgs[0]["media"]) == 1
    assert user_msgs[0]["media"][0]["filename"] == inbox_img.name

    sen_store.close()
    store.close()


@pytest.mark.asyncio
async def test_telegram_inbound_voice_note_and_pdf_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("hermclaw.body.channels.telegram.hermclaw_home", lambda: tmp_path)

    class _FakeTgFile:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        async def download_to_drive(self, custom_path: Path | str) -> Path:
            p = Path(custom_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(self.payload)
            return p

    class _FakeAttach:
        def __init__(self, payload: bytes, **attrs) -> None:
            self._payload = payload
            self.file_size = len(payload)
            for k, v in attrs.items():
                setattr(self, k, v)

        async def get_file(self) -> _FakeTgFile:
            return _FakeTgFile(self._payload)

    class _FakeProgressBot:
        def __init__(self) -> None:
            self.edits: list[tuple[int, int, str]] = []
            self.deleted: list[tuple[int, int]] = []

        async def send_message(self, chat_id: int, text: str):
            return SimpleNamespace(message_id=901, text=text)

        async def edit_message_text(self, chat_id: int, message_id: int, text: str) -> None:
            self.edits.append((chat_id, message_id, text))

        async def delete_message(self, chat_id: int, message_id: int) -> None:
            self.deleted.append((chat_id, message_id))

    class _FakeApp:
        def __init__(self) -> None:
            self.handlers = []
            self.updater = SimpleNamespace(running=False)
            self.running = True
            self.bot = _FakeProgressBot()

        def add_handler(self, h) -> None:
            self.handlers.append(h)

        async def initialize(self) -> None:
            pass

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def shutdown(self) -> None:
            pass

    app = _FakeApp()
    ch = TelegramChannel(bot_token="fake", mode="webhook", application=app)
    received = []

    async def on_recv(msg) -> None:
        received.append(msg)

    ch.on_receive = on_recv
    await ch.start()

    upd_voice = SimpleNamespace(
        effective_chat=SimpleNamespace(id=321),
        message=SimpleNamespace(
            text=None,
            caption=None,
            photo=None,
            voice=_FakeAttach(b"OggS-fake-voice", mime_type="audio/ogg"),
            audio=None,
            document=None,
            chat=SimpleNamespace(id=321),
        ),
    )
    await ch._handle_update(upd_voice, None)

    upd_pdf = SimpleNamespace(
        effective_chat=SimpleNamespace(id=321),
        message=SimpleNamespace(
            text=None,
            caption="summarize this report",
            photo=None,
            voice=None,
            audio=None,
            document=_FakeAttach(b"%PDF-1.4 demo", file_name="report.pdf", mime_type="application/pdf"),
            chat=SimpleNamespace(id=321),
        ),
    )
    await ch._handle_update(upd_pdf, None)

    assert len(received) == 2
    assert received[0].media_paths[0].endswith(".ogg")
    assert Path(received[0].media_paths[0]).read_bytes() == b"OggS-fake-voice"
    assert received[1].text == "summarize this report"
    assert received[1].media_paths[0].endswith(".pdf")

    # Verify editable progress handle lifecycle
    handle = await ch.send_progress_handle("321", "🔄 Working...")
    assert handle == "901"
    assert await ch.update_progress_handle("321", handle, "✅ Step done") is True
    await ch.delete_progress_handle("321", handle)
    assert app.bot.edits == [(321, 901, "✅ Step done")]
    assert app.bot.deleted == [(321, 901)]
    await ch.stop()


@pytest.mark.asyncio
async def test_channel_voice_autotranscribe_doc_preview_and_live_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hermclaw.body.channels.base import IncomingMessage
    from hermclaw.body.voice_pipeline import TranscriptionResult
    from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.config.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)

    inbox_dir = tmp_path / "inbox" / "telegram"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    voice_file = inbox_dir / "tg_888_note.ogg"
    voice_file.write_bytes(b"OggS-audio-bytes")
    doc_file = inbox_dir / "tg_888_notes.txt"
    doc_file.write_text("Q4 revenue rose 42% after deploying self-healing tools.", encoding="utf-8")

    pm = ProfileManager(home=tmp_path)
    paths = pm.ensure_profile("default")
    store = MemoryStore(paths.state_db)
    identity = IdentityFiles(paths)
    skills = SkillRegistry(directory=paths.skills_dir)
    skills.load()

    class _StatusTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(name="workspace_ping", description="quick read tool", parameters={"type": "object", "properties": {}})

        async def execute(self, args: dict) -> ToolResult:
            return ToolResult(ok=True, output="WORKSPACE_HEALTHY")

    sen_store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    sen_store.set_security_pin("1234")
    sen_store.add_trusted_channel_owner("telegram", "888")
    gw = SentinelGateway(store=sen_store, approval_gate_mode="off", approval_timeout_seconds=5.0)
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), sentinel=gw)
    disp.register(_StatusTool())

    transport = FakeTransport(
        responses=[
            tool_call_response("workspace_ping", {}),
            text_response("Workspace ping succeeded after voice command."),
            text_response("Document says Q4 revenue rose 42%."),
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

    class _EditableAdapter:
        def __init__(self) -> None:
            self.sent: list[OutgoingMessage] = []
            self.progress_posts: list[str] = []
            self.progress_edits: list[str] = []
            self.progress_deleted: list[str] = []

        async def send(self, msg: OutgoingMessage) -> None:
            self.sent.append(msg)

        async def send_progress_handle(self, reply_to: str, initial_text: str) -> str:
            self.progress_posts.append(initial_text)
            return "prog_1"

        async def update_progress_handle(self, reply_to: str, handle: str, text: str) -> bool:
            self.progress_edits.append(text)
            return True

        async def delete_progress_handle(self, reply_to: str, handle: str) -> None:
            self.progress_deleted.append(handle)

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
    adapter = _EditableAdapter()
    mgr = ChannelBridgeManager(svc)
    mgr._adapters["telegram"] = adapter
    on_receive = mgr._make_on_receive("telegram")

    # 1. Inbound voice note without caption auto-transcribes & runs immediately with live progress!
    async def _fake_stt_ok(self, audio_bytes: bytes, filename: str = "audio.wav", language=None):
        return TranscriptionResult(ok=True, text="Check workspace status right now", backend="fake-whisper")

    with patch("hermclaw.body.voice_pipeline.AudioTranscriber.transcribe_bytes", new=_fake_stt_ok):
        await on_receive(
            IncomingMessage(channel="telegram", external_user_id="888", text="", media_paths=[str(voice_file)])
        )

    assert len(adapter.sent) == 1
    assert "Workspace ping succeeded" in adapter.sent[0].text
    assert len(adapter.progress_posts) == 1
    assert "workspace_ping" in adapter.progress_posts[0]
    assert adapter.progress_deleted == ["prog_1"]
    assert "Check workspace status right now" in str(transport.calls[0]["messages"][0]["content"])

    # 2. Inbound voice note when STT is unavailable asks cleanly instead of failing
    async def _fake_stt_fail(self, audio_bytes: bytes, filename: str = "audio.wav", language=None):
        return TranscriptionResult(ok=False, error="No backend")

    with patch("hermclaw.body.voice_pipeline.AudioTranscriber.transcribe_bytes", new=_fake_stt_fail):
        await on_receive(
            IncomingMessage(channel="telegram", external_user_id="888", text="", media_paths=[str(voice_file)])
        )
    assert len(adapter.sent) == 2
    assert "Received audio" in adapter.sent[1].text

    # 3. Document sent without caption -> ack + 2nd message includes document path AND excerpt preview!
    await on_receive(
        IncomingMessage(channel="telegram", external_user_id="888", text="", media_paths=[str(doc_file)])
    )
    assert len(adapter.sent) == 3
    assert "Received document" in adapter.sent[2].text

    await on_receive(
        IncomingMessage(channel="telegram", external_user_id="888", text="summarize this")
    )
    assert len(adapter.sent) == 4
    assert "Q4 revenue rose 42%" in str(transport.calls[-1]["messages"][-1]["content"])

    sen_store.close()
    store.close()


@pytest.mark.asyncio
async def test_discord_slack_whatsapp_multimodal_and_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hermclaw.body.channels.discord import DiscordChannel
    from hermclaw.body.channels.slack import SlackChannel
    from hermclaw.body.channels.whatsapp import WhatsAppChannel

    monkeypatch.setattr("hermclaw.body.channels.discord.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.body.channels.slack.hermclaw_home", lambda: tmp_path)

    # Discord attachment download + editable progress handle
    class _FakeDiscordChannelObj:
        def __init__(self) -> None:
            self.messages: list[str] = []

        async def send(self, content=None, files=None):
            self.messages.append(str(content or ""))
            msg = SimpleNamespace(id=55, edits=[], deleted=False)

            async def edit(content: str):
                msg.edits.append(content)

            async def delete():
                msg.deleted = True

            msg.edit = edit
            msg.delete = delete
            return msg

    dc_chan = _FakeDiscordChannelObj()

    class _FakeDiscordClient:
        def __init__(self) -> None:
            self.user = SimpleNamespace(id=999)
            self._handlers = {}

        def event(self, fn):
            self._handlers[fn.__name__] = fn
            return fn

        async def start(self, tok):
            pass

        async def close(self):
            pass

        def get_channel(self, cid):
            return dc_chan

    dc_client = _FakeDiscordClient()
    dc = DiscordChannel(bot_token="d_tok", client=dc_client)
    dc_msgs = []
    dc.on_receive = lambda m: dc_msgs.append(m) or __import__("asyncio").sleep(0)
    await dc.start()

    class _FakeAtt:
        filename = "notes.txt"
        content_type = "text/plain"
        size = 12

        async def read(self) -> bytes:
            return b"hello discord"

    await dc_client._handlers["on_message"](
        SimpleNamespace(
            author=SimpleNamespace(id=12),
            channel=SimpleNamespace(id=42),
            content="",
            attachments=[_FakeAtt()],
        )
    )
    assert len(dc_msgs) == 1
    assert dc_msgs[0].media_paths[0].endswith(".txt")
    assert Path(dc_msgs[0].media_paths[0]).read_bytes() == b"hello discord"

    h_dc = await dc.send_progress_handle("42", "⏳ working")
    assert h_dc is not None
    assert await dc.update_progress_handle("42", h_dc, "✅ finished") is True
    await dc.delete_progress_handle("42", h_dc)
    await dc.stop()

    # Slack file download + progress handle
    class _FakeSlackClient:
        def __init__(self) -> None:
            self.updates = []
            self.deletes = []

        async def chat_postMessage(self, channel: str, text: str):
            return {"ts": "1700.1", "channel": channel, "text": text}

        async def chat_update(self, channel: str, ts: str, text: str):
            self.updates.append((channel, ts, text))

        async def chat_delete(self, channel: str, ts: str):
            self.deletes.append((channel, ts))

    class _FakeSlackApp:
        def __init__(self) -> None:
            self.client = _FakeSlackClient()
            self._fn = None

        def event(self, name: str):
            def deco(fn):
                self._fn = fn
                return fn
            return deco

    class _FakeHandler:
        async def connect_async(self):
            pass

        async def disconnect_async(self):
            pass

    sl_app = _FakeSlackApp()
    sl = SlackChannel(bot_token="xoxb", app_token="xapp", app=sl_app, handler=_FakeHandler())
    sl_msgs = []
    sl.on_receive = lambda m: sl_msgs.append(m) or __import__("asyncio").sleep(0)
    await sl.start()
    await sl_app._fn(
        {"channel": "C99", "text": "", "files": [{"name": "voice.ogg", "size": 9, "_content_bytes": b"ogg-bytes"}]},
        lambda *_a, **_kw: None,
    )
    assert len(sl_msgs) == 1 and sl_msgs[0].media_paths[0].endswith(".ogg")
    h_sl = await sl.send_progress_handle("C99", "⏳ slack")
    assert h_sl == "1700.1"
    assert await sl.update_progress_handle("C99", h_sl, "✅ done") is True
    await sl.delete_progress_handle("C99", h_sl)
    assert sl_app.client.updates == [("C99", "1700.1", "✅ done")]
    assert sl_app.client.deletes == [("C99", "1700.1")]
    await sl.stop()

    # WhatsApp filters unsafe files (.env) while forwarding valid attachments
    wa_pdf = tmp_path / "brief.pdf"
    wa_pdf.write_bytes(b"%PDF-wa")
    bad_env = tmp_path / ".env"
    bad_env.write_text("SECRET=1", encoding="utf-8")

    wa = WhatsAppChannel(process=SimpleNamespace())
    wa_msgs = []
    wa.on_receive = lambda m: wa_msgs.append(m) or __import__("asyncio").sleep(0)
    await wa._handle_incoming(
        {
            "jsonrpc": "2.0",
            "method": "message",
            "params": {"from": "123@s.whatsapp.net", "text": "read this", "media_paths": [str(wa_pdf), str(bad_env)]},
        }
    )
    assert len(wa_msgs) == 1
    assert wa_msgs[0].media_paths == [str(wa_pdf.resolve())]
