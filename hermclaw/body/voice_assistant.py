"""Hands-Free Voice Assistant: Ambient listening loop and audio interaction ('Jarvis' mode).

Coordinates:
- Speech input capture (microphone or push-to-talk fallback)
- Audio transcription (STT)
- Agent turn execution (LLM + tools)
- Text-to-speech spoken responses (TTS)
"""

from __future__ import annotations

import asyncio
import os
import platform
import sys
import time
from typing import Any, Callable, Coroutine, Optional

import structlog

logger = structlog.get_logger(__name__)

# Trigger wake phrases
WAKE_WORDS = ["hey hermclaw", "hermclaw", "jarvis", "assistant"]
EXIT_PHRASES = ["exit", "quit", "goodbye", "stop listening", "bye hermclaw"]


class VoiceAssistantSession:
    """Manages an active hands-free voice interaction session."""

    def __init__(
        self,
        agent_runtime: Any,
        wake_word_enabled: bool = True,
        voice_preset: str = "en-female",
        listen_timeout: float = 10.0,
        use_mic: bool = True,
        barge_in: bool = True,
        vad_threshold: float = 450.0,
        transcriber: Optional[Any] = None,
        player: Optional[Any] = None,
    ) -> None:
        from hermclaw.body.voice_pipeline import AudioTranscriber, VadConfig, VoiceActivityDetector, VoicePlayer

        self.runtime = agent_runtime
        self.wake_word_enabled = wake_word_enabled
        self.voice_preset = voice_preset
        self.listen_timeout = listen_timeout
        self.use_mic = use_mic
        self.barge_in = barge_in
        self.vad_threshold = vad_threshold
        self.transcriber = transcriber or AudioTranscriber()
        self.player = player or VoicePlayer()
        self._vad = VoiceActivityDetector(VadConfig(energy_threshold=vad_threshold))
        self.is_running = False
        self._session_id: Optional[str] = None
        self._buffered_utterance: Optional[str] = None

    async def speak(self, text: str) -> None:
        """Speak response aloud using interruptible VoicePlayer (falls back to TTSTool / stdout)."""
        try:
            played = await self.player.play_text(text, voice=self.voice_preset)
            if played:
                return
        except Exception as exc:
            logger.debug("voice_assistant.player_failed", error=str(exc))
        try:
            from hermclaw.tools.tts_tool import TTSTool
            tts = TTSTool()
            await tts.execute({"text": text, "voice": self.voice_preset, "action": "speak"})
        except Exception as exc:
            logger.warning("voice_assistant.speak_failed", error=str(exc))
            print(f"🔊 [Spoken]: {text}")

    async def speak_with_barge_in(self, text: str, mic: Optional[Any] = None) -> Optional[str]:
        """Speak reply while monitoring mic VAD; if user interrupts, stop audio and transcribe interruption."""
        if not self.barge_in or mic is None:
            await self.speak(text)
            return None

        from hermclaw.body.voice_pipeline import UtteranceSegmenter

        interrupted = asyncio.Event()
        segmenter = UtteranceSegmenter(
            vad=self._vad,
            on_speech_start=lambda: interrupted.set(),
        )
        speak_task = asyncio.create_task(self.speak(text))
        captured_wav: Optional[bytes] = None

        try:
            while not speak_task.done():
                chunk = await mic.read_chunk(timeout=0.08)
                if not chunk:
                    continue
                wavs = segmenter.push_pcm(chunk)
                if interrupted.is_set():
                    await self.player.stop()
                    if not speak_task.done():
                        speak_task.cancel()
                        try:
                            await speak_task
                        except (asyncio.CancelledError, Exception):
                            pass
                    if wavs:
                        captured_wav = wavs[0]
                    else:
                        # Continue listening until user finishes interrupting phrase
                        deadline = asyncio.get_running_loop().time() + self.listen_timeout
                        while asyncio.get_running_loop().time() < deadline:
                            c2 = await mic.read_chunk(timeout=0.1)
                            if c2:
                                w2 = segmenter.push_pcm(c2)
                                if w2:
                                    captured_wav = w2[0]
                                    break
                        if captured_wav is None:
                            captured_wav = segmenter.flush()
                    break
        finally:
            if not speak_task.done():
                await speak_task

        if captured_wav:
            res = await self.transcriber.transcribe_bytes(captured_wav, filename="barge_in.wav")
            if res.ok and res.text.strip():
                return res.text.strip()
        return None

    async def run_voice_loop(self) -> None:
        """Start the continuous hands-free voice assistant loop."""
        from hermclaw.body.voice_pipeline import MicrophoneCapture, detect_voice_capabilities

        self.is_running = True
        caps = detect_voice_capabilities()
        mic: Optional[MicrophoneCapture] = None
        if self.use_mic and caps["has_live_mic"] and caps["has_stt"]:
            try:
                mic = MicrophoneCapture(sample_rate=self._vad.config.sample_rate, frame_ms=self._vad.config.frame_ms)
                await mic.start()
            except Exception as exc:
                logger.warning("voice_assistant.mic_init_failed", error=str(exc))
                mic = None

        greeting = "Hermclaw Voice Assistant active. I'm listening. How can I help you today?"
        print("\n" + "=" * 60)
        print("🎙️  HERMCLAW VOICE ASSISTANT (JARVIS MODE)")
        print(f"    Voice preset: {self.voice_preset}")
        print(f"    Input mode: {'Live Mic VAD' if mic else 'Console Text Fallback'} | Barge-in: {self.barge_in}")
        print("    Say 'exit' or press Ctrl+C to terminate.")
        print("=" * 60 + "\n")

        await self.speak(greeting)

        try:
            while self.is_running:
                try:
                    if self._buffered_utterance:
                        prompt = self._buffered_utterance
                        self._buffered_utterance = None
                    elif mic is not None:
                        prompt = await self._listen_from_mic(mic)
                    else:
                        # Fallback to async console input
                        prompt = await self._listen_for_input()
                    if not prompt:
                        continue

                    prompt_clean = prompt.strip().lower()

                    # Check exit phrases
                    if any(phrase in prompt_clean for phrase in EXIT_PHRASES):
                        farewell = "Goodbye! Returning to background mode."
                        print(f"\n[Hermclaw]: {farewell}")
                        await self.speak(farewell)
                        break

                    # Filter wake word if enabled
                    effective_prompt = prompt
                    for ww in WAKE_WORDS:
                        if prompt_clean.startswith(ww):
                            effective_prompt = prompt[len(ww):].strip(", !.?")
                            break

                    if not effective_prompt:
                        continue

                    print(f"\n🗣️  User: {effective_prompt}")
                    print("⏳ Thinking & executing...")

                    # Run full agent turn
                    if not self._session_id:
                        store = getattr(self.runtime, "memory_store", None)
                        if store is not None and hasattr(store, "a_create_session"):
                            model_name = getattr(getattr(self.runtime.agent, "model_config", None), "model_name", None)
                            self._session_id = await store.a_create_session(channel="voice", model=model_name)
                        else:
                            self._session_id = "voice_session"
                    result = await self.runtime.agent.run_turn(self._session_id, effective_prompt)
                    response_text = result.text or "I have completed the task."
                    print(f"🤖 Hermclaw: {response_text}\n")

                    # Speak reply (truncate to first 2 sentences for natural voice pace if very long)
                    spoken_text = response_text
                    if len(spoken_text) > 400:
                        sentences = response_text.split(". ")
                        spoken_text = ". ".join(sentences[:2]) + ". I have displayed the complete details on your screen."

                    interruption = await self.speak_with_barge_in(spoken_text, mic=mic)
                    if interruption:
                        self._buffered_utterance = interruption

                except (KeyboardInterrupt, asyncio.CancelledError):
                    print("\nVoice assistant stopped by user.")
                    break
                except Exception as exc:
                    logger.error("voice_assistant.error", exc_info=exc)
                    print(f"Error in voice loop: {exc}")
                    await asyncio.sleep(1.0)
        finally:
            await self.player.stop()
            if mic is not None:
                await mic.stop()

        self.is_running = False

    async def _listen_from_mic(self, mic: Any) -> str:
        """Record one VAD-segmented utterance from `mic` and transcribe via `self.transcriber`."""
        from hermclaw.body.voice_pipeline import UtteranceSegmenter

        segmenter = UtteranceSegmenter(vad=self._vad)
        sys.stdout.write("🎙️ Listening (VAD active)... ")
        sys.stdout.flush()
        wav_bytes: Optional[bytes] = None
        deadline = asyncio.get_running_loop().time() + max(self.listen_timeout, 5.0)

        while self.is_running and asyncio.get_running_loop().time() < deadline:
            chunk = await mic.read_chunk(timeout=0.1)
            if not chunk:
                continue
            wavs = segmenter.push_pcm(chunk)
            if wavs:
                wav_bytes = wavs[0]
                break

        if wav_bytes is None:
            wav_bytes = segmenter.flush()
        if not wav_bytes:
            return ""

        res = await self.transcriber.transcribe_bytes(wav_bytes, filename="mic.wav")
        if not res.ok:
            logger.warning("voice_assistant.stt_failed", error=res.error)
            return ""
        return res.text.strip()

    async def _listen_for_input(self) -> str:
        """Read microphone or input stream asynchronously."""
        loop = asyncio.get_running_loop()
        try:
            # Use non-blocking standard input prompt
            sys.stdout.write("🎤 Listening (type or speak)... ")
            sys.stdout.flush()
            user_input = await loop.run_in_executor(None, sys.stdin.readline)
            return user_input.strip() if user_input else ""
        except Exception:
            return ""


async def start_voice_assistant(
    runtime: Any,
    voice_preset: str = "en-female",
    use_mic: bool = True,
    barge_in: bool = True,
    vad_threshold: float = 450.0,
) -> None:
    """Entry point to launch the voice assistant session."""
    session = VoiceAssistantSession(
        runtime,
        voice_preset=voice_preset,
        use_mic=use_mic,
        barge_in=barge_in,
        vad_threshold=vad_threshold,
    )
    await session.run_voice_loop()
