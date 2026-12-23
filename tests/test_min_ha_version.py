"""낮은 HA에서 업데이트 막기 (hacs.json 최소 HA 버전) — Given/When/Then(BDD)

릴리스가 hacs.json의 homeassistant 키에 시험한 HA 버전을 적는다. Private Marketplace는
설치하려는 버전의 그 값을 읽어, 설치된 HA가 더 낮으면 업데이트를 띄우지 않고
설치도 거부하며, 설정 > 수리 항목으로 HA를 먼저 올리라고 알린다.
값이 없거나 읽지 못하면 지금처럼 막지 않는다.

인수 기준: AC-6 낮으면 업데이트 숨김·표시, AC-7 같거나 높으면 그대로, AC-8 설치 거부,
AC-9 HA를 올리면 풀림, AC-10 값 없음·못 읽음이면 막지 않음.
(설계: ha-min-version-design/design.md)
"""
from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from conftest import make_repo_item, make_store
from custom_components.private_hacs import ha_issues, ha_version
from custom_components.private_hacs.const import DOMAIN
from custom_components.private_hacs.coordinator import make_entry_key
from custom_components.private_hacs.github import GitHubApiError, GitHubAuthError
from custom_components.private_hacs.services import _do_install
from test_coordinator import _commit_latest, _make_coord, _release_latest
from test_github_paging_errors import _client
from test_services import _latest_release, _make_install_setup

_API = "https://api.github.com/repos/owner/repo"
_KEY = make_entry_key("private_hacs", "main")


def _contents(payload: str) -> dict:
    """contents API의 파일 응답(base64)."""
    return {"encoding": "base64", "content": base64.b64encode(payload.encode()).decode()}


def _hacs_url(ref: str) -> str:
    return f"{_API}/contents/hacs.json?ref={ref}"


@pytest.fixture
def ha_at():
    """설치된 HA 버전을 바꾼다."""
    def _set(version: str):
        return patch.object(ha_version, "HA_VERSION", version)
    return _set


# ── hacs.json 읽기 ────────────────────────────────────────────────────

class TestReadMinVersionFromHacsJson:

    async def test_given_hacs_json_with_key__when_read__then_value_returned(self):
        """
        Given: 태그 v2.0.0의 hacs.json에 homeassistant "2026.12.0"이 있다
        When:  그 태그의 최소 HA 버전을 읽는다
        Then:  "2026.12.0"을 돌려준다
        """
        client, session = _client({
            _hacs_url("v2.0.0"): (200, _contents('{"name": "x", "homeassistant": "2026.12.0"}'), {}),
        })

        assert await client.get_min_ha_version("owner/repo", "v2.0.0") == "2026.12.0"
        assert session.urls == [_hacs_url("v2.0.0")]

    @pytest.mark.parametrize(
        "status, payload",
        [
            (404, {}),                                        # hacs.json 없음
            (200, _contents('{"name": "x"}')),                # 키 없음
            (200, _contents("{not json")),                    # JSON 아님
            (200, _contents('["2026.12.0"]')),                # 객체가 아님
            (200, {"encoding": "none", "content": ""}),       # 파일 내용 없음
        ],
        ids=["no-file", "no-key", "bad-json", "not-object", "no-content"],
    )
    async def test_given_no_usable_value__when_read__then_none(self, status, payload):
        """
        Given: hacs.json이 없거나, 키가 없거나, 내용을 해석할 수 없다
        When:  최소 HA 버전을 읽는다
        Then:  None(제한 없음)을 돌려준다
        """
        client, _ = _client({_hacs_url("v1"): (status, payload, {})})

        assert await client.get_min_ha_version("owner/repo", "v1") is None

    async def test_given_server_error__when_read__then_api_error(self):
        """
        Given: GitHub가 500을 돌려준다
        When:  최소 HA 버전을 읽는다
        Then:  일시 오류(GitHubApiError)로 알린다(없음과 구분)
        """
        client, _ = _client({_hacs_url("v1"): (500, {}, {})})

        with pytest.raises(GitHubApiError):
            await client.get_min_ha_version("owner/repo", "v1")

    async def test_given_bad_token__when_read__then_auth_error(self):
        """
        Given: 토큰이 유효하지 않다(401)
        When:  최소 HA 버전을 읽는다
        Then:  재인증이 필요하다는 오류를 낸다
        """
        client, _ = _client({_hacs_url("v1"): (401, {}, {})})

        with pytest.raises(GitHubAuthError):
            await client.get_min_ha_version("owner/repo", "v1")


