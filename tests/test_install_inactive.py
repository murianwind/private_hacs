"""
tests/test_install_inactive.py
비활성 브랜치 설치 거부 테스트 (이슈 #48) — Given/When/Then(BDD) 형식

같은 component_id의 브랜치들은 설치 위치를 함께 쓴다
(통합: custom_components/{id}/, 대시보드 카드: www/community/{id}/).
비활성 브랜치를 설치하면 활성 브랜치의 설치 기록과 실제 파일이 어긋나므로,
저장소 종류와 관계없이 비활성 브랜치는 먼저 활성화해야 설치할 수 있다.
"""
from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError

from unittest.mock import AsyncMock

from custom_components.private_hacs.coordinator import make_entry_key
from custom_components.private_hacs.services import _do_install, _do_toggle_branch
from conftest import make_hass_for_services, make_repo_item, make_store
from test_coordinator import _make_coord, _release_latest
from test_services import _latest_release, _make_install_setup


class TestInstallInactiveBranch:

    @pytest.mark.asyncio
    async def test_given_inactive_branch__when_install__then_rejected_without_changes(self):
        """
        Given: main(활성) + dev(비활성) 두 브랜치, main이 설치돼 있다
        When:  dev 브랜치를 설치한다
        Then:  먼저 활성화하라는 오류가 나고, 다운로드나 설치 기록 변경이 없다
        """
        repos = [make_repo_item(branch="main"), make_repo_item(branch="dev", active=False)]
        store = make_store({("private_hacs", "main"): {"installed_version": "2.0.0"}})
        hass, _, github = _make_install_setup(repos, store, _latest_release(), branch="dev")
        coord = hass.data["private_hacs"]["test_entry_id"]["coordinator"]
        coord.data[make_entry_key("private_hacs", "dev")]["active"] = False

        with pytest.raises(HomeAssistantError, match="활성화"):
            await _do_install(hass, "private_hacs", "dev")

        github.download_and_install.assert_not_called()
        store.async_set_branch.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_active_branch__when_install__then_installed(self):
        """
        Given: 활성 브랜치(active=True)
        When:  설치한다
        Then:  정상적으로 다운로드한다
        """
        repos = [make_repo_item(branch="main")]
        store = make_store()
        hass, _, github = _make_install_setup(repos, store, _latest_release())
        coord = hass.data["private_hacs"]["test_entry_id"]["coordinator"]
        coord.data[make_entry_key("private_hacs", "main")]["active"] = True

        await _do_install(hass, "private_hacs", "main")

        github.download_and_install.assert_called_once()

    @pytest.mark.asyncio
    async def test_given_inactive_branch__when_install_with_ref__then_rejected(self):
        """
        Given: 비활성 브랜치
        When:  버전(ref)을 지정해 설치한다
        Then:  마찬가지로 거부되고 다운로드하지 않는다
        """
        repos = [make_repo_item(branch="main"), make_repo_item(branch="dev", active=False)]
        hass, _, github = _make_install_setup(repos, make_store(), _latest_release(), branch="dev")
        coord = hass.data["private_hacs"]["test_entry_id"]["coordinator"]
        coord.data[make_entry_key("private_hacs", "dev")]["active"] = False

        with pytest.raises(HomeAssistantError, match="활성화"):
            await _do_install(hass, "private_hacs", "dev", ref="v1.0.0")

        github.download_and_install.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_inactive_plugin_branch__when_install__then_rejected(self):
        """
        Given: 대시보드 카드(plugin) 저장소의 비활성 브랜치
               (카드도 브랜치끼리 www/community/{id}/를 함께 쓴다)
        When:  설치한다
        Then:  통합과 같이 거부되고 카드 파일을 받지 않는다
        """
        repos = [
            make_repo_item(component_id="card", branch="main", repo_type="plugin"),
            make_repo_item(component_id="card", branch="dev", active=False, repo_type="plugin"),
        ]
        github = AsyncMock()
        coord_data = {
            make_entry_key("card", "dev"): {
                "latest": _latest_release(), "repo": "Murianwind/card",
                "repo_type": "plugin", "active": False,
            },
        }
        hass, _, _, _ = make_hass_for_services(repos, make_store(), github, coord_data=coord_data)

        with pytest.raises(HomeAssistantError, match="활성화"):
            await _do_install(hass, "card", "dev")

        github.download_and_install_plugin.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_inactive_branch__when_activated_then_installed__then_downloads(self):
        """
        Given: main(활성) + dev(비활성)
        When:  dev를 활성화한 뒤 설치한다 (패널의 활성화 후 설치 흐름)
        Then:  오류 없이 dev를 내려받는다
        """
        repos = [make_repo_item(branch="main"), make_repo_item(branch="dev", active=False)]
        hass, _, github = _make_install_setup(repos, make_store(), _latest_release(), branch="dev")
        coord = hass.data["private_hacs"]["test_entry_id"]["coordinator"]
        coord.data[make_entry_key("private_hacs", "dev")]["active"] = False
        coord.data[make_entry_key("private_hacs", "main")] = {
            "latest": _latest_release(), "repo": "Murianwind/private_hacs", "active": True,
        }

        await _do_toggle_branch(hass, "private_hacs", "dev", True)
        await _do_install(hass, "private_hacs", "dev")

        github.download_and_install.assert_called_once()

    @pytest.mark.asyncio
    async def test_given_active_plugin_branch__when_install__then_downloads_plugin(self):
        """
        Given: 대시보드 카드(plugin) 저장소의 활성 브랜치
        When:  설치한다
        Then:  가드에 막히지 않고 카드 파일을 내려받는다
        """
        repos = [make_repo_item(component_id="card", branch="main", repo_type="plugin")]
        github = AsyncMock()
        github.download_and_install_plugin = AsyncMock(return_value=[])
        coord_data = {
            make_entry_key("card", "main"): {
                "latest": _latest_release(), "repo": "Murianwind/card",
                "repo_type": "plugin", "active": True,
            },
        }
        hass, _, _, _ = make_hass_for_services(repos, make_store(), github, coord_data=coord_data)

        await _do_install(hass, "card", "main")

        github.download_and_install_plugin.assert_called_once()


class TestInstallInactiveFromCoordinatorData:

    @pytest.mark.asyncio
    async def test_given_repo_saved_inactive__when_install__then_rejected(self, hass):
        """
        Given: 설정에 active=False로 저장된 브랜치를 coordinator가 실제로 읽어 만든 데이터
        When:  그 브랜치를 설치한다
        Then:  거부된다 (설정의 active가 coordinator 데이터를 거쳐 가드까지 이어진다)
        """
        repos = [make_repo_item(branch="main"), make_repo_item(branch="dev", active=False)]
        store = make_store()
        poll_github = AsyncMock()
        poll_github.resolve_latest = AsyncMock(return_value=_release_latest())
        coord_data = await _make_coord(hass, repos, poll_github, store)._async_update_data()

        install_github = AsyncMock()
        services_hass, _, _, _ = make_hass_for_services(
            repos, store, install_github, coord_data=coord_data
        )

        with pytest.raises(HomeAssistantError, match="활성화"):
            await _do_install(services_hass, "private_hacs", "dev")

        install_github.download_and_install.assert_not_called()
