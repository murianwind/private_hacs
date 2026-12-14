"""
tests/test_token_validation_errors.py
토큰 검증 중 GitHub 쪽 문제 구분 테스트 — Given/When/Then(BDD) 형식

GitHub가 401을 주면 토큰이 유효하지 않은 것이다. 서버 오류(5xx)나
호출 한도 초과(403)는 토큰 문제가 아니므로 "연결할 수 없음"으로 보여 준다.
처음 설정, 옵션, 재인증 화면이 같은 규칙을 따른다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.private_hacs.const import CONF_GITHUB_TOKEN, CONF_REPOS, DOMAIN
from custom_components.private_hacs.github import GitHubApiError, GitHubClient

FLOW_MODULE = "custom_components.private_hacs.config_flow"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """custom_components/private_hacs를 HA가 찾을 수 있게 한다."""
    yield


@pytest.fixture
def setup_entry():
    """entry 로드는 실제 GitHub 호출 없이 성공한 것으로 둔다."""
    with patch("custom_components.private_hacs.async_setup_entry", return_value=True), \
         patch("custom_components.private_hacs.async_unload_entry", return_value=True):
        yield


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DOMAIN, data={CONF_GITHUB_TOKEN: "old", CONF_REPOS: []}
    )
    entry.add_to_hass(hass)
    return entry


def _github_unavailable():
    client = MagicMock()
    client.validate_token = AsyncMock(side_effect=GitHubApiError("HTTP 503"))
    return patch(f"{FLOW_MODULE}.GitHubClient", return_value=client)


def _client_returning(status: int) -> GitHubClient:
    resp = MagicMock()
    resp.status = status
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=resp)
    ctx.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.get = MagicMock(return_value=ctx)
    return GitHubClient(token="tok", session=session)


class TestValidateToken:

    @pytest.mark.parametrize("status", [403, 500, 502, 503])
    async def test_given_github_not_answering_normally__when_validate__then_api_error(self, status):
        """
        Given: GitHub가 호출 한도 초과(403)나 서버 오류(5xx)를 준다
        When:  토큰을 검증한다
        Then:  토큰이 틀렸다고 하지 않고 GitHubApiError를 낸다
        """
        with pytest.raises(GitHubApiError):
            await _client_returning(status).validate_token()

    async def test_given_unauthorized__when_validate__then_false(self):
        """
        Given: GitHub가 401을 준다
        When:  토큰을 검증한다
        Then:  False (토큰이 유효하지 않음)
        """
        assert await _client_returning(401).validate_token() is False


class TestFlowsShowCannotConnect:

    async def test_given_github_unavailable__when_user_step_submits_token__then_cannot_connect(
        self, hass
    ):
        """
        Given: 처음 설정 화면, GitHub 서버 오류
        When:  토큰을 제출한다
        Then:  cannot_connect 오류로 폼을 다시 보여 주고 entry를 만들지 않는다
        """
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        with _github_unavailable():
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "new"}
            )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        assert hass.config_entries.async_entries(DOMAIN) == []

    async def test_given_github_unavailable__when_options_submit_token__then_cannot_connect(
        self, hass, entry, setup_entry
    ):
        """
        Given: 옵션 화면, GitHub 서버 오류
        When:  새 토큰을 제출한다
        Then:  cannot_connect 오류로 폼을 다시 보여 주고 토큰은 그대로다
        """
        result = await hass.config_entries.options.async_init(entry.entry_id)
        with _github_unavailable():
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "new"}
            )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        assert entry.data[CONF_GITHUB_TOKEN] == "old"

    async def test_given_github_unavailable__when_reauth_submits_token__then_cannot_connect(
        self, hass, entry
    ):
        """
        Given: 재인증 화면, GitHub 서버 오류
        When:  새 토큰을 제출한다
        Then:  cannot_connect 오류로 폼을 다시 보여 주고 토큰은 그대로다
        """
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
            data=entry.data,
        )
        with _github_unavailable():
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "new"}
            )

        assert result["errors"] == {"base": "cannot_connect"}
        assert entry.data[CONF_GITHUB_TOKEN] == "old"
