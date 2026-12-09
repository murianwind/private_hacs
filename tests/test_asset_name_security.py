"""
릴리즈 asset 이름 경로 탈출 방지 테스트 — Given/When/Then(BDD)

asset['name']은 GitHub API(외부 저장소)가 돌려주는 값이므로 신뢰할 수 없다.
os.path.join(dest_dir, name)에 그대로 쓰면 '../../x.js' 같은 이름으로
www/community 밖에 파일이 써진다.
"""
from __future__ import annotations

import os
import tempfile
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.private_hacs.github import GitHubClient
from custom_components.private_hacs.helpers import is_safe_asset_name

SAFE_NAMES = ["apexcharts-card.js", "my_card.js", "card.min.js", "Card 2.js", "a.b.c.js"]
UNSAFE_NAMES = [
    "../x.js", "../../x.js", "a/b.js", "/etc/x.js", "..\\x.js", "a\\b.js",
    "..js/../x.js", ".js", "x.js\x00.png", "", ".", "..", "x.txt",
]


class TestIsSafeAssetName:
    @pytest.mark.parametrize("name", SAFE_NAMES)
    def test_given_plain_js_filename__when_checked__then_safe(self, name):
        """Given: 구분자 없는 일반 .js 파일명 / When: 검사 / Then: 허용"""
        assert is_safe_asset_name(name) is True

    @pytest.mark.parametrize("name", UNSAFE_NAMES)
    def test_given_traversal_or_non_js__when_checked__then_unsafe(self, name):
        """Given: 경로 구분자/상위 참조/널 문자/.js 아님 / When: 검사 / Then: 거부"""
        assert is_safe_asset_name(name) is False

    @pytest.mark.parametrize("name", [None, 1, ["a.js"]])
    def test_given_non_string__when_checked__then_unsafe(self, name):
        """Given: 문자열이 아닌 값 / When: 검사 / Then: 거부"""
        assert is_safe_asset_name(name) is False


def _client_returning_assets(assets):
    session = MagicMock()

    @asynccontextmanager
    async def _get(*args, **kwargs):
        resp = MagicMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"assets": assets})
        yield resp

    session.get = _get
    return GitHubClient(token="t", session=session)


class TestGetReleaseAssets:
    @pytest.mark.asyncio
    async def test_given_malicious_asset_names__when_listed__then_only_safe_ones_returned(self):
        """
        Given: 릴리즈 asset에 '../../x.js', 'a/b.js'가 섞여 있음
        When:  get_release_assets
        Then:  안전한 이름의 asset만 반환
        """
        client = _client_returning_assets([
            {"name": "../../x.js", "url": "u1"},
            {"name": "a/b.js", "url": "u2"},
            {"name": "card.js", "url": "u3"},
        ])

        result = await client.get_release_assets("o/r", "v1")

        assert result == [{"name": "card.js", "url": "u3"}]


class TestWritePluginFiles:
    def test_given_traversal_name__when_written__then_raises_and_keeps_existing_install(self):
        """
        Given: 기존 설치본이 있고, 새 파일 목록에 '../evil.js'가 있음
        When:  _write_plugin_files
        Then:  ValueError, 기존 디렉터리는 삭제되지 않고 바깥에도 파일이 생기지 않는다
        """
        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "community", "card")
            os.makedirs(dest_dir)
            keep = os.path.join(dest_dir, "old.js")
            with open(keep, "w") as f:
                f.write("old")

            with pytest.raises(ValueError):
                GitHubClient._write_plugin_files(
                    [("good.js", b"1"), ("../evil.js", b"2")], dest_dir
                )

            assert os.path.isfile(keep), "검증 실패 시 기존 설치본을 지우면 안 된다"
            assert not os.path.exists(os.path.join(base, "community", "evil.js"))
            assert not os.path.exists(os.path.join(dest_dir, "good.js"))

    def test_given_duplicate_names__when_written__then_raises_before_touching_install(self):
        """
        Given: 같은 이름의 asset이 두 번 들어옴 (뒤가 앞을 조용히 덮어쓸 수 있음)
        When:  _write_plugin_files
        Then:  ValueError, 기존 설치본 유지
        """
        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "community", "card")
            os.makedirs(dest_dir)
            keep = os.path.join(dest_dir, "old.js")
            with open(keep, "w") as f:
                f.write("old")

            with pytest.raises(ValueError):
                GitHubClient._write_plugin_files(
                    [("card.js", b"1"), ("card.js", b"2")], dest_dir
                )

            assert os.path.isfile(keep)


class TestDownloadAndInstallPlugin:
    @pytest.mark.asyncio
    async def test_given_safe_and_unsafe_assets__when_installed__then_only_safe_files_written(self):
        """
        Given: 목록 조회 단계를 통과한 안전한 asset만 있음 (unsafe는 get_release_assets에서 제외)
        When:  download_and_install_plugin
        Then:  안전한 파일만 설치되고 반환 목록에도 그 파일만 들어 있다
        """
        raw = [
            {"name": "../../x.js", "url": "u1"},
            {"name": "card.js", "url": "u2"},
        ]
        session = MagicMock()

        @asynccontextmanager
        async def _get(url, **kwargs):
            resp = MagicMock()
            resp.status = 200
            if "releases/tags" in url:
                resp.json = AsyncMock(return_value={"assets": raw})
            else:
                resp.read = AsyncMock(return_value=b"code")
            yield resp

        session.get = _get
        client = GitHubClient(token="t", session=session)

        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "www", "community", "card")
            hass = MagicMock()
            hass.config.path = MagicMock(return_value=dest_dir)

            async def _run(func, *args):
                return func(*args)

            hass.async_add_executor_job = _run

            names = await client.download_and_install_plugin(hass, "o/r", "card", "v1")

            assert names == ["card.js"]
            assert sorted(os.listdir(dest_dir)) == ["card.js"]
            assert not os.path.exists(os.path.join(base, "x.js"))
            assert not os.path.exists(os.path.join(base, "www", "x.js"))

    @pytest.mark.asyncio
    async def test_given_only_unsafe_assets__when_installed__then_error_and_existing_install_kept(self):
        """
        Given: 안전하지 않은 이름의 asset만 있어 필터링 후 0개, 기존 설치본이 있음
        When:  download_and_install_plugin
        Then:  RuntimeError, 기존 설치본은 그대로 남는다
        """
        session = MagicMock()

        @asynccontextmanager
        async def _get(url, **kwargs):
            resp = MagicMock()
            resp.status = 200
            resp.json = AsyncMock(return_value={"assets": [{"name": "../x.js", "url": "u"}]})
            yield resp

        session.get = _get
        client = GitHubClient(token="t", session=session)

        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "www", "community", "card")
            os.makedirs(dest_dir)
            keep = os.path.join(dest_dir, "old.js")
            with open(keep, "w") as f:
                f.write("old")
            hass = MagicMock()
            hass.config.path = MagicMock(return_value=dest_dir)
            hass.async_add_executor_job = AsyncMock()

            with pytest.raises(RuntimeError):
                await client.download_and_install_plugin(hass, "o/r", "card", "v1")

            assert os.path.isfile(keep)
            hass.async_add_executor_job.assert_not_called()
