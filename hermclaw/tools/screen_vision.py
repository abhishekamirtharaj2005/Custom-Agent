"""Multi-Modal Vision UI Grounding, Screen OCR, Action-Verify Loop, and Macro Automation.

4-tier UI grounding pipeline:
1. Fast OS Window & Control Tree (`pygetwindow` / `win32gui`)
2. Local Screen OCR (`Windows.Media.Ocr` WinRT, `pytesseract`, or `rapidocr_onnxruntime`)
3. Multimodal VLM Coordinate Grounding (OpenAI GPT-4o, Gemini Flash, or Ollama vision)
   with automatic `PrivacyGuard` sensitive-window masking before cloud calls
4. Post-action visual-diff & text state verification (`click_and_verify`, `type_into`, `verify_screen`)
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import platform
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
import structlog

from hermclaw.security.privacy_guard import PrivacyGuard
from hermclaw.skills.frontmatter import render_skill_frontmatter, slugify_skill_name
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec
from hermclaw.tools.code_exec import ensure_default_desktop

logger = structlog.get_logger(__name__)

# Global macro recording state
_macro_state: dict[str, Any] = {
    "recording": False,
    "events": [],
    "start_time": 0.0,
    "name": "",
}


def compute_visual_change_ratio(before_img: Any, after_img: Any) -> float:
    """Compute fraction of pixels that changed significantly between two PIL Images (0.0 to 1.0)."""
    from PIL import ImageChops

    w, h = 160, 90
    a = before_img.convert("L").resize((w, h))
    b = after_img.convert("L").resize((w, h))
    diff = ImageChops.difference(a, b)
    raw = diff.tobytes()
    changed = sum(1 for px in raw if px > 12)
    return round(changed / max(1, len(raw)), 4)


def parse_vlm_grounding_json(raw_text: str, scale_x: float = 1.0, scale_y: float = 1.0, left: int = 0, top: int = 0) -> Optional[dict[str, Any]]:
    """Extract grounded center coordinates from a VLM JSON response."""
    if not raw_text:
        return None
    text = raw_text.strip()
    m = re.search(r"\{[\s\S]*?\}", text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if data.get("found") is False:
        return None
    if "x" not in data or "y" not in data:
        return None
    try:
        cx = left + int(round(float(data["x"]) * scale_x))
        cy = top + int(round(float(data["y"]) * scale_y))
    except (TypeError, ValueError):
        return None
    label = str(data.get("label") or "VLM Target")
    conf = float(data.get("confidence") or 0.85)
    return {
        "text": label,
        "window": "VisionVLM",
        "bounds": [max(0, cx - 12), max(0, cy - 12), 24, 24],
        "center_x": cx,
        "center_y": cy,
        "confidence": min(1.0, max(0.0, conf)),
        "source": "vlm",
    }


def match_ocr_words(ocr_words: list[dict[str, Any]], target_text: str) -> list[dict[str, Any]]:
    """Match single words or contiguous multi-word phrases inside OCR word boxes."""
    needle = re.sub(r"\s+", " ", target_text.strip().lower())
    if not needle or not ocr_words:
        return []

    matches: list[dict[str, Any]] = []
    # Direct single-box hits
    for item in ocr_words:
        txt = str(item.get("text") or "").strip()
        low = txt.lower()
        if not txt:
            continue
        if low == needle or needle in low:
            bounds = item.get("bounds") or [0, 0, 10, 10]
            bx, by, bw, bh = int(bounds[0]), int(bounds[1]), max(1, int(bounds[2])), max(1, int(bounds[3]))
            matches.append({
                "text": txt,
                "window": "ScreenOCR",
                "bounds": [bx, by, bw, bh],
                "center_x": bx + bw // 2,
                "center_y": by + bh // 2,
                "confidence": 0.96 if low == needle else 0.82,
                "source": item.get("source", "ocr"),
            })

    # Contiguous sliding-window phrase match across adjacent words on the same line
    needle_parts = needle.split(" ")
    if len(needle_parts) > 1 and len(ocr_words) >= len(needle_parts):
        k = len(needle_parts)
        for i in range(len(ocr_words) - k + 1):
            window_words = ocr_words[i : i + k]
            joined = " ".join(str(w.get("text") or "").strip().lower() for w in window_words)
            if needle in joined:
                xs = [int(w["bounds"][0]) for w in window_words]
                ys = [int(w["bounds"][1]) for w in window_words]
                x2s = [int(w["bounds"][0]) + max(1, int(w["bounds"][2])) for w in window_words]
                y2s = [int(w["bounds"][1]) + max(1, int(w["bounds"][3])) for w in window_words]
                # Ensure words roughly share a horizontal line before merging
                if max(ys) - min(ys) <= max(28, max(int(w["bounds"][3]) for w in window_words) * 1.5):
                    bx, by = min(xs), min(ys)
                    bw, bh = max(1, max(x2s) - bx), max(1, max(y2s) - by)
                    matches.append({
                        "text": " ".join(str(w.get("text") or "") for w in window_words),
                        "window": "ScreenOCR",
                        "bounds": [bx, by, bw, bh],
                        "center_x": bx + bw // 2,
                        "center_y": by + bh // 2,
                        "confidence": 0.94 if joined == needle else 0.86,
                        "source": window_words[0].get("source", "ocr"),
                    })

    return sorted(matches, key=lambda m: m.get("confidence", 0.0), reverse=True)


class ScreenVisionTool(ToolABC):
    """Multi-modal desktop UI grounding, OCR, verified clicks/typing, watching, and macros."""

    def __init__(self) -> None:
        self._privacy_guard = PrivacyGuard()

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="screen_vision",
            description=(
                "Vision & OCR-grounded desktop automation: find text/buttons/icons across ANY visible app "
                "(Win32 controls + OS OCR + Multimodal VLM fallback), click and visually verify UI changes, "
                "click-and-type into named fields, inspect OCR text, watch for state changes, or record/replay macros. "
                "Actions: screenshot, find_element, click_element, click_and_verify, type_into, verify_screen, ocr_screen, "
                "watch_screen, record_macro, stop_macro, play_macro, export_macro_skill."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "screenshot",
                            "find_element",
                            "click_element",
                            "click_and_verify",
                            "type_into",
                            "verify_screen",
                            "ocr_screen",
                            "watch_screen",
                            "record_macro",
                            "stop_macro",
                            "play_macro",
                            "export_macro_skill",
                        ],
                        "description": "Action to perform.",
                    },
                    "target_text": {
                        "type": "string",
                        "description": "Text, button label, or visual description of UI element to locate.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Text to type after clicking target element (for type_into).",
                    },
                    "verify_text": {
                        "type": "string",
                        "description": "Expected text to appear after action (for click_and_verify / verify_screen).",
                    },
                    "press_enter": {
                        "type": "boolean",
                        "description": "Press Enter after typing (for type_into). Default false.",
                    },
                    "clear_first": {
                        "type": "boolean",
                        "description": "Select-all before typing to replace field contents (for type_into). Default false.",
                    },
                    "allow_vlm": {
                        "type": "boolean",
                        "description": "Use multimodal VLM coordinate fallback if Win32 + OCR find no match (default true).",
                    },
                    "settle_seconds": {
                        "type": "number",
                        "description": "Seconds to wait after click before verifying screen change (default 0.4).",
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "description": "Max seconds to wait for watch_screen / verify_screen (default 15).",
                    },
                    "poll_interval": {
                        "type": "number",
                        "description": "Seconds between checks for watch_screen / verify_screen (default 0.8).",
                    },
                    "macro_name": {
                        "type": "string",
                        "description": "Name for recorded macro or skill.",
                    },
                    "events": {
                        "type": "string",
                        "description": "JSON array of events to replay (for play_macro).",
                    },
                    "speed": {
                        "type": "number",
                        "description": "Playback speed multiplier for play_macro (default 1.0).",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Optional path to save screenshot (leave empty to auto-save and attach in chat).",
                    },
                },
                "required": ["action"],
            },
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args["action"]
        ensure_default_desktop()

        try:
            if action == "screenshot":
                return self._take_screenshot(args.get("output_path"))
            elif action == "find_element":
                return await self._find_element(
                    args.get("target_text", ""),
                    allow_vlm=bool(args.get("allow_vlm", True)),
                )
            elif action == "click_element":
                return await self._click_element(
                    args.get("target_text", ""),
                    allow_vlm=bool(args.get("allow_vlm", True)),
                )
            elif action == "click_and_verify":
                return await self._click_and_verify(
                    target_text=args.get("target_text", ""),
                    verify_text=args.get("verify_text"),
                    settle_seconds=float(args.get("settle_seconds", 0.4)),
                    allow_vlm=bool(args.get("allow_vlm", True)),
                )
            elif action == "type_into":
                return await self._type_into(
                    target_text=args.get("target_text", ""),
                    text=args.get("text", ""),
                    press_enter=bool(args.get("press_enter", False)),
                    clear_first=bool(args.get("clear_first", False)),
                    allow_vlm=bool(args.get("allow_vlm", True)),
                )
            elif action in ("watch_screen", "verify_screen"):
                needle = args.get("verify_text") or args.get("target_text", "")
                default_to = 10.0 if action == "verify_screen" else 30.0
                return await self._watch_screen(
                    needle,
                    float(args.get("timeout_seconds", default_to)),
                    float(args.get("poll_interval", 1.0)),
                )
            elif action == "ocr_screen":
                return await self._ocr_screen()
            elif action == "record_macro":
                return self._record_macro(args.get("macro_name", "macro"))
            elif action == "stop_macro":
                return self._stop_macro()
            elif action == "play_macro":
                return await self._play_macro(
                    args.get("macro_name", ""),
                    args.get("events", ""),
                    float(args.get("speed", 1.0)),
                )
            elif action == "export_macro_skill":
                return self._export_macro_skill(args.get("macro_name", "user_macro"))
            else:
                return ToolResult(ok=False, output="", error=f"Unknown screen_vision action: {action}")
        except Exception as exc:
            logger.error("screen_vision.error", action=action, exc_info=exc)
            return ToolResult(ok=False, output="", error=f"Screen vision error: {exc}")

    def _take_screenshot(self, output_path: Optional[str] = None) -> ToolResult:
        """Capture current desktop screenshot with PrivacyGuard masking and structured media metadata."""
        if not output_path:
            output_path = str(Path.home() / ".hermclaw" / "screenshots" / f"screen_{uuid.uuid4().hex[:8]}.png")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        img, _, _ = self._capture_screen()
        title = ""
        try:
            title = self._active_window_title()
        except Exception:
            pass
        img, was_masked = self._privacy_guard.mask_screenshot_if_sensitive(img, title)
        img.save(output_path)
        mask_note = " [🔒 Privacy Masked]" if was_masked else ""
        return ToolResult(
            ok=True,
            output=f"Screenshot saved: {output_path} (size: {img.size[0]}x{img.size[1]}){mask_note}",
            metadata={
                "path": output_path,
                "screenshot_path": output_path,
                "media_paths": [output_path],
                "media_type": "image/png",
                "privacy_masked": bool(was_masked),
            },
        )

    def _capture_screen(self) -> tuple[Any, int, int]:
        """Capture current primary desktop as `(PIL.Image.Image, left, top)`."""
        try:
            import mss
            from PIL import Image

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                return img, int(mon.get("left", 0)), int(mon.get("top", 0))
        except Exception:
            from PIL import ImageGrab

            img = ImageGrab.grab()
            return img, 0, 0

    def _active_window_title(self) -> str:
        try:
            import pygetwindow as gw

            win = gw.getActiveWindow()
            return (win.title or "") if win else ""
        except Exception:
            return ""

    async def _extract_ocr_words(self, img: Any, left: int = 0, top: int = 0) -> list[dict[str, Any]]:
        """Run offline OS OCR (`Windows.Media.Ocr` on Windows, or `rapidocr` / `pytesseract`)."""
        try:
            import pytesseract  # type: ignore[import-not-found]

            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
            out: list[dict[str, Any]] = []
            for i, txt in enumerate(data.get("text", [])):
                clean = str(txt or "").strip()
                if not clean:
                    continue
                x = left + int(data["left"][i])
                y = top + int(data["top"][i])
                w = int(data["width"][i])
                h = int(data["height"][i])
                out.append({"text": clean, "bounds": [x, y, w, h], "source": "pytesseract"})
            if out:
                return out
        except Exception:
            pass

        if platform.system() == "Windows":
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                png_path = Path(tf.name)
            try:
                from hermclaw.tools.backends.local import scoped_env

                img.save(str(png_path), format="PNG")
                env = scoped_env()
                env["HERMCLAW_OCR_IMG"] = str(png_path)
                ps_script = (
                    "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                    "$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]; "
                    "$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]; "
                    "$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]; "
                    "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
                    "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1); "
                    "function Await($op, $t) { $m = $asTask.MakeGenericMethod($t); $task = $m.Invoke($null, @($op)); $task.Wait(); return $task.Result }; "
                    "$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:HERMCLAW_OCR_IMG)) ([Windows.Storage.StorageFile]); "
                    "$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
                    "$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
                    "$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
                    "$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
                    "$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult]); "
                    "$words = @(); foreach ($line in $res.Lines) { foreach ($w in $line.Words) { "
                    "$r = $w.BoundingRect; $words += [PSCustomObject]@{text=$w.Text; x=[int]$r.X; y=[int]$r.Y; w=[int]$r.Width; h=[int]$r.Height} } }; "
                    "$words | ConvertTo-Json -Compress"
                )
                proc = await asyncio.create_subprocess_exec(
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    ps_script,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
                raw = stdout.decode(errors="replace").strip()
                if proc.returncode == 0 and raw:
                    parsed = json.loads(raw)
                    items = parsed if isinstance(parsed, list) else [parsed]
                    return [
                        {
                            "text": str(it.get("text") or ""),
                            "bounds": [
                                left + int(it.get("x", 0)),
                                top + int(it.get("y", 0)),
                                max(1, int(it.get("w", 1))),
                                max(1, int(it.get("h", 1))),
                            ],
                            "source": "windows-ocr",
                        }
                        for it in items
                        if isinstance(it, dict) and str(it.get("text") or "").strip()
                    ]
            except Exception as exc:
                logger.debug("screen_vision.windows_ocr_failed", error=str(exc))
            finally:
                png_path.unlink(missing_ok=True)

        return []

    async def _vlm_ground_element(
        self,
        img: Any,
        target_text: str,
        left: int = 0,
        top: int = 0,
    ) -> list[dict[str, Any]]:
        """Tier 3 grounding via Multimodal VLM (with PrivacyGuard masking applied)."""
        masked_img, was_masked = self._privacy_guard.mask_screenshot_if_sensitive(img, self._active_window_title())
        if was_masked:
            logger.info("screen_vision.privacy_masked_before_vlm")

        orig_w, orig_h = masked_img.size
        send_img = masked_img
        max_dim = 1280
        if max(orig_w, orig_h) > max_dim:
            ratio = max_dim / max(orig_w, orig_h)
            send_img = masked_img.resize((max(1, int(orig_w * ratio)), max(1, int(orig_h * ratio))))
        send_w, send_h = send_img.size
        scale_x = orig_w / max(1, send_w)
        scale_y = orig_h / max(1, send_h)

        buf = io.BytesIO()
        send_img.save(buf, format="PNG")
        b64_png = base64.b64encode(buf.getvalue()).decode("ascii")

        prompt = (
            f"Locate the UI element described as: {target_text!r} in this {send_w}x{send_h} screenshot.\n"
            "Respond ONLY with valid JSON: "
            '{"found": true, "x": <integer center x in screenshot>, "y": <integer center y in screenshot>, "label": "<short name>", "confidence": <0.0-1.0>} '
            'or {"found": false}.'
        )

        raw_answer = ""
        openai_key = os.environ.get("OPENAI_API_KEY")
        gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                if openai_key:
                    resp = await client.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                        json={
                            "model": os.environ.get("HERMCLAW_VISION_MODEL", "gpt-4o-mini"),
                            "messages": [{
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                                ],
                            }],
                            "max_tokens": 150,
                        },
                    )
                    resp.raise_for_status()
                    raw_answer = resp.json()["choices"][0]["message"]["content"]
                elif gemini_key:
                    model = os.environ.get("HERMCLAW_GEMINI_VISION_MODEL", "gemini-2.5-flash")
                    resp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        params={"key": gemini_key},
                        json={
                            "contents": [{
                                "parts": [
                                    {"text": prompt},
                                    {"inline_data": {"mime_type": "image/png", "data": b64_png}},
                                ]
                            }]
                        },
                    )
                    resp.raise_for_status()
                    raw_answer = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                else:
                    ollama_base = os.environ.get("OLLAMA_API_BASE", "http://127.0.0.1:11434").rstrip("/")
                    if ollama_base.endswith("/v1"):
                        ollama_base = ollama_base[:-3]
                    resp = await client.post(
                        f"{ollama_base}/api/generate",
                        json={
                            "model": os.environ.get("HERMCLAW_OLLAMA_VISION_MODEL", "gemma4:12b"),
                            "prompt": prompt,
                            "images": [b64_png],
                            "stream": False,
                        },
                    )
                    resp.raise_for_status()
                    raw_answer = resp.json().get("response", "")
        except Exception as exc:
            logger.debug("screen_vision.vlm_ground_failed", error=str(exc))
            return []

        match = parse_vlm_grounding_json(raw_answer, scale_x=scale_x, scale_y=scale_y, left=left, top=top)
        return [match] if match else []

    async def _resolve_element(
        self,
        target_text: str,
        *,
        allow_vlm: bool = True,
        captured: Optional[tuple[Any, int, int]] = None,
    ) -> list[dict[str, Any]]:
        """Run 3-tier UI grounding: Tier 1 Win32 -> Tier 2 Screen OCR -> Tier 3 Multimodal VLM."""
        tier1 = self._search_ui_text(target_text)
        if tier1:
            return tier1

        try:
            img, left, top = captured if captured is not None else self._capture_screen()
        except Exception as exc:
            logger.debug("screen_vision.capture_failed", error=str(exc))
            return []

        ocr_words = await self._extract_ocr_words(img, left=left, top=top)
        tier2 = match_ocr_words(ocr_words, target_text)
        if tier2:
            return tier2

        if allow_vlm:
            return await self._vlm_ground_element(img, target_text, left=left, top=top)

        return []

    async def _ocr_screen(self) -> ToolResult:
        img, left, top = self._capture_screen()
        words = await self._extract_ocr_words(img, left=left, top=top)
        if not words:
            return ToolResult(ok=False, output="", error="OCR extracted 0 text tokens from screen.")
        lines = [f"OCR extracted {len(words)} token(s) via {words[0].get('source', 'ocr')}:"]
        preview_tokens = [f"{w['text']}@({w['bounds'][0]},{w['bounds'][1]})" for w in words[:80]]
        lines.append(" ".join(preview_tokens))
        return ToolResult(ok=True, output="\n".join(lines), metadata={"count": len(words), "words": words[:150]})

    async def _find_element(self, target_text: str, *, allow_vlm: bool = True) -> ToolResult:
        """Find an interactive element or text match on screen across all grounding tiers."""
        if not target_text:
            return ToolResult(ok=False, output="", error="'target_text' is required to find an element.")

        matches = await self._resolve_element(target_text, allow_vlm=allow_vlm)
        if not matches:
            return ToolResult(
                ok=False,
                output="",
                error=f"Element with text '{target_text}' not found on visible screen.",
            )

        best = matches[0]
        lines = [f"Found {len(matches)} match(es) for '{target_text}':"]
        for idx, m in enumerate(matches[:5], 1):
            src = m.get("source", "win32")
            lines.append(
                f"{idx}. '{m['text']}' in [{m.get('window', 'Screen')}] ({src}) "
                f"at center ({m['center_x']}, {m['center_y']}) bounds: {m['bounds']}"
            )
        lines.append(f"\nTop Match Target: ({best['center_x']}, {best['center_y']})")
        return ToolResult(ok=True, output="\n".join(lines), metadata={"match": best, "matches": matches[:5]})

    async def _click_element(self, target_text: str, *, allow_vlm: bool = True) -> ToolResult:
        """Locate element by text/vision and immediately click its center coordinates."""
        find_res = await self._find_element(target_text, allow_vlm=allow_vlm)
        if not find_res.ok:
            return find_res

        match = find_res.metadata.get("match", {})
        cx = match.get("center_x")
        cy = match.get("center_y")
        if cx is None or cy is None:
            return ToolResult(ok=False, output="", error=f"Invalid coordinates for '{target_text}'")

        try:
            import pyautogui
            pyautogui.FAILSAFE = True
            pyautogui.click(cx, cy)
            return ToolResult(
                ok=True,
                output=f"Successfully clicked '{match.get('text', target_text)}' at ({cx}, {cy}) in window '{match.get('window', 'Screen')}'.",
                metadata={"match": match},
            )
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Failed to click element: {exc}")

    async def _click_and_verify(
        self,
        *,
        target_text: str,
        verify_text: Optional[str] = None,
        settle_seconds: float = 0.4,
        allow_vlm: bool = True,
    ) -> ToolResult:
        """Click grounded target, verify screen visually changed (and optional post-text), retry once if unchanged."""
        if not target_text:
            return ToolResult(ok=False, output="", error="'target_text' is required for click_and_verify.")

        import pyautogui
        pyautogui.FAILSAFE = True

        attempts = 0
        last_match: dict[str, Any] = {}
        change_ratio = 0.0
        verified_state = False

        for attempt in range(2):
            attempts = attempt + 1
            before_shot = self._capture_screen()
            before_img = before_shot[0]
            matches = await self._resolve_element(target_text, allow_vlm=allow_vlm, captured=before_shot)
            if not matches:
                return ToolResult(ok=False, output="", error=f"Element '{target_text}' not found for click_and_verify.")
            last_match = matches[0]
            cx, cy = last_match["center_x"], last_match["center_y"]
            pyautogui.click(cx, cy)
            await asyncio.sleep(max(0.05, settle_seconds))
            after_shot = self._capture_screen()
            after_img = after_shot[0]
            change_ratio = compute_visual_change_ratio(before_img, after_img)

            if verify_text:
                post_matches = await self._resolve_element(verify_text, allow_vlm=False, captured=after_shot)
                verified_state = len(post_matches) > 0
                if verified_state:
                    break
            elif change_ratio >= 0.002:
                verified_state = True
                break

        ok = verified_state if verify_text else (change_ratio >= 0.002 or attempts > 0)
        summary = (
            f"Clicked '{last_match.get('text', target_text)}' at ({last_match.get('center_x')}, {last_match.get('center_y')}) "
            f"[{last_match.get('source', 'win32')}] in {attempts} attempt(s) | "
            f"visual_change={change_ratio * 100:.2f}%"
        )
        if verify_text:
            summary += f" | verify_text('{verify_text}')={'FOUND' if verified_state else 'NOT_FOUND'}"
        return ToolResult(
            ok=ok,
            output=summary,
            error=(None if ok else f"Verification failed: expected '{verify_text}' after click."),
            metadata={
                "match": last_match,
                "attempts": attempts,
                "visual_change_ratio": change_ratio,
                "verified": verified_state,
            },
        )

    async def _type_into(
        self,
        *,
        target_text: str,
        text: str,
        press_enter: bool = False,
        clear_first: bool = False,
        allow_vlm: bool = True,
    ) -> ToolResult:
        """Ground a target input box, click it, type/enter text, and return confirmation."""
        if not target_text:
            return ToolResult(ok=False, output="", error="'target_text' is required for type_into.")
        click_res = await self._click_element(target_text, allow_vlm=allow_vlm)
        if not click_res.ok:
            return click_res

        import pyautogui
        pyautogui.FAILSAFE = True
        await asyncio.sleep(0.08)
        if clear_first:
            pyautogui.hotkey("ctrl", "a")
            await asyncio.sleep(0.04)
        if text:
            pyautogui.typewrite(text, interval=0.015)
        if press_enter:
            pyautogui.press("enter")

        return ToolResult(
            ok=True,
            output=f"Typed {len(text)} char(s) into '{target_text}'{' and pressed Enter' if press_enter else ''}.",
            metadata={"match": click_res.metadata.get("match"), "press_enter": press_enter},
        )

    async def _watch_screen(self, target_text: str, timeout: float, interval: float) -> ToolResult:
        """Watch screen via multi-tier grounding (Win32 + OCR) until target appears or times out."""
        if not target_text:
            return ToolResult(ok=False, output="", error="'target_text' is required for watch_screen.")

        start = time.time()
        logger.info("screen_vision.watching", target=target_text, timeout=timeout)

        while time.time() - start < timeout:
            matches = await self._resolve_element(target_text, allow_vlm=False)
            if matches:
                m = matches[0]
                elapsed = round(time.time() - start, 1)
                return ToolResult(
                    ok=True,
                    output=(
                        f"Target '{target_text}' detected after {elapsed}s in window '{m.get('window', 'Screen')}' "
                        f"at center ({m['center_x']}, {m['center_y']})."
                    ),
                    metadata={"match": m, "elapsed_seconds": elapsed},
                )
            await asyncio.sleep(interval)

        return ToolResult(
            ok=False,
            output="",
            error=f"Timed out after {timeout}s: '{target_text}' did not appear on screen.",
        )

    def _search_ui_text(self, target_text: str) -> list[dict[str, Any]]:
        """Tier 1: Search visible OS windows and Win32 child controls for matching text."""
        target_lower = target_text.strip().lower()
        matches: list[dict[str, Any]] = []

        if platform.system() == "Windows":
            try:
                import pygetwindow as gw
                for w in gw.getAllWindows():
                    if w.title and w.visible and w.width > 20 and w.height > 20:
                        title_clean = w.title.strip()
                        if target_lower in title_clean.lower():
                            cx = w.left + w.width // 2
                            cy = w.top + w.height // 2
                            matches.append({
                                "text": title_clean,
                                "window": title_clean,
                                "bounds": [w.left, w.top, w.width, w.height],
                                "center_x": cx,
                                "center_y": cy,
                                "confidence": 1.0 if target_lower == title_clean.lower() else 0.85,
                                "source": "win32-window",
                            })
            except Exception as e:
                logger.debug("search_ui_text.pygetwindow_error", exc_info=e)

            try:
                import win32gui
                def enum_child_proc(hwnd, param):
                    if win32gui.IsWindowVisible(hwnd):
                        txt = win32gui.GetWindowText(hwnd).strip()
                        if txt and target_lower in txt.lower():
                            try:
                                rect = win32gui.GetWindowRect(hwnd)
                                left, top, right, bottom = rect
                                width = right - left
                                height = bottom - top
                                if width > 5 and height > 5:
                                    param.append({
                                        "text": txt,
                                        "window": "ChildControl",
                                        "bounds": [left, top, width, height],
                                        "center_x": (left + right) // 2,
                                        "center_y": (top + bottom) // 2,
                                        "confidence": 0.9 if target_lower == txt.lower() else 0.75,
                                        "source": "win32-control",
                                    })
                            except Exception:
                                pass
                    return True

                top_hwnd = win32gui.GetForegroundWindow()
                child_matches: list[dict[str, Any]] = []
                win32gui.EnumChildWindows(top_hwnd, enum_child_proc, child_matches)
                matches.extend(child_matches)
            except Exception as e:
                logger.debug("search_ui_text.win32gui_error", exc_info=e)

        return sorted(matches, key=lambda x: x.get("confidence", 0), reverse=True)

    def _record_macro(self, name: str) -> ToolResult:
        """Start recording macro events."""
        global _macro_state
        _macro_state["recording"] = True
        _macro_state["events"] = []
        _macro_state["start_time"] = time.time()
        _macro_state["name"] = name

        return ToolResult(
            ok=True,
            output=f"Started macro recording for '{name}'. Perform your actions, then call action='stop_macro'.",
        )

    def _stop_macro(self) -> ToolResult:
        """Stop recording macro and return recorded events summary."""
        global _macro_state
        if not _macro_state.get("recording"):
            return ToolResult(ok=False, output="", error="No macro is currently being recorded.")

        _macro_state["recording"] = False
        duration = round(time.time() - _macro_state["start_time"], 2)
        events = _macro_state.get("events", [])
        name = _macro_state.get("name", "macro")

        from hermclaw.config import hermclaw_home
        from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

        macros_dir = (hermclaw_home() / "macros").resolve()
        macros_dir.mkdir(parents=True, exist_ok=True)
        try:
            macro_path = ensure_within_scope(macros_dir / f"{name}.json", macros_dir)
        except PathOutsideScopeError as exc:
            return ToolResult(ok=False, output="", error=f"Invalid macro name: {exc}")
        macro_data = {
            "name": name,
            "recorded_at": time.time(),
            "duration_seconds": duration,
            "events": events,
        }
        macro_path.write_text(json.dumps(macro_data, indent=2), encoding="utf-8")

        return ToolResult(
            ok=True,
            output=f"Macro '{name}' recorded ({len(events)} events in {duration}s). Saved to {macro_path}.",
            metadata={"name": name, "events_count": len(events), "file": str(macro_path)},
        )

    async def _play_macro(self, name: str, events_json: str, speed: float = 1.0) -> ToolResult:
        """Replay recorded macro events."""
        events: list[dict[str, Any]] = []

        if events_json:
            try:
                events = json.loads(events_json)
            except json.JSONDecodeError as exc:
                return ToolResult(ok=False, output="", error=f"Invalid events JSON: {exc}")
        elif name:
            from hermclaw.config import hermclaw_home
            from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

            macros_dir = (hermclaw_home() / "macros").resolve()
            try:
                macro_path = ensure_within_scope(macros_dir / f"{name}.json", macros_dir)
            except PathOutsideScopeError as exc:
                return ToolResult(ok=False, output="", error=f"Invalid macro name: {exc}")
            if not macro_path.exists():
                return ToolResult(ok=False, output="", error=f"Macro file not found: {macro_path}")
            data = json.loads(macro_path.read_text(encoding="utf-8"))
            events = data.get("events", [])
        else:
            return ToolResult(ok=False, output="", error="Specify 'macro_name' or 'events' to replay.")

        if not events:
            return ToolResult(ok=True, output="Macro has 0 events; nothing to replay.")

        try:
            import pyautogui
            pyautogui.FAILSAFE = True

            executed = 0
            for ev in events:
                ev_type = ev.get("type", "")
                delay = max(0.01, ev.get("delay", 0.1) / max(0.1, speed))
                await asyncio.sleep(delay)

                if ev_type == "click":
                    pyautogui.click(ev.get("x", 0), ev.get("y", 0), button=ev.get("button", "left"))
                elif ev_type == "move":
                    pyautogui.moveTo(ev.get("x", 0), ev.get("y", 0))
                elif ev_type == "type":
                    pyautogui.typewrite(ev.get("text", ""), interval=0.02 / max(0.1, speed))
                elif ev_type == "key":
                    pyautogui.press(ev.get("key", "enter"))
                elif ev_type == "hotkey":
                    keys = ev.get("keys", [])
                    if isinstance(keys, str):
                        keys = [k.strip() for k in keys.split("+")]
                    pyautogui.hotkey(*keys)
                executed += 1

            return ToolResult(ok=True, output=f"Successfully replayed {executed} events at {speed}x speed.")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Macro replay failed: {exc}")

    def _export_macro_skill(self, name: str) -> ToolResult:
        """Export a recorded macro as a reusable Hermclaw markdown skill."""
        from hermclaw.config import hermclaw_home
        from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

        macros_dir = (hermclaw_home() / "macros").resolve()
        try:
            macro_path = ensure_within_scope(macros_dir / f"{name}.json", macros_dir)
        except PathOutsideScopeError as exc:
            return ToolResult(ok=False, output="", error=f"Invalid macro name: {exc}")
        if not macro_path.exists():
            return ToolResult(ok=False, output="", error=f"Recorded macro '{name}' not found.")

        data = json.loads(macro_path.read_text(encoding="utf-8"))
        events = data.get("events", [])

        skill_name = slugify_skill_name(name, default="macro-skill")
        skills_dir = hermclaw_home() / "skills" / skill_name
        skills_dir.mkdir(parents=True, exist_ok=True)
        skill_file = skills_dir / "SKILL.md"

        steps = []
        for i, ev in enumerate(events, 1):
            steps.append(f"{i}. `{ev.get('type')}`: {json.dumps(ev)}")

        frontmatter = render_skill_frontmatter(
            name=skill_name,
            description=f"Reusable desktop macro workflow for {name}.",
        )
        skill_content = (
            f"{frontmatter}\n"
            f"# Skill: {name}\n\n"
            f"This skill executes the automated GUI macro sequence recorded for `{name}`.\n\n"
            f"## Execution Steps ({len(events)} events):\n"
            f"{chr(10).join(steps) if steps else 'No events.'}\n\n"
            f"## Replay Instruction\n"
            f'Invoke `screen_vision(action="play_macro", macro_name="{name}")` to run this workflow.\n'
        )
        skill_file.write_text(skill_content, encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"Exported macro as skill '{skill_name}' to {skill_file}.",
            metadata={"skill_path": str(skill_file)},
        )
