"""
tests/test_install_inactive.py
비활성 브랜치 설치 거부 테스트 (이슈 #48) — Given/When/Then(BDD) 형식

같은 component_id의 브랜치들은 custom_components/{id}/ 디렉터리를 함께 쓴다.
비활성 브랜치를 설치하면 활성 브랜치의 설치 기록과 실제 파일이 어긋나므로,
비활성 브랜치는 먼저 활성화해야 설치할 수 있다.
"""
from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.private_hacs.coordinator import make_entry_key
from custom_components.private_hacs.services import _do_install
from conftest import make_repo_item, make_store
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
