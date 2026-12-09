"""
component_id 경로 탈출 방지 테스트 — Given/When/Then(BDD)

component_id는 hass.config.path(...)에 들어가 rmtree/copytree의 대상이 되므로
'..', 절대 경로, 경로 구분자가 들어간 값은 어느 진입점에서도 받아들이면 안 된다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from conftest import make_hass_for_services, make_store
from custom_components.private_hacs.github import GitHubClient
from custom_components.private_hacs import services
from custom_components.private_hacs.helpers import (
    component_path,
    is_valid_component_id,
    valid_component_id,
)

VALID_IDS = ["private_hacs", "costco_rewards", "kma_weather", "apexcharts-card", "a1"]
INVALID_IDS = [
    "", "..", "../..", "../x", "x/..", "/etc", "a/b", "a\\b", ".hidden",
    "a.b", "a b", "a\n", "x;rm", "..\\..",
]

# component_id를 받는 서비스 스키마 (스키마 이름, 나머지 필수 필드)
SCHEMAS = [
    ("_SCHEMA_INSTALL", {"branch": "main"}),
    ("_SCHEMA_UNINSTALL", {}),
    ("_SCHEMA_ADD_REPO", {"repo": "o/r", "name": "n"}),
    ("_SCHEMA_REMOVE_REPO", {"branch": "main"}),
    ("_SCHEMA_TOGGLE_BRANCH", {"branch": "main", "active": True}),
    ("_SCHEMA_SET_UPDATE_MODE", {"branch": "main", "update_mode": "release"}),
    ("_SCHEMA_CHANGE_BRANCH", {"branch": "main", "new_branch": "dev"}),
    ("_SCHEMA_GET_RELEASES", {"branch": "main"}),
]


class TestValidComponentId:
    @pytest.mark.parametrize("value", VALID_IDS)
    def test_given_normal_id__when_validate__then_accepted(self, value):
        """
        Given: 통합구성요소 도메인/카드 이름 형식의 ID
        When:  검증
        Then:  그대로 통과 (기존 등록 ID가 거부되면 안 된다)
        """
        assert is_valid_component_id(value) is True
        assert valid_component_id(value) == value

    @pytest.mark.parametrize("value", INVALID_IDS)
    def test_given_traversal_id__when_validate__then_rejected(self, value):
        """
        Given: '..', 절대 경로, 구분자, 빈 문자열 등
        When:  검증
        Then:  거부
        """
        assert is_valid_component_id(value) is False
        with pytest.raises(vol.Invalid):
            valid_component_id(value)

    @pytest.mark.parametrize("value", [None, 123, ["a"], {"a": 1}])
    def test_given_non_string__when_validate__then_rejected(self, value):
        """Given: 문자열이 아닌 값 / When: 검증 / Then: 거부"""
        assert is_valid_component_id(value) is False


class TestComponentPath:
    def test_given_valid_id__when_build_path__then_uses_config_path(self):
        """
        Given: 올바른 component_id
        When:  component_path 호출
        Then:  hass.config.path(*base, component_id) 결과를 그대로 반환
        """
        hass = MagicMock()
        hass.config.path = MagicMock(return_value="/config/www/community/x")
        assert component_path(hass, "www", "community", "x") == "/config/www/community/x"
        hass.config.path.assert_called_once_with("www", "community", "x")

    @pytest.mark.parametrize("value", INVALID_IDS)
    def test_given_traversal_id__when_build_path__then_raises_without_touching_fs(self, value):
        """
        Given: 경로 탈출 ID
        When:  component_path 호출
        Then:  ValueError, 경로는 만들지 않는다
        """
        hass = MagicMock()
        with pytest.raises(ValueError):
            component_path(hass, "custom_components", value)
        hass.config.path.assert_not_called()


class TestServiceSchemas:
    @pytest.mark.parametrize("schema_name,extra", SCHEMAS)
    @pytest.mark.parametrize("value", ["..", "../..", "/etc", "a/b", ""])
    def test_given_traversal_id__when_service_called__then_schema_rejects(
        self, schema_name, extra, value
    ):
        """
        Given: component_id가 경로 탈출 값인 서비스 호출
        When:  서비스 스키마로 검증
        Then:  vol.Invalid
        """
        schema = getattr(services, schema_name)
        with pytest.raises(vol.Invalid):
            schema({"component_id": value, **extra})

    @pytest.mark.parametrize("schema_name,extra", SCHEMAS)
    def test_given_normal_id__when_service_called__then_schema_accepts(self, schema_name, extra):
        """Given: 정상 ID / When: 스키마 검증 / Then: 통과"""
        schema = getattr(services, schema_name)
        assert schema({"component_id": "apexcharts-card", **extra})["component_id"] == "apexcharts-card"


class TestDoAddRepo:
    @pytest.mark.asyncio
    async def test_given_traversal_id__when_add_repo__then_raises_and_saves_nothing(self):
        """
        Given: 스키마를 거치지 않고 _do_add_repo로 직접 들어온 '..'
        When:  _do_add_repo 호출
        Then:  HomeAssistantError, config entry 갱신 없음 (2차 방어)
        """
        store = make_store()
        github = AsyncMock()
        hass, entry, _, _ = make_hass_for_services([], store, github)

        with pytest.raises(HomeAssistantError):
            await services._do_add_repo(hass, "o/r", "n", "..", "main")

        hass.config_entries.async_update_entry.assert_not_called()


class TestGitHubFileOperations:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["uninstall", "uninstall_plugin"])
    async def test_given_traversal_id__when_uninstall__then_raises_before_delete(self, method):
        """
        Given: component_id='..'
        When:  uninstall / uninstall_plugin
        Then:  ValueError, 디렉터리 삭제(executor)는 호출되지 않는다
        """
        client = GitHubClient(token="t", session=MagicMock())
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock()

        with pytest.raises(ValueError):
            await getattr(client, method)(hass, "..")

        hass.async_add_executor_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_traversal_id__when_download_and_install__then_raises_before_extract(self):
        """
        Given: component_id='../..'
        When:  download_and_install
        Then:  ValueError, 압축 해제/복사는 호출되지 않는다
        """
        client = GitHubClient(token="t", session=MagicMock())
        client._download_archive = AsyncMock(return_value=b"zip")
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock()

        with pytest.raises(ValueError):
            await client.download_and_install(hass, "o/r", "../..", "main")

        hass.async_add_executor_job.assert_not_called()


class TestLegacyInvalidIdIsHandledGracefully:
    """이미 저장된 옵션에 잘못된 ID가 남아 있어도 폴링/조회가 예외로 중단되지 않는다."""

    @pytest.mark.asyncio
    async def test_given_traversal_id__when_verify_installed_sha__then_false_without_network(self):
        """
        Given: component_id='..'
        When:  verify_installed_sha
        Then:  False, 원격 tree 조회(네트워크)는 하지 않는다
        """
        client = GitHubClient(token="t", session=MagicMock())
        client.get_tree = AsyncMock()
        hass = MagicMock()

        assert await client.verify_installed_sha(hass, "o/r", "..", "abc") is False
        client.get_tree.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_traversal_id__when_download_plugin__then_rejected_before_asset_lookup(self):
        """
        Given: component_id='..'
        When:  download_and_install_plugin
        Then:  ValueError, get_release_assets는 호출되지 않는다
        """
        client = GitHubClient(token="t", session=MagicMock())
        client.get_release_assets = AsyncMock()
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock()

        with pytest.raises(ValueError):
            await client.download_and_install_plugin(hass, "o/r", "..", "v1")

        client.get_release_assets.assert_not_called()
        hass.async_add_executor_job.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("repo_type", ["integration", "plugin"])
    async def test_given_traversal_id__when_check_installed__then_false(self, repo_type):
        """Given: 잘못된 ID / When: _check_installed / Then: 예외 없이 미설치(False)"""
        from custom_components.private_hacs.coordinator import PrivateHacsCoordinator

        coord = MagicMock()
        coord.hass = MagicMock()
        coord.hass.async_add_executor_job = AsyncMock()

        result = await PrivateHacsCoordinator._check_installed(coord, "..", repo_type)

        assert result is False
        coord.hass.async_add_executor_job.assert_not_called()

    def test_given_traversal_id__when_read_manifest_version__then_none(self):
        """Given: 잘못된 ID / When: manifest 버전 조회 / Then: None (파일 접근 없음)"""
        from custom_components.private_hacs.coordinator import PrivateHacsCoordinator

        coord = MagicMock()
        coord.hass = MagicMock()

        assert PrivateHacsCoordinator._read_manifest_version_sync(coord, "../..") is None
        coord.hass.config.path.assert_not_called()
