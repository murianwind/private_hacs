"""낮은 HA 때문에 업데이트가 막힌 저장소를 설정 > 수리 항목으로 알립니다.

업데이트 알림을 숨기므로, 패널을 열지 않아도 HA를 먼저 올려야 한다는 걸 알 수 있게 한다.
항목은 코디네이터 상태에서 매번 다시 맞춘다(만들 것은 만들고, 풀린 것과 사라진 저장소는 지운다).
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .ha_version import current_ha_version

TRANSLATION_KEY = "ha_version_too_low"
_ISSUE_PREFIX = f"{TRANSLATION_KEY}_"


def _issue_id(entry_key: str) -> str:
    return f"{_ISSUE_PREFIX}{entry_key}"


def _our_issue_ids(hass: HomeAssistant) -> set[str]:
    return {
        issue_id
        for (domain, issue_id) in ir.async_get(hass).issues
        if domain == DOMAIN and issue_id.startswith(_ISSUE_PREFIX)
    }


@callback
def async_sync_ha_issues(hass: HomeAssistant, states: dict[str, dict] | None) -> None:
    """설치·활성 상태에서 막힌 저장소마다 경고 항목 하나를 두고, 나머지 항목은 지웁니다."""
    wanted: set[str] = set()
    for entry_key, state in (states or {}).items():
        if not (state.get("ha_blocked") and state.get("is_installed") and state.get("active", True)):
            continue
        issue_id = _issue_id(entry_key)
        wanted.add(issue_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=TRANSLATION_KEY,
            translation_placeholders={
                "name": str(state.get("name") or entry_key),
                "min_version": str(state.get("min_ha_version")),
                "current_version": current_ha_version(),
            },
        )
    for issue_id in _our_issue_ids(hass) - wanted:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_clear_ha_issues(hass: HomeAssistant) -> None:
    """이 통합이 만든 막힘 항목을 모두 지웁니다(통합을 내릴 때)."""
    for issue_id in _our_issue_ids(hass):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