# ── 버전 비교 ─────────────────────────────────────────────────────────

class TestHaCompatibility:

    @pytest.mark.parametrize(
        "current, minimum, expected",
        [
            ("2026.11.5", "2026.12.0", False),   # 경계 바로 아래
            ("2026.12.0", "2026.12.0", True),    # 경계
            ("2026.12.1", "2026.12.0", True),    # 경계 바로 위
            ("2027.1.0", "2026.12.0", True),     # 해가 바뀐 경우
            ("2026.12.0b1", "2026.12.0", False),  # 베타는 정식판보다 낮다
            ("2026.11.5", None, True),           # 값 없음
        ],
    )
    def test_given_versions__when_compared__then_compatible_only_at_or_above(
        self, ha_at, current, minimum, expected
    ):
        """
        Given: 설치된 HA 버전과 최소 버전
        When:  설치할 수 있는지 판단한다
        Then:  설치된 HA가 최소 버전 이상일 때만 True (값이 없으면 True)
        """
        with ha_at(current):
            assert ha_version.is_ha_compatible(minimum) is expected

    @pytest.mark.parametrize("raw", ["2026.12.0", "2026.12", "2026.12.3"])
    def test_given_valid_text__when_parsed__then_kept(self, raw):
        """
        Given: 버전 형식의 문자열
        When:  최소 버전으로 해석한다
        Then:  그대로 쓴다
        """
        assert ha_version.parse_min_version(raw) == raw

    @pytest.mark.parametrize("raw", [None, "", "latest", 2026, ["2026.12.0"]])
    def test_given_invalid_value__when_parsed__then_none(self, raw):
        """
        Given: 비었거나 버전 형식이 아닌 값
        When:  최소 버전으로 해석한다
        Then:  None(제한 없음)으로 본다
        """
        assert ha_version.parse_min_version(raw) is None


# ── 코디네이터: 업데이트 표시 ─────────────────────────────────────────

def _installed_store():
    return make_store({("private_hacs", "main"): {"installed_version": "v1.0.0"}})


def _coord(hass, latest, min_version=None, *, side_effect=None, repos=None):
    github = AsyncMock()
    github.resolve_latest = AsyncMock(return_value=latest)
    github.resolve_branch_latest = AsyncMock(return_value=latest)
    github.get_min_ha_version = AsyncMock(return_value=min_version, side_effect=side_effect)
    coord = _make_coord(hass, repos or [make_repo_item()], github, _installed_store())
    return coord, github


