"""Unit and integration tests for Browser & Vision Automation (Playwright + Set-of-Mark)."""

from __future__ import annotations

import os
from pathlib import Path
import pytest

pytest.importorskip("playwright", reason="Playwright is required for browser_vision tests")

from hermclaw.tools.browser_tool import BrowserTool
from hermclaw.tools.browser_vision import BrowserVisionTool


@pytest.fixture
def sample_html_file(tmp_path: Path) -> Path:
    html_content = """<!DOCTYPE html>
<html>
<head>
    <title>Hermclaw Vision Test Page</title>
    <style>
        body { font-family: sans-serif; padding: 20px; background: #0f172a; color: #f8fafc; }
        .btn { padding: 8px 16px; background: #2563eb; color: #fff; border: none; cursor: pointer; }
        .input-box { padding: 8px; border: 1px solid #475569; background: #1e293b; color: #fff; }
        #output-log { margin-top: 15px; padding: 10px; background: #1e293b; border-radius: 4px; }
    </style>
</head>
<body>
    <h1 id="hero-heading">Welcome to Hermclaw Agent</h1>
    <p>Automated visual testing and Set-of-Mark verification.</p>
    
    <div style="margin: 20px 0;">
        <input type="text" id="username-input" class="input-box" placeholder="Enter username..." />
        <button id="submit-btn" class="btn" onclick="document.getElementById('output-log').innerText = 'User submitted: ' + document.getElementById('username-input').value;">Submit Action</button>
        <a href="#docs" id="docs-link" style="color: #38bdf8; margin-left: 15px;">Read Documentation</a>
    </div>

    <div id="output-log">Waiting for interaction...</div>
</body>
</html>
"""
    p = tmp_path / "test_page.html"
    p.write_text(html_content, encoding="utf-8")
    return p


@pytest.mark.asyncio
async def test_browser_set_of_mark_and_interactions(sample_html_file: Path, tmp_path: Path):
    browser = BrowserTool(headless=True)
    file_url = sample_html_file.as_uri()

    try:
        # 1. Navigate to local HTML file
        nav_res = await browser.execute({"action": "navigate", "url": file_url})
        assert nav_res.ok
        assert "Hermclaw Vision Test Page" in nav_res.output

        # 2. Annotate Set-of-Mark
        ss_path = tmp_path / "marked.png"
        mark_res = await browser.execute({"action": "annotate_marks", "path": str(ss_path)})
        assert mark_res.ok
        assert mark_res.metadata["marks_count"] >= 3  # input, button, link
        assert ss_path.exists()
        assert "Visible Interactive Marks" in mark_res.output

        # Find the mark for the input and button
        marks = mark_res.metadata["marks"]
        input_mark = None
        btn_mark = None
        for mid, m in marks.items():
            if m.get("tag") == "input":
                input_mark = mid
            elif m.get("tag") == "button":
                btn_mark = mid

        assert input_mark is not None
        assert btn_mark is not None

        # 3. Fill mark (type username)
        fill_res = await browser.execute({"action": "fill_mark", "mark": input_mark, "text": "ClawAgent"})
        assert fill_res.ok
        assert "ClawAgent" in fill_res.output

        # 4. Click mark (click submit)
        click_res = await browser.execute({"action": "click_mark", "mark": btn_mark})
        assert click_res.ok
        assert "Clicked mark" in click_res.output

        # 5. Assert visual / text state
        vis_res = await browser.execute({"action": "assert_visual", "text": "User submitted: ClawAgent"})
        assert vis_res.ok
        assert "All visual checks PASSED" in vis_res.output

        # 6. Extract clean DOM tree
        dom_res = await browser.execute({"action": "extract_dom"})
        assert dom_res.ok
        assert "hero-heading" in dom_res.output or "Welcome to Hermclaw Agent" in dom_res.output

    finally:
        await browser.execute({"action": "close"})


@pytest.mark.asyncio
async def test_browser_vision_tool_workflow(sample_html_file: Path):
    browser = BrowserTool(headless=True)
    vision_tool = BrowserVisionTool(browser_tool=browser)
    file_url = sample_html_file.as_uri()

    try:
        # 1. Open and Inspect
        inspect_res = await vision_tool.execute({"action": "open_and_inspect", "url": file_url})
        assert inspect_res.ok
        assert "Visual markers injected" in inspect_res.output

        # 2. Vision Verify
        verify_res = await vision_tool.execute({
            "action": "vision_verify",
            "url": file_url,
            "expected_elements": ["Welcome to Hermclaw Agent", "#submit-btn"],
        })
        assert verify_res.ok
        assert "All visual checks PASSED" in verify_res.output

        # 3. Screenshot Preview
        prev_res = await vision_tool.execute({"action": "screenshot_preview"})
        assert prev_res.ok
        assert Path(prev_res.metadata["path"]).exists()

    finally:
        await browser.execute({"action": "close"})
