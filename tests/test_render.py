"""渲染器输出的格式与体积约束。

渲染器统一输出 JPEG（为了压体积、加快 QQ 上传），这里锁住这个行为，
而不是旧版的「按大小在 PNG / JPEG 之间切换」。
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from core import render


def test_capture_is_usable_rejects_empty_file(tmp_path):
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    assert render._capture_is_usable(empty) is False


def test_capture_is_usable_accepts_non_empty_file(tmp_path):
    ok = tmp_path / "ok.jpg"
    ok.write_bytes(b"\xff\xd8\xff")
    assert render._capture_is_usable(ok) is True


def test_capture_is_usable_rejects_missing_file(tmp_path):
    assert render._capture_is_usable(tmp_path / "nope.jpg") is False


def test_max_card_px_is_conservative():
    # Above this a card is forwarded as source artwork instead of rendered.
    assert render.MAX_CARD_PX <= 30000


@pytest.mark.parametrize("height", [100, 8000])
def test_render_output_is_jpeg(tmp_path, monkeypatch, height):
    """不管卡片多高，截图都按 JPEG 落盘，且文件非空。"""
    (tmp_path / "test.html").write_text("<div>test</div>", encoding="utf-8")
    renderer = render.Renderer(tmp_path, tmp_path / "cache")
    page = AsyncMock()
    page.locator = Mock(return_value=page)
    page.first = page
    page.bounding_box.return_value = {"width": 100, "height": height}
    page.evaluate.return_value = []
    page.count.return_value = 0

    async def screenshot(**kwargs):
        assert kwargs["type"] == "jpeg"
        assert 1 <= kwargs["quality"] <= 100
        Image.new("RGB", (100, height), (100, 120, 140)).save(
            kwargs["path"], "JPEG"
        )

    page.screenshot.side_effect = screenshot
    renderer.start = AsyncMock(return_value=True)
    renderer._browser = AsyncMock()
    renderer._load_card_page = AsyncMock(return_value=page)
    monkeypatch.setattr(render, "decorate_html", AsyncMock())

    output = asyncio.run(renderer.render_html("test.html", {}))
    assert output is not None
    assert output.suffix == ".jpg"
    assert output.stat().st_size > 0
    with Image.open(output) as image:
        assert image.format == "JPEG"
        assert image.size == (100, height)


def test_render_slots_follow_the_config(tmp_path):
    """并发闸门默认 2，配多少就是多少，非法值夹回 1。"""
    cozy = render.Renderer(tmp_path, tmp_path / "cache")
    assert cozy._render_slots._value == 2

    wide = render.Renderer(tmp_path, tmp_path / "cache", max_concurrent=5)
    assert wide._render_slots._value == 5

    bogus = render.Renderer(tmp_path, tmp_path / "cache", max_concurrent=0)
    assert bogus._render_slots._value == 1


@pytest.mark.anyio
async def test_concurrent_renders_wait_for_a_free_slot(tmp_path, monkeypatch):
    """5 张卡同时来，真正并行的只有 2 张，其余排队。"""
    renderer = render.Renderer(tmp_path, tmp_path / "cache", max_concurrent=2)
    active = 0
    peak = 0

    async def fake_inner(template_name, data):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return None

    monkeypatch.setattr(renderer, "_render_html_inner", fake_inner)
    await asyncio.gather(*(renderer.render_html("sanity.html", {}) for _ in range(5)))
    assert peak == 2