class TestCoordinatorBlocksLowHa:

    async def test_given_low_ha__when_polled__then_update_hidden_and_marked(self, hass, ha_at):
        """
        Given: HA 2026.11.5, 최신 릴리즈 v2.0.0의 최소 HA 2026.12.0 (AC-6)
        When:  상태를 갱신한다
        Then:  업데이트가 없다고 보고, 막힌 이유(최소 버전)를 상태에 담는다
        """
        coord, github = _coord(hass, _release_latest("v2.0.0"), "2026.12.0")

        with ha_at("2026.11.5"):
            data = await coord._async_update_data()

        state = data[_KEY]
        assert state["has_update"] is False
        assert state["ha_blocked"] is True
        assert state["min_ha_version"] == "2026.12.0"
        github.get_min_ha_version.assert_awaited_once_with("Murianwind/private_hacs", "v2.0.0")

    async def test_given_latest_already_installed__when_polled__then_not_blocked(self, hass, ha_at):
        """
        Given: 최신 버전 v2.0.0이 이미 설치돼 있고 최소 HA가 설치된 HA보다 높다
        When:  상태를 갱신한다
        Then:  기다리는 업데이트가 없으므로 막힘으로 보지 않는다(수리 항목 없음)
        """
        github = AsyncMock()
        github.resolve_latest = AsyncMock(return_value=_release_latest("v2.0.0"))
        github.get_min_ha_version = AsyncMock(return_value="2026.12.0")
        store = make_store({("private_hacs", "main"): {"installed_version": "v2.0.0"}})
        coord = _make_coord(hass, [make_repo_item()], github, store)

        with ha_at("2026.11.5"):
            data = await coord._async_update_data()

        assert data[_KEY]["has_update"] is False
        assert data[_KEY]["ha_blocked"] is False
        assert data[_KEY]["min_ha_version"] == "2026.12.0"

    async def test_given_not_installed__when_polled__then_blocked(self, hass, ha_at):
        """
        Given: 설치하지 않은 저장소의 최신 버전이 더 새 HA를 요구한다
        When:  상태를 갱신한다
        Then:  설치를 막은 것으로 표시한다
        """
        github = AsyncMock()
        github.resolve_latest = AsyncMock(return_value=_release_latest("v2.0.0"))
        github.get_min_ha_version = AsyncMock(return_value="2026.12.0")
        coord = _make_coord(hass, [make_repo_item()], github, make_store())

        with ha_at("2026.11.5"):
            data = await coord._async_update_data()

        assert data[_KEY]["is_installed"] is False
        assert data[_KEY]["ha_blocked"] is True

    async def test_given_same_entry_key_other_repo__when_polled__then_read_again(self, hass, ha_at):
        """
        Given: 같은 component_id@branch를 다른 저장소로 다시 등록했고 태그 이름(v2.0.0)이 같다
        When:  다시 갱신한다
        Then:  새 저장소의 hacs.json을 읽는다
        """
        coord, github = _coord(hass, _release_latest("v2.0.0"), "2026.11.0")
        with ha_at("2026.12.0"):
            coord.data = await coord._async_update_data()
            coord.repos = [make_repo_item(repo="Other/repo")]
            await coord._async_update_data()

        assert [c.args[0] for c in github.get_min_ha_version.await_args_list] == [
            "Murianwind/private_hacs", "Other/repo",
        ]

    async def test_given_ha_at_minimum__when_polled__then_update_shown(self, hass, ha_at):
        """
        Given: HA 2026.12.0, 최소 HA 2026.12.0 (AC-7)
        When:  상태를 갱신한다
        Then:  지금처럼 업데이트가 있다고 보고 막지 않는다
        """
        coord, _ = _coord(hass, _release_latest("v2.0.0"), "2026.12.0")

        with ha_at("2026.12.0"):
            data = await coord._async_update_data()

        assert data[_KEY]["has_update"] is True
        assert data[_KEY]["ha_blocked"] is False

    async def test_given_ha_upgraded__when_polled_again__then_unblocked(self, hass, ha_at):
        """
        Given: HA 2026.11.5에서 막혀 있었다 (AC-9)
        When:  HA를 2026.12.1로 올린 뒤 다시 갱신한다
        Then:  업데이트가 뜨고, 같은 태그의 hacs.json은 다시 읽지 않는다
        """
        coord, github = _coord(hass, _release_latest("v2.0.0"), "2026.12.0")
        with ha_at("2026.11.5"):
            coord.data = await coord._async_update_data()

        with ha_at("2026.12.1"):
            data = await coord._async_update_data()

        assert data[_KEY]["has_update"] is True and data[_KEY]["ha_blocked"] is False
        assert github.get_min_ha_version.await_count == 1

    async def test_given_no_min_version__when_polled__then_not_blocked(self, hass, ha_at):
        """
        Given: 최신 릴리즈의 hacs.json에 최소 버전이 없다 (AC-10)
        When:  상태를 갱신한다
        Then:  지금처럼 업데이트가 뜬다
        """
        coord, _ = _coord(hass, _release_latest("v2.0.0"), None)

        with ha_at("2020.1.0"):
            data = await coord._async_update_data()

        assert data[_KEY]["has_update"] is True
        assert data[_KEY]["ha_blocked"] is False
        assert data[_KEY]["min_ha_version"] is None

    async def test_given_invalid_min_version__when_polled__then_not_blocked(self, hass, ha_at):
        """
        Given: hacs.json의 homeassistant 값이 버전 형식이 아니다 (AC-10)
        When:  상태를 갱신한다
        Then:  막지 않는다
        """
        coord, _ = _coord(hass, _release_latest("v2.0.0"), "latest")

        with ha_at("2026.11.5"):
            data = await coord._async_update_data()

        assert data[_KEY]["ha_blocked"] is False
        assert data[_KEY]["min_ha_version"] is None

    async def test_given_read_fails_first_time__when_polled__then_not_blocked_and_retried(
        self, hass, ha_at
    ):
        """
        Given: 처음 읽을 때 GitHub 일시 오류가 난다 (AC-10)
        When:  상태를 갱신하고, 다음 갱신에서는 읽힌다
        Then:  처음에는 막지 않고, 다음 갱신에서 다시 읽어 막는다
        """
        coord, github = _coord(
            hass, _release_latest("v2.0.0"),
            side_effect=[GitHubApiError("503"), "2026.12.0"],
        )

        with ha_at("2026.11.5"):
            first = await coord._async_update_data()
            coord.data = first
            second = await coord._async_update_data()

        assert first[_KEY]["ha_blocked"] is False
        assert second[_KEY]["ha_blocked"] is True
        assert github.get_min_ha_version.await_count == 2

    async def test_given_value_read_before__when_read_fails_later__then_previous_kept(
        self, hass, ha_at
    ):
        """
        Given: 같은 태그의 최소 버전을 이전에 읽었다 (AC-10)
        When:  다음 갱신들을 한다
        Then:  다시 조회하지 않고 이전 값으로 계속 막는다
        """
        coord, github = _coord(
            hass, _release_latest("v2.0.0"),
            side_effect=["2026.12.0", GitHubApiError("503")],
        )

        with ha_at("2026.11.5"):
            coord.data = await coord._async_update_data()
            data = await coord._async_update_data()

        assert data[_KEY]["ha_blocked"] is True
        assert github.get_min_ha_version.await_count == 1

    async def test_given_new_release__when_polled__then_new_tag_read(self, hass, ha_at):
        """
        Given: v2.0.0의 최소 버전을 읽은 뒤 v2.1.0이 나왔다
        When:  다시 갱신한다
        Then:  새 태그의 hacs.json을 읽는다
        """
        coord, github = _coord(hass, _release_latest("v2.0.0"), "2026.11.0")
        with ha_at("2026.12.0"):
            coord.data = await coord._async_update_data()
            github.resolve_latest.return_value = _release_latest("v2.1.0")
            await coord._async_update_data()

        assert [c.args[1] for c in github.get_min_ha_version.await_args_list] == ["v2.0.0", "v2.1.0"]

    async def test_given_commit_mode__when_polled__then_head_commit_read(self, hass, ha_at):
        """
        Given: 커밋 추적 저장소, 최신 커밋 abc123abc123
        When:  상태를 갱신한다
        Then:  그 커밋의 hacs.json을 읽는다(브랜치 이름이 아니라 커밋)
        """
        coord, github = _coord(
            hass, _commit_latest("abc123abc123"), None,
            repos=[make_repo_item(update_mode="commit")],
        )

        with ha_at("2026.12.0"):
            await coord._async_update_data()

        github.get_min_ha_version.assert_awaited_once_with("Murianwind/private_hacs", "abc123abc123")

    async def test_given_inactive_branch__when_polled__then_not_read(self, hass, ha_at):
        """
        Given: 비활성 브랜치
        When:  상태를 갱신한다
        Then:  hacs.json을 읽지 않는다(업데이트를 띄우지 않는 브랜치)
        """
        coord, github = _coord(
            hass, _release_latest("v2.0.0"), "2030.1.0",
            repos=[make_repo_item(active=False)],
        )

        with ha_at("2026.12.0"):
            data = await coord._async_update_data()

        github.get_min_ha_version.assert_not_awaited()
        assert data[_KEY]["ha_blocked"] is False


