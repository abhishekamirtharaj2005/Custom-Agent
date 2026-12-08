"""Tests for streaming voice pipeline (VAD, barge-in, STT/TTS) and Dashboard voice endpoints."""

from __future__ import annotations

import asyncio
import base64
import io
import shutil
import struct
import wave
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from hermclaw.body.voice_assistant import VoiceAssistantSession
from hermclaw.body.voice_pipeline import (
    AudioTranscriber,
    TranscriptionResult,
    UtteranceSegmenter,
    VadConfig,
    VoiceActivityDetector,
    detect_voice_capabilities,
    encode_wav_pcm16,
    pcm16_rms,
)
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


def _make_pcm_frame(amplitude: int, sample_rate: int = 16000, frame_ms: int = 30) -> bytes:
    count = int(sample_rate * frame_ms / 1000)
    return struct.pack(f"<{count}h", *([amplitude] * count))


def test_pcm16_rms_and_encode_wav_roundtrip():
    silence = _make_pcm_frame(0)
    assert pcm16_rms(silence) == 0.0

    loud = _make_pcm_frame(2000)
    assert pcm16_rms(loud) == pytest.approx(2000.0)

    wav_bytes = encode_wav_pcm16(loud, sample_rate=16000, channels=1)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(wf.getnframes()) == loud


def test_vad_energy_and_adaptive_noise_floor():
    cfg = VadConfig(energy_threshold=450.0, adaptive=True, noise_floor_alpha=0.5, speech_multiplier=2.5)
    vad = VoiceActivityDetector(cfg)
    vad._webrtc_vad = None  # Force deterministic energy check even if webrtcvad is installed

    quiet = _make_pcm_frame(80)
    speech = _make_pcm_frame(2200)

    assert vad.is_speech(quiet) is False
    assert vad.is_speech(speech) is True

    # Slowly raise ambient noise around 300; adaptive floor (~300 * 2.5 = 750) should reject moderate spikes (~600)
    medium_noise = _make_pcm_frame(350)
    for _ in range(10):
        vad.is_speech(medium_noise)
    assert vad.is_speech(_make_pcm_frame(500)) is False
    assert vad.is_speech(speech) is True


def test_utterance_segmenter_emits_wav_and_ignores_short_glitches():
    cfg = VadConfig(
        sample_rate=16000,
        frame_ms=30,
        energy_threshold=400.0,
        adaptive=False,
        pre_roll_ms=60,
        silence_hangover_ms=90,
        min_speech_ms=120,
    )
    vad = VoiceActivityDetector(cfg)
    vad._webrtc_vad = None

    started_calls: list[bool] = []
    segmenter = UtteranceSegmenter(vad=vad, on_speech_start=lambda: started_calls.append(True))

    silence = _make_pcm_frame(0)
    speech = _make_pcm_frame(2500)

    # 1. Short 2-frame glitch (< 120ms min_speech_ms) + hangover -> suppressed
    for f in [silence, silence, speech, speech, silence, silence, silence]:
        assert segmenter.push_pcm(f) == []

    # 2. Real 5-frame utterance (150ms >= 120ms) + 3-frame hangover -> emits WAV
    started_calls.clear()
    emitted: list[bytes] = []
    for f in [silence, silence] + [speech] * 5 + [silence] * 3:
        emitted.extend(segmenter.push_pcm(f))

    assert len(started_calls) == 1
    assert len(emitted) == 1
    with wave.open(io.BytesIO(emitted[0]), "rb") as wf:
        # Includes pre-roll (2 frames) + speech (5 frames) + hangover (3 frames) = 10 frames * 480 samples
        assert wf.getframerate() == 16000
        assert wf.getnframes() >= 5 * 480

    # 3. Partial mid-speech flush emits WAV too
    for f in [speech] * 5:
        segmenter.push_pcm(f)
    flushed = segmenter.flush()
    assert flushed is not None
    assert flushed.startswith(b"RIFF")


def test_detect_voice_capabilities_shape():
    caps = detect_voice_capabilities()
    assert "vad_backends" in caps
    assert "energy" in caps["vad_backends"]
    assert isinstance(caps["stt_backends"], list)
    assert isinstance(caps["tts_backends"], list)


