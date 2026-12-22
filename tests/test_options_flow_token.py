"""
tests/test_options_flow_token.py
옵션 플로우 토큰 변경 반영 테스트 (이슈 #46) — Given/When/Then(BDD) 형식

GitHubClient는 setup 시점의 토큰으로 만들어지므로, 토큰이 바뀌면 config entry를
다시 로드해야 새 토큰이 쓰인다. 토큰이 그대로면 다시 로드하지 않는다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.private_hacs.config_flow import PrivateHacsOptionsFlow
from custom_components.private_hacs.const import CONF_GITHUB_TOKEN, CONF_REMOVE_TOKEN, CONF_REPOS

FLOW_MODULE = "custom_components.private_hacs.config_flow"


def _make_flow(current_token: str | None):
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    entry.data = {CONF_GITHUB_TOKEN: current_token, CONF_REPOS: []}

    flow = PrivateHacsOptionsFlow(entry)
    flow.hass = MagicMock()
    return flow, entry


async def _submit(flow, token: str, valid: bool = True, remove: bool | None = None):
    client = MagicMock()
    client.validate_token = AsyncMock(return_value=valid)
    user_input = {CONF_GITHUB_TOKEN: token}
    if remove is not None:
        user_input[CONF_REMOVE_TOKEN] = remove
    with patch(f"{FLOW_MODULE}.async_get_clientsession"), \
         patch(f"{FLOW_MODULE}.GitHubClient", return_value=client):
        return await flow.async_step_init(user_input)


class TestOptionsFlowTokenReload:

    async def test_given_old_token__when_new_token_saved__then_entry_reloaded(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  옵션 플로우에서 유효한 'new' 토큰을 저장한다
        Then:  entry에 새 토큰이 저장되고, entry를 다시 로드하도록 예약한다
        """
        flow, entry = _make_flow("old")

        result = await _submit(flow, "new")

        assert result["type"] == "create_entry"
        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_GITHUB_TOKEN: "new", CONF_REPOS: []}
        )
        flow.hass.config_entries.async_schedule_reload.assert_called_once_with("test_entry_id")

    async def test_given_old_token__when_same_token_saved__then_entry_not_reloaded(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  옵션 플로우에서 같은 토큰을 다시 저장한다
        Then:  entry를 다시 로드하지 않는다
        """
        flow, _entry = _make_flow("old")

        result = await _submit(flow, " old ")

        assert result["type"] == "create_entry"
        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_token__when_remove_token_checked__then_cleared_and_reloaded(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  옵션 플로우에서 토큰 칸을 비우고 '토큰 삭제'를 선택한다 (공개 저장소만 사용)
        Then:  토큰이 None으로 저장되고 entry를 다시 로드한다
        """
        flow, entry = _make_flow("old")

        await _submit(flow, "", remove=True)

        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_GITHUB_TOKEN: None, CONF_REPOS: []}
        )
        flow.hass.config_entries.async_schedule_reload.assert_called_once_with("test_entry_id")

    async def test_given_no_token__when_still_empty__then_entry_not_reloaded(self):
        """
        Given: 토큰 없이(None) 설정된 entry
        When:  옵션 플로우에서 빈 토큰으로 저장한다
        Then:  None과 빈 값은 같은 상태로 보고 다시 로드하지 않는다
        """
        flow, _entry = _make_flow(None)

        await _submit(flow, "")

        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_old_token__when_invalid_token_submitted__then_nothing_saved(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  유효하지 않은 토큰을 제출한다
        Then:  오류 폼을 다시 보여 주고, 저장하거나 다시 로드하지 않는다
        """
        flow, _entry = _make_flow("old")

        result = await _submit(flow, "bad", valid=False)

        assert result["type"] == "form"
        assert result["errors"] == {CONF_GITHUB_TOKEN: "invalid_token"}
        flow.hass.config_entries.async_update_entry.assert_not_called()
        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_token__when_blank_spaces_submitted__then_existing_token_kept(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  공백만 있는 토큰을 저장한다 ('토큰 삭제'는 선택하지 않음)
        Then:  빈 값으로 보아 기존 토큰을 그대로 두고 다시 로드하지 않는다
        """
        flow, entry = _make_flow("old")

        await _submit(flow, "   ")

        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_GITHUB_TOKEN: "old", CONF_REPOS: []}
        )
        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_token__when_empty_submitted__then_existing_token_kept(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  토큰 칸을 비운 채 저장한다 (기본값이 빈칸이라 그대로 저장한 경우)
        Then:  기존 토큰을 그대로 두고 다시 로드하지 않는다
        """
        flow, entry = _make_flow("old")

        await _submit(flow, "", remove=False)

        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_GITHUB_TOKEN: "old", CONF_REPOS: []}
        )
        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_token__when_new_token_and_remove_both_set__then_new_token_saved(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  새 토큰을 입력하고 '토큰 삭제'도 선택한다
        Then:  입력한 새 토큰을 저장한다 (입력값이 우선)
        """
        flow, entry = _make_flow("old")

        await _submit(flow, "new", remove=True)

        flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={CONF_GITHUB_TOKEN: "new", CONF_REPOS: []}
        )

    async def test_given_no_token__when_new_token_saved__then_entry_reloaded(self):
        """
        Given: 토큰 없이(None) 설정된 entry
        When:  유효한 'new' 토큰을 저장한다
        Then:  entry를 다시 로드한다
        """
        flow, _entry = _make_flow(None)

        await _submit(flow, "new")

        flow.hass.config_entries.async_schedule_reload.assert_called_once_with("test_entry_id")

    async def test_given_entry_changed_after_form_opened__when_saved__then_compared_with_latest_token(self):
        """
        Given: 폼을 연 뒤 다른 곳에서 토큰이 'new'로 바뀌었다
        When:  폼에서 'new'를 저장한다
        Then:  저장 직전 값과 같으므로 다시 로드하지 않는다
        """
        flow, entry = _make_flow("old")
        await flow.async_step_init(None)
        entry.data = {CONF_GITHUB_TOKEN: "new", CONF_REPOS: []}

        await _submit(flow, "new")

        flow.hass.config_entries.async_schedule_reload.assert_not_called()

    async def test_given_options__when_form_first_opened__then_nothing_saved(self):
        """
        Given: 'old' 토큰으로 설정된 entry
        When:  옵션 폼을 처음 연다 (user_input 없음)
        Then:  폼만 보여 주고 저장하거나 다시 로드하지 않는다
        """
        flow, _entry = _make_flow("old")

        result = await flow.async_step_init(None)

        assert result["type"] == "form"
        flow.hass.config_entries.async_update_entry.assert_not_called()
        flow.hass.config_entries.async_schedule_reload.assert_not_called()