# ── 설치 거부 ─────────────────────────────────────────────────────────

def _install_setup(min_version=None, blocked=False, ref_min=None, ref_error=None, latest=None):
    hass, entry, github = _make_install_setup(
        [make_repo_item()], make_store(), latest or _latest_release("v2.0.0")
    )
    repo_data = hass.data[DOMAIN]["test_entry_id"]["coordinator"].data[_KEY]
    repo_data["min_ha_version"] = min_version
    repo_data["ha_blocked"] = blocked
    github.get_min_ha_version = AsyncMock(return_value=ref_min, side_effect=ref_error)
    return hass, github


class TestInstallRefusedOnLowHa:

    async def test_given_latest_needs_newer_ha__when_installed__then_refused(self, ha_at):
        """
        Given: 최신 버전 v2.0.0의 최소 HA 2026.12.0, 설치된 HA 2026.11.5 (AC-8)
        When:  최신 버전을 설치한다(패널 버튼·update.install)
        Then:  설치할 태그의 hacs.json을 다시 읽고, 파일을 바꾸지 않고 HA를 먼저 올리라는 오류가 난다
        """
        hass, github = _install_setup("2026.12.0", blocked=True, ref_min="2026.12.0")

        with ha_at("2026.11.5"), pytest.raises(HomeAssistantError) as err:
            await _do_install(hass, "private_hacs", "main")

        assert "2026.12.0" in str(err.value) and "2026.11.5" in str(err.value)
        github.get_min_ha_version.assert_awaited_once_with("Murianwind/private_hacs", "v2.0.0")
        github.download_and_install.assert_not_called()

    async def test_given_commit_mode_head_moved__when_installed__then_head_checked_and_refused(self, ha_at):
        """
        Given: 커밋 추적 저장소. 폴링 때는 최소 버전이 없었지만, 그 뒤 브랜치에 최소 HA 2026.12.0 커밋이 올라왔다
        When:  설치한다(다운로드는 브랜치의 지금 HEAD)
        Then:  설치할 브랜치의 hacs.json을 다시 읽어 거부한다
        """
        hass, github = _install_setup(None, ref_min="2026.12.0", latest=_commit_latest("abc123abc123"))

        with ha_at("2026.11.5"), pytest.raises(HomeAssistantError, match="2026.12.0"):
            await _do_install(hass, "private_hacs", "main")

        github.get_min_ha_version.assert_awaited_once_with("Murianwind/private_hacs", "main")
        github.download_and_install.assert_not_called()

    async def test_given_latest_read_fails__when_installed__then_polled_value_used(self, ha_at):
        """
        Given: 폴링 때 최신 버전의 최소 HA 2026.12.0을 읽어 두었고, 설치 때는 읽지 못한다 (AC-10)
        When:  최신 버전을 설치한다
        Then:  폴링 때 읽은 값으로 거부한다
        """
        hass, github = _install_setup("2026.12.0", blocked=True, ref_error=GitHubApiError("503"))

        with ha_at("2026.11.5"), pytest.raises(HomeAssistantError, match="2026.12.0"):
            await _do_install(hass, "private_hacs", "main")

        github.download_and_install.assert_not_called()

    async def test_given_latest_tag_picked_and_read_fails__when_installed__then_polled_value_used(self, ha_at):
        """
        Given: 폴링 때 최신 v2.0.0의 최소 HA 2026.12.0을 읽어 두었고, 설치 때는 읽지 못한다
        When:  버전 선택 창에서 최신 태그 v2.0.0을 골라 설치한다
        Then:  최신 버전과 같으므로 폴링 때 읽은 값으로 거부한다
        """
        hass, github = _install_setup("2026.12.0", blocked=True, ref_error=GitHubApiError("503"))

        with ha_at("2026.11.5"), pytest.raises(HomeAssistantError, match="2026.12.0"):
            await _do_install(hass, "private_hacs", "main", ref="v2.0.0")

        github.download_and_install.assert_not_called()

    async def test_given_specific_version_needs_newer_ha__when_installed__then_refused(self, ha_at):
        """
        Given: 고른 버전 v1.5.0의 최소 HA 2026.12.0, 설치된 HA 2026.11.5 (AC-8)
        When:  그 버전을 골라 설치한다
        Then:  그 태그의 hacs.json을 읽고 설치를 거부한다
        """
        hass, github = _install_setup(None, ref_min="2026.12.0")

        with ha_at("2026.11.5"), pytest.raises(HomeAssistantError, match="2026.12.0"):
            await _do_install(hass, "private_hacs", "main", ref="v1.5.0")

        github.get_min_ha_version.assert_awaited_once_with("Murianwind/private_hacs", "v1.5.0")
        github.download_and_install.assert_not_called()

    async def test_given_specific_version_compatible__when_installed__then_installed(self, ha_at):
        """
        Given: 고른 버전의 최소 HA가 설치된 HA 이하다
        When:  그 버전을 설치한다
        Then:  설치한다
        """
        hass, github = _install_setup(None, ref_min="2026.11.0")

        with ha_at("2026.11.5"), patch(
            "custom_components.private_hacs.panel.async_ensure_frontend_assets", AsyncMock()
        ):
            await _do_install(hass, "private_hacs", "main", ref="v1.5.0")

        github.download_and_install.assert_called_once()

    async def test_given_specific_version_read_fails__when_installed__then_installed(self, ha_at):
        """
        Given: 고른 버전의 hacs.json을 읽지 못하고, 최신 버전에는 제한이 있다 (AC-10)
        When:  최신이 아닌 그 버전을 설치한다
        Then:  최신 버전의 값은 쓰지 않고, 막지 않고 설치한다
        """
        hass, github = _install_setup("2026.12.0", blocked=True, ref_error=GitHubApiError("503"))

        with ha_at("2026.11.5"), patch(
            "custom_components.private_hacs.panel.async_ensure_frontend_assets", AsyncMock()
        ):
            await _do_install(hass, "private_hacs", "main", ref="v1.5.0")

        github.download_and_install.assert_called_once()


