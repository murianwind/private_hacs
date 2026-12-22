"""Config flow for Private HACS."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_GITHUB_TOKEN, CONF_REMOVE_TOKEN, CONF_REPOS, DOMAIN
from .github import GitHubApiError, GitHubClient

_LOGGER = logging.getLogger(__name__)


async def _async_validate_token(hass: HomeAssistant, token: str) -> dict[str, str]:
    """토큰을 검증해 폼 오류를 돌려준다 (문제가 없으면 빈 dict).

    토큰이 틀렸으면 invalid_token, GitHub에 닿지 못했거나 GitHub가
    정상 응답을 주지 못했으면 cannot_connect다.
    """
    client = GitHubClient(token=token, session=async_get_clientsession(hass))
    try:
        valid = await client.validate_token()
    except (aiohttp.ClientError, TimeoutError, GitHubApiError) as err:
        _LOGGER.warning("Could not reach GitHub to validate the token: %s", err)
        return {"base": "cannot_connect"}
    return {} if valid else {CONF_GITHUB_TOKEN: "invalid_token"}


class PrivateHacsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input.get(CONF_GITHUB_TOKEN, "").strip()

            if token:
                errors = await _async_validate_token(self.hass, token)

            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Private Marketplace",
                    data={
                        CONF_GITHUB_TOKEN: token or None,
                        CONF_REPOS: [],
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Optional(CONF_GITHUB_TOKEN, default=""): str}
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> config_entries.FlowResult:
        """토큰 인증이 실패하면(GitHubAuthError) HA가 여기서 재인증을 시작한다."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """새 토큰(필수)을 검증해 저장하고 entry를 다시 로드한다."""
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input.get(CONF_GITHUB_TOKEN, "").strip()

            if not token:
                errors[CONF_GITHUB_TOKEN] = "token_required"
            else:
                errors = await _async_validate_token(self.hass, token)

            if not errors:
                # 오래된 HA에서도 동작하도록 _get_reauth_entry/data_updates 대신
                # context의 entry_id와 data 전체 교체를 쓴다.
                entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
                if entry is None:
                    return self.async_abort(reason="reauth_entry_missing")
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_GITHUB_TOKEN: token},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_GITHUB_TOKEN): str}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return PrivateHacsOptionsFlow(config_entry)


class PrivateHacsOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """GitHub 토큰을 바꾸거나 지웁니다.

        저장된 토큰은 폼으로 내려보내지 않는다(기본값 빈칸, password 입력). 그래서
        빈칸으로 저장하면 기존 토큰을 그대로 두고, 토큰을 지우려면 '토큰 삭제'를
        선택한다. 새 토큰을 입력하면 '토큰 삭제' 선택과 관계없이 새 토큰을 저장한다.
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input.get(CONF_GITHUB_TOKEN, "").strip()
            remove = bool(user_input.get(CONF_REMOVE_TOKEN, False))

            if token:
                errors = await _async_validate_token(self.hass, token)

            if not errors:
                # 폼을 연 뒤 entry가 바뀌었을 수 있으므로 저장 직전 값과 비교한다.
                old_token = self._entry.data.get(CONF_GITHUB_TOKEN) or None
                if token:
                    new_token = token
                elif remove:
                    new_token = None
                else:
                    new_token = old_token
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={**self._entry.data, CONF_GITHUB_TOKEN: new_token},
                )
                # GitHubClient는 setup 시점의 토큰을 쓰므로 토큰이 바뀐 경우에만
                # entry를 다시 로드한다 (저장소 변경 때는 다시 로드하지 않음).
                if new_token != old_token:
                    self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
                return self.async_create_entry(title="", data={})

        fields: dict[Any, Any] = {
            vol.Optional(CONF_GITHUB_TOKEN, default=""): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
        if self._entry.data.get(CONF_GITHUB_TOKEN):
            fields[vol.Optional(CONF_REMOVE_TOKEN, default=False)] = BooleanSelector()

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
            errors=errors,
        )