class TestOptionsFormDoesNotExposeToken:

    async def test_given_saved_token__when_form_opened__then_token_not_sent_as_default(self):
        """
        Given: 'secret' 토큰으로 설정된 entry
        When:  옵션 폼을 연다
        Then:  폼 스키마 어디에도 저장된 토큰이 기본값·추천값으로 들어가지 않는다
        """
        flow, _entry = _make_flow("secret")

        result = await flow.async_step_init(None)

        for key in result["data_schema"].schema:
            assert getattr(key, "default", lambda: None)() != "secret"
            assert (getattr(key, "description", None) or {}).get("suggested_value") != "secret"

    async def test_given_saved_token__when_form_opened__then_token_field_is_password(self):
        """
        Given: 토큰이 설정된 entry
        When:  옵션 폼을 연다
        Then:  토큰 칸은 password 입력이고, '토큰 삭제' 선택지가 함께 보인다
        """
        flow, _entry = _make_flow("secret")

        result = await flow.async_step_init(None)

        fields = {str(k): v for k, v in result["data_schema"].schema.items()}
        assert fields[CONF_GITHUB_TOKEN].config["type"] == "password"
        assert CONF_REMOVE_TOKEN in fields

    async def test_given_no_token__when_form_opened__then_remove_option_hidden(self):
        """
        Given: 토큰 없이 설정된 entry
        When:  옵션 폼을 연다
        Then:  지울 토큰이 없으므로 '토큰 삭제' 선택지는 보이지 않는다
        """
        flow, _entry = _make_flow(None)

        result = await flow.async_step_init(None)

        fields = {str(k) for k in result["data_schema"].schema}
        assert CONF_REMOVE_TOKEN not in fields
