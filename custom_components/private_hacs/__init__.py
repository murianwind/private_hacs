"""Private HACS — manage private GitHub repositories like HACS."""
from __future__ import annotations

import logging

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_GITHUB_TOKEN, CONF_REPOS, DOMAIN
from .coordinator import PrivateHacsCoordinator
from .github import GitHubClient
from .ha_issues import async_clear_ha_issues, async_sync_ha_issues
from .helpers import drop_invalid_branch_entries, normalize_repo_config
from .panel import async_remove_panel, async_setup_panel
from .services import async_register_services, async_unregister_services
from .store import RepositoryStore

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["update"]


def _cleanup_invalid_branches(hass: HomeAssistant, repos: list[dict]) -> list[dict]:
    """비정상 branch가 저장된 예전 항목을 걸러 낸 목록을 돌려준다.

    모든 서비스가 이런 branch를 거부하므로 서비스로는 지울 수 없다. 제거한 항목은
    경고 로그와 지속 알림으로 알린다. 설정 저장은 호출부가 정규화와 함께 한 번에 하고,
    엔티티 레지스트리 정리는 _async_cleanup_legacy_entities가 맡는다.
    (remove_repo와 같게 저장소(store) 데이터는 남긴다.)
    """
    kept, dropped = drop_invalid_branch_entries(repos)
    if not dropped:
        return repos

    lines = []
    for r in dropped:
        _LOGGER.warning(
            "Private HACS: 비정상 branch가 저장된 항목을 제거합니다: %s@%r (repo=%s)",
            r.get("component_id"), r.get("branch", "main"), r.get("repo"),
        )
        lines.append(
            f"- {r.get('component_id')} (repo: {r.get('repo')}, branch: {r.get('branch', 'main')!r})"
        )
    persistent_notification.async_create(
        hass,
        "저장된 branch 값이 올바르지 않은 항목을 Private Marketplace 설정에서 제거했습니다. "
        "필요하면 올바른 branch로 다시 등록해 주세요.\n" + "\n".join(lines),
        title="Private Marketplace",
        notification_id=f"{DOMAIN}_removed_invalid_branches",
    )
    return kept


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    token: str | None = entry.data.get(CONF_GITHUB_TOKEN)
    repos: list[dict] = entry.data.get(CONF_REPOS, [])

    # active 필드가 없는 기존 항목 정규화 + 비정상 branch 항목 정리를 한 번에 저장
    stored = entry.data.get(CONF_REPOS, [])
    repos = _cleanup_invalid_branches(hass, normalize_repo_config(repos))
    if repos != stored:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REPOS: repos}
        )
        _LOGGER.info("Private HACS: normalized/cleaned repo entries (%d remaining)", len(repos))

    session = async_get_clientsession(hass)
    github = GitHubClient(token=token, session=session)

    store = RepositoryStore(hass)
    await store.async_load()

    coordinator = PrivateHacsCoordinator(hass, repos, github, store)
    await coordinator.async_config_entry_first_refresh()

    # 낮은 HA 때문에 막힌 업데이트를 설정 > 수리 항목으로 알린다(갱신될 때마다 다시 맞춘다)
    async_sync_ha_issues(hass, coordinator.data)
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: async_sync_ha_issues(hass, coordinator.data))
    )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "coordinator": coordinator,
        "github": github,
        "store": store,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_services(hass)
    await async_setup_panel(hass)

    # 레거시 unique_id 엔티티 정리
    _async_cleanup_legacy_entities(hass, entry, repos)

    return True


def _async_cleanup_legacy_entities(
    hass: HomeAssistant, entry: ConfigEntry, repos: list[dict]
) -> None:
    """
    구형 unique_id(repo_{component_id}) 형식의 엔티티를 entity registry에서 제거.
    신형(repo_{component_id}_{branch})과 중복되어 패널에 정체불명 항목으로 표시되는 문제 방지.
    """
    ent_reg = er.async_get(hass)
    valid_uids: set[str] = {
        f"repo_{r['component_id']}_{r.get('branch', 'main')}"
        for r in repos
    }

    stale = [
        entity for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        if entity.domain == "update"
        and entity.unique_id not in valid_uids
    ]

    for entity in stale:
        _LOGGER.info(
            "Removing legacy/stale entity %s (unique_id=%s)",
            entity.entity_id, entity.unique_id,
        )
        ent_reg.async_remove(entity.entity_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        async_clear_ha_issues(hass)

    if not hass.data.get(DOMAIN):
        async_unregister_services(hass)
        await async_remove_panel(hass)

    return unload_ok