@pytest.mark.asyncio
async def test_audio_transcriber_unconfigured_and_mocked_groq(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None if name == "faster_whisper" else object())
    monkeypatch.setattr(shutil, "which", lambda cmd: None if cmd == "whisper" else f"/usr/bin/{cmd}")

    wav = encode_wav_pcm16(_make_pcm_frame(1200), sample_rate=16000)
    transcriber = AudioTranscriber()

    res_missing = await transcriber.transcribe_bytes(wav)
    assert res_missing.ok is False
    assert "GROQ_API_KEY" in (res_missing.error or "")

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"text": "check project status"}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

        async def post(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_key")
    monkeypatch.setattr("hermclaw.body.voice_pipeline.httpx.AsyncClient", _FakeAsyncClient)

    res_ok = await transcriber.transcribe_bytes(wav, filename="mic.wav")
    assert res_ok.ok is True
    assert res_ok.backend == "groq-whisper"
    assert res_ok.text == "check project status"


class _FakeMic:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read_chunk(self, timeout: float = 0.5) -> Optional[bytes]:
        if not self._chunks:
            await asyncio.sleep(0.01)
            return None
        return self._chunks.pop(0)


class _StubPlayer:
    def __init__(self) -> None:
        self.stop_called = False
        self.is_speaking = False
        self._stop_event = asyncio.Event()

    async def play_text(self, text: str, voice: str = "en-female", rate: str = "+0%") -> bool:
        self.is_speaking = True
        self._stop_event.clear()
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
            return False
        except asyncio.TimeoutError:
            return True
        finally:
            self.is_speaking = False

    async def stop(self) -> None:
        self.stop_called = True
        self.is_speaking = False
        self._stop_event.set()


class _StubTranscriber:
    def __init__(self, text: str) -> None:
        self._text = text
        self.calls: int = 0

    async def transcribe_bytes(self, audio_bytes: bytes, filename: str = "audio.wav", language: Optional[str] = None):
        self.calls += 1
        assert audio_bytes.startswith(b"RIFF")
        return TranscriptionResult(ok=True, text=self._text, backend="stub")


@pytest.mark.asyncio
async def test_voice_assistant_mic_vad_and_barge_in():
    silence = _make_pcm_frame(0)
    speech = _make_pcm_frame(2800)

    # 1. Test _listen_from_mic
    mic_chunks = [silence, silence] + [speech] * 8 + [silence] * 30
    stub_stt = _StubTranscriber("hello hermclaw")
    session = VoiceAssistantSession(
        agent_runtime=None,
        vad_threshold=400.0,
        listen_timeout=2.0,
        transcriber=stub_stt,
        player=_StubPlayer(),
    )
    session._vad._webrtc_vad = None
    session.is_running = True

    heard = await session._listen_from_mic(_FakeMic(mic_chunks))
    assert heard == "hello hermclaw"
    assert stub_stt.calls == 1

    # 2. Test speak_with_barge_in stops playback and returns interrupting phrase
    player = _StubPlayer()
    barge_stt = _StubTranscriber("stop right there")
    session2 = VoiceAssistantSession(
        agent_runtime=None,
        barge_in=True,
        vad_threshold=400.0,
        listen_timeout=2.0,
        transcriber=barge_stt,
        player=player,
    )
    session2._vad._webrtc_vad = None

    barge_chunks = [silence, silence] + [speech] * 8 + [silence] * 30
    interruption = await session2.speak_with_barge_in("Long explanation text...", mic=_FakeMic(barge_chunks))
    assert player.stop_called is True
    assert interruption == "stop right there"


def test_dashboard_voice_rest_and_ws_endpoints(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    svc = DashboardService()

    async def _fake_create_session(title: Optional[str] = None) -> str:
        return "sess_voice_1"

    async def _fake_send_message(session_id: str, message: str, model=None, provider=None) -> dict[str, Any]:
        return {
            "text": f"Echoed: {message}",
            "elapsed_seconds": 0.12,
            "output_tokens": 5,
        }

    monkeypatch.setattr(svc, "create_session", _fake_create_session)
    monkeypatch.setattr(svc, "send_message", _fake_send_message)

    async def _fake_transcribe(self, audio_bytes: bytes, filename: str = "audio.wav", language=None):
        if filename == "fail.wav":
            return TranscriptionResult(ok=False, error="mock stt unavailable")
        return TranscriptionResult(ok=True, text="run diagnostics", backend="mock-stt")

    async def _fake_synth(text: str, voice: str = "en-female", rate: str = "+0%") -> tuple[bytes, str]:
        return b"RIFFfakewavbytes", "audio/wav"

    monkeypatch.setattr(AudioTranscriber, "transcribe_bytes", _fake_transcribe)
    monkeypatch.setattr("hermclaw.body.voice_pipeline.synthesize_speech_bytes", _fake_synth)

    app = create_dashboard_app(service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    # 1. Status endpoint + UI markup check
    st = client.get("/api/voice/status")
    assert st.status_code == 200
    assert "vad_backends" in st.json()

    ui_html = (Path(__file__).resolve().parents[1] / "hermclaw" / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
    assert "btn-mic-ptt" in ui_html
    assert "btn-voice-autospeak" in ui_html
    assert "btn-voice-stop" in ui_html

    # 2. REST Transcribe (success & error & empty)
    wav_payload = encode_wav_pcm16(_make_pcm_frame(1500), sample_rate=16000)
    up_ok = client.post("/api/voice/transcribe", files={"file": ("ptt.wav", wav_payload, "audio/wav")})
    assert up_ok.status_code == 200
    assert up_ok.json() == {"ok": True, "text": "run diagnostics", "backend": "mock-stt"}

    up_fail = client.post("/api/voice/transcribe", files={"file": ("fail.wav", wav_payload, "audio/wav")})
    assert up_fail.status_code == 422

    up_empty = client.post("/api/voice/transcribe", files={"file": ("empty.wav", b"", "audio/wav")})
    assert up_empty.status_code == 400

    # 3. REST Synthesize
    syn = client.post("/api/voice/synthesize", json={"text": "Hello voice", "voice": "en-female"})
    assert syn.status_code == 200
    assert syn.headers["content-type"].startswith("audio/wav")
    assert syn.content == b"RIFFfakewavbytes"

    # 4. WebSocket /ws/voice
    b64_wav = base64.b64encode(wav_payload).decode("ascii")
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        ws.send_json({"type": "audio_b64", "data": b64_wav, "filename": "mic.wav", "speak": True})
        msg1 = ws.receive_json()
        assert msg1 == {"type": "transcript", "text": "run diagnostics", "backend": "mock-stt"}

        msg2 = ws.receive_json()
        assert msg2["type"] == "response"
        assert msg2["session_id"] == "sess_voice_1"
        assert msg2["text"] == "Echoed: run diagnostics"
        assert base64.b64decode(msg2["audio_b64"]) == b"RIFFfakewavbytes"

        ws.send_json({"type": "barge_in"})
        assert ws.receive_json() == {"type": "barge_in_ack"}


@pytest.mark.asyncio
async def test_transcription_tool_delegates_to_audio_transcriber(monkeypatch, tmp_path: Path):
    from hermclaw.tools.tts_tool import TranscriptionTool

    wav_file = tmp_path / "clip.wav"
    wav_file.write_bytes(encode_wav_pcm16(_make_pcm_frame(1400), sample_rate=16000))

    async def _fake_transcribe(self, audio_bytes: bytes, filename: str = "audio.wav", language=None):
        assert filename == "clip.wav"
        assert language == "en"
        return TranscriptionResult(ok=True, text="delegated stt works", backend="mock-stt")

    monkeypatch.setattr(AudioTranscriber, "transcribe_bytes", _fake_transcribe)

    tool = TranscriptionTool()
    res = await tool.execute({"path": str(wav_file), "language": "en"})
    assert res.ok is True
    assert "delegated stt works" in res.output
    assert res.metadata.get("backend") == "mock-stt"
