"""Streaming Voice Pipeline: Energy/WebRTC VAD, Microphone Capture, Multi-Backend STT, and Interruptible TTS.

Designed cleanly so core VAD framing and WAV encoding use zero mandatory third-party
libraries (pure stdlib wave/struct/math), while automatically using faster-whisper,
edge-tts, webrtcvad, sounddevice, pyaudio, Groq Whisper, or OpenAI Whisper when available.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import importlib.util
import io
import math
import os
import platform
import shutil
import struct
import subprocess
import tempfile
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Deque, Optional

import httpx
import structlog

logger = structlog.get_logger(__name__)

# Voice preset map shared with TTSTool
VOICE_PRESETS: dict[str, str] = {
    "en-male": "en-US-GuyNeural",
    "en-female": "en-US-JennyNeural",
    "en-uk-male": "en-GB-RyanNeural",
    "en-uk-female": "en-GB-SoniaNeural",
    "en-au-female": "en-AU-NatashaNeural",
    "en-in-male": "en-IN-PrabhatNeural",
    "en-in-female": "en-IN-NeerjaNeural",
    "es-female": "es-ES-ElviraNeural",
    "fr-female": "fr-FR-DeniseNeural",
    "de-male": "de-DE-ConradNeural",
    "ja-female": "ja-JP-NanamiNeural",
    "zh-female": "zh-CN-XiaoxiaoNeural",
    "ko-female": "ko-KR-SunHiNeural",
    "hi-female": "hi-IN-SwaraNeural",
    "hi-male": "hi-IN-MadhurNeural",
    "ta-male": "ta-IN-ValluvarNeural",
}


def pcm16_rms(frame: bytes) -> float:
    """Compute RMS amplitude of 16-bit signed little-endian PCM bytes."""
    sample_count = len(frame) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack_from(f"<{sample_count}h", frame)
    mean_sq = sum(s * s for s in samples) / sample_count
    return math.sqrt(mean_sq)


def encode_wav_pcm16(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw PCM-16 mono/stereo bytes in an in-memory RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


@dataclasses.dataclass
class VadConfig:
    sample_rate: int = 16000
    frame_ms: int = 30
    energy_threshold: float = 450.0
    adaptive: bool = True
    noise_floor_alpha: float = 0.92
    speech_multiplier: float = 2.6
    pre_roll_ms: int = 150
    silence_hangover_ms: int = 750
    min_speech_ms: int = 210
    max_utterance_s: float = 25.0
    webrtc_mode: int = 2

    @property
    def frame_bytes(self) -> int:
        return int(self.sample_rate * self.frame_ms / 1000) * 2


class VoiceActivityDetector:
    """Hybrid Energy + optional WebRTC Voice Activity Detector for 16-bit PCM frames."""

    def __init__(self, config: Optional[VadConfig] = None) -> None:
        self.config = config or VadConfig()
        self.noise_floor: float = self.config.energy_threshold / max(self.config.speech_multiplier, 1.0)
        self._webrtc_vad: Any = None
        try:
            import webrtcvad  # type: ignore[import-not-found]
            if self.config.sample_rate in (8000, 16000, 32000, 48000) and self.config.frame_ms in (10, 20, 30):
                self._webrtc_vad = webrtcvad.Vad(self.config.webrtc_mode)
        except Exception:
            self._webrtc_vad = None

    def is_speech(self, frame: bytes) -> bool:
        """Return True if the PCM-16 frame likely contains human speech."""
        rms = pcm16_rms(frame)
        threshold = self.config.energy_threshold
        if self.config.adaptive:
            threshold = max(self.config.energy_threshold, self.noise_floor * self.config.speech_multiplier)

        energy_hit = rms >= threshold
        if self._webrtc_vad is not None and len(frame) == self.config.frame_bytes:
            try:
                webrtc_hit = bool(self._webrtc_vad.is_speech(frame, self.config.sample_rate))
                active = webrtc_hit and energy_hit
            except Exception:
                active = energy_hit
        else:
            active = energy_hit

        if not active and self.config.adaptive:
            # Slowly adapt ambient noise floor during non-speech segments
            alpha = self.config.noise_floor_alpha
            self.noise_floor = alpha * self.noise_floor + (1.0 - alpha) * rms

        return active


class UtteranceSegmenter:
    """Segments a continuous PCM-16 audio stream into complete WAV utterances."""

    def __init__(
        self,
        vad: Optional[VoiceActivityDetector] = None,
        on_speech_start: Optional[Callable[[], None]] = None,
    ) -> None:
        self.vad = vad or VoiceActivityDetector()
        self.cfg = self.vad.config
        self.on_speech_start = on_speech_start
        self._pending = bytearray()
        pre_frames = max(1, self.cfg.pre_roll_ms // self.cfg.frame_ms)
        self._pre_roll: Deque[bytes] = collections.deque(maxlen=pre_frames)
        self._active_frames: list[bytes] = []
        self._speaking = False
        self._speech_frames_count = 0
        self._silence_frames_count = 0
        self._hangover_frames = max(1, self.cfg.silence_hangover_ms // self.cfg.frame_ms)
        self._min_speech_frames = max(1, self.cfg.min_speech_ms // self.cfg.frame_ms)
        self._max_frames = max(1, int(self.cfg.max_utterance_s * 1000 / self.cfg.frame_ms))

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def push_pcm(self, chunk: bytes) -> list[bytes]:
        """Feed PCM-16 bytes and return any completed WAV utterance payloads."""
        if not chunk:
            return []
        self._pending.extend(chunk)
        frame_bytes = self.cfg.frame_bytes
        completed: list[bytes] = []

        while len(self._pending) >= frame_bytes:
            frame = bytes(self._pending[:frame_bytes])
            del self._pending[:frame_bytes]
            emitted = self._process_frame(frame)
            if emitted is not None:
                completed.append(emitted)

        return completed

    def _process_frame(self, frame: bytes) -> Optional[bytes]:
        speech = self.vad.is_speech(frame)

        if not self._speaking:
            if speech:
                self._speaking = True
                self._speech_frames_count = 1
                self._silence_frames_count = 0
                self._active_frames = list(self._pre_roll) + [frame]
                self._pre_roll.clear()
                if self.on_speech_start is not None:
                    try:
                        self.on_speech_start()
                    except Exception:
                        pass
            else:
                self._pre_roll.append(frame)
            return None

        # Inside active speech utterance
        self._active_frames.append(frame)
        if speech:
            self._speech_frames_count += 1
            self._silence_frames_count = 0
        else:
            self._silence_frames_count += 1

        if self._silence_frames_count >= self._hangover_frames or len(self._active_frames) >= self._max_frames:
            return self._finalize()
        return None

    def flush(self) -> Optional[bytes]:
        """Emit any in-progress utterance (e.g. on push-to-talk release or EOF)."""
        if self._pending:
            frame_bytes = self.cfg.frame_bytes
            padded = bytes(self._pending) + b"\x00" * max(0, frame_bytes - len(self._pending))
            self._pending.clear()
            emitted = self._process_frame(padded[:frame_bytes])
            if emitted is not None:
                return emitted
        if self._speaking:
            return self._finalize()
        return None

    def _finalize(self) -> Optional[bytes]:
        frames = self._active_frames
        speech_count = self._speech_frames_count
        self._active_frames = []
        self._speaking = False
        self._speech_frames_count = 0
        self._silence_frames_count = 0
        if speech_count < self._min_speech_frames:
            return None
        return encode_wav_pcm16(b"".join(frames), sample_rate=self.cfg.sample_rate, channels=1)


def detect_voice_capabilities() -> dict[str, Any]:
    """Inspect available microphone, VAD, STT, and TTS backends without side effects."""
    has_sd = importlib.util.find_spec("sounddevice") is not None
    has_pa = importlib.util.find_spec("pyaudio") is not None
    has_webrtcvad = importlib.util.find_spec("webrtcvad") is not None
    has_fw = importlib.util.find_spec("faster_whisper") is not None
    has_edge_tts = importlib.util.find_spec("edge_tts") is not None

    stt = []
    if has_fw:
        stt.append("faster-whisper")
    if os.environ.get("GROQ_API_KEY"):
        stt.append("groq-whisper")
    if os.environ.get("OPENAI_API_KEY"):
        stt.append("openai-whisper")
    if shutil.which("whisper"):
        stt.append("whisper-cli")

    tts = []
    if has_edge_tts:
        tts.append("edge-tts")
    sys_name = platform.system()
    if sys_name == "Windows":
        tts.append("windows-sapi")
    elif sys_name == "Darwin":
        tts.append("macos-say")
    elif shutil.which("espeak"):
        tts.append("espeak")

    return {
        "microphone_backends": [b for b, ok in (("sounddevice", has_sd), ("pyaudio", has_pa)) if ok],
        "vad_backends": ["energy"] + (["webrtcvad"] if has_webrtcvad else []),
        "stt_backends": stt,
        "tts_backends": tts,
        "has_live_mic": has_sd or has_pa,
        "has_stt": len(stt) > 0,
        "has_tts": len(tts) > 0,
    }


class MicrophoneCapture:
    """Async streaming microphone capture yielding PCM-16 mono frames via sounddevice or pyaudio."""

    def __init__(self, sample_rate: int = 16000, frame_ms: int = 30) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.blocksize = int(sample_rate * frame_ms / 1000)
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stream: Any = None
        self._pa: Any = None
        self._running = False

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if importlib.util.find_spec("sounddevice") is not None:
            import sounddevice as sd  # type: ignore[import-not-found]

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                if not self._running or self._loop is None:
                    return
                raw = bytes(indata)
                try:
                    self._loop.call_soon_threadsafe(self._queue.put_nowait, raw)
                except Exception:
                    pass

            self._running = True
            self._stream = sd.RawInputStream(
                samplerate=self.sample_rate,
                blocksize=self.blocksize,
                channels=1,
                dtype="int16",
                callback=_callback,
            )
            self._stream.start()
            return

        if importlib.util.find_spec("pyaudio") is not None:
            import pyaudio  # type: ignore[import-not-found]

            def _pa_callback(in_data: bytes, frame_count: int, time_info: Any, status_flags: int) -> tuple[None, int]:
                if self._running and self._loop is not None and in_data:
                    try:
                        self._loop.call_soon_threadsafe(self._queue.put_nowait, bytes(in_data))
                    except Exception:
                        pass
                return (None, pyaudio.paContinue)

            self._running = True
            self._pa = pyaudio.PyAudio()
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=self.sample_rate,
                input=True,
                frames_per_buffer=self.blocksize,
                stream_callback=_pa_callback,
            )
            self._stream.start_stream()
            return

        raise RuntimeError(
            "No live microphone backend installed. Install `sounddevice` (or `pyaudio`) for live audio capture."
        )

    async def read_chunk(self, timeout: float = 0.5) -> Optional[bytes]:
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                if hasattr(self._stream, "stop_stream"):
                    self._stream.stop_stream()
                elif hasattr(self._stream, "stop"):
                    self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


@dataclasses.dataclass
class TranscriptionResult:
    ok: bool
    text: str = ""
    backend: str = ""
    error: Optional[str] = None


_WHISPER_MODEL_CACHE: dict[tuple[str, str], Any] = {}


def _get_whisper_model(model_name: str, compute_type: str = "int8") -> Any:
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]

    key = (model_name, compute_type)
    model = _WHISPER_MODEL_CACHE.get(key)
    if model is None:
        model = WhisperModel(model_name, compute_type=compute_type)
        _WHISPER_MODEL_CACHE[key] = model
    return model


class AudioTranscriber:
    """Multi-backend Speech-to-Text transcriber supporting local and cloud Whisper."""

    async def transcribe_bytes(
        self,
        audio_bytes: bytes,
        filename: str = "audio.wav",
        language: Optional[str] = None,
    ) -> TranscriptionResult:
        if not audio_bytes:
            return TranscriptionResult(ok=False, error="Empty audio payload.")

        suffix = Path(filename).suffix.lower() or ".wav"

        # 1. Local faster-whisper
        if importlib.util.find_spec("faster_whisper") is not None:
            try:
                text = await asyncio.to_thread(self._run_faster_whisper, audio_bytes, suffix, language)
                return TranscriptionResult(ok=True, text=text, backend="faster-whisper")
            except Exception as exc:
                logger.warning("stt.faster_whisper_failed", error=str(exc))

        # 2. Groq Whisper (fast & generous tier)
        groq_key = os.environ.get("GROQ_API_KEY")
        if groq_key:
            res = await self._openai_compatible_whisper(
                audio_bytes=audio_bytes,
                filename=filename,
                endpoint="https://api.groq.com/openai/v1/audio/transcriptions",
                api_key=groq_key,
                model="whisper-large-v3-turbo",
                backend="groq-whisper",
                language=language,
            )
            if res.ok:
                return res
            logger.warning("stt.groq_failed", error=res.error)

        # 3. OpenAI Whisper
        openai_key = os.environ.get("OPENAI_API_KEY")
        if openai_key:
            res = await self._openai_compatible_whisper(
                audio_bytes=audio_bytes,
                filename=filename,
                endpoint="https://api.openai.com/v1/audio/transcriptions",
                api_key=openai_key,
                model="whisper-1",
                backend="openai-whisper",
                language=language,
            )
            if res.ok:
                return res
            logger.warning("stt.openai_failed", error=res.error)

        # 4. Local whisper CLI fallback
        if shutil.which("whisper"):
            res = await self._run_whisper_cli(audio_bytes, suffix, language)
            if res.ok:
                return res
            return res

        return TranscriptionResult(
            ok=False,
            error=(
                "No transcription backend available. Configure GROQ_API_KEY / OPENAI_API_KEY "
                "or install `faster-whisper` (`pip install faster-whisper`)."
            ),
        )

    @staticmethod
    def _run_faster_whisper(audio_bytes: bytes, suffix: str, language: Optional[str]) -> str:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
            tf.write(audio_bytes)
            temp_path = Path(tf.name)
        try:
            model_name = os.environ.get("HERMCLAW_WHISPER_MODEL", "base")
            model = _get_whisper_model(model_name, compute_type="int8")
            segments, _info = model.transcribe(str(temp_path), language=language or None)
            return " ".join(seg.text.strip() for seg in segments).strip()
        finally:
            temp_path.unlink(missing_ok=True)

    @staticmethod
    async def _openai_compatible_whisper(
        audio_bytes: bytes,
        filename: str,
        endpoint: str,
        api_key: str,
        model: str,
        backend: str,
        language: Optional[str],
    ) -> TranscriptionResult:
        mime = "audio/wav" if filename.lower().endswith(".wav") else "application/octet-stream"
        data: dict[str, str] = {"model": model}
        if language:
            data["language"] = language
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {api_key}"},
                    files={"file": (filename, audio_bytes, mime)},
                    data=data,
                )
                resp.raise_for_status()
                payload = resp.json()
            return TranscriptionResult(ok=True, text=str(payload.get("text", "")).strip(), backend=backend)
        except Exception as exc:
            return TranscriptionResult(ok=False, backend=backend, error=f"{backend} error: {exc}")

    @staticmethod
    async def _run_whisper_cli(audio_bytes: bytes, suffix: str, language: Optional[str]) -> TranscriptionResult:
        with tempfile.TemporaryDirectory(prefix="hermclaw_stt_") as tmpdir:
            audio_file = Path(tmpdir) / f"input{suffix}"
            audio_file.write_bytes(audio_bytes)
            cmd = ["whisper", str(audio_file), "--output_format", "txt", "--output_dir", tmpdir]
            if language:
                cmd.extend(["--language", language])
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass
                    return TranscriptionResult(ok=False, backend="whisper-cli", error="whisper-cli timed out")
                if proc.returncode != 0:
                    return TranscriptionResult(ok=False, backend="whisper-cli", error=stderr.decode(errors="replace")[:300])
                txt_path = audio_file.with_suffix(".txt")
                text = txt_path.read_text(encoding="utf-8").strip() if txt_path.exists() else stdout.decode(errors="replace").strip()
                return TranscriptionResult(ok=True, text=text, backend="whisper-cli")
            except Exception as exc:
                return TranscriptionResult(ok=False, backend="whisper-cli", error=str(exc))


async def synthesize_speech_bytes(
    text: str,
    voice: str = "en-female",
    rate: str = "+0%",
) -> tuple[bytes, str]:
    """Synthesize text to audio bytes + MIME type without spawning orphaned GUI apps."""
    if not text.strip():
        raise ValueError("Cannot synthesize empty text.")
    resolved_voice = VOICE_PRESETS.get(voice, voice)

    if importlib.util.find_spec("edge_tts") is not None:
        import edge_tts  # type: ignore[import-not-found]

        communicate = edge_tts.Communicate(text, resolved_voice, rate=rate)
        buf = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                buf.extend(chunk.get("data", b""))
        if buf:
            return bytes(buf), "audio/mpeg"

    system = platform.system()
    if system == "Windows":
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = Path(tf.name)
        try:
            env = os.environ.copy()
            env["HERMCLAW_TTS_TEXT"] = text[:2000]
            env["HERMCLAW_TTS_OUT"] = str(wav_path)
            ps_script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.SetOutputToWaveFile($env:HERMCLAW_TTS_OUT); "
                "$s.Speak($env:HERMCLAW_TTS_TEXT); "
                "$s.Dispose()"
            )
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=30)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise
            if proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 44:
                return wav_path.read_bytes(), "audio/wav"
        finally:
            wav_path.unlink(missing_ok=True)
    elif system == "Darwin" and shutil.which("say"):
        with tempfile.NamedTemporaryFile(suffix=".aiff", delete=False) as tf:
            aiff_path = Path(tf.name)
        try:
            proc = await asyncio.create_subprocess_exec(
                "say", "-o", str(aiff_path), text[:2000],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=30)
            if proc.returncode == 0 and aiff_path.exists():
                return aiff_path.read_bytes(), "audio/aiff"
        finally:
            aiff_path.unlink(missing_ok=True)
    elif shutil.which("espeak"):
        proc = await asyncio.create_subprocess_exec(
            "espeak", "--stdout", text[:2000],
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        if proc.returncode == 0 and stdout:
            return stdout, "audio/wav"

    raise RuntimeError("No TTS synthesizer succeeded on this host (install `edge-tts` for best quality).")


class VoicePlayer:
    """Async audio playback controller supporting instant barge-in cancellation."""

    def __init__(self) -> None:
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._temp_file: Optional[Path] = None
        self.is_speaking = False

    async def play_text(self, text: str, voice: str = "en-female", rate: str = "+0%") -> bool:
        """Synthesize and play `text`; returns True if finished, False if interrupted/failed."""
        await self.stop()
        try:
            audio_bytes, media_type = await synthesize_speech_bytes(text, voice=voice, rate=rate)
        except Exception as exc:
            logger.debug("voice_player.synthesize_failed", error=str(exc))
            return False

        suffix = ".wav" if "wav" in media_type else (".aiff" if "aiff" in media_type else ".mp3")
        with tempfile.NamedTemporaryFile(prefix="hermclaw_play_", suffix=suffix, delete=False) as tf:
            tf.write(audio_bytes)
            temp_path = Path(tf.name)
        self._temp_file = temp_path

        cmd = self._build_play_command(temp_path, suffix)
        if cmd is None:
            self._cleanup_temp()
            return False

        self.is_speaking = True
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            rc = await self._proc.wait()
            return rc == 0 and self.is_speaking
        except asyncio.CancelledError:
            await self.stop()
            raise
        except Exception as exc:
            logger.debug("voice_player.play_failed", error=str(exc))
            return False
        finally:
            self.is_speaking = False
            self._proc = None
            self._cleanup_temp()

    @staticmethod
    def _build_play_command(path: Path, suffix: str) -> Optional[list[str]]:
        system = platform.system()
        if system == "Windows":
            if suffix == ".wav":
                safe = str(path).replace("'", "''")
                return [
                    "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    f"(New-Object System.Media.SoundPlayer '{safe}').PlaySync()",
                ]
            if shutil.which("ffplay"):
                return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
        elif system == "Darwin" and shutil.which("afplay"):
            return ["afplay", str(path)]
        elif shutil.which("ffplay"):
            return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
        elif shutil.which("aplay") and suffix == ".wav":
            return ["aplay", str(path)]
        return None

    async def stop(self) -> None:
        """Immediately halt active audio playback (used for barge-in)."""
        self.is_speaking = False
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=1.0)
            except Exception:
                try:
                    self._proc.kill()
                    await self._proc.wait()
                except Exception:
                    pass
        self._proc = None
        self._cleanup_temp()

    def _cleanup_temp(self) -> None:
        if self._temp_file is not None:
            try:
                self._temp_file.unlink(missing_ok=True)
            except Exception:
                pass
            self._temp_file = None
