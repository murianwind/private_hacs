"""
marked 번들 고정 테스트 — Given/When/Then(BDD)

README 렌더러(marked)를 런타임에 CDN에서 버전 없이 받던 방식(무결성 검증 없음)에서,
버전과 sha256을 고정한 파일을 저장소에 포함하는 방식으로 바꾼 것을 검증한다.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from custom_components.private_hacs.panel import async_ensure_frontend_assets

COMPONENT = Path(__file__).parent.parent / "custom_components" / "private_hacs"
JS_DIR = COMPONENT / "frontend" / "js"
MARKED = JS_DIR / "marked.umd.js"

# npm marked@18.4.1 의 lib/marked.umd.js 에서 마지막 줄의 소스맵 참조
# (`//# sourceMappingURL=marked.umd.js.map`, 맵 파일 미포함)만 지운 파일.
# 재현: `npm pack marked@18.4.1` → lib/marked.umd.js 마지막 줄 삭제 → sha256.
MARKED_VERSION = "18.4.1"
MARKED_SHA256 = "1b6ff8a5f322247833943f9ef141722938efa1cfc48bc5c26c1c1e848be9b42c"


class TestVendoredMarked:
    def test_given_repo__when_look_for_marked__then_pinned_file_and_license_exist(self):
        """
        Given: 저장소
        When:  frontend/js를 본다
        Then:  버전이 고정된 marked와 라이선스 파일이 있다
        """
        assert MARKED.is_file()
        assert f"marked v{MARKED_VERSION}" in MARKED.read_text(encoding="utf-8")[:200]
        assert (JS_DIR / "LICENSE.marked").is_file()

    def test_given_vendored_marked__when_hashed__then_matches_pinned_sha256(self):
        """
        Given: 포함된 marked
        When:  sha256을 계산한다
        Then:  고정한 값과 같다 (임의 변조·무단 교체 탐지)
        """
        assert hashlib.sha256(MARKED.read_bytes()).hexdigest() == MARKED_SHA256

    def test_given_vendored_marked__when_read__then_no_dangling_sourcemap_reference(self):
        assert "sourceMappingURL" not in MARKED.read_text(encoding="utf-8")

    def test_given_panel_html__when_read__then_loads_pinned_file_not_legacy_name(self):
        """
        Given: panel.html
        When:  marked 로드 태그를 본다
        Then:  고정 파일을 가리키고, 런타임 생성되던 옛 파일명은 쓰지 않는다
        """
        html = (COMPONENT / "frontend" / "panel.html").read_text(encoding="utf-8")
        assert '<script src="/private_hacs_panel/js/marked.umd.js"></script>' in html
        assert "marked.min.js" not in html

    def test_given_panel_module__when_read__then_no_runtime_cdn_download(self):
        """
        Given: panel.py
        When:  소스를 본다
        Then:  CDN 다운로드 코드가 없다 (버전 미고정·무결성 미검증 다운로드 제거)
        """
        src = (COMPONENT / "panel.py").read_text(encoding="utf-8")
        assert "jsdelivr" not in src
        assert "_async_ensure_marked_js" not in src
        assert "async_get_clientsession" not in src


class TestLegacyMarkedCleanup:
    @pytest.mark.asyncio
    async def test_given_legacy_runtime_downloaded_marked__when_ensure_assets__then_removed(self, tmp_path):
        """
        Given: 이전 버전이 CDN에서 받아 둔 marked.min.js(무결성 미검증)가 js 폴더에 남아 있음
        When:  async_ensure_frontend_assets 호출
        Then:  그 파일은 삭제된다 (고정되지 않은 파일이 계속 제공되지 않도록)
        """
        js_dir = tmp_path / "frontend" / "js"
        js_dir.mkdir(parents=True)
        legacy = js_dir / "marked.min.js"
        legacy.write_text("// downloaded unpinned")
        hass = MagicMock()

        async def run(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = run

        with patch("custom_components.private_hacs.panel.os.path.dirname", return_value=str(tmp_path)):
            await async_ensure_frontend_assets(hass)

        assert not legacy.exists()
        assert (js_dir / "panel.js").is_file()

    @pytest.mark.asyncio
    async def test_given_no_legacy_file__when_ensure_assets__then_no_error(self, tmp_path):
        hass = MagicMock()

        async def run(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = run

        with patch("custom_components.private_hacs.panel.os.path.dirname", return_value=str(tmp_path)):
            await async_ensure_frontend_assets(hass)

        assert os.path.isfile(tmp_path / "frontend" / "js" / "panel.js")

    @pytest.mark.asyncio
    async def test_given_pinned_marked_present__when_ensure_assets__then_pinned_file_untouched(self, tmp_path):
        """
        Given: 자기 재설치 후 git 내용으로 복원된 고정 marked.umd.js가 있음
        When:  async_ensure_frontend_assets 호출
        Then:  고정 파일은 삭제·변경되지 않는다 (정리 대상은 옛 marked.min.js뿐)
        """
        js_dir = tmp_path / "frontend" / "js"
        js_dir.mkdir(parents=True)
        pinned = js_dir / "marked.umd.js"
        pinned.write_text("// pinned")
        hass = MagicMock()

        async def run(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = run

        with patch("custom_components.private_hacs.panel.os.path.dirname", return_value=str(tmp_path)):
            await async_ensure_frontend_assets(hass)

        assert pinned.read_text() == "// pinned"

    @pytest.mark.asyncio
    async def test_given_legacy_file_cannot_be_removed__when_ensure_assets__then_warns_and_continues(
        self, tmp_path, caplog
    ):
        """
        Given: 옛 marked.min.js 삭제가 PermissionError로 실패
        When:  async_ensure_frontend_assets 호출
        Then:  예외가 전파되지 않고 경고 로그만 남기며 panel.js 생성은 계속된다
        """
        js_dir = tmp_path / "frontend" / "js"
        js_dir.mkdir(parents=True)
        hass = MagicMock()

        async def run(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = run

        with patch("custom_components.private_hacs.panel.os.path.dirname", return_value=str(tmp_path)), \
             patch("custom_components.private_hacs.panel.os.remove", side_effect=PermissionError("denied")), \
             caplog.at_level("WARNING"):
            await async_ensure_frontend_assets(hass)

        assert "marked.min.js 삭제 실패" in caplog.text
        assert (js_dir / "panel.js").is_file()
