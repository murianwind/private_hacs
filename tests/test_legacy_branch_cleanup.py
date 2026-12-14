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


class TestCleanupInvalidBranches:
    def _hass(self):
        hass = MagicMock()
        hass.config_entries.async_update_entry = MagicMock()
        return hass

    def test_given_legacy_bad_entries__when_cleanup__then_config_updated_registry_cleaned_and_warned(self, caplog):
        """
        Given: 비정상 branch 항목이 저장된 설정 항목
        When:  _cleanup_invalid_branches
        Then:  정상 항목만 남기도록 설정을 갱신하고, 그 항목의 엔티티 레지스트리를 지우며, 경고를 남긴다
        """
        hass = self._hass()
        good = _r("good", "main")
        bad = {**_r("bad"), "branch": ".."}
        entry = MagicMock()
        entry.data = {CONF_REPOS: [good, bad], "github_token": "t"}
        ent_reg = MagicMock()
        ent_reg.async_get_entity_id.return_value = "update.bad"

        with patch("custom_components.private_hacs.er.async_get", return_value=ent_reg), \
             caplog.at_level("WARNING"):
            kept = _cleanup_invalid_branches(hass, entry, [good, bad])

        assert kept == [good]
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={**entry.data, CONF_REPOS: [good]}
        )
        ent_reg.async_get_entity_id.assert_called_once_with("update", DOMAIN, "repo_bad_..")
        ent_reg.async_remove.assert_called_once_with("update.bad")
        assert "bad@'..'" in caplog.text

    def test_given_no_bad_entries__when_cleanup__then_nothing_changed(self):
        hass = self._hass()
        entry = MagicMock()
        repos = [_r("good", "main")]

        with patch("custom_components.private_hacs.er.async_get") as get_reg:
            kept = _cleanup_invalid_branches(hass, entry, repos)

        assert kept == repos
        hass.config_entries.async_update_entry.assert_not_called()
        get_reg.assert_not_called()

    def test_given_bad_entry_without_registry_entity__when_cleanup__then_no_error(self):
        hass = self._hass()
        bad = {**_r("bad"), "branch": ""}
        entry = MagicMock()
        entry.data = {CONF_REPOS: [bad]}
        ent_reg = MagicMock()
        ent_reg.async_get_entity_id.return_value = None

        with patch("custom_components.private_hacs.er.async_get", return_value=ent_reg):
            kept = _cleanup_invalid_branches(hass, entry, [bad])

        assert kept == []
        ent_reg.async_remove.assert_not_called()


class TestSetupEntryIntegration:
    @pytest.mark.asyncio
    async def test_given_legacy_bad_entry__when_setup_entry__then_coordinator_gets_only_valid_repos(self):
        """
        Given: 비정상 branch 항목이 저장된 설정 항목
        When:  async_setup_entry
        Then:  코디네이터는 정상 항목만 받고, 설정은 정리된 목록으로 갱신된다
        """
        from unittest.mock import AsyncMock

        from custom_components.private_hacs import async_setup_entry

        good = _r("good", "main")
        bad = {**_r("bad"), "branch": ".."}
        hass = MagicMock()
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.data = {CONF_REPOS: [good, bad]}
        ent_reg = MagicMock()
        ent_reg.async_get_entity_id.return_value = None
        ent_reg.entities = {}

        with patch("custom_components.private_hacs.er.async_get", return_value=ent_reg), \
             patch("custom_components.private_hacs.async_get_clientsession"), \
             patch("custom_components.private_hacs.GitHubClient"), \
             patch("custom_components.private_hacs.RepositoryStore") as store_cls, \
             patch("custom_components.private_hacs.PrivateHacsCoordinator") as coord_cls, \
             patch("custom_components.private_hacs.async_register_services"), \
             patch("custom_components.private_hacs.async_setup_panel", AsyncMock()), \
             patch("custom_components.private_hacs._async_cleanup_legacy_entities"):
            store_cls.return_value.async_load = AsyncMock()
            coord_cls.return_value.async_config_entry_first_refresh = AsyncMock()
            assert await async_setup_entry(hass, entry) is True

        assert coord_cls.call_args.args[1] == [good]
        hass.config_entries.async_update_entry.assert_called_with(
            entry, data={CONF_REPOS: [good]}
        )
