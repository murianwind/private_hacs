"""디스크 manifest 버전 자동 감지와 브랜치 (점검 이슈 #71) — Given/When/Then(BDD)

custom_components/{component_id}/는 브랜치와 관계없이 하나다. 그래서 디스크의
manifest.json 버전을 어느 브랜치의 설치 버전으로 볼지 알 수 없을 때(같은 component_id에
브랜치가 여럿 등록됐거나, Private HACS가 다른 브랜치를 설치했거나, 추적 브랜치를 바꾼 경우)는
자동 감지하지 않는다. 브랜치가 하나뿐이고 Private HACS 설치 기록이 없을 때(HACS 등 다른
도구로 설치해 둔 경우)만 감지한다.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.private_hacs import services
from custom_components.private_hacs.const import CONF_REPOS
from custom_components.private_hacs.coordinator import make_entry_key
from conftest import make_hass_for_services, make_repo_item, make_store
from test_coordinator import _make_coord, _release_latest

_CID = "my_comp"


def _repos(*branches, active="main", update_mode="release"):
    return [
        make_repo_item(repo="owner/my_comp", component_id=_CID, branch=b,
                       active=(b == active), update_mode=update_mode)
        for b in branches
    ]


async def _poll(hass, repos, store):
    github = AsyncMock()
    github.resolve_latest = AsyncMock(return_value=_release_latest("v1.0.0"))
    coord = _make_coord(hass, repos, github, store)
    with patch.object(coord, "_read_manifest_version_sync", return_value="1.0.0"):
        return coord, await coord._async_update_data()


class TestManifestDetectDecision:

    async def test_given_two_branches_registered__when_active_branch_polled__then_manifest_not_adopted(self, hass):
        """
        Given: 같은 component_id로 main·dev가 등록됨, dev 활성, dev의 store 기록 없음, 디스크 manifest 1.0.0
        When:  폴링한다
        Then:  디스크 버전을 dev의 설치 버전으로 쓰지도 저장하지도 않는다 (어느 브랜치 파일인지 모름)
        """
        store = make_store()
        coord, data = await _poll(hass, _repos("main", "dev", active="dev"), store)

        state = data[make_entry_key(_CID, "dev")]
        assert state["installed_version"] is None
        assert state["has_update"] is False
        assert not any("installed_version" in c.args[2] for c in store.async_set_branch.await_args_list)

    async def test_given_other_branch_was_installed__when_branch_polled__then_manifest_not_adopted(self, hass):
        """
        Given: 브랜치는 하나뿐이지만 store에 '다른 브랜치 파일이 디스크에 있음' 표시가 있음
        When:  폴링한다
        Then:  디스크 manifest 버전을 이 브랜치 설치 버전으로 채택하지 않는다
        """
        store = make_store({(_CID, "main"): {"installed_version": None, "skip_manifest_detect": True}})
        _coord, data = await _poll(hass, _repos("main"), store)

        assert data[make_entry_key(_CID, "main")]["installed_version"] is None
        assert not any("installed_version" in c.args[2] for c in store.async_set_branch.await_args_list)

    async def test_given_installed_branch_unregistered__when_remaining_branch_polled__then_manifest_not_adopted(self, hass):
        """
        Given: main만 등록해 설치한 뒤 dev를 추가하고 main을 등록 해제함
               (dev가 자동 활성화되어 등록 브랜치는 하나, store에는 main 설치 기록이 남음)
        When:  폴링한다
        Then:  디스크(main 파일) 버전을 dev의 설치 버전으로 채택하지도 저장하지도 않는다
        """
        store = make_store({(_CID, "main"): {"installed_version": "1.0.0", "installed_commit_sha": None}})
        _coord, data = await _poll(hass, _repos("dev", active="dev"), store)

        assert data[make_entry_key(_CID, "dev")]["installed_version"] is None
        assert not any("installed_version" in c.args[2] for c in store.async_set_branch.await_args_list)

    async def test_given_changed_branch_unregistered__when_new_branch_polled__then_manifest_not_adopted(self, hass):
        """
        Given: main→dev로 추적 브랜치를 바꾼 뒤(dev에 감지 금지 표시) dev를 해제하고 test를 새로 등록함
        When:  test를 폴링한다
        Then:  디스크(main 파일) 버전을 test의 설치 버전으로 채택하지 않는다
        """
        store = make_store({(_CID, "dev"): {"skip_manifest_detect": True}})
        _coord, data = await _poll(hass, _repos("test", active="test"), store)

        assert data[make_entry_key(_CID, "test")]["installed_version"] is None

    async def test_given_other_branch_only_has_release_cache__when_polled__then_manifest_adopted(self, hass):
        """
        Given: 해제한 다른 브랜치의 기록에 릴리즈 유무 캐시만 있음 (설치 기록·감지 금지 표시 없음)
        When:  하나 남은 브랜치를 폴링한다
        Then:  Private HACS가 설치한 적이 없으므로 지금처럼 디스크 버전을 채택한다
        """
        store = make_store({(_CID, "old"): {"has_release_or_tag": True}})
        _coord, data = await _poll(hass, _repos("main"), store)

        assert data[make_entry_key(_CID, "main")]["installed_version"] == "1.0.0"

    async def test_given_single_branch_without_record__when_polled__then_manifest_adopted(self, hass):
        """
        Given: 브랜치가 하나뿐이고 Private HACS 설치 기록이 없음 (다른 도구로 설치된 파일)
        When:  폴링한다
        Then:  지금처럼 디스크 manifest 버전을 설치 버전으로 채택해 저장한다
        """
        store = make_store()
        _coord, data = await _poll(hass, _repos("main"), store)

        assert data[make_entry_key(_CID, "main")]["installed_version"] == "1.0.0"
        store.async_set_branch.assert_any_await(_CID, "main", {"installed_version": "1.0.0"})


def _services_setup(repos, coord_data):
    store = make_store()
    github = AsyncMock()
    coord = MagicMock()
    coord.repos = list(repos)
    coord.data = coord_data
    coord.async_refresh = AsyncMock()
    coord.async_update_listeners = MagicMock()
    hass, entry, ed, coord = make_hass_for_services(repos, store, github, coord, coord_data)
    return hass, entry, ed, store, github


class TestServicesMarkOtherBranches:

    async def test_given_two_branches__when_one_installed__then_other_marked_not_to_detect(self):
        """
        Given: main(활성)·dev 등록
        When:  main을 설치한다
        Then:  dev의 설치 기록을 지우면서 디스크 감지를 하지 않도록 표시한다
        """
        repos = _repos("main", "dev")
        data = {
            make_entry_key(_CID, "main"): {"repo": "owner/my_comp", "component_id": _CID, "active": True,
                                           "repo_type": "integration", "latest": _release_latest("v1.0.0")},
            make_entry_key(_CID, "dev"): {"repo": "owner/my_comp", "component_id": _CID, "active": False,
                                          "repo_type": "integration", "latest": _release_latest("v1.0.0")},
        }
        hass, _entry, _ed, store, _github = _services_setup(repos, data)

        await services._do_install(hass, _CID, "main")

        store.async_set_branch.assert_any_await(
            _CID, "dev",
            {"installed_version": None, "installed_commit_sha": None, "skip_manifest_detect": True},
        )

    async def test_given_installed_branch__when_installed_again__then_detect_mark_cleared(self):
        """
        Given: 예전에 다른 브랜치 설치로 감지 금지 표시가 붙은 main
        When:  main을 설치한다
        Then:  main 기록에서 감지 금지 표시를 지운다 (이제 디스크 파일이 main 것)
        """
        repos = _repos("main")
        data = {make_entry_key(_CID, "main"): {"repo": "owner/my_comp", "component_id": _CID, "active": True,
                                               "repo_type": "integration", "latest": _release_latest("v1.0.0")}}
        hass, _entry, _ed, store, _github = _services_setup(repos, data)

        await services._do_install(hass, _CID, "main")

        saved = [c.args[2] for c in store.async_set_branch.await_args_list if c.args[1] == "main"]
        assert saved and saved[0]["skip_manifest_detect"] is False

    async def test_given_commit_tracking__when_branch_changed__then_new_branch_marked_not_to_detect(self):
        """
        Given: 커밋 추적으로 main 등록 (디스크에는 main 파일)
        When:  추적 브랜치를 dev로 바꾼다
        Then:  dev에 디스크 감지 금지 표시를 남겨, 재설치 전까지 main 파일 버전을 dev 것으로 보지 않는다
        """
        repos = _repos("main", update_mode="commit")
        data = {make_entry_key(_CID, "main"): {"repo": "owner/my_comp", "component_id": _CID, "active": True}}
        hass, entry, _ed, store, _github = _services_setup(repos, data)

        with patch("custom_components.private_hacs.services.er.async_get"):
            await services._do_change_branch(hass, _CID, "main", "dev")

        assert entry.data[CONF_REPOS][0]["branch"] == "dev"
        store.async_set_branch.assert_any_await(_CID, "dev", {"skip_manifest_detect": True})
