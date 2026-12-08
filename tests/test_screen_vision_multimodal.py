"""Tests for multi-tier ScreenVisionTool: OCR phrase matching, VLM grounding + PrivacyGuard, click_and_verify, type_into."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest
from PIL import Image, ImageDraw

from hermclaw.tools.screen_vision import (
    ScreenVisionTool,
    compute_visual_change_ratio,
    match_ocr_words,
    parse_vlm_grounding_json,
)


def test_match_ocr_words_single_and_multiline_phrase():
    words = [
        {"text": "Save", "bounds": [100, 50, 40, 20], "source": "windows-ocr"},
        {"text": "Changes", "bounds": [145, 51, 60, 20], "source": "windows-ocr"},
        {"text": "Other", "bounds": [100, 300, 40, 20], "source": "windows-ocr"},
        {"text": "Row", "bounds": [145, 300, 35, 20], "source": "windows-ocr"},
    ]

    single = match_ocr_words(words, "Save")
    assert len(single) == 1
    assert (single[0]["center_x"], single[0]["center_y"]) == (120, 60)

    phrase = match_ocr_words(words, "save changes")
    assert len(phrase) == 1
    assert phrase[0]["bounds"] == [100, 50, 105, 21]
    assert (phrase[0]["center_x"], phrase[0]["center_y"]) == (152, 60)

    # Words on far-apart lines shouldn't merge into a phrase
    split = match_ocr_words(words, "Changes Other")
    assert split == []


def test_parse_vlm_grounding_json_scaling_and_offset():
    raw = 'Here is the button:\n```json\n{"found": true, "x": 200, "y": 150, "label": "Submit", "confidence": 0.92}\n```'
    match = parse_vlm_grounding_json(raw, scale_x=2.0, scale_y=2.0, left=1920, top=0)
    assert match is not None
    assert match["center_x"] == 1920 + 400
    assert match["center_y"] == 300
    assert match["source"] == "vlm"

    assert parse_vlm_grounding_json('{"found": false}') is None
    assert parse_vlm_grounding_json("no json here") is None


def test_compute_visual_change_ratio():
    img1 = Image.new("RGB", (320, 180), color=(20, 20, 20))
    img2 = Image.new("RGB", (320, 180), color=(20, 20, 20))
    assert compute_visual_change_ratio(img1, img2) == 0.0

    draw = ImageDraw.Draw(img2)
    draw.rectangle([40, 40, 220, 140], fill=(240, 240, 240))
    assert compute_visual_change_ratio(img1, img2) > 0.25


@pytest.mark.asyncio
async def test_resolve_element_tiers_and_privacy_masking(monkeypatch):
    tool = ScreenVisionTool()
    blank = Image.new("RGB", (800, 600), color=(30, 30, 30))

    # Tier 1 empty -> Tier 2 OCR hit stops before VLM
    monkeypatch.setattr(tool, "_search_ui_text", lambda q: [])
    monkeypatch.setattr(tool, "_capture_screen", lambda: (blank, 0, 0))

    async def _ocr_hit(img, left=0, top=0):
        return [{"text": "Deploy", "bounds": [300, 400, 80, 30], "source": "windows-ocr"}]

    vlm_called = False

    async def _vlm_should_not_run(*args, **kwargs):
        nonlocal vlm_called
        vlm_called = True
        return []

    monkeypatch.setattr(tool, "_extract_ocr_words", _ocr_hit)
    monkeypatch.setattr(tool, "_vlm_ground_element", _vlm_should_not_run)

    res = await tool.execute({"action": "find_element", "target_text": "Deploy"})
    assert res.ok is True
    assert vlm_called is False
    assert (res.metadata["match"]["center_x"], res.metadata["match"]["center_y"]) == (340, 415)

    # Now verify _vlm_ground_element invokes PrivacyGuard before outbound HTTP when window is sensitive
    async def _ocr_empty(img, left=0, top=0):
        return []

    monkeypatch.setattr(tool, "_extract_ocr_words", _ocr_empty)
    monkeypatch.setattr(tool, "_active_window_title", lambda: "1Password - Vault")

    masked_spy = []
    orig_mask = tool._privacy_guard.mask_screenshot_if_sensitive

    def _mask_wrapper(img, title):
        masked_img, did_mask = orig_mask(img, title)
        masked_spy.append(did_mask)
        return masked_img, did_mask

    monkeypatch.setattr(tool._privacy_guard, "mask_screenshot_if_sensitive", _mask_wrapper)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"found": true, "x": 120, "y": 240, "label": "Gear"}'}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr("hermclaw.tools.screen_vision.httpx.AsyncClient", _FakeClient)
    monkeypatch.delattr(tool, "_vlm_ground_element")

    vlm_matches = await tool._vlm_ground_element(blank, "settings gear icon", left=0, top=0)
    assert masked_spy == [True]
    assert len(vlm_matches) == 1
    assert (vlm_matches[0]["center_x"], vlm_matches[0]["center_y"]) == (120, 240)


@pytest.mark.asyncio
async def test_click_and_verify_type_into_and_ocr_screen(monkeypatch):
    tool = ScreenVisionTool()
    img_before = Image.new("RGB", (400, 300), color=(10, 10, 10))
    img_after = Image.new("RGB", (400, 300), color=(10, 10, 10))
    ImageDraw.Draw(img_after).rectangle([20, 20, 350, 250], fill=(220, 220, 220))

    capture_seq = [img_before, img_before, img_after, img_before]
    monkeypatch.setattr(tool, "_search_ui_text", lambda q: [])
    monkeypatch.setattr(tool, "_capture_screen", lambda: (capture_seq.pop(0) if capture_seq else img_after, 0, 0))

    async def _ocr(img, left=0, top=0):
        if img is img_before:
            return [
                {"text": "Run", "bounds": [50, 80, 40, 20], "source": "windows-ocr"},
                {"text": "Search", "bounds": [100, 20, 80, 24], "source": "windows-ocr"},
            ]
        return [{"text": "Build", "bounds": [60, 120, 40, 20]}, {"text": "Succeeded", "bounds": [105, 120, 80, 20]}]

    monkeypatch.setattr(tool, "_extract_ocr_words", _ocr)

    # 1. ocr_screen
    ocr_res = await tool.execute({"action": "ocr_screen"})
    assert ocr_res.ok is True
    assert "tokens" in ocr_res.output or "token(s)" in ocr_res.output

    # 2. click_and_verify verifies both pixel delta AND post-click verify_text
    fake_pyautogui = MagicMock()
    with patch.dict("sys.modules", {"pyautogui": fake_pyautogui}):
        cv_res = await tool.execute({
            "action": "click_and_verify",
            "target_text": "Run",
            "verify_text": "Build Succeeded",
            "settle_seconds": 0.05,
            "allow_vlm": False,
        })
    assert cv_res.ok is True
    assert cv_res.metadata["verified"] is True
    assert cv_res.metadata["visual_change_ratio"] > 0.2
    fake_pyautogui.click.assert_called_with(70, 90)

    # 3. type_into clicks grounded input box, clears, types, presses Enter
    capture_seq.append(img_before)
    fake_pyautogui2 = MagicMock()
    with patch.dict("sys.modules", {"pyautogui": fake_pyautogui2}):
        ti_res = await tool.execute({
            "action": "type_into",
            "target_text": "Search",
            "text": "hermclaw",
            "clear_first": True,
            "press_enter": True,
            "allow_vlm": False,
        })
    assert ti_res.ok is True
    fake_pyautogui2.click.assert_called_with(140, 32)
    fake_pyautogui2.hotkey.assert_called_with("ctrl", "a")
    fake_pyautogui2.typewrite.assert_called_with("hermclaw", interval=0.015)
    fake_pyautogui2.press.assert_called_with("enter")
