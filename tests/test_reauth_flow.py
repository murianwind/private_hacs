"""
tests/test_reauth_flow.py
재인증 플로우 테스트 (이슈 #47) — Given/When/Then(BDD) 형식

GitHubAuthError(ConfigEntryAuthFailed)가 나면 HA가 재인증 플로우를 시작한다.
사용자는 새 토큰(필수)을 넣고, 토큰을 검증한 뒤 저장하고 entry를 다시 로드한다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.private_hacs.const import CONF_GITHUB_TOKEN, CONF_REPOS, DOMAIN

FLOW_MODULE = "custom_components.private_hacs.config_flow"
REPOS = [{"repo": "o/r", "component_id": "c", "branch": "main", "name": "C", "active": True}]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """custom_components/private_hacs를 HA가 찾을 수 있게 한다."""
    yield


@pytest.fixture
def setup_entry():
    """entry 로드/다시 로드는 실제 GitHub 호출 없이 성공한 것으로 둔다."""
    with patch("custom_components.private_hacs.async_setup_entry", return_value=True) as mock_setup, \
         patch("custom_components.private_hacs.async_unload_entry", return_value=True):
        yield mock_setup


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={CONF_GITHUB_TOKEN: "old", CONF_REPOS: REPOS},
    )
    entry.add_to_hass(hass)
    return entry


def _validator(valid: bool):
    client = MagicMock()
    client.validate_token = AsyncMock(return_value=valid)
    return patch(f"{FLOW_MODULE}.GitHubClient", return_value=client)


async def _start_reauth(hass, entry):
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )


class TestReauthFlow:

    async def test_given_auth_failed__when_reauth_starts__then_token_form_shown(self, hass, entry):
        """
        Given: 토큰 인증이 실패한 entry
        When:  재인증 플로우가 시작된다
        Then:  토큰 입력 폼(reauth_confirm)이 나온다
        """
        result = await _start_reauth(hass, entry)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

    async def test_given_reauth_form__when_valid_token_submitted__then_saved_and_reloaded(
        self, hass, entry, setup_entry
    ):
        """
        Given: 재인증 폼
        When:  유효한 새 토큰을 제출한다
        Then:  토큰만 바뀌고 저장소 목록은 유지되며, entry를 다시 로드하고 reauth_successful로 끝난다
        """
        result = await _start_reauth(hass, entry)

        with _validator(True):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: " new "}
            )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data == {CONF_GITHUB_TOKEN: "new", CONF_REPOS: REPOS}
        assert setup_entry.call_count == 1

    async def test_given_reauth_form__when_invalid_token_submitted__then_error_and_not_saved(
        self, hass, entry
    ):
        """
        Given: 재인증 폼
        When:  유효하지 않은 토큰을 제출한다
        Then:  invalid_token 오류로 폼을 다시 보여 주고 기존 토큰은 그대로다
        """
        result = await _start_reauth(hass, entry)

        with _validator(False):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "bad"}
            )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_GITHUB_TOKEN: "invalid_token"}
        assert entry.data[CONF_GITHUB_TOKEN] == "old"

    async def test_given_reauth_form__when_blank_token_submitted__then_token_required_error(
        self, hass, entry
    ):
        """
        Given: 재인증 폼
        When:  공백만 있는 토큰을 제출한다
        Then:  토큰은 필수이므로 token_required 오류를 내고, 검증 요청도 하지 않는다
        """
        result = await _start_reauth(hass, entry)

        with _validator(True) as client_cls:
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "   "}
            )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_GITHUB_TOKEN: "token_required"}
        client_cls.assert_not_called()
        assert entry.data[CONF_GITHUB_TOKEN] == "old"
