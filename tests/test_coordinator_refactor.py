"""
tests/test_coordinator_refactor.py
_async_update_data 분리(리팩토링) 테스트 — Given/When/Then(BDD)

1) TestCharacterization: 분리 전후 동일해야 하는 폴링 동작(특성화)
2) TestFetchLatest / TestConfirmHeadSha / TestSwitchToCommitMode:
   분리된 단계 메서드의 단위 테스트
"""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed

from conftest import make_github_client, make_repo_item, make_store
from custom_components.private_hacs.const import CONF_REPOS
from custom_components.private_hacs.coordinator import (
    UPDATE_MODE_COMMIT,
    UPDATE_MODE_RELEASE,
    PrivateHacsCoordinator,
    make_entry_key,
)


def _coord(hass, repos, github=None, store=None):
    coord = PrivateHacsCoordinator(
        hass=hass,
        repos=list(repos),
        github=github or make_github_client(),
        store=store or make_store(),
    )
    hass.config_entries.async_entries = MagicMock(return_value=[])
    return coord


def _release(version="v2.0.0"):
    return {"type": "release", "version": version, "commit_sha": None,
            "remote_manifest_version": None}


def _branch(sha="abc123abc123", manifest="9.9.9"):
    return {"type": "branch", "version": sha[:7], "commit_sha": sha,
            "remote_manifest_version": manifest}


class TestCharacterization:
    @pytest.mark.asyncio
    async def test_given_manifest_version__when_polled__then_persisted_and_source_store(self, hass):
        """
        Given: 설치 버전을 manifest에서만 읽을 수 있음 (store에 기록 없음)
        When:  _async_update_data 실행
        Then:  버전이 store에 저장되고 version_source는 "store"로 보고된다
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(return_value=_release("v1.0.0"))
        store = make_store()
        coord = _coord(hass, [make_repo_item()], github, store)
        coord._check_installed = AsyncMock(return_value=True)
        coord._resolve_installed_version = AsyncMock(return_value=("1.0.0", "manifest"))

        data = await coord._async_update_data()

        entry = data[make_entry_key("private_hacs", "main")]
        store.async_set_branch.assert_any_call(
            "private_hacs", "main", {"installed_version": "1.0.0"}
        )
        assert entry["version_source"] == "store"
        assert entry["installed_version"] == "1.0.0"


class TestFetchLatest:
    @pytest.mark.asyncio
    async def test_given_lookup_ok__when_fetch__then_returns_latest(self, hass):
        """
        Given: release 조회 성공
        When:  _fetch_latest
        Then:  그 값을 반환한다
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(return_value=_release())
        coord = _coord(hass, [], github)

        latest = await coord._fetch_latest(
            "o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main"
        )

        assert latest == _release()

    @pytest.mark.asyncio
    async def test_given_lookup_raises__when_fetch__then_previous_value_kept(self, hass, caplog):
        """
        Given: 이전 폴링 데이터가 있고, 이번 조회가 예외
        When:  _fetch_latest
        Then:  이전 값을 유지하고 경고를 남긴다
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(side_effect=RuntimeError("boom"))
        coord = _coord(hass, [], github)
        coord.data = {"cid@main": {"latest": _release("v1.0.0")}}

        with caplog.at_level(logging.WARNING):
            latest = await coord._fetch_latest(
                "o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main"
            )

        assert latest == _release("v1.0.0")
        assert "Failed to fetch version info" in caplog.text

    @pytest.mark.asyncio
    async def test_given_lookup_returns_none__when_fetch__then_previous_value_kept(self, hass):
        """
        Given: 이전 폴링 데이터가 있고, 이번 조회가 예외 없이 None (서버 일시 장애)
        When:  _fetch_latest
        Then:  이전 값을 유지한다
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(return_value=None)
        coord = _coord(hass, [], github)
        coord.data = {"cid@main": {"latest": _release("v1.0.0")}}

        latest = await coord._fetch_latest(
            "o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main"
        )

        assert latest == _release("v1.0.0")

    @pytest.mark.asyncio
    async def test_given_no_previous_data__when_lookup_fails__then_none(self, hass):
        """
        Given: 이전 데이터가 없고 조회가 None
        When:  _fetch_latest
        Then:  None
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(return_value=None)
        coord = _coord(hass, [], github)

        assert await coord._fetch_latest(
            "o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main"
        ) is None

    @pytest.mark.asyncio
    async def test_given_auth_failure__when_fetch__then_propagates(self, hass):
        """
        Given: 조회 중 ConfigEntryAuthFailed
        When:  _fetch_latest
        Then:  삼키지 않고 전파한다 (재인증 흐름)
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(side_effect=ConfigEntryAuthFailed("expired"))
        coord = _coord(hass, [], github)

        with pytest.raises(ConfigEntryAuthFailed):
            await coord._fetch_latest(
                "o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main"
            )

    @pytest.mark.asyncio
    async def test_given_commit_mode__when_fetch__then_has_release_flag_cached_and_set(self, hass):
        """
        Given: commit 모드, 저장소에 릴리즈/태그가 있음
        When:  _fetch_latest
        Then:  latest에 has_release_or_tag=True가 들어가고 store에 캐시된다
        """
        github = make_github_client()
        github.resolve_branch_latest = AsyncMock(return_value=_branch())
        github.has_any_release_or_tag = AsyncMock(return_value=True)
        store = make_store()
        coord = _coord(hass, [], github, store)

        latest = await coord._fetch_latest(
            "o/r", "cid", "main", UPDATE_MODE_COMMIT, "cid@main"
        )

        assert latest["has_release_or_tag"] is True
        store.async_set_branch.assert_awaited_once_with("cid", "main", {"has_release_or_tag": True})

    @pytest.mark.asyncio
    async def test_given_release_mode_with_release__when_fetch__then_cache_filled(self, hass):
        """
        Given: release 모드에서 release 타입 결과
        When:  _fetch_latest
        Then:  has_release_or_tag 캐시를 채운다
        """
        github = make_github_client()
        github.resolve_latest = AsyncMock(return_value=_release())
        store = make_store()
        coord = _coord(hass, [], github, store)

        await coord._fetch_latest("o/r", "cid", "main", UPDATE_MODE_RELEASE, "cid@main")

        store.async_set_branch.assert_awaited_once_with("cid", "main", {"has_release_or_tag": True})


