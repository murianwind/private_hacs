"""
tests/test_services_repos_helpers.py
services.py의 저장소 목록 저장/반영 헬퍼와 entry_id 기준 조회 — Given/When/Then(BDD)
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from conftest import make_github_client, make_hass, make_hass_for_services, make_repo_item, make_store
from custom_components.private_hacs import services
from custom_components.private_hacs.const import CONF_REPOS, DOMAIN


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

        with pytest.raises(HomeAssistantError, match="config entry"):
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