# ── 수리(Repairs) 항목 ────────────────────────────────────────────────

def _state(entry_key=_KEY, *, blocked=True, installed=True, active=True, name="My Comp"):
    return {
        entry_key: {
            "entry_key": entry_key, "name": name, "active": active,
            "is_installed": installed, "ha_blocked": blocked,
            "min_ha_version": "2026.12.0" if blocked else None,
        }
    }


def _issues(hass) -> dict:
    return {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    }


class TestRepairIssues:

    async def test_given_installed_and_blocked__when_synced__then_issue_created(self, hass, ha_at):
        """
        Given: 설치된 저장소가 낮은 HA 때문에 막혔다 (AC-6)
        When:  수리 항목을 맞춘다
        Then:  이 저장소의 경고 항목 하나가 생기고 이름·버전을 담는다
        """
        with ha_at("2026.11.5"):
            ha_issues.async_sync_ha_issues(hass, _state())

        issues = _issues(hass)
        assert len(issues) == 1
        issue = next(iter(issues.values()))
        assert issue.severity == ir.IssueSeverity.WARNING
        assert issue.is_fixable is False
        assert issue.translation_key == "ha_version_too_low"
        assert issue.translation_placeholders == {
            "name": "My Comp", "min_version": "2026.12.0", "current_version": "2026.11.5",
        }

    async def test_given_issue__when_unblocked__then_issue_removed(self, hass, ha_at):
        """
        Given: 막힘 항목이 있다 (AC-9)
        When:  HA를 올려 막힘이 풀린 상태로 맞춘다
        Then:  항목이 사라진다
        """
        with ha_at("2026.11.5"):
            ha_issues.async_sync_ha_issues(hass, _state())
        ha_issues.async_sync_ha_issues(hass, _state(blocked=False))

        assert _issues(hass) == {}

    async def test_given_issue__when_repo_removed__then_issue_removed(self, hass, ha_at):
        """
        Given: 막힘 항목이 있다
        When:  그 저장소가 목록에서 빠진 상태로 맞춘다
        Then:  항목이 사라진다
        """
        with ha_at("2026.11.5"):
            ha_issues.async_sync_ha_issues(hass, _state())
        ha_issues.async_sync_ha_issues(hass, {})

        assert _issues(hass) == {}

    @pytest.mark.parametrize("kw", [{"installed": False}, {"active": False}], ids=["not-installed", "inactive"])
    async def test_given_not_installed_or_inactive__when_synced__then_no_issue(self, hass, kw):
        """
        Given: 막혔지만 설치하지 않았거나 비활성인 브랜치
        When:  수리 항목을 맞춘다
        Then:  항목을 만들지 않는다(기다리는 업데이트가 없다)
        """
        ha_issues.async_sync_ha_issues(hass, _state(**kw))

        assert _issues(hass) == {}

    async def test_given_issues__when_cleared__then_all_removed(self, hass, ha_at):
        """
        Given: 막힘 항목이 두 개 있다
        When:  통합을 내릴 때 모두 지운다
        Then:  이 통합의 항목만 모두 사라진다
        """
        other = make_entry_key("other", "dev")
        with ha_at("2026.11.5"):
            ha_issues.async_sync_ha_issues(hass, {**_state(), **_state(other)})
        ir.async_create_issue(hass, "other_domain", "x", is_fixable=False,
                              severity=ir.IssueSeverity.WARNING, translation_key="x")

        ha_issues.async_clear_ha_issues(hass)

        assert _issues(hass) == {}
        assert ("other_domain", "x") in ir.async_get(hass).issues

    def test_issue_text_exists_in_strings_and_korean(self):
        """
        Given: 수리 항목 번역 키 ha_version_too_low
        When:  strings.json과 한국어 번역을 읽는다
        Then:  제목과 설명이 있고, 설명에 이름·최소 버전·현재 버전 자리표시자가 있다
        """
        from pathlib import Path
        base = Path(__file__).parent.parent / "custom_components" / "private_hacs"
        for path in (base / "strings.json", base / "translations" / "ko.json"):
            issue = json.loads(path.read_text(encoding="utf-8"))["issues"]["ha_version_too_low"]
            assert issue["title"]
            for placeholder in ("{name}", "{min_version}", "{current_version}"):
                assert placeholder in issue["description"], (path.name, placeholder)


