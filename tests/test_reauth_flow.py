"""
tests/test_reauth_flow.py
재인증 플로우 테스트 (이슈 #47) — Given/When/Then(BDD) 형식

GitHubAuthError(ConfigEntryAuthFailed)가 나면 HA가 재인증 플로우를 시작한다.
사용자는 새 토큰(필수)을 넣고, 토큰을 검증한 뒤 저장하고 entry를 다시 로드한다.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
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
         patch("custom_components.private_hacs.async_unload_entry", return_value=True) as mock_unload:
        yield mock_setup, mock_unload


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={CONF_GITHUB_TOKEN: "old", CONF_REPOS: REPOS},
    )
    entry.add_to_hass(hass)
    return entry


def _validator(valid: bool = True, error: Exception | None = None):
    client = MagicMock()
    client.validate_token = AsyncMock(return_value=valid, side_effect=error)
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
        await hass.config_entries.async_setup(entry.entry_id)
        mock_setup, _ = setup_entry
        mock_setup.reset_mock()
        result = await _start_reauth(hass, entry)

        with _validator(True):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: " new "}
            )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data == {CONF_GITHUB_TOKEN: "new", CONF_REPOS: REPOS}
        mock_setup, mock_unload = setup_entry
        assert mock_unload.call_count == 1
        assert mock_setup.call_count == 1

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

    async def test_given_reauth_form__when_validation_fails_to_connect__then_cannot_connect_error(
        self, hass, entry
    ):
        """
        Given: 재인증 폼
        When:  토큰 검증 요청이 네트워크 오류로 실패한다
        Then:  예외가 퍼지지 않고 cannot_connect 오류로 폼을 다시 보여 주며 토큰은 그대로다
        """
        result = await _start_reauth(hass, entry)

        with _validator(error=aiohttp.ClientError("boom")):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "new"}
            )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        assert entry.data[CONF_GITHUB_TOKEN] == "old"

    async def test_given_entry_without_token__when_reauth__then_token_still_required(self, hass):
        """
        Given: 토큰 없이(공개 저장소만) 설정된 entry
        When:  재인증 플로우가 시작되고 빈 토큰을 제출한다
        Then:  폼이 나오고, 재인증에서는 토큰이 필수이므로 token_required 오류를 낸다
        """
        entry = MockConfigEntry(
            domain=DOMAIN, unique_id=DOMAIN, data={CONF_GITHUB_TOKEN: None, CONF_REPOS: []}
        )
        entry.add_to_hass(hass)

        result = await _start_reauth(hass, entry)
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_GITHUB_TOKEN: ""}
        )

        assert result["errors"] == {CONF_GITHUB_TOKEN: "token_required"}

    async def test_given_entry_removed_during_reauth__when_token_submitted__then_aborts(
        self, hass, entry
    ):
        """
        Given: 재인증 폼이 떠 있는 동안 entry가 사라졌다
               (최신 HA는 entry 삭제 시 플로우를 함께 닫지만, 그렇지 않은
               버전에서는 제출 시점에 entry를 찾지 못할 수 있다)
        When:  유효한 토큰을 제출한다
        Then:  예외 없이 reauth_entry_missing 사유로 끝난다
        """
        result = await _start_reauth(hass, entry)

        with _validator(True), patch.object(
            hass.config_entries, "async_get_entry", return_value=None
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_GITHUB_TOKEN: "new"}
            )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_entry_missing"


class TestTranslations:

    def test_given_strings__when_compared_with_korean_translation__then_identical(self):
        """
        Given: strings.json과 translations/ko.json (기본 언어가 한국어)
        When:  두 파일 내용을 비교한다
        Then:  같다 (한쪽만 고쳐 어긋나는 것을 막는다)
        """
        base = Path(__file__).parent.parent / "custom_components" / "private_hacs"
        strings = json.loads((base / "strings.json").read_text(encoding="utf-8"))
        korean = json.loads((base / "translations" / "ko.json").read_text(encoding="utf-8"))

        assert strings == korean
