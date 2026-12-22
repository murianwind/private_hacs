"""
tests/test_services_repos_helpers.py
services.py의 저장소 목록 저장/반영 헬퍼와 entry_id 기준 조회 — Given/When/Then(BDD)
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from conftest import make_github_client, make_hass, make_hass_for_services, make_repo_item, make_store
from custom_components.private_hacs import services
from custom_components.private_hacs.const import CONF_REPOS, DOMAIN
from custom_components.private_hacs.coordinator import make_entry_key


def _entry(entry_id: str, repos: list[dict] | None = None):
    entry = MagicMock()
    entry.entry_id = entry_id
    entry.data = {CONF_REPOS: list(repos or [])}
    return entry


class TestGetEntryData:
    def test_given_multiple_entry_data__when_get__then_resolved_by_entry_id(self):
        """
        Given: hass.data에 다른 entry의 데이터가 먼저 들어 있고, 대상 entry는 둘째
        When:  _get_entry_data
        Then:  _get_entry가 돌려주는 entry의 entry_id로 조회한다 (hass.data 첫 값이 아님)
        """
        hass = make_hass()
        target = _entry("target")
        hass.config_entries.async_entries = MagicMock(return_value=[target])
        hass.data[DOMAIN] = {"other": {"id": "other"}, "target": {"id": "target"}}

        assert services._get_entry_data(hass) == {"id": "target"}

    def test_given_entry_data_missing_for_entry__when_get__then_none(self):
        """
        Given: entry는 있으나 그 entry_id의 데이터는 없고 다른 entry 데이터만 있음
        When:  _get_entry_data
        Then:  None (다른 entry의 데이터를 잘못 쓰지 않는다)
        """
        hass = make_hass()
        hass.config_entries.async_entries = MagicMock(return_value=[_entry("target")])
        hass.data[DOMAIN] = {"other": {"id": "other"}}

        assert services._get_entry_data(hass) is None

    def test_given_no_entry__when_get__then_none(self):
        """
        Given: config entry 없음
        When:  _get_entry_data
        Then:  None
        """
        hass = make_hass()
        hass.data[DOMAIN] = {"other": {"id": "other"}}

        assert services._get_entry_data(hass) is None

    def test_given_explicit_entry__when_get__then_uses_that_entry(self):
        """
        Given: 두 entry
        When:  _get_entry_data(hass, 두 번째)
        Then:  지정한 entry의 데이터
        """
        hass = make_hass()
        first, second = _entry("a"), _entry("b")
        hass.config_entries.async_entries = MagicMock(return_value=[first, second])
        hass.data[DOMAIN] = {"a": {"id": "a"}, "b": {"id": "b"}}

        assert services._get_entry_data(hass, second) == {"id": "b"}


class TestRequireEntry:
    def test_given_entry__when_require__then_returned(self):
        hass = make_hass()
        entry = _entry("a")
        hass.config_entries.async_entries = MagicMock(return_value=[entry])

        assert services._require_entry(hass) is entry

    def test_given_no_entry__when_require__then_raises(self):
        """
        Given: config entry 없음
        When:  _require_entry
        Then:  HomeAssistantError
        """
        hass = make_hass()

        with pytest.raises(HomeAssistantError, match="설정을 찾을 수 없습니다"):
            services._require_entry(hass)


class TestCurrentRepos:
    def test_given_legacy_item_without_active__when_load__then_normalized(self):
        """
        Given: active 필드가 없는 과거 형식 항목들
        When:  _current_repos
        Then:  normalize_repo_config가 적용된 새 리스트를 돌려주고 entry.data는 건드리지 않는다
        """
        legacy = [{"repo": "o/r", "component_id": "x", "branch": "main"}]
        entry = _entry("a", legacy)

        repos = services._current_repos(entry)

        assert repos[0]["active"] is True
        assert repos is not entry.data[CONF_REPOS]
        assert "active" not in entry.data[CONF_REPOS][0]


class TestSaveRepos:
    def test_given_entry_data__when_save__then_entry_and_coordinator_updated(self):
        """
        Given: entry와 coordinator가 있는 hass
        When:  _save_repos(new_repos)
        Then:  config entry data와 coordinator.repos가 새 목록이고, entry_data를 돌려준다
        """
        old = make_repo_item()
        new = [make_repo_item(), make_repo_item(component_id="b", repo="o/b")]
        hass, entry, entry_data, coord = make_hass_for_services(
            [old], make_store(), make_github_client()
        )

        ed = services._save_repos(hass, entry, new)

        assert ed is entry_data
        assert entry.data[CONF_REPOS] == new
        assert coord.repos is new

    def test_given_no_entry_data__when_save__then_entry_updated_and_none_returned(self):
        """
        Given: entry는 있으나 로드된 entry_data는 없음 (예: 언로드 중)
        When:  _save_repos
        Then:  config entry는 갱신하고 None을 돌려준다 (예외 없음)
        """
        hass = make_hass()
        entry = _entry("a", [make_repo_item()])
        hass.config_entries.async_entries = MagicMock(return_value=[entry])
        new = [make_repo_item(), make_repo_item(component_id="b", repo="o/b")]

        assert services._save_repos(hass, entry, new) is None
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_REPOS: new}
        )


class TestPatchCoordinatorData:
    def test_given_patches__when_apply__then_existing_keys_updated_and_listeners_notified(self):
        """
        Given: coordinator.data에 두 키
        When:  _patch_coordinator_data(patches — 존재하는 키와 없는 키)
        Then:  존재하는 키만 갱신하고, 리스너를 한 번 알린다
        """
        coord = MagicMock()
        coord.data = {"a@main": {"active": True}, "b@main": {"active": True}}

        services._patch_coordinator_data(
            coord, {"a@main": {"active": False}, "zzz@main": {"active": False}}
        )

        assert coord.data == {"a@main": {"active": False}, "b@main": {"active": True}}
        coord.async_update_listeners.assert_called_once_with()

    def test_given_no_data_yet__when_apply__then_listeners_still_notified(self):
        """
        Given: 아직 첫 갱신 전이라 coordinator.data가 None
        When:  _patch_coordinator_data
        Then:  예외 없이 리스너만 알린다
        """
        coord = MagicMock()
        coord.data = None

        services._patch_coordinator_data(coord, {"a@main": {"active": False}})

        coord.async_update_listeners.assert_called_once_with()


class TestFalsyEntry:
    def test_given_falsy_entry__when_get_entry_data__then_still_used(self):
        """
        Given: bool()이 False인 entry 객체를 명시적으로 넘김
        When:  _get_entry_data(hass, entry)
        Then:  `entry or ...`처럼 truthiness로 건너뛰지 않고 그 entry를 사용한다
        """
        class FalsyEntry:
            entry_id = "mine"

            def __bool__(self):
                return False

        hass = make_hass()
        hass.config_entries.async_entries = MagicMock(return_value=[_entry("other")])
        hass.data[DOMAIN] = {"mine": {"id": "mine"}, "other": {"id": "other"}}

        assert services._get_entry_data(hass, FalsyEntry()) == {"id": "mine"}


class TestDropCoordinatorData:
    def test_given_keys__when_drop__then_removed_without_listener_call(self):
        """
        Given: coordinator.data에 두 키
        When:  _drop_coordinator_data(존재하는 키와 없는 키)
        Then:  존재하는 키만 제거하고 예외가 없다 (리스너는 호출하지 않는다 — 호출 측이 결정)
        """
        coord = MagicMock()
        coord.data = {"a@main": {}, "b@main": {}}

        services._drop_coordinator_data(coord, "a@main", "zzz@main")

        assert coord.data == {"b@main": {}}
        coord.async_update_listeners.assert_not_called()

    def test_given_no_data__when_drop__then_no_error(self):
        coord = MagicMock()
        coord.data = None

        services._drop_coordinator_data(coord, "a@main")


class TestServiceLevelReflection:
    @pytest.mark.asyncio
    async def test_given_toggle_activate__when_called__then_all_sibling_data_reflected_and_listeners_once(self):
        """
        Given: main(활성) + test(비활성), 다른 component는 별도
        When:  _do_toggle_branch(test, active=True)
        Then:  coordinator.data의 main/test active가 즉시 바뀌고 리스너는 한 번, 다른 component는 그대로
        """
        repos = [
            make_repo_item(branch="main", active=True),
            make_repo_item(branch="test", active=False),
            make_repo_item(component_id="other", repo="o/other", branch="main", active=True),
        ]
        data = {
            make_entry_key("private_hacs", "main"): {"active": True},
            make_entry_key("private_hacs", "test"): {"active": False},
            make_entry_key("other", "main"): {"active": True},
        }
        hass, _entry_, _ed, coord = make_hass_for_services(
            repos, make_store(), make_github_client(), None, data
        )

        await services._do_toggle_branch(hass, "private_hacs", "test", True)

        assert coord.data[make_entry_key("private_hacs", "main")]["active"] is False
        assert coord.data[make_entry_key("private_hacs", "test")]["active"] is True
        assert coord.data[make_entry_key("other", "main")]["active"] is True
        coord.async_update_listeners.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_given_remove_active_branch_without_data__when_called__then_no_error_and_listeners_notified(self):
        """
        Given: 활성 브랜치를 삭제하면 형제 1개가 자동 활성화되는 구성, coordinator.data는 None
        When:  _do_remove_repo
        Then:  예외 없이 config entry가 갱신되고 리스너가 호출된다
        """
        repos = [
            make_repo_item(branch="main", active=True),
            make_repo_item(branch="test", active=False),
        ]
        hass, entry, _ed, coord = make_hass_for_services(
            repos, make_store(), make_github_client()
        )
        coord.data = None

        with patch("custom_components.private_hacs.services.er"):
            await services._do_remove_repo(hass, "private_hacs", "main")

        remaining = entry.data[CONF_REPOS]
        assert [(r["branch"], r["active"]) for r in remaining] == [("test", True)]
        coord.async_update_listeners.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_given_remove_with_auto_activate__when_called__then_sibling_data_reflected(self):
        """
        Given: 활성 main 삭제 시 test가 자동 활성화되는 구성
        When:  _do_remove_repo
        Then:  coordinator.data에서 main은 제거되고 test는 active=True로 즉시 반영된다
        """
        repos = [
            make_repo_item(branch="main", active=True),
            make_repo_item(branch="test", active=False),
        ]
        data = {
            make_entry_key("private_hacs", "main"): {"active": True},
            make_entry_key("private_hacs", "test"): {"active": False},
        }
        hass, _entry_, _ed, coord = make_hass_for_services(
            repos, make_store(), make_github_client(), None, data
        )

        with patch("custom_components.private_hacs.services.er"):
            await services._do_remove_repo(hass, "private_hacs", "main")

        assert list(coord.data) == [make_entry_key("private_hacs", "test")]
        assert coord.data[make_entry_key("private_hacs", "test")]["active"] is True

    @pytest.mark.asyncio
    async def test_given_only_other_entry_data__when_refresh_and_require__then_noop_and_error(self):
        """
        Given: entry는 있으나 hass.data에는 다른 entry의 데이터만 있음
        When:  _do_refresh / _require_entry_data
        Then:  다른 entry의 coordinator를 건드리지 않고 no-op / HomeAssistantError
        """
        hass = make_hass()
        hass.config_entries.async_entries = MagicMock(return_value=[_entry("mine")])
        other_coord = MagicMock()
        other_coord.async_refresh = AsyncMock()
        hass.data[DOMAIN] = {"other": {"coordinator": other_coord}}

        await services._do_refresh(hass)

        other_coord.async_refresh.assert_not_awaited()
        with pytest.raises(HomeAssistantError, match="로드되지 않았습니다"):
            services._require_entry_data(hass)
