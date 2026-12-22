"""설치 상태 표시 수정 (점검 이슈 #76, #80, #82) — Given/When/Then(BDD)

- #76: 릴리즈·태그 설치는 커밋 SHA가 없으므로 이전 설치의 SHA를 지워야 한다.
- #80: 등록 해제로 남은 브랜치가 자동 활성화되면 즉시 상태를 다시 계산해야 한다.
- #82: 설치 파일이 지워졌으면 store 기록이 남아 있어도 설치 버전을 보여 주지 않는다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.private_hacs import services
from custom_components.private_hacs.coordinator import make_entry_key
from conftest import make_hass_for_services, make_repo_item, make_store
from test_coordinator import _commit_latest, _release_latest
from test_update import _make_entity

_CID = "my_comp"


def _setup(repos, coord_data):
    store = make_store()
    github = AsyncMock()
    coord = MagicMock()
    coord.repos = list(repos)
    coord.data = coord_data
    coord.async_refresh = AsyncMock()
    coord.async_update_listeners = MagicMock()
    hass, entry, ed, coord = make_hass_for_services(repos, store, github, coord, coord_data)
    return hass, entry, store, coord


def _state(latest, active=True):
    return {"repo": "owner/my_comp", "component_id": _CID, "active": active,
            "repo_type": "integration", "latest": latest}


class TestInstallClearsOldSha:

    async def test_given_commit_mode_sha_recorded__when_release_installed__then_sha_cleared(self):
        """
        Given: 커밋 모드에서 설치해 SHA가 기록된 저장소를 릴리즈 모드로 바꿈
        When:  ref 없이 최신 릴리즈(commit_sha 없음)를 설치한다
        Then:  store의 installed_commit_sha를 None으로 덮어써 옛 SHA가 남지 않는다
        """
        repos = [make_repo_item(repo="owner/my_comp", component_id=_CID)]
        hass, _entry, store, _coord = _setup(repos, {make_entry_key(_CID, "main"): _state(_release_latest("v2.0.0"))})

        await services._do_install(hass, _CID, "main")

        main_writes = [c.args[2] for c in store.async_set_branch.await_args_list if c.args[1] == "main"]
        assert main_writes[0]["installed_version"] == "v2.0.0"
        assert "installed_commit_sha" in main_writes[0] and main_writes[0]["installed_commit_sha"] is None

    async def test_given_commit_latest__when_installed__then_head_sha_recorded(self):
        """
        Given: 커밋 추적 저장소의 최신 HEAD SHA
        When:  ref 없이 설치한다
        Then:  그 SHA를 설치 SHA로 기록한다 (기존 동작 유지)
        """
        repos = [make_repo_item(repo="owner/my_comp", component_id=_CID, update_mode="commit")]
        hass, _entry, store, _coord = _setup(
            repos, {make_entry_key(_CID, "main"): _state(_commit_latest("abc123abc123"))}
        )

        await services._do_install(hass, _CID, "main")

        main_writes = [c.args[2] for c in store.async_set_branch.await_args_list if c.args[1] == "main"]
        assert main_writes[0]["installed_commit_sha"] == "abc123abc123"


class TestRemoveRepoAutoActivateRefresh:

    async def test_given_two_branches__when_active_removed__then_remaining_activated_and_refreshed(self):
        """
        Given: main(활성)·dev(비활성) 등록
        When:  main을 등록 해제한다 (dev가 자동 활성화됨)
        Then:  dev 상태를 다시 계산하도록 coordinator를 즉시 갱신한다
        """
        repos = [
            make_repo_item(repo="owner/my_comp", component_id=_CID, branch="main", active=True),
            make_repo_item(repo="owner/my_comp", component_id=_CID, branch="dev", active=False),
        ]
        data = {make_entry_key(_CID, "main"): _state(None), make_entry_key(_CID, "dev"): _state(None, active=False)}
        hass, entry, _store, coord = _setup(repos, data)

        with patch("custom_components.private_hacs.services.er.async_get"):
            await services._do_remove_repo(hass, _CID, "main")

        assert [r["branch"] for r in entry.data["repositories"] if r["active"]] == ["dev"]
        coord.async_refresh.assert_awaited_once()

    async def test_given_inactive_branch__when_removed__then_no_refresh(self):
        """
        Given: main(활성)·dev(비활성) 등록
        When:  비활성인 dev를 등록 해제한다 (자동 활성화 없음)
        Then:  상태가 바뀌지 않으므로 갱신하지 않는다
        """
        repos = [
            make_repo_item(repo="owner/my_comp", component_id=_CID, branch="main", active=True),
            make_repo_item(repo="owner/my_comp", component_id=_CID, branch="dev", active=False),
        ]
        data = {make_entry_key(_CID, "main"): _state(None), make_entry_key(_CID, "dev"): _state(None, active=False)}
        hass, _entry, _store, coord = _setup(repos, data)

        with patch("custom_components.private_hacs.services.er.async_get"):
            await services._do_remove_repo(hass, _CID, "dev")

        coord.async_refresh.assert_not_called()


class TestMissingFilesNotShownInstalled:

    def test_given_store_record_but_files_missing__when_read__then_installed_version_none(self, hass):
        """
        Given: store에는 설치 버전 2.0.0이 남아 있지만 설치 디렉터리가 없음 (수동 삭제 등)
        When:  update 엔티티의 설치 버전을 읽는다
        Then:  설치되지 않은 것으로 보아 None을 돌려준다 (패널도 미설치로 표시)
        """
        cfg = make_repo_item(component_id=_CID)
        key = make_entry_key(_CID, "main")
        entity = _make_entity(hass, cfg, {key: {"installed_version": "2.0.0", "is_installed": False,
                                                "has_update": False, "active": True, "latest": None}})

        assert entity.installed_version is None

    def test_given_files_present__when_read__then_installed_version_shown(self, hass):
        """
        Given: 설치 디렉터리가 있고 store 설치 버전 2.0.0
        When:  설치 버전을 읽는다
        Then:  2.0.0을 돌려준다 (기존 동작 유지)
        """
        cfg = make_repo_item(component_id=_CID)
        key = make_entry_key(_CID, "main")
        entity = _make_entity(hass, cfg, {key: {"installed_version": "2.0.0", "is_installed": True,
                                                "has_update": False, "active": True, "latest": None}})

        assert entity.installed_version == "2.0.0"
