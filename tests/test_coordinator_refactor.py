"""
tests/test_coordinator_refactor.py
_async_update_data 분리(리팩토링) 테스트 — Given/When/Then(BDD)

1) TestCharacterization: 분리 전후 동일해야 하는 폴링 동작(특성화)
2) TestFetchLatest / TestConfirmHeadSha / TestSwitchToCommitMode:
   분리된 단계 메서드의 단위 테스트
"""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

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


SHA_OLD = "1" * 40
SHA_HEAD = "2" * 40


class TestConfirmInstalledState:
    """SHA 확정과 has_update 계산 분기."""

    async def _run(self, hass, *, verify, repo_type="integration", is_installed=True,
                   version="1.0.0", sha=None, latest=None):
        github = make_github_client()
        github.verify_installed_sha = AsyncMock(
            side_effect=verify if isinstance(verify, Exception) else None,
            return_value=None if isinstance(verify, Exception) else verify,
        )
        store = make_store()
        coord = _coord(hass, [], github, store)
        result = await coord._confirm_installed_state(
            "o/r", "cid", "main", repo_type, is_installed,
            latest if latest is not None else _branch(SHA_HEAD, "2.0.0"), version, sha,
        )
        return result, github, store

    @pytest.mark.asyncio
    async def test_given_sha_unknown_and_unverified__when_confirm__then_has_update_forced(self, hass):
        """
        Given: integration, 설치됨, installed_commit_sha 없음, latest=branch, verify False
        When:  _confirm_installed_state
        Then:  has_update=True, SHA는 알 수 없음 그대로, store 변경 없음
        """
        (version, sha, has_update), _gh, store = await self._run(hass, verify=False)

        assert (version, sha, has_update) == ("1.0.0", None, True)
        store.async_set_branch.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("remote_manifest", [None, "1.0.0"])
    async def test_given_sha_unknown_and_version_not_decisive__when_unverified__then_forced_update(
        self, hass, remote_manifest
    ):
        """
        Given: SHA를 모르고 검증도 실패, 원격 manifest 버전이 없거나 설치 버전과 같음
               (버전 비교만으로는 has_update=False가 되는 상황)
        When:  _confirm_installed_state
        Then:  has_update=True로 강제한다 (재설치로 정확한 SHA를 기록하도록 유도)
        """
        (_v, sha, has_update), _gh, _store = await self._run(
            hass, verify=False, latest=_branch(SHA_HEAD, remote_manifest)
        )

        assert sha is None
        assert has_update is True

    @pytest.mark.asyncio
    async def test_given_sha_unknown_and_verified__when_confirm__then_sha_confirmed(self, hass):
        """
        Given: 위와 같고 verify True
        When:  _confirm_installed_state
        Then:  SHA·버전이 HEAD 기준으로 확정되고 has_update=False
        """
        (version, sha, has_update), _gh, store = await self._run(hass, verify=True)

        assert (version, sha, has_update) == ("2.0.0", SHA_HEAD, False)
        store.async_set_branch.assert_awaited_once_with(
            "cid", "main", {"installed_commit_sha": SHA_HEAD, "installed_version": "2.0.0"}
        )

    @pytest.mark.asyncio
    async def test_given_external_update__when_confirm__then_has_update_cleared(self, hass):
        """
        Given: 기록된 SHA가 HEAD와 다르지만 실제 파일은 HEAD와 일치(verify True)
        When:  _confirm_installed_state
        Then:  has_update=False, SHA와 버전 갱신
        """
        (version, sha, has_update), _gh, store = await self._run(
            hass, verify=True, sha=SHA_OLD
        )

        assert (version, sha, has_update) == ("2.0.0", SHA_HEAD, False)
        store.async_set_branch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_given_real_update_needed__when_confirm__then_has_update_kept(self, hass):
        """
        Given: 기록된 SHA가 HEAD와 다르고 파일도 다름(verify False)
        When:  _confirm_installed_state
        Then:  has_update=True 유지, store 변경 없음
        """
        (version, sha, has_update), _gh, store = await self._run(
            hass, verify=False, sha=SHA_OLD
        )

        assert (version, sha, has_update) == ("1.0.0", SHA_OLD, True)
        store.async_set_branch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_given_same_sha__when_confirm__then_no_verify_and_no_update(self, hass):
        """
        Given: 기록된 SHA가 HEAD와 같음
        When:  _confirm_installed_state
        Then:  has_update=False, 검증을 호출하지 않는다
        """
        (_v, _s, has_update), github, _store = await self._run(
            hass, verify=True, sha=SHA_HEAD, latest=_branch(SHA_HEAD, "1.0.0")
        )

        assert has_update is False
        github.verify_installed_sha.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_given_plugin__when_confirm__then_verify_skipped(self, hass):
        """
        Given: repo_type=plugin (latest가 branch처럼 보이는 방어 상황 포함)
        When:  _confirm_installed_state
        Then:  verify_installed_sha를 호출하지 않는다
        """
        (_v, _s, _h), github, _store = await self._run(hass, verify=True, repo_type="plugin")

        github.verify_installed_sha.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_given_not_installed__when_confirm__then_verify_skipped(self, hass):
        """
        Given: 설치되지 않음
        When:  _confirm_installed_state
        Then:  verify_installed_sha를 호출하지 않는다
        """
        (_v, _s, _h), github, _store = await self._run(
            hass, verify=True, is_installed=False, version=None
        )

        github.verify_installed_sha.assert_not_awaited()


class TestCheckHasIcon:
    @pytest.mark.asyncio
    async def test_given_plugin__when_check__then_false_without_disk_access(self, hass):
        """
        Given: repo_type=plugin
        When:  _check_has_icon
        Then:  디스크를 조회하지 않고 False
        """
        coord = _coord(hass, [])
        with patch("os.path.isfile") as isfile:
            assert await coord._check_has_icon("cid", "plugin") is False
        isfile.assert_not_called()

    @pytest.mark.asyncio
    async def test_given_invalid_component_id__when_check__then_false_without_disk_access(self, hass):
        """
        Given: 경로 이탈 시도 등 유효하지 않은 component_id
        When:  _check_has_icon
        Then:  디스크를 조회하지 않고 False
        """
        coord = _coord(hass, [])
        with patch("os.path.isfile") as isfile:
            assert await coord._check_has_icon("../evil", "integration") is False
        isfile.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exists", [True, False])
    async def test_given_integration__when_check__then_reflects_icon_file(self, hass, exists):
        """
        Given: 유효한 integration, brand/icon.png 존재 여부 exists
        When:  _check_has_icon
        Then:  그 값을 반환한다 (조회 경로는 custom_components/<id>/brand/icon.png)
        """
        coord = _coord(hass, [])
        with patch("os.path.isfile", return_value=exists) as isfile:
            assert await coord._check_has_icon("cid", "integration") is exists
        assert isfile.call_args.args[0].endswith("custom_components/cid/brand/icon.png")
