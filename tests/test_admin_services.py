"""서비스 관리자 권한 테스트 — Given/When/Then(BDD)

패널은 관리자 전용(require_admin=True)이므로, 패널 뒤의 서비스도 관리자만 호출할 수 있어야
한다. 관리자가 아닌 HA 사용자가 저장소를 추가·설치하거나 비공개 저장소의 README를 읽지
못하게 막는다. 사용자 정보가 없는 호출(자동화 등)은 그대로 허용된다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import Unauthorized

from custom_components.private_hacs.const import DOMAIN
from custom_components.private_hacs.services import async_register_services

# (서비스, 유효한 호출 데이터, 응답을 돌려주는 서비스인지, 가로챌 내부 함수)
CASES = [
    ("install", {"component_id": "my_comp", "branch": "main"}, False, "_do_install"),
    ("uninstall", {"component_id": "my_comp"}, False, "_do_uninstall"),
    ("refresh", {}, False, "_do_refresh"),
    ("add_repo", {"repo": "owner/repo", "name": "x", "component_id": "my_comp"}, False, "_do_add_repo"),
    ("remove_repo", {"component_id": "my_comp", "branch": "main"}, False, "_do_remove_repo"),
    ("toggle_branch", {"component_id": "my_comp", "branch": "main", "active": True}, False, "_do_toggle_branch"),
    ("set_update_mode", {"component_id": "my_comp", "branch": "main", "update_mode": "commit"}, False, "_do_set_update_mode"),
    ("change_branch", {"component_id": "my_comp", "branch": "main", "new_branch": "dev"}, False, "_do_change_branch"),
    ("get_repo_info", {"repo": "owner/repo"}, True, "_do_get_repo_info"),
    ("get_readme", {"repo": "owner/repo"}, True, "_do_get_readme"),
    ("get_releases", {"component_id": "my_comp", "branch": "main"}, True, "_do_get_releases"),
]


async def _call(hass, service, data, returns, user_id):
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True,
        context=Context(user_id=user_id),
        return_response=returns,
    )


@pytest.mark.parametrize("service, data, returns, target", CASES)
async def test_given_non_admin_user__when_call_service__then_unauthorized(
    hass, hass_read_only_user, service, data, returns, target
):
    """
    Given: 관리자가 아닌 HA 사용자
    When:  Private HACS 서비스를 호출한다
    Then:  Unauthorized로 거부되고 내부 처리는 실행되지 않는다
    """
    with patch(f"custom_components.private_hacs.services.{target}", AsyncMock(return_value={})) as inner:
        async_register_services(hass)
        with pytest.raises(Unauthorized):
            await _call(hass, service, data, returns, hass_read_only_user.id)
    inner.assert_not_called()


@pytest.mark.parametrize("service, data, returns, target", CASES)
async def test_given_admin_user__when_call_service__then_handled(
    hass, hass_admin_user, service, data, returns, target
):
    """
    Given: 관리자 HA 사용자
    When:  Private HACS 서비스를 호출한다
    Then:  내부 처리가 그대로 실행된다
    """
    with patch(f"custom_components.private_hacs.services.{target}", AsyncMock(return_value={})) as inner:
        async_register_services(hass)
        await _call(hass, service, data, returns, hass_admin_user.id)
    inner.assert_awaited_once()


async def test_given_no_user_context__when_call_service__then_handled(hass):
    """
    Given: 사용자 정보가 없는 호출(자동화 등)
    When:  refresh 서비스를 호출한다
    Then:  거부되지 않고 처리된다
    """
    with patch("custom_components.private_hacs.services._do_refresh", AsyncMock()) as inner:
        async_register_services(hass)
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    inner.assert_awaited_once()


class _Entity:
    """async_install만 쓰는 최소 대역 (hass와 _context만 있으면 된다)."""

    def __init__(self, hass, context):
        self.hass = hass
        self._context = context
        self._component_id = "my_comp"
        self._branch = "main"


@pytest.mark.parametrize("who, allowed", [("read_only", False), ("admin", True), ("none", True)])
async def test_given_user__when_update_entity_install__then_only_admin_or_automation_allowed(
    hass, hass_read_only_user, hass_admin_user, who, allowed
):
    """
    Given: 관리자가 아닌 사용자 / 관리자 / 사용자 정보 없는 호출(자동화)
    When:  update 엔티티의 설치(update.install → async_install)를 실행한다
    Then:  관리자가 아니면 Unauthorized이고 설치하지 않는다. 관리자와 자동화는 설치한다
    """
    from custom_components.private_hacs.update import PrivateHacsUpdateEntity

    user_id = {"read_only": hass_read_only_user.id, "admin": hass_admin_user.id, "none": None}[who]
    entity = _Entity(hass, Context(user_id=user_id))
    with patch("custom_components.private_hacs.services._do_install", AsyncMock()) as inner:
        if allowed:
            await PrivateHacsUpdateEntity.async_install(entity, None, False)
            inner.assert_awaited_once()
        else:
            with pytest.raises(Unauthorized):
                await PrivateHacsUpdateEntity.async_install(entity, None, False)
            inner.assert_not_called()
