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
    ("get_readme_image", {"repo": "owner/repo", "path": "docs/a.png"}, True, "_do_get_readme_image"),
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
    Given: 관리자가 아닌 사용자 / 관리자 / 사용자 정보 없는 호출
    When:  update 엔티티의 async_install을 직접 실행한다 (HA의 update.install 서비스는 이 엔티티에
           INSTALL 기능이 없어 여기까지 오지 않는다. 이 확인은 2차 방어다)
    Then:  관리자가 아니면 Unauthorized이고 설치하지 않는다. 관리자와 사용자 정보 없는 호출은 설치한다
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


async def test_given_non_admin_with_control__when_update_install_service_called__then_not_installed(hass):
    """
    Given: update 통합에 등록된 private_hacs 업데이트 엔티티(업데이트 있음)와
           엔티티 제어 권한은 있지만 관리자가 아닌 사용자(system-users 그룹)
    When:  HA의 update.install 서비스를 그 사용자 컨텍스트로 호출한다 (HA가 엔티티를 찾는 실제 경로)
    Then:  거부되고 설치(_do_install)는 실행되지 않는다
           (이 엔티티는 INSTALL 기능을 내세우지 않아 HA가 먼저 거부하고, async_install의
           관리자 확인은 그 경로가 바뀌어도 막는 2차 방어다)
    """
    from conftest import make_repo_item
    from homeassistant.components.update import DATA_COMPONENT
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.setup import async_setup_component
    from pytest_homeassistant.common import MockUser
    from test_update import _make_entity

    from custom_components.private_hacs.coordinator import make_entry_key

    assert await async_setup_component(hass, "update", {})
    entity = _make_entity(hass, make_repo_item(component_id="my_comp"), {
        make_entry_key("my_comp", "main"): {
            "installed_version": "1.0.0", "has_update": True, "active": True, "is_installed": True,
            "latest": {"type": "release", "version": "v2.0.0"},
        },
    })
    await hass.data[DATA_COMPONENT].async_add_entities([entity])
    group = await hass.auth.async_get_group("system-users")
    user = MockUser(is_owner=False, groups=[group]).add_to_hass(hass)
    assert not user.is_admin

    with patch("custom_components.private_hacs.services._do_install", AsyncMock()) as inner:
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "update", "install", {"entity_id": entity.entity_id, "version": "v2.0.0"},
                blocking=True, context=Context(user_id=user.id),
            )
    inner.assert_not_called()
