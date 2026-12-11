"""Autonomous visual web browser tool combining Playwright with Set-of-Mark visual grounding.

Allows the agent to:
1. Open pages and automatically generate annotated visual maps.
2. Visually interact with elements by mark number and immediately verify the visual result.
3. Conduct automated visual UI verification of local web apps and live sites.
"""

from __future__ import annotations

from typing import Any, Optional

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec
from hermclaw.tools.browser_tool import BrowserTool


class BrowserVisionTool(ToolABC):
    """High-level visual browser agent tool with Set-of-Mark visual feedback loops."""

    def __init__(self, browser_tool: Optional[BrowserTool] = None) -> None:
        self.browser = browser_tool or BrowserTool(headless=True)

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_vision",
            description=(
                "Autonomous visual web browser automation. Combines Playwright with Set-of-Mark "
                "visual grounding to visually inspect pages, click/fill elements by mark number, "
                "verify web UI states, and capture screenshots."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "open_and_inspect",
                            "vision_interact",
                            "vision_verify",
                            "screenshot_preview",
                        ],
                        "description": "High-level visual automation action.",
                    },
                    "url": {
                        "type": "string",
                        "description": "URL or local file path to open (e.g. 'http://localhost:5173', 'https://github.com').",
                    },
                    "mark": {
                        "type": "string",
                        "description": "Visual mark number (e.g. '1', '2') to interact with.",
                    },
                    "interact_action": {
                        "type": "string",
                        "enum": ["click", "fill", "hover"],
                        "description": "Type of interaction to perform on the mark.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Text to fill when interact_action is 'fill'.",
                    },
                    "expected_elements": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Selectors or text expected to be visible for 'vision_verify'.",
                    },
                },
                "required": ["action"],
            },
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "")

        # ---------------------------------------------------------------------
        # 1. Open and Inspect: Navigate + Annotate + Capture
        # ---------------------------------------------------------------------
        if action == "open_and_inspect":
            url = args.get("url", "")
            if not url:
                return ToolResult(ok=False, output="", error="'url' parameter is required for 'open_and_inspect'.")

            # 1. Navigate
            nav_res = await self.browser.execute({"action": "navigate", "url": url})
            if not nav_res.ok:
                return nav_res

            # Brief wait for animations / dynamic rendering
            await self.browser.execute({"action": "wait"})

            # 2. Annotate marks
            mark_res = await self.browser.execute({"action": "annotate_marks"})
            return ToolResult(
                ok=True,
                output=(
                    f"🌐 Successfully loaded {url}\n\n"
                    f"{nav_res.output}\n\n"
                    f"{mark_res.output}"
                ),
                metadata={
                    "nav": nav_res.metadata,
                    "marks": mark_res.metadata,
                },
            )

        # ---------------------------------------------------------------------
        # 2. Vision Interact: Act on mark + Re-annotate + Capture outcome
        # ---------------------------------------------------------------------
        elif action == "vision_interact":
            mark = str(args.get("mark", "")).strip()
            interact_action = args.get("interact_action", "click")
            text = args.get("text", "")

            if not mark:
                return ToolResult(ok=False, output="", error="'mark' parameter is required for 'vision_interact'.")

            if interact_action == "fill":
                act_res = await self.browser.execute({"action": "fill_mark", "mark": mark, "text": text})
            elif interact_action == "hover":
                act_res = await self.browser.execute({"action": "hover_mark", "mark": mark})
            else:
                act_res = await self.browser.execute({"action": "click_mark", "mark": mark})

            if not act_res.ok:
                return act_res

            # Wait briefly for DOM / navigation changes
            await self.browser.execute({"action": "wait"})

            # Re-annotate to show the visual outcome of the action
            next_mark_res = await self.browser.execute({"action": "annotate_marks"})

            return ToolResult(
                ok=True,
                output=(
                    f"{act_res.output}\n\n"
                    f"Visual state after action:\n{next_mark_res.output}"
                ),
                metadata={
                    "action_result": act_res.metadata,
                    "updated_state": next_mark_res.metadata,
                },
            )

        # ---------------------------------------------------------------------
        # 3. Vision Verify: Check UI elements and layout
        # ---------------------------------------------------------------------
        elif action == "vision_verify":
            url = args.get("url")
            if url:
                nav_res = await self.browser.execute({"action": "navigate", "url": url})
                if not nav_res.ok:
                    return nav_res
                await self.browser.execute({"action": "wait"})

            expected = args.get("expected_elements") or []
            verification_results = []
            all_passed = True

            for item in expected:
                res = await self.browser.execute({"action": "assert_visual", "text": item, "selector": item})
                # Check if either text or selector passed
                is_pass = any("PASS" in str(d) for d in res.metadata.get("details", []))
                if is_pass:
                    verification_results.append(f"✅ '{item}' is visible")
                else:
                    verification_results.append(f"❌ '{item}' NOT found or not visible")
                    all_passed = False

            ss_res = await self.browser.execute({"action": "screenshot"})

            status_summary = "All visual checks PASSED" if all_passed else "Some visual checks FAILED"
            return ToolResult(
                ok=all_passed,
                output=(
                    f"👁️ Visual Verification ({status_summary}):\n"
                    + "\n".join(verification_results)
                    + f"\n\nVerification screenshot: {ss_res.metadata.get('path', '')}"
                ),
                metadata={
                    "all_passed": all_passed,
                    "checks": verification_results,
                    "screenshot": ss_res.metadata.get("path"),
                    "media_paths": [ss_res.metadata.get("path")] if ss_res.metadata.get("path") else [],
                },
            )

        # ---------------------------------------------------------------------
        # 4. Screenshot Preview: Capture high-res screenshot
        # ---------------------------------------------------------------------
        elif action == "screenshot_preview":
            url = args.get("url")
            if url:
                nav_res = await self.browser.execute({"action": "navigate", "url": url})
                if not nav_res.ok:
                    return nav_res
                await self.browser.execute({"action": "wait"})

            ss_res = await self.browser.execute({"action": "full_page_screenshot"})
            return ss_res

        else:
            return ToolResult(ok=False, output="", error=f"Unknown vision action: '{action}'.")
