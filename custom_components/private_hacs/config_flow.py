"""Config flow for Private HACS."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_GITHUB_TOKEN, CONF_REPOS, DOMAIN
from .github import GitHubClient

_LOGGER = logging.getLogger(__name__)


class PrivateHacsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input.get(CONF_GITHUB_TOKEN, "").strip()

            if token:
                session = async_get_clientsession(self.hass)
                client = GitHubClient(token=token, session=session)
                if not await client.validate_token():
                    errors[CONF_GITHUB_TOKEN] = "invalid_token"

            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Private HACS",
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
        errors: dict[str, str] = {}
        current_token = self._entry.data.get(CONF_GITHUB_TOKEN) or ""

        if user_input is not None:
            token = user_input.get(CONF_GITHUB_TOKEN, "").strip()

            if token:
                session = async_get_clientsession(self.hass)
                client = GitHubClient(token=token, session=session)
                if not await client.validate_token():
                    errors[CONF_GITHUB_TOKEN] = "invalid_token"

            if not errors:
                new_token = token or None
                # 폼을 연 뒤 entry가 바뀌었을 수 있으므로 저장 직전 값과 비교한다.
                old_token = self._entry.data.get(CONF_GITHUB_TOKEN) or None
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={**self._entry.data, CONF_GITHUB_TOKEN: new_token},
                )
                # GitHubClient는 setup 시점의 토큰을 쓰므로 토큰이 바뀐 경우에만
                # entry를 다시 로드한다 (저장소 변경 때는 다시 로드하지 않음).
                if new_token != old_token:
                    self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
                return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Optional(CONF_GITHUB_TOKEN, default=current_token): str}
            ),
            errors=errors,
        )