class TestConfirmHeadSha:
    @pytest.mark.asyncio
    async def test_given_files_match_head__when_confirm__then_store_updated_and_returned(self, hass):
        """
        Given: 설치 파일이 원격 HEAD와 일치(verify True), 원격 manifest 버전 있음
        When:  _confirm_head_sha
        Then:  (HEAD sha, manifest 버전)을 반환하고 둘 다 store에 저장한다
        """
        github = make_github_client()
        github.verify_installed_sha = AsyncMock(return_value=True)
        store = make_store()
        coord = _coord(hass, [], github, store)

        result = await coord._confirm_head_sha(
            "o/r", "cid", "main", _branch("a" * 40, "3.1.0"), "3.0.0", "test"
        )

        assert result == ("a" * 40, "3.1.0")
        store.async_set_branch.assert_awaited_once_with(
            "cid", "main", {"installed_commit_sha": "a" * 40, "installed_version": "3.1.0"}
        )

    @pytest.mark.asyncio
    async def test_given_no_remote_manifest_version__when_confirm__then_version_unchanged(self, hass):
        """
        Given: verify True, 원격 manifest 버전 없음
        When:  _confirm_head_sha
        Then:  sha만 저장하고 기존 버전을 그대로 돌려준다
        """
        github = make_github_client()
        github.verify_installed_sha = AsyncMock(return_value=True)
        store = make_store()
        coord = _coord(hass, [], github, store)

        result = await coord._confirm_head_sha(
            "o/r", "cid", "main", _branch("b" * 40, None), "3.0.0", "test"
        )

        assert result == ("b" * 40, "3.0.0")
        store.async_set_branch.assert_awaited_once_with(
            "cid", "main", {"installed_commit_sha": "b" * 40}
        )

    @pytest.mark.asyncio
    async def test_given_files_differ__when_confirm__then_none_and_store_untouched(self, hass):
        """
        Given: verify False
        When:  _confirm_head_sha
        Then:  None, store 변경 없음
        """
        github = make_github_client()
        github.verify_installed_sha = AsyncMock(return_value=False)
        store = make_store()
        coord = _coord(hass, [], github, store)

        assert await coord._confirm_head_sha(
            "o/r", "cid", "main", _branch(), "3.0.0", "test"
        ) is None
        store.async_set_branch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_given_verify_raises__when_confirm__then_none_and_store_untouched(self, hass):
        """
        Given: verify가 예외
        When:  _confirm_head_sha
        Then:  None (검증 실패와 동일), store 변경 없음
        """
        github = make_github_client()
        github.verify_installed_sha = AsyncMock(side_effect=RuntimeError("net"))
        store = make_store()
        coord = _coord(hass, [], github, store)

        assert await coord._confirm_head_sha(
            "o/r", "cid", "main", _branch(), "3.0.0", "test"
        ) is None
        store.async_set_branch.assert_not_awaited()


class TestSwitchToCommitMode:
    def test_given_repo_and_entry__when_switch__then_both_updated_only_for_target(self, hass):
        """
        Given: repos 두 건(같은 component_id 다른 브랜치 포함)과 config entry
        When:  _switch_to_commit_mode(cid, main)
        Then:  대상 브랜치만 commit으로 바뀌고 config entry data에도 반영된다
        """
        main = make_repo_item(component_id="cid", branch="main", update_mode="release")
        other = make_repo_item(component_id="cid", branch="dev", update_mode="release")
        coord = _coord(hass, [main, other])
        entry = MagicMock()
        entry.data = {CONF_REPOS: [dict(main), dict(other)]}
        hass.config_entries.async_entries = MagicMock(return_value=[entry])
        hass.config_entries.async_update_entry = MagicMock()

        coord._switch_to_commit_mode("cid", "main")

        assert coord.repos[0]["update_mode"] == UPDATE_MODE_COMMIT
        assert coord.repos[1]["update_mode"] == UPDATE_MODE_RELEASE
        new_data = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        modes = {r["branch"]: r["update_mode"] for r in new_data[CONF_REPOS]}
        assert modes == {"main": UPDATE_MODE_COMMIT, "dev": UPDATE_MODE_RELEASE}

    def test_given_no_entry__when_switch__then_only_repos_updated(self, hass):
        """
        Given: config entry 없음
        When:  _switch_to_commit_mode
        Then:  repos만 갱신하고 예외 없음
        """
        item = make_repo_item(component_id="cid", branch="main", update_mode="release")
        coord = _coord(hass, [item])
        hass.config_entries.async_update_entry = MagicMock()

        coord._switch_to_commit_mode("cid", "main")

        assert coord.repos[0]["update_mode"] == UPDATE_MODE_COMMIT
        hass.config_entries.async_update_entry.assert_not_called()