# ── 업데이트 엔티티 속성 ──────────────────────────────────────────────

class TestEntityExposesBlock:

    def test_given_blocked_state__when_attributes_read__then_min_version_and_flag_exposed(self, hass):
        """
        Given: 낮은 HA 때문에 막힌 저장소 상태
        When:  업데이트 엔티티 속성을 읽는다
        Then:  패널이 쓸 최소 버전과 막힘 여부가 있다
        """
        from test_update import _make_entity
        repo = make_repo_item()
        entity = _make_entity(hass, repo, {_KEY: {
            "latest": _release_latest("v2.0.0"), "installed_version": "v1.0.0",
            "has_update": False, "active": True, "is_installed": True,
            "min_ha_version": "2026.12.0", "ha_blocked": True,
        }})

        attrs = entity.extra_state_attributes

        assert attrs["min_ha_version"] == "2026.12.0"
        assert attrs["ha_blocked"] is True
        assert entity.latest_version == entity.installed_version   # 업데이트 알림 없음

    def test_given_old_state_without_fields__when_attributes_read__then_not_blocked(self, hass):
        """
        Given: 새 필드가 없는 상태(이전 버전에서 만든 값)
        When:  속성을 읽는다
        Then:  막히지 않은 것으로 보인다
        """
        from test_update import _make_entity
        entity = _make_entity(hass, make_repo_item(), {_KEY: {"latest": _release_latest(), "active": True}})

        attrs = entity.extra_state_attributes

        assert attrs["min_ha_version"] is None
        assert attrs["ha_blocked"] is False
