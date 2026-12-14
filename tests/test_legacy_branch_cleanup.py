"""
비정상 branch 항목 자동 정리 테스트 — Given/When/Then(BDD)

PR #31 이전에 저장된 비정상 branch(``..``, 빈 문자열, ``a//b`` 등)는 이제 모든 서비스 스키마가
거부하므로 서비스로 지울 수 없다. 시작할 때 이런 항목을 설정에서 제거하고 경고를 남긴다.
(remove_repo와 같게 저장소(store) 데이터는 남기고, 엔티티 레지스트리 항목은 지운다.)
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from custom_components.private_hacs import _cleanup_invalid_branches
from custom_components.private_hacs.const import CONF_REPOS, DOMAIN
from custom_components.private_hacs.helpers import drop_invalid_branch_entries


def _r(cid, branch=None, active=True):
    r = {"component_id": cid, "repo": "o/r", "name": cid, "active": active}
    if branch is not None:
        r["branch"] = branch
    return r


class TestDropInvalidBranchEntries:
    @pytest.mark.parametrize("bad", ["..", "", "a//b", "a/../b", "/a", "a/", None, 123])
    def test_given_bad_branch__when_dropped__then_removed_and_reported(self, bad):
        """
        Given: 비정상 branch 항목과 정상 항목
        When:  drop_invalid_branch_entries
        Then:  비정상 항목만 제거되고 보고된다
        """
        good = _r("good", "main")
        bad_entry = {**_r("bad"), "branch": bad}

        kept, dropped = drop_invalid_branch_entries([good, bad_entry])

        assert kept == [good]
        assert dropped == [bad_entry]

    def test_given_missing_branch_key__when_dropped__then_treated_as_main_and_kept(self):
        """Given: branch 키가 없는 오래된 항목 / When: 정리 / Then: 기본값 main으로 보고 유지"""
        entry = _r("old")

        kept, dropped = drop_invalid_branch_entries([entry])

        assert kept == [entry]
        assert dropped == []

    def test_given_all_valid__when_dropped__then_same_list_content(self):
        entries = [_r("a", "main"), _r("a", "feature/x", active=False), _r("b", "v1.0.0")]

        kept, dropped = drop_invalid_branch_entries(entries)

        assert kept == entries
        assert dropped == []

    def test_given_active_bad_entry_with_one_sibling__when_dropped__then_sibling_activated(self):
        """
        Given: 같은 component_id의 활성 비정상 항목 + 비활성 정상 항목 1개
        When:  정리
        Then:  남은 정상 항목이 활성화된다 (remove_repo의 자동 활성화 규칙과 동일)
        """
        bad = {**_r("c", active=True), "branch": ".."}
        sibling = _r("c", "main", active=False)

        kept, dropped = drop_invalid_branch_entries([bad, sibling])

        assert dropped == [bad]
        assert kept == [{**sibling, "active": True}]

    def test_given_inactive_bad_entry__when_dropped__then_sibling_active_state_untouched(self):
        bad = {**_r("c", active=False), "branch": ".."}
        sibling = _r("c", "main", active=True)

        kept, _ = drop_invalid_branch_entries([bad, sibling])

        assert kept == [sibling]

    def test_given_input_list__when_dropped__then_input_not_mutated(self):
        bad = {**_r("c", active=True), "branch": ".."}
        sibling = _r("c", "main", active=False)
        original = [dict(bad), dict(sibling)]
        entries = [bad, sibling]

        drop_invalid_branch_entries(entries)

        assert entries == original


class TestDropInvalidBranchEntriesEdgeCases:
    def test_given_two_active_bad_entries_and_one_good__when_dropped__then_good_activated_once(self):
        """
        Given: 같은 component_id의 활성 비정상 항목 2개와 정상 항목 1개
        When:  정리
        Then:  정상 항목이 활성화되고 오류 없이 끝난다
        """
        bad1 = {**_r("c", active=True), "branch": ".."}
        bad2 = {**_r("c", active=True), "branch": ""}
        good = _r("c", "main", active=False)

        kept, dropped = drop_invalid_branch_entries([bad1, bad2, good])

        assert dropped == [bad1, bad2]
        assert kept == [{**good, "active": True}]

    def test_given_entry_without_component_id__when_dropped__then_no_keyerror(self):
        """
        Given: component_id가 없는 손상 항목(정상 branch)과 비정상 branch 항목
        When:  정리
        Then:  KeyError 없이 처리된다 (손상 항목은 branch가 정상이면 그대로 둔다)
        """
        broken = {"repo": "o/r", "branch": "main", "active": True}
        bad = {**_r("c", active=True), "branch": ".."}
        other = _r("c", "main", active=False)

        kept, dropped = drop_invalid_branch_entries([broken, bad, other])

        assert dropped == [bad]
        assert kept == [broken, {**other, "active": True}]

    def test_given_bad_entry_without_component_id__when_dropped__then_dropped_without_error(self):
        bad = {"repo": "o/r", "branch": "..", "active": True}

        kept, dropped = drop_invalid_branch_entries([bad, _r("c", "main")])

        assert dropped == [bad]
        assert kept == [_r("c", "main")]


class TestCleanupInvalidBranches:
    def test_given_legacy_bad_entries__when_cleanup__then_returns_valid_only_warns_and_notifies(self, caplog):
        """
        Given: 비정상 branch 항목이 저장된 설정
        When:  _cleanup_invalid_branches
        Then:  정상 항목만 돌려주고, 경고 로그를 남기며, 사용자에게 지속 알림으로 알린다
               (설정 갱신과 엔티티 레지스트리 정리는 호출부와 _async_cleanup_legacy_entities가 맡는다)
        """
        hass = MagicMock()
        good = _r("good", "main")
        bad = {**_r("bad"), "branch": ".."}

        with patch("custom_components.private_hacs.persistent_notification.async_create") as notify, \
             caplog.at_level("WARNING"):
            kept = _cleanup_invalid_branches(hass, [good, bad])

        assert kept == [good]
        assert "bad@'..'" in caplog.text
        notify.assert_called_once()
        assert notify.call_args.args[0] is hass
        message = notify.call_args.args[1]
        assert "bad" in message and "o/r" in message and "'..'" in message
        assert notify.call_args.kwargs["notification_id"] == f"{DOMAIN}_removed_invalid_branches"

    def test_given_no_bad_entries__when_cleanup__then_no_notification(self):
        hass = MagicMock()
        repos = [_r("good", "main")]

        with patch("custom_components.private_hacs.persistent_notification.async_create") as notify:
            kept = _cleanup_invalid_branches(hass, repos)

        assert kept == repos
        notify.assert_not_called()


class TestSetupEntryIntegration:
    async def _run_setup(self, repos):
        from unittest.mock import AsyncMock

        from custom_components.private_hacs import async_setup_entry

        hass = MagicMock()
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.data = {CONF_REPOS: repos}

        def _update(e, data):  # 실제 HA처럼 갱신 결과가 entry.data에 반영된다
            e.data = data

        hass.config_entries.async_update_entry.side_effect = _update

        with patch("custom_components.private_hacs.async_get_clientsession"), \
             patch("custom_components.private_hacs.GitHubClient"), \
             patch("custom_components.private_hacs.RepositoryStore") as store_cls, \
             patch("custom_components.private_hacs.PrivateHacsCoordinator") as coord_cls, \
             patch("custom_components.private_hacs.async_register_services"), \
             patch("custom_components.private_hacs.async_setup_panel", AsyncMock()), \
             patch("custom_components.private_hacs.persistent_notification.async_create"), \
             patch("custom_components.private_hacs._async_cleanup_legacy_entities") as legacy:
            store_cls.return_value.async_load = AsyncMock()
            coord_cls.return_value.async_config_entry_first_refresh = AsyncMock()
            assert await async_setup_entry(hass, entry) is True
        return hass, entry, coord_cls, legacy

    @pytest.mark.asyncio
    async def test_given_legacy_bad_entry__when_setup_entry__then_coordinator_gets_only_valid_repos(self):
        """
        Given: 비정상 branch 항목이 저장된 설정 항목
        When:  async_setup_entry
        Then:  코디네이터와 이후 엔티티 정리는 정상 항목만 받고, 설정은 정리된 목록으로 갱신된다
        """
        good = _r("good", "main")
        bad = {**_r("bad"), "branch": ".."}

        hass, entry, coord_cls, legacy = await self._run_setup([good, bad])

        assert coord_cls.call_args.args[1] == [good]
        assert legacy.call_args.args[2] == [good]
        assert entry.data == {CONF_REPOS: [good]}

    @pytest.mark.asyncio
    async def test_given_missing_active_and_bad_entry__when_setup_entry__then_single_update_with_final_data(self):
        """
        Given: active 필드가 없는 항목(정규화 필요)과 비정상 branch 항목(정리 필요)
        When:  async_setup_entry
        Then:  설정 갱신은 한 번이고, 최종 데이터는 active가 채워진 정상 항목만 담는다
        """
        no_active = {"component_id": "good", "repo": "o/r", "name": "good", "branch": "main"}
        bad = {**_r("bad"), "branch": ".."}

        hass, entry, _coord, _legacy = await self._run_setup([no_active, bad])

        hass.config_entries.async_update_entry.assert_called_once()
        assert entry.data == {CONF_REPOS: [{**no_active, "active": True}]}

    @pytest.mark.asyncio
    async def test_given_clean_config__when_setup_entry__then_entry_not_updated(self):
        good = _r("good", "main")

        hass, _entry, coord_cls, _legacy = await self._run_setup([good])

        hass.config_entries.async_update_entry.assert_not_called()
        assert coord_cls.call_args.args[1] == [good]

    @pytest.mark.asyncio
    async def test_given_all_entries_invalid__when_setup_entry__then_empty_repos_and_one_notification(self):
        """
        Given: 모든 항목의 branch가 비정상인 설정
        When:  async_setup_entry
        Then:  repos=[]로 크래시 없이 설정되고, 설정은 빈 목록으로 갱신되며, 알림은 한 번 발생한다
        """
        from unittest.mock import AsyncMock

        from custom_components.private_hacs import async_setup_entry

        bad1 = {**_r("a"), "branch": ".."}
        bad2 = {**_r("b"), "branch": ""}
        hass = MagicMock()
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.data = {CONF_REPOS: [bad1, bad2]}

        with patch("custom_components.private_hacs.async_get_clientsession"), \
             patch("custom_components.private_hacs.GitHubClient"), \
             patch("custom_components.private_hacs.RepositoryStore") as store_cls, \
             patch("custom_components.private_hacs.PrivateHacsCoordinator") as coord_cls, \
             patch("custom_components.private_hacs.async_register_services"), \
             patch("custom_components.private_hacs.async_setup_panel", AsyncMock()), \
             patch("custom_components.private_hacs.persistent_notification.async_create") as notify, \
             patch("custom_components.private_hacs._async_cleanup_legacy_entities"):
            store_cls.return_value.async_load = AsyncMock()
            coord_cls.return_value.async_config_entry_first_refresh = AsyncMock()
            assert await async_setup_entry(hass, entry) is True

        assert coord_cls.call_args.args[1] == []
        hass.config_entries.async_update_entry.assert_called_once_with(entry, data={CONF_REPOS: []})
        notify.assert_called_once()
