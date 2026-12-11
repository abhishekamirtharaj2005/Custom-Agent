"""Browser automation and visual grounding tool using Playwright.

Provides the agent with:
1. Full browser navigation and interaction (click, type, fill_form, evaluate_js).
2. Resilient browser launching with automatic fallback to system Chrome/Edge.
3. Set-of-Mark (SoM) visual grounding: overlays numbered badges on interactive elements.
4. Mark-based interaction (click_mark, fill_mark, hover_mark).
5. Clean accessibility DOM extraction and layout assertions.
6. High-res full page & viewport screenshot capture with artifact registration.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

logger = structlog.get_logger(__name__)

# JavaScript snippet for Set-of-Mark visual grounding
_INJECT_SOM_JS = """
() => {
    const existing = document.getElementById('hermclaw-som-container');
    if (existing) existing.remove();

    const container = document.createElement('div');
    container.id = 'hermclaw-som-container';
    container.style.position = 'absolute';
    container.style.top = '0';
    container.style.left = '0';
    container.style.width = '100%';
    container.style.height = '100%';
    container.style.pointerEvents = 'none';
    container.style.zIndex = '2147483647';
    document.body.appendChild(container);

    const candidates = Array.from(document.querySelectorAll(
        'button, a, input, select, textarea, [role="button"], [role="link"], [role="checkbox"], [role="menuitem"], [role="tab"], [onclick], [tabindex]:not([tabindex="-1"])'
    ));

    const marks = {};
    let count = 0;

    candidates.forEach((el) => {
        const rect = el.getBoundingClientRect();
        if (rect.width < 8 || rect.height < 8) return;
        const style = window.getComputedStyle(el);
        if (style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0') return;
        if (rect.bottom < 0 || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) return;

        count++;
        const markId = String(count);
        el.setAttribute('data-hermclaw-mark', markId);

        // Highlight box
        const outline = document.createElement('div');
        outline.style.position = 'fixed';
        outline.style.top = `${rect.top}px`;
        outline.style.left = `${rect.left}px`;
        outline.style.width = `${rect.width}px`;
        outline.style.height = `${rect.height}px`;
        outline.style.border = '2px solid #e11d48';
        outline.style.borderRadius = '3px';
        outline.style.pointerEvents = 'none';
        outline.style.zIndex = '2147483646';

        // Badge pill
        const badge = document.createElement('div');
        badge.textContent = markId;
        badge.style.position = 'fixed';
        badge.style.top = `${Math.max(0, rect.top - 14)}px`;
        badge.style.left = `${rect.left}px`;
        badge.style.background = '#e11d48';
        badge.style.color = '#ffffff';
        badge.style.fontSize = '11px';
        badge.style.fontWeight = 'bold';
        badge.style.fontFamily = 'monospace';
        badge.style.padding = '1px 5px';
        badge.style.borderRadius = '3px';
        badge.style.border = '1px solid #ffffff';
        badge.style.boxShadow = '0 2px 4px rgba(0,0,0,0.5)';
        badge.style.pointerEvents = 'none';
        badge.style.zIndex = '2147483647';

        container.appendChild(outline);
        container.appendChild(badge);

        const textContent = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
        marks[markId] = {
            mark: markId,
            tag: el.tagName.toLowerCase(),
            text: textContent,
            role: el.getAttribute('role') || el.tagName.toLowerCase(),
            selector: `[data-hermclaw-mark="${markId}"]`,
            box: {
                x: Math.round(rect.left),
                y: Math.round(rect.top),
                width: Math.round(rect.width),
                height: Math.round(rect.height),
            }
        };
    });

    return marks;
}
"""

_CLEAR_SOM_JS = """
() => {
    const existing = document.getElementById('hermclaw-som-container');
    if (existing) existing.remove();
    document.querySelectorAll('[data-hermclaw-mark]').forEach(el => el.removeAttribute('data-hermclaw-mark'));
}
"""

_EXTRACT_ACCESSIBILITY_DOM_JS = """
() => {
    function traverse(node, depth = 0) {
        if (!node || depth > 6) return '';
        if (node.nodeType === Node.TEXT_NODE) {
            const txt = node.textContent.trim();
            return txt ? `${'  '.repeat(depth)}\\"${txt}\\"\\n` : '';
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return '';
        const tag = node.tagName.toLowerCase();
        if (['script', 'style', 'svg', 'noscript', 'meta', 'link'].includes(tag)) return '';

        const style = window.getComputedStyle(node);
        if (style.display === 'none' || style.visibility === 'hidden') return '';

        const role = node.getAttribute('role') || '';
        const ariaLabel = node.getAttribute('aria-label') || '';
        const placeholder = node.getAttribute('placeholder') || '';
        const href = node.getAttribute('href') || '';
        const mark = node.getAttribute('data-hermclaw-mark') || '';

        let attrStr = '';
        if (mark) attrStr += ` [mark=${mark}]`;
        if (role) attrStr += ` [role=${role}]`;
        if (ariaLabel) attrStr += ` [label=\\"${ariaLabel}\\"]`;
        if (placeholder) attrStr += ` [placeholder=\\"${placeholder}\\"]`;
        if (href && href.length < 50) attrStr += ` [href=\\"${href}\\"]`;

        let result = `${'  '.repeat(depth)}<${tag}${attrStr}>\\n`;
        for (const child of node.childNodes) {
            result += traverse(child, depth + 1);
        }
        return result;
    }
    return traverse(document.body);
}
"""


class BrowserTool(ToolABC):
    """Automate browser interactions and visual grounding via Playwright."""

    def __init__(
        self,
        headless: bool = True,
        timeout_ms: int = 30000,
        web_policy: Optional[WebSearchPolicy] = None,
    ) -> None:
        self._headless = headless
        self._timeout_ms = timeout_ms
        self._web_policy = web_policy
        self._browser = None
        self._page = None
        self._playwright = None
        self._marks: dict[str, Any] = {}

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser",
            description=(
                "Full browser automation and visual grounding. Actions: "
                "navigate, annotate_marks, click_mark, fill_mark, hover_mark, "
                "click, type, screenshot, full_page_screenshot, get_text, "
                "extract_dom, assert_visual, evaluate_js, scroll, wait, fill_form, back, forward, close. "
                "Use 'annotate_marks' to overlay numbered badges [1], [2] on all interactive elements "
                "and 'click_mark' / 'fill_mark' to interact without guessing complex CSS selectors."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "navigate", "annotate_marks", "click_mark", "fill_mark", "hover_mark",
                            "click", "type", "screenshot", "full_page_screenshot",
                            "get_text", "extract_dom", "assert_visual", "evaluate_js",
                            "scroll", "wait", "fill_form", "back", "forward", "close",
                        ],
                        "description": "The browser action to perform.",
                    },
                    "url": {"type": "string", "description": "URL to navigate to (for 'navigate' action)."},
                    "selector": {"type": "string", "description": "CSS selector for target element."},
                    "mark": {"type": "string", "description": "Numeric visual mark identifier (e.g. '1', '2') from annotate_marks."},
                    "text": {"type": "string", "description": "Text to type or value to fill."},
                    "script": {"type": "string", "description": "JavaScript to evaluate (for 'evaluate_js')."},
                    "path": {"type": "string", "description": "File path for screenshot output."},
                    "direction": {"type": "string", "enum": ["up", "down"], "description": "Scroll direction."},
                    "amount": {"type": "integer", "description": "Scroll amount in pixels (default 500)."},
                    "fields": {
                        "type": "object",
                        "description": "Key-value pairs for fill_form: {selector: value}.",
                    },
                },
                "required": ["action"],
            },
            requires_approval_gate=True,
        )

    async def _ensure_browser(self) -> None:
        """Lazily launch browser on first use with automatic channel fallback."""
        if self._page is not None and not self._page.is_closed():
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise RuntimeError(
                "Playwright is not installed. Run: pip install playwright && playwright install chromium"
            )

        if not self._playwright:
            self._playwright = await async_playwright().start()

        # Resilient launcher cascade: try default chromium, then system Chrome, then system Edge
        browser = None
        last_err = None
        for channel in [None, "chrome", "msedge"]:
            try:
                kwargs = {"headless": self._headless}
                if channel:
                    kwargs["channel"] = channel
                browser = await self._playwright.chromium.launch(**kwargs)
                logger.info("browser.launched", channel=channel or "chromium-bundled")
                break
            except Exception as exc:
                last_err = exc
                continue

        if not browser:
            raise RuntimeError(
                f"Failed to launch browser with any channel (chromium, chrome, msedge): {last_err}. "
                "Run 'playwright install chromium' to download browser binaries."
            )

        self._browser = browser
        context = await self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self._page = await context.new_page()
        self._page.set_default_timeout(self._timeout_ms)

    async def _cleanup(self) -> None:
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
            self._page = None
            self._marks = {}
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _default_screenshot_path(self, prefix: str = "hermclaw_ss_") -> Path:
        out_dir = Path.home() / ".hermclaw" / "artifacts" / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir / f"{prefix}{int(time.time())}.png"

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "")

        if action == "close":
            await self._cleanup()
            return ToolResult(ok=True, output="Browser closed successfully.")

        nav_url = ""
        if action == "navigate":
            nav_url = str(args.get("url") or "").strip()
            if not nav_url:
                return ToolResult(ok=False, output="", error="'url' is required for navigate.")
            if not nav_url.startswith(("http://", "https://", "file://")):
                nav_url = f"https://{nav_url}"
            from hermclaw.security.url_safety import UnsafeURLError, is_loopback_http_url, validate_url

            is_local_prev = is_loopback_http_url(nav_url)
            if self._web_policy is not None:
                decision = self._web_policy.is_url_allowed(
                    nav_url, for_fetch=True, allow_local_preview=is_local_prev, check_ssrf=(not is_local_prev)
                )
                if not decision.allowed:
                    return ToolResult(
                        ok=False,
                        output="",
                        error=decision.reason,
                        metadata={"mode": decision.mode, "blocked": True},
                    )
            elif not is_local_prev:
                try:
                    validate_url(nav_url, allow_private=False)
                except UnsafeURLError as exc:
                    return ToolResult(ok=False, output="", error=str(exc), metadata={"blocked": True})

        try:
            await self._ensure_browser()
        except RuntimeError as exc:
            return ToolResult(ok=False, output="", error=str(exc))

        try:
            # -----------------------------------------------------------------
            # 1. Navigation & State
            # -----------------------------------------------------------------
            if action == "navigate":
                await self._page.goto(nav_url, wait_until="domcontentloaded")
                current_url = self._page.url
                if current_url and current_url != nav_url:
                    is_redir_local = is_loopback_http_url(current_url)
                    if self._web_policy is not None:
                        redirect_decision = self._web_policy.is_url_allowed(
                            current_url, for_fetch=True, allow_local_preview=is_redir_local, check_ssrf=(not is_redir_local)
                        )
                        if not redirect_decision.allowed:
                            try:
                                await self._page.goto("about:blank", wait_until="domcontentloaded")
                            except Exception:
                                pass
                            return ToolResult(
                                ok=False,
                                output="",
                                error=f"Redirect blocked: {redirect_decision.reason}",
                                metadata={"mode": redirect_decision.mode, "blocked": True},
                            )
                    elif not is_redir_local:
                        from hermclaw.security.url_safety import UnsafeURLError, validate_url

                        try:
                            validate_url(current_url, allow_private=False)
                        except UnsafeURLError as exc:
                            try:
                                await self._page.goto("about:blank", wait_until="domcontentloaded")
                            except Exception:
                                pass
                            return ToolResult(
                                ok=False,
                                output="",
                                error=f"Redirect blocked: {exc}",
                                metadata={"blocked": True},
                            )
                title = await self._page.title()
                return ToolResult(
                    ok=True,
                    output=f"🌐 Navigated to: {current_url}\nPage Title: {title}",
                    metadata={"url": current_url, "title": title},
                )

            # -----------------------------------------------------------------
            # 2. Visual Grounding (Set-of-Mark)
            # -----------------------------------------------------------------
            elif action == "annotate_marks":
                # Inject visual badges
                marks = await self._page.evaluate(_INJECT_SOM_JS)
                self._marks = marks or {}

                # Capture marked screenshot
                save_path = args.get("path") or str(self._default_screenshot_path("marked_"))
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                await self._page.screenshot(path=save_path, full_page=False)

                # Format human & LLM readable element list
                lines = [
                    f"✨ Visual markers injected ({len(self._marks)} interactive elements found).",
                    f"Screenshot saved with overlays to: {save_path}",
                    "\nVisible Interactive Marks:",
                ]
                for mid, m in list(self._marks.items())[:30]:
                    tag = m.get("tag", "el")
                    txt = m.get("text", "")
                    label = f' "{txt}"' if txt else ""
                    lines.append(f"  [{mid}] <{tag}>{label} (at x:{m['box']['x']}, y:{m['box']['y']})")
                if len(self._marks) > 30:
                    lines.append(f"  ... and {len(self._marks) - 30} more marks.")

                return ToolResult(
                    ok=True,
                    output="\n".join(lines),
                    metadata={
                        "marks_count": len(self._marks),
                        "screenshot_path": save_path,
                        "media_paths": [save_path],
                        "media_type": "image/png",
                        "marks": self._marks,
                    },
                )

            elif action == "click_mark":
                mark = str(args.get("mark", "")).strip()
                if not mark:
                    return ToolResult(ok=False, output="", error="'mark' parameter is required.")
                selector = f'[data-hermclaw-mark="{mark}"]'
                el = await self._page.query_selector(selector)
                if not el:
                    # If marks were not injected or cleared, try re-annotating first
                    return ToolResult(
                        ok=False,
                        output="",
                        error=f"Mark [{mark}] not found on page. Run 'annotate_marks' first to update visual overlays.",
                    )
                info = self._marks.get(mark, {})
                await el.click()
                return ToolResult(
                    ok=True,
                    output=f"🖱️ Clicked mark [{mark}] (<{info.get('tag', 'element')}>: \"{info.get('text', '')}\").",
                    metadata={"mark": mark, "target": info},
                )

            elif action == "fill_mark":
                mark = str(args.get("mark", "")).strip()
                text = str(args.get("text", ""))
                if not mark:
                    return ToolResult(ok=False, output="", error="'mark' parameter is required.")
                selector = f'[data-hermclaw-mark="{mark}"]'
                el = await self._page.query_selector(selector)
                if not el:
                    return ToolResult(
                        ok=False,
                        output="",
                        error=f"Mark [{mark}] not found. Run 'annotate_marks' first to refresh overlays.",
                    )
                await el.fill(text)
                return ToolResult(
                    ok=True,
                    output=f"⌨️ Typed into mark [{mark}]: \"{text}\"",
                    metadata={"mark": mark, "text": text},
                )

            elif action == "hover_mark":
                mark = str(args.get("mark", "")).strip()
                if not mark:
                    return ToolResult(ok=False, output="", error="'mark' parameter is required.")
                selector = f'[data-hermclaw-mark="{mark}"]'
                el = await self._page.query_selector(selector)
                if not el:
                    return ToolResult(ok=False, output="", error=f"Mark [{mark}] not found.")
                await el.hover()
                return ToolResult(ok=True, output=f"Hovered over mark [{mark}].")

            # -----------------------------------------------------------------
            # 3. Standard Interactions
            # -----------------------------------------------------------------
            elif action == "click":
                selector = args.get("selector", "")
                if not selector:
                    return ToolResult(ok=False, output="", error="'selector' is required for click.")
                await self._page.click(selector)
                return ToolResult(ok=True, output=f"Clicked element: {selector}")

            elif action == "type":
                selector = args.get("selector", "")
                text = args.get("text", "")
                if not selector:
                    return ToolResult(ok=False, output="", error="'selector' is required for type.")
                await self._page.fill(selector, text)
                return ToolResult(ok=True, output=f"Typed into {selector}: {text[:50]}...")

            elif action == "fill_form":
                fields = args.get("fields", {})
                if not fields:
                    return ToolResult(ok=False, output="", error="'fields' dict is required for fill_form.")
                filled = []
                for sel, val in fields.items():
                    await self._page.fill(sel, str(val))
                    filled.append(sel)
                return ToolResult(ok=True, output=f"Filled {len(filled)} fields: {', '.join(filled)}")

            # -----------------------------------------------------------------
            # 4. Screenshots & Visual Artifacts
            # -----------------------------------------------------------------
            elif action == "screenshot":
                save_path = args.get("path") or str(self._default_screenshot_path("viewport_"))
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                await self._page.screenshot(path=save_path, full_page=False)
                return ToolResult(
                    ok=True,
                    output=f"📸 Viewport screenshot captured: {save_path}",
                    metadata={"path": save_path, "media_paths": [save_path], "media_type": "image/png", "type": "viewport"},
                )

            elif action == "full_page_screenshot":
                save_path = args.get("path") or str(self._default_screenshot_path("fullpage_"))
                Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                await self._page.screenshot(path=save_path, full_page=True)
                return ToolResult(
                    ok=True,
                    output=f"🖼️ Full document screenshot captured: {save_path}",
                    metadata={"path": save_path, "media_paths": [save_path], "media_type": "image/png", "type": "full_page"},
                )

            # -----------------------------------------------------------------
            # 5. Inspection, DOM & Visual Assertions
            # -----------------------------------------------------------------
            elif action == "extract_dom":
                dom_tree = await self._page.evaluate(_EXTRACT_ACCESSIBILITY_DOM_JS)
                lines = dom_tree.splitlines()
                trimmed = "\n".join(lines[:120])
                if len(lines) > 120:
                    trimmed += f"\n... [truncated {len(lines) - 120} deeper nodes]"
                return ToolResult(
                    ok=True,
                    output=f"🌳 Accessibility DOM Snapshot:\n\n{trimmed}",
                    metadata={"total_lines": len(lines)},
                )

            elif action == "assert_visual":
                text = args.get("text", "")
                selector = args.get("selector", "")
                results = []
                all_ok = True

                if text:
                    found = await self._page.evaluate(
                        f"() => document.body.innerText.includes({json.dumps(text)})"
                    )
                    results.append(f"Text '{text}' visible: {'PASS' if found else 'FAIL'}")
                    if not found:
                        all_ok = False

                if selector:
                    el = await self._page.query_selector(selector)
                    visible = False
                    if el:
                        visible = await el.is_visible()
                    results.append(f"Selector '{selector}' visible: {'PASS' if visible else 'FAIL'}")
                    if not visible:
                        all_ok = False

                status_str = "All visual checks PASSED" if all_ok else "One or more visual checks FAILED"
                return ToolResult(
                    ok=all_ok,
                    output=f"👁️ Visual Assertion: {status_str}\n" + "\n".join(f"- {r}" for r in results),
                    metadata={"all_passed": all_ok, "details": results},
                )

            elif action == "get_text":
                selector = args.get("selector", "body")
                element = await self._page.query_selector(selector)
                if element is None:
                    return ToolResult(ok=False, output="", error=f"Element not found: {selector}")
                text = await element.inner_text()
                if len(text) > 5000:
                    text = text[:5000] + "\n... [truncated]"
                return ToolResult(ok=True, output=text)

            elif action == "evaluate_js":
                script = args.get("script", "")
                if not script:
                    return ToolResult(ok=False, output="", error="'script' is required for evaluate_js.")
                result = await self._page.evaluate(script)
                return ToolResult(ok=True, output=str(result))

            elif action == "scroll":
                direction = args.get("direction", "down")
                amount = args.get("amount", 500)
                delta = amount if direction == "down" else -amount
                await self._page.mouse.wheel(0, delta)
                return ToolResult(ok=True, output=f"Scrolled {direction} by {amount}px")

            elif action == "wait":
                selector = args.get("selector", "")
                if selector:
                    await self._page.wait_for_selector(selector)
                    return ToolResult(ok=True, output=f"Element appeared: {selector}")
                else:
                    await asyncio.sleep(2)
                    return ToolResult(ok=True, output="Waited 2 seconds.")

            elif action == "back":
                await self._page.go_back()
                return ToolResult(ok=True, output="Navigated back.")

            elif action == "forward":
                await self._page.go_forward()
                return ToolResult(ok=True, output="Navigated forward.")

            else:
                return ToolResult(ok=False, output="", error=f"Unknown browser action: '{action}'.")

        except Exception as exc:
            logger.error("browser.action_error", action=action, error=str(exc))
            return ToolResult(ok=False, output="", error=f"Browser action '{action}' failed: {exc}")
