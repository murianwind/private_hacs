"""
아이콘 제공 뷰 테스트 — Given/When/Then(BDD)

예전에는 /private_hacs_icons 를 custom_components 디렉터리 전체에 대한 인증 없는 정적
경로로 열어 두어, 설치된 모든 통합구성요소의 소스와 manifest까지 로그인 없이 읽을 수 있었다.
필요한 것은 {component_id}/brand/icon.png 뿐이므로 그 파일만 제공하는 전용 뷰로 바꾼다.
(<img>와 엔티티 사진은 인증 헤더를 보낼 수 없어 이 뷰는 인증 없이 열려 있어야 한다.)
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from homeassistant.helpers.http import KEY_HASS

from custom_components.private_hacs.panel import (
    _ICON_VIEW_HASS_IDS,
    _REGISTERED_HASS_IDS,
    PrivateHacsIconView,
    async_remove_panel,
    async_setup_panel,
)

PNG = b"\x89PNG\r\n\x1a\nfake"


def _hass(tmp_path):
    hass = MagicMock()
    hass.is_stopping = False  # HA의 요청 핸들러는 종료 중이면 503을 돌려준다
    hass.config.path = lambda *parts: os.path.join(str(tmp_path), *parts)
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))
    hass.http.async_register_static_paths = AsyncMock()
    return hass


@pytest.fixture
def custom_components(tmp_path):
    """custom_components/{good,secret_less}/ 와 설정 디렉터리 밖의 비밀 파일을 만든다."""
    cc = tmp_path / "custom_components"
    (cc / "good" / "brand").mkdir(parents=True)
    (cc / "good" / "brand" / "icon.png").write_bytes(PNG)
    (cc / "good" / "manifest.json").write_text('{"secret": "manifest"}')
    (cc / "good" / "__init__.py").write_text("SECRET = 1")
    (cc / "noicon").mkdir()
    (tmp_path / "secrets.yaml").write_text("password: hunter2")
    return cc


@asynccontextmanager
async def _serve(tmp_path):
    """실제 aiohttp 서버에 아이콘 뷰를 올리고 클라이언트를 돌려준다."""
    hass = _hass(tmp_path)
    app = web.Application()
    app[KEY_HASS] = hass
    PrivateHacsIconView(hass).register(hass, app, app.router)  # HA가 실제로 등록하는 방식
    async with TestClient(TestServer(app)) as client:
        yield client


class TestIconView:
    def test_given_view__when_inspected__then_public_and_fixed_filename(self):
        """
        Given: 아이콘 뷰
        When:  설정을 본다
        Then:  인증 없이 열려 있고(<img> 용), URL은 brand/icon.png로 고정돼 있다
        """
        view = PrivateHacsIconView(MagicMock())

        assert view.requires_auth is False
        assert view.url == "/private_hacs_icons/{component_id}/brand/icon.png"

    @pytest.mark.asyncio
    async def test_given_existing_icon__when_requested__then_png_served(self, socket_enabled, tmp_path, custom_components):
        """
        Given: brand/icon.png가 있는 통합구성요소
        When:  아이콘을 요청한다
        Then:  PNG 내용이 200으로 제공된다
        """
        async with _serve(tmp_path) as client:
            resp = await client.get("/private_hacs_icons/good/brand/icon.png")
            assert resp.status == 200
            assert await resp.read() == PNG

    @pytest.mark.asyncio
    async def test_given_component_without_icon__when_requested__then_404(self, socket_enabled, tmp_path, custom_components):
        """
        Given: 아이콘이 없는 통합구성요소
        When:  아이콘을 요청한다
        Then:  404
        """
        async with _serve(tmp_path) as client:
            resp = await client.get("/private_hacs_icons/noicon/brand/icon.png")

            assert resp.status == 404

    @pytest.mark.parametrize(
        "path",
        [
            "/private_hacs_icons/good/manifest.json",
            "/private_hacs_icons/good/__init__.py",
            "/private_hacs_icons/good/brand/",
            "/private_hacs_icons/good",
            "/private_hacs_icons/",
        ],
    )
    @pytest.mark.asyncio
    async def test_given_non_icon_files__when_requested__then_not_served(self, socket_enabled, tmp_path, custom_components, path):
        """
        Given: 같은 통합구성요소 폴더의 manifest.json, 소스, 디렉터리
        When:  요청한다
        Then:  제공되지 않는다 (icon.png 외에는 라우트 자체가 없다)
        """
        async with _serve(tmp_path) as client:
            resp = await client.get(path)

            assert resp.status == 404
            assert b"secret" not in await resp.read()

    @pytest.mark.parametrize("component_id", ["..", "a.b", "%2e%2e", "good%2f..", "..%5c.."])
    @pytest.mark.asyncio
    async def test_given_traversal_component_id__when_requested__then_404(self, socket_enabled, tmp_path, custom_components, component_id):
        """
        Given: 경로를 벗어나려는 component_id
        When:  요청한다
        Then:  404이고 설정 디렉터리 밖의 파일은 읽히지 않는다
        """
        async with _serve(tmp_path) as client:
            resp = await client.get(f"/private_hacs_icons/{component_id}/brand/icon.png")

            assert resp.status == 404
            assert b"hunter2" not in await resp.read()

    @pytest.mark.asyncio
    async def test_given_icon_symlink_outside_config__when_requested__then_404(
        self, socket_enabled, custom_components, tmp_path
    ):
        """
        Given: icon.png가 설정 디렉터리 밖 파일을 가리키는 심볼릭 링크
        When:  요청한다
        Then:  404 (realpath가 custom_components 밖이면 제공하지 않는다)
        """
        link = custom_components / "noicon" / "brand"
        link.mkdir()
        (link / "icon.png").symlink_to(tmp_path / "secrets.yaml")

        async with _serve(tmp_path) as client:
            resp = await client.get("/private_hacs_icons/noicon/brand/icon.png")

            assert resp.status == 404
            assert b"hunter2" not in await resp.read()


    @pytest.mark.asyncio
    async def test_given_symlinked_component_dir_outside_config__when_requested__then_404(
        self, socket_enabled, custom_components, tmp_path
    ):
        """
        Given: custom_components/linked 가 설정 디렉터리 밖 디렉터리를 가리키는 심볼릭 링크
               (이전 정적 경로도 follow_symlinks=False라 같은 경우를 제공하지 않았다)
        When:  그 컴포넌트의 아이콘을 요청한다
        Then:  404 — 링크된 컴포넌트는 지원하지 않는 것이 의도된 동작이다
        """
        outside = tmp_path / "outside" / "brand"
        outside.mkdir(parents=True)
        (outside / "icon.png").write_bytes(PNG)
        (custom_components / "linked").symlink_to(tmp_path / "outside")

        async with _serve(tmp_path) as client:
            resp = await client.get("/private_hacs_icons/linked/brand/icon.png")

            assert resp.status == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("component_id", ["ＧＯＯＤ", "gööd", "good%00", "good%20"])
    async def test_given_non_ascii_or_control_component_id__when_requested__then_404(
        self, socket_enabled, tmp_path, custom_components, component_id
    ):
        """
        Given: 전각/악센트 문자나 NUL·공백이 든 component_id
        When:  요청한다
        Then:  404 (is_valid_component_id의 ASCII 규칙대로 처리된다)
        """
        async with _serve(tmp_path) as client:
            resp = await client.get(f"/private_hacs_icons/{component_id}/brand/icon.png")

            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_given_unsafe_but_existing_dir_name__when_requested__then_404(
        self, socket_enabled, custom_components, tmp_path
    ):
        """
        Given: component_id 규칙(영문/숫자/_/-)에 맞지 않는 이름의 폴더에 icon.png가 실제로 있음
        When:  요청한다
        Then:  404 (파일이 있어도 ID 검증을 먼저 통과해야 한다)
        """
        odd = custom_components / "a.b" / "brand"
        odd.mkdir(parents=True)
        (odd / "icon.png").write_bytes(PNG)

        async with _serve(tmp_path) as client:
            resp = await client.get("/private_hacs_icons/a.b/brand/icon.png")

            assert resp.status == 404


class TestPanelRegistration:
    @pytest.mark.asyncio
    async def test_given_setup_remove_setup__when_re_registered__then_icon_view_registered_once(self, tmp_path):
        """
        Given: 설정 → 제거 → 재설정 순서로 호출 (엔트리 재로드)
        When:  async_setup_panel을 다시 호출
        Then:  뷰는 한 번만 등록된다 (HA 라우터는 뷰를 제거할 수 없고,
               같은 경로를 두 번 등록하면 RuntimeError가 난다)
        """
        _REGISTERED_HASS_IDS.clear()
        _ICON_VIEW_HASS_IDS.clear()
        hass = _hass(tmp_path)

        with patch("custom_components.private_hacs.panel.async_ensure_frontend_assets", AsyncMock()), \
             patch("custom_components.private_hacs.panel.async_register_panel", AsyncMock()), \
             patch("custom_components.private_hacs.panel.frontend_remove_panel"):
            await async_setup_panel(hass)
            await async_remove_panel(hass)
            await async_setup_panel(hass)

        assert hass.http.register_view.call_count == 1

    @pytest.mark.asyncio
    async def test_given_setup__when_registered__then_no_static_path_for_custom_components(self, tmp_path):
        """
        Given: 패널 설정
        When:  async_setup_panel
        Then:  custom_components 전체를 여는 정적 경로는 등록하지 않고, 아이콘 뷰만 등록한다
        """
        _REGISTERED_HASS_IDS.clear()
        # 앞 테스트의 가짜 hass와 id가 겹치면 아이콘 뷰 등록을 건너뛰므로 함께 비운다
        _ICON_VIEW_HASS_IDS.clear()
        hass = _hass(tmp_path)

        with patch("custom_components.private_hacs.panel.async_ensure_frontend_assets", AsyncMock()), \
             patch("custom_components.private_hacs.panel.async_register_panel", AsyncMock()):
            await async_setup_panel(hass)

        configs = hass.http.async_register_static_paths.call_args.args[0]
        assert all(c.url_path != "/private_hacs_icons" for c in configs)
        assert all(c.path != hass.config.path("custom_components") for c in configs)
        views = [c.args[0] for c in hass.http.register_view.call_args_list]
        assert any(isinstance(v, PrivateHacsIconView) for v in views)
