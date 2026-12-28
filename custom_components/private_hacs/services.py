"""Service handlers for Private HACS."""
from __future__ import annotations

import base64
import functools
import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_register_admin_service

from .const import (
    CONF_REPOS,
    DOMAIN,
    README_IMAGE_MAX_BYTES,
    REPO_TYPE_INTEGRATION,
    REPO_TYPE_PLUGIN,
    REPO_TYPES,
)
from .coordinator import SKIP_MANIFEST_DETECT, make_entry_key
from .ha_version import current_ha_version, is_ha_compatible, parse_min_version
from .helpers import (
    hold_mutation_lock,
    is_valid_component_id,
    normalize_repo_config,
    readme_image_type,
    valid_component_id,
    valid_readme_image_path,
    valid_ref,
    valid_repo,
)

_LOGGER = logging.getLogger(__name__)

_INSTALL       = "install"
_UNINSTALL     = "uninstall"
_REFRESH       = "refresh"
_ADD_REPO      = "add_repo"
_REMOVE_REPO   = "remove_repo"
_TOGGLE_BRANCH = "toggle_branch"
_SET_UPDATE_MODE = "set_update_mode"
_CHANGE_BRANCH = "change_branch"
_GET_REPO_INFO = "get_repo_info"
_GET_README    = "get_readme"
_GET_RELEASES  = "get_releases"
_GET_README_IMAGE = "get_readme_image"

# 저장된 branch를 식별자로 받는 서비스용. 이전 cv.string이 하던 문자열 변환(YAML의
# 따옴표 없는 숫자 등)을 유지하고, 그 위에 git 참조명 검증을 더한다.
_BRANCH = vol.All(cv.string, valid_ref)

_SCHEMA_INSTALL = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
        vol.Optional("ref"): valid_ref,
    }
)
_SCHEMA_UNINSTALL = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
    }
)
_SCHEMA_EMPTY = vol.Schema({})
_SCHEMA_ADD_REPO = vol.Schema(
    {
        vol.Required("repo"): valid_repo,
        vol.Required("name"): cv.string,
        vol.Required("component_id"): valid_component_id,
        vol.Optional("branch", default="main"): valid_ref,
        vol.Optional("update_mode", default="release"): vol.In(["release", "commit"]),
        vol.Optional("repo_type", default=REPO_TYPE_INTEGRATION): vol.In(REPO_TYPES),
    }
)
_SCHEMA_REMOVE_REPO = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
    }
)
_SCHEMA_TOGGLE_BRANCH = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
        vol.Required("active"): cv.boolean,
    }
)
_SCHEMA_SET_UPDATE_MODE = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
        vol.Required("update_mode"): vol.In(["release", "commit"]),
    }
)
_SCHEMA_CHANGE_BRANCH = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
        vol.Required("new_branch"): valid_ref,
    }
)
_SCHEMA_GET_REPO_INFO = vol.Schema({vol.Required("repo"): valid_repo})
# branch가 없으면 저장소 기본 브랜치의 README를 조회한다 (main을 강제하지 않음).
_SCHEMA_GET_README    = vol.Schema(
    {
        vol.Required("repo"): valid_repo,
        vol.Optional("branch"): valid_ref,
    }
)
_SCHEMA_GET_README_IMAGE = vol.Schema(
    {
        vol.Required("repo"): valid_repo,
        vol.Optional("branch"): valid_ref,
        vol.Required("path"): valid_readme_image_path,
    }
)
_SCHEMA_GET_RELEASES = vol.Schema(
    {
        vol.Required("component_id"): valid_component_id,
        vol.Required("branch"): _BRANCH,
    }
)


def async_register_services(hass: HomeAssistant) -> None:

    async def handle_install(call: ServiceCall) -> None:
        await _do_install(hass, call.data["component_id"], call.data["branch"], call.data.get("ref"))

    async def handle_uninstall(call: ServiceCall) -> None:
        await _do_uninstall(hass, call.data["component_id"])

    async def handle_refresh(call: ServiceCall) -> None:
        await _do_refresh(hass)

    async def handle_add_repo(call: ServiceCall) -> None:
        await _do_add_repo(
            hass,
            repo=call.data["repo"],
            name=call.data["name"],
            component_id=call.data["component_id"],
            branch=call.data.get("branch", "main"),
            update_mode=call.data.get("update_mode", "release"),
            repo_type=call.data.get("repo_type", REPO_TYPE_INTEGRATION),
        )

    async def handle_remove_repo(call: ServiceCall) -> None:
        await _do_remove_repo(hass, call.data["component_id"], call.data["branch"])

    async def handle_toggle_branch(call: ServiceCall) -> None:
        await _do_toggle_branch(
            hass, call.data["component_id"], call.data["branch"], call.data["active"]
        )

    async def handle_get_repo_info(call: ServiceCall) -> ServiceResponse:
        return await _do_get_repo_info(hass, call.data["repo"])

    async def handle_get_readme(call: ServiceCall) -> ServiceResponse:
        return await _do_get_readme(hass, call.data["repo"], call.data.get("branch"))

    async def handle_get_readme_image(call: ServiceCall) -> ServiceResponse:
        return await _do_get_readme_image(
            hass, call.data["repo"], call.data.get("branch"), call.data["path"]
        )

    async def handle_get_releases(call: ServiceCall) -> ServiceResponse:
        return await _do_get_releases(hass, call.data["component_id"], call.data["branch"])

    async def handle_set_update_mode(call: ServiceCall) -> None:
        await _do_set_update_mode(
            hass, call.data["component_id"], call.data["branch"], call.data["update_mode"]
        )

    async def handle_change_branch(call: ServiceCall) -> None:
        await _do_change_branch(
            hass, call.data["component_id"], call.data["branch"], call.data["new_branch"]
        )

    _register_once(hass, _INSTALL,         handle_install,         _SCHEMA_INSTALL)
    _register_once(hass, _UNINSTALL,       handle_uninstall,       _SCHEMA_UNINSTALL)
    _register_once(hass, _REFRESH,         handle_refresh,         _SCHEMA_EMPTY)
    _register_once(hass, _ADD_REPO,        handle_add_repo,        _SCHEMA_ADD_REPO)
    _register_once(hass, _REMOVE_REPO,     handle_remove_repo,     _SCHEMA_REMOVE_REPO)
    _register_once(hass, _TOGGLE_BRANCH,   handle_toggle_branch,   _SCHEMA_TOGGLE_BRANCH)
    _register_once(hass, _SET_UPDATE_MODE, handle_set_update_mode, _SCHEMA_SET_UPDATE_MODE)
    _register_once(hass, _CHANGE_BRANCH,   handle_change_branch,   _SCHEMA_CHANGE_BRANCH)
    _register_once(hass, _GET_REPO_INFO, handle_get_repo_info, _SCHEMA_GET_REPO_INFO,
                   supports_response=SupportsResponse.ONLY)
    _register_once(hass, _GET_README,    handle_get_readme,    _SCHEMA_GET_README,
                   supports_response=SupportsResponse.ONLY)
    _register_once(hass, _GET_README_IMAGE, handle_get_readme_image, _SCHEMA_GET_README_IMAGE,
                   supports_response=SupportsResponse.ONLY)
    _register_once(hass, _GET_RELEASES,  handle_get_releases,  _SCHEMA_GET_RELEASES,
                   supports_response=SupportsResponse.ONLY)


def _register_once(hass, service, handler, schema, supports_response=SupportsResponse.NONE):
    """서비스를 관리자 전용으로 한 번만 등록합니다.

    패널이 관리자 전용(require_admin=True)이므로 서비스도 관리자만 호출할 수 있게
    한다. 사용자 정보가 없는 호출(자동화 등)은 HA가 그대로 허용한다.
    """
    if not hass.services.has_service(DOMAIN, service):
        async_register_admin_service(
            hass, DOMAIN, service, handler,
            schema=schema, supports_response=supports_response,
        )


def async_unregister_services(hass: HomeAssistant) -> None:
    for svc in (
        _INSTALL, _UNINSTALL, _REFRESH, _ADD_REPO, _REMOVE_REPO,
        _TOGGLE_BRANCH, _SET_UPDATE_MODE, _CHANGE_BRANCH,
        _GET_REPO_INFO, _GET_README, _GET_README_IMAGE, _GET_RELEASES,
    ):
        if hass.services.has_service(DOMAIN, svc):
            hass.services.async_remove(DOMAIN, svc)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _get_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """Private HACS의 config entry를 돌려줍니다.

    config flow가 unique_id=DOMAIN으로 단일 인스턴스만 허용하므로(중복 설정은
    abort) entry는 최대 하나이고, 첫 번째 entry를 대상으로 한다.
    """
    entries = hass.config_entries.async_entries(DOMAIN)
    return entries[0] if entries else None


def _get_entry_data(hass: HomeAssistant, entry: ConfigEntry | None = None) -> dict | None:
    """entry_id 기준으로 entry_data를 조회합니다.

    entry를 생략하면 _get_entry()가 돌려주는 entry를 기준으로 한다. 이렇게
    해서 entry와 entry_data가 항상 같은 config entry를 가리킨다.
    """
    if entry is None:
        entry = _get_entry(hass)
    if entry is None:
        return None
    return hass.data.get(DOMAIN, {}).get(entry.entry_id)


def _require_entry(hass: HomeAssistant) -> ConfigEntry:
    entry = _get_entry(hass)
    if entry is None:
        raise HomeAssistantError("Private Marketplace 설정을 찾을 수 없습니다.")
    return entry


def _current_repos(entry: ConfigEntry) -> list[dict]:
    """config entry에 저장된 저장소 목록(active 필드 정규화 적용, 새 리스트)."""
    return normalize_repo_config(list(entry.data.get(CONF_REPOS, [])))


def _save_repos(
    hass: HomeAssistant, entry: ConfigEntry, new_repos: list[dict]
) -> dict | None:
    """저장소 목록을 config entry에 저장하고 coordinator.repos에 반영합니다.

    로드된 entry_data가 있으면 돌려준다(없으면 None). 이후 data 즉시 반영,
    리스너 갱신, refresh는 작업마다 다르므로 호출 측이 이어서 처리한다.
    """
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_REPOS: new_repos}
    )
    entry_data = _get_entry_data(hass, entry)
    if entry_data:
        entry_data["coordinator"].repos = new_repos
    return entry_data


def _drop_coordinator_data(coordinator, *entry_keys: str) -> None:
    """coordinator.data에서 항목을 즉시 제거합니다 (없는 키는 무시).

    리스너 갱신은 호출 측이 결정한다(뒤이어 refresh를 하는 경우 등).
    """
    if coordinator.data:
        for entry_key in entry_keys:
            coordinator.data.pop(entry_key, None)


def _patch_coordinator_data(coordinator, patches: dict[str, dict]) -> None:
    """coordinator.data의 항목별 필드를 즉시 반영하고 리스너를 갱신합니다.

    다음 폴링을 기다리지 않고 패널/엔티티가 바로 바뀌게 한다. 존재하지 않는
    키는 무시한다.
    """
    if coordinator.data:
        for entry_key, fields in patches.items():
            if entry_key in coordinator.data:
                coordinator.data[entry_key].update(fields)
    coordinator.async_update_listeners()


def _require_entry_data(hass: HomeAssistant) -> dict:
    ed = _get_entry_data(hass)
    if ed is None:
        raise HomeAssistantError("Private Marketplace가 로드되지 않았습니다.")
    return ed


# ------------------------------------------------------------------
# 변경 작업 직렬화
# ------------------------------------------------------------------

def _serialized(func):
    """변경 작업을 변경 작업 락(helpers.hold_mutation_lock) 안에서 실행합니다.

    락을 잡은 작업 안에서 coordinator.async_refresh()를 불러도 교착하지 않지만,
    이 데코레이터를 붙인 함수끼리는 서로 호출하지 않는다.
    """

    @functools.wraps(func)
    async def wrapper(hass: HomeAssistant, *args, **kwargs):
        async with hold_mutation_lock(hass):
            return await func(hass, *args, **kwargs)

    return wrapper



# ------------------------------------------------------------------
# Lovelace 리소스 자동 등록 — 프론트엔드 카드(plugin) 설치 전용
# ------------------------------------------------------------------

async def _get_lovelace_resources(hass: HomeAssistant):
    """
    Lovelace 리소스 스토리지 컬렉션을 반환합니다.

    스토리지 모드가 아니라 컬렉션 자체가 없으면 None을 반환합니다(YAML
    모드 등). 컬렉션은 있지만 아직 로드되지 않았다면(예: 프런트엔드가
    완전히 초기화되기 전, 즉 사용자가 대시보드를 한 번도 열지 않은
    상태에서 설치를 시도한 경우) 직접 로드를 시도합니다 — 단순히
    loaded=False라고 포기하면 이런 경우 리소스가 영영 자동 등록되지
    않기 때문입니다. 로드 자체가 실패해도 best-effort로 None을
    반환해 설치/삭제를 막지 않습니다.
    """
    lovelace_data = hass.data.get("lovelace")
    resources = (
        lovelace_data.get("resources")
        if isinstance(lovelace_data, dict)
        else getattr(lovelace_data, "resources", None)
    )
    if resources is None:
        return None
    if not getattr(resources, "loaded", False):
        try:
            await resources.async_load()
        except Exception as err:
            _LOGGER.debug("Lovelace 리소스 컬렉션 로드 실패: %s", err)
            return None
    if not getattr(resources, "loaded", False):
        return None
    return resources


async def _prune_lovelace_resources(
    resources, component_id: str, keep_filenames: set[str] | None
) -> None:
    """
    component_id가 등록한 Lovelace 리소스(/local/community/{component_id}/*) 중
    keep_filenames에 없는 것을 제거합니다. keep_filenames가 None이면 전부 제거합니다.

    업그레이드로 asset 파일명이 바뀌거나 사라진 경우, 또는 플러그인을 완전히
    삭제한 경우 더 이상 디스크에 없는 파일을 계속 요청하는 리소스가 남지
    않도록 합니다.
    """
    prefix = f"/local/community/{component_id}/"
    for item in list(resources.async_items()):
        base_url = item.get("url", "").split("?")[0]
        if not base_url.startswith(prefix):
            continue
        filename = base_url[len(prefix):]
        if keep_filenames is not None and filename in keep_filenames:
            continue
        try:
            await resources.async_delete_item(item["id"])
        except Exception as err:
            _LOGGER.warning(
                "'%s' 오래된 Lovelace 리소스 제거 실패: %s (%s) — "
                "설정 > 대시보드 > 리소스에서 직접 제거하세요.",
                component_id, err, base_url,
            )


async def _ensure_lovelace_resources(
    hass: HomeAssistant, component_id: str, filenames: list[str], version: str
) -> None:
    """
    설치된 프론트엔드 카드(.js)를 Lovelace 리소스에 자동으로 등록/갱신합니다.

    Lovelace가 스토리지 모드일 때만 가능합니다(resources 컬렉션이 로드돼
    있어야 함). YAML 모드 등으로 불가능하면 설치 자체는 그대로 성공시키고
    수동 등록 방법을 로그로 안내합니다(best-effort — 설치를 막지 않음).

    같은 파일 경로(쿼리스트링 제외)로 이미 등록된 리소스가 있으면 새로
    추가하지 않고 url만 갱신해서(버전 쿼리스트링 교체) 브라우저 캐시를
    무효화하고, 재설치할 때마다 리소스가 중복 등록되는 것을 막습니다.
    이번 설치에 포함되지 않은(이전 릴리즈에서 남은) 파일명의 리소스는
    제거합니다.
    """
    resources = await _get_lovelace_resources(hass)
    if resources is None:
        _LOGGER.info(
            "'%s' Lovelace 리소스 자동 등록 불가(스토리지 모드가 아님). "
            "설정 > 대시보드 > 리소스에서 /local/community/%s/{파일명}을 수동으로 추가하세요.",
            component_id, component_id,
        )
        return

    for filename in filenames:
        base_url = f"/local/community/{component_id}/{filename}"
        url = f"{base_url}?v={version}"
        try:
            existing = next(
                (item for item in resources.async_items()
                 if item.get("url", "").split("?")[0] == base_url),
                None,
            )
            if existing:
                await resources.async_update_item(existing["id"], {"url": url})
            else:
                await resources.async_create_item({"res_type": "module", "url": url})
        except Exception as err:
            _LOGGER.warning(
                "'%s' Lovelace 리소스 자동 등록 실패: %s — "
                "설정 > 대시보드 > 리소스에서 %s을 수동으로 추가하세요.",
                component_id, err, base_url,
            )

    await _prune_lovelace_resources(resources, component_id, keep_filenames=set(filenames))


async def _remove_lovelace_resources(hass: HomeAssistant, component_id: str) -> None:
    """플러그인 삭제 시 등록돼 있던 Lovelace 리소스를 전부 제거합니다(best-effort)."""
    resources = await _get_lovelace_resources(hass)
    if resources is None:
        _LOGGER.info(
            "'%s' Lovelace 리소스 자동 제거 불가(스토리지 모드가 아님). "
            "설정 > 대시보드 > 리소스에서 /local/community/%s/ 관련 항목을 수동으로 제거하세요.",
            component_id, component_id,
        )
        return
    await _prune_lovelace_resources(resources, component_id, keep_filenames=None)


# ------------------------------------------------------------------
# Service implementations
# ------------------------------------------------------------------

@_serialized
async def _do_install(
    hass: HomeAssistant, component_id: str, branch: str, ref: str | None = None
) -> None:
    ed = _require_entry_data(hass)
    coordinator = ed["coordinator"]
    github = ed["github"]
    store = ed["store"]

    entry_key = make_entry_key(component_id, branch)
    if coordinator.data is None or entry_key not in coordinator.data:
        raise HomeAssistantError(f"'{entry_key}'를 찾을 수 없습니다.")

    repo_data = coordinator.data[entry_key]
    if not repo_data.get("active", True):
        # 같은 component_id의 브랜치들은 설치 위치를 함께 쓴다
        # (통합: custom_components/{id}/, 대시보드 카드: www/community/{id}/).
        # 비활성 브랜치를 설치하면 활성 브랜치의 설치 기록과 실제 파일이 어긋나므로
        # 저장소 종류와 관계없이 거부한다.
        raise HomeAssistantError(
            f"'{entry_key}'는 비활성 브랜치입니다. 먼저 이 브랜치를 활성화한 뒤 설치하세요."
        )

    latest = repo_data.get("latest")
    if latest is None:
        raise HomeAssistantError(f"'{entry_key}' 버전 정보가 없습니다. 새로고침 후 다시 시도하세요.")

    repo_type: str = repo_data.get("repo_type", REPO_TYPE_INTEGRATION)
    if repo_type == REPO_TYPE_PLUGIN and latest.get("type") != "release":
        # 프론트엔드 카드는 GitHub Release에 첨부된 asset으로만 배포된다.
        # latest.type="tag"는 (resolve_latest 기준) 브랜치를 타겟으로 하는
        # Release 없이 순수 git 태그만 있는 경우로, 해당 태그에는 대응하는
        # Release 자체가 없어 asset 조회(releases/tags/{tag})가 항상 404로
        # 실패한다. 다운로드를 시도해서 실패하게 두지 않고 미리 거부한다.
        raise HomeAssistantError(
            "이 저장소에는 설치 가능한 릴리즈가 없습니다. 대시보드는 "
            "빌드된 파일이 GitHub Release의 asset으로 첨부된 경우에만 설치할 "
            "수 있습니다(git 태그만으로는 설치할 수 없습니다)."
        )

    repo: str = repo_data["repo"]
    download_ref = ref if ref else latest["download_ref"]
    install_version = ref if ref else latest["version"]

    await _ensure_ha_compatible(github, repo, repo_data, download_ref, ref)

    _LOGGER.debug("Installing %s from %s @ %s", entry_key, repo, download_ref)

    saved_files: list[str] = []
    try:
        if repo_type == REPO_TYPE_PLUGIN:
            saved_files = await github.download_and_install_plugin(
                hass, repo, component_id, download_ref
            )
        else:
            await github.download_and_install(hass, repo, component_id, download_ref)
    except Exception as exc:
        raise HomeAssistantError(f"설치 실패: {exc}") from exc

    if repo_type == REPO_TYPE_PLUGIN:
        await _ensure_lovelace_resources(hass, component_id, saved_files, install_version)

    if repo_type == REPO_TYPE_INTEGRATION and component_id == DOMAIN:
        # Private HACS가 자기 자신을 재설치하면 download_and_install이
        # custom_components/private_hacs/ 전체를 git 저장소 내용으로
        # 덮어쓴다. frontend/js/panel.js는 git 저장소에
        # 없는 런타임 생성 파일이라 이 과정에서 함께 삭제되고, 원래는
        # HA 재시작 시 async_setup_panel()이 다시 호출될 때만 복구됐다.
        # 재시작 없이도 패널이 계속 동작하도록 여기서 즉시 재생성한다.
        try:
            from .panel import async_ensure_frontend_assets
            await async_ensure_frontend_assets(hass)
        except Exception as err:
            _LOGGER.warning(
                "Private HACS 자체 재설치 후 프론트엔드 자산 재생성 실패: %s. "
                "패널이 깨졌다면 HA를 재시작해주세요.", err
            )

    # installed_commit_sha는 항상 이번 설치 기준으로 쓴다. 특정 태그/ref 지정 설치나
    # 릴리즈·태그 설치는 commit_sha가 없으므로 None으로 지워, 커밋 모드에서 전환한
    # 저장소에 이전 SHA가 남아 함께 표시되지 않게 한다. 디스크 파일이 이제 이 브랜치
    # 것이므로 디스크 감지 금지 표시도 지운다.
    store_data: dict = {
        "installed_version": install_version,
        "installed_commit_sha": None if ref else latest.get("commit_sha"),
        SKIP_MANIFEST_DETECT: False,
    }
    await store.async_set_branch(component_id, branch, store_data)

    # 같은 component_id의 다른 브랜치 설치 기록 초기화
    # custom_components/{component_id}/ 는 하나뿐이므로
    # 다른 브랜치의 installed_version/sha를 남겨두면 UI에서 모두 설치됨으로 표시됨.
    # 그 브랜치를 나중에 활성화했을 때 이 브랜치 파일의 manifest 버전을 그 브랜치의
    # 설치 버전으로 감지하지 않도록 감지 금지 표시를 남긴다.
    # 등록 해제한 브랜치의 기록도 store에 남아 있으므로 함께 초기화한다.
    other_branches = {
        r.get("branch", "main") for r in coordinator.repos if r["component_id"] == component_id
    } | set(store.get_component(component_id))
    for other_branch in sorted(other_branches - {branch}):
        await store.async_set_branch(
            component_id, other_branch,
            {"installed_version": None, "installed_commit_sha": None, SKIP_MANIFEST_DETECT: True},
        )

    # async_request_refresh()는 디바운서(기본 10초)를 거치므로 직전 갱신과
    # 겹치면 이 호출이 즉시 반환되고 실제 갱신은 나중에 일어날 수 있다.
    # 설치 직후에는 사용자가 결과를 바로 봐야 하므로 즉시 실행되는
    # async_refresh()를 사용한다.
    await coordinator.async_refresh()


async def _ensure_ha_compatible(
    github, repo: str, repo_data: dict, download_ref: str, ref: str | None
) -> None:
    """설치할 버전이 요구하는 HA보다 설치된 HA가 낮으면 아무것도 바꾸기 전에 거부합니다.

    실제로 받을 ref(download_ref: 태그, 커밋 추적이면 브랜치의 지금 HEAD)의 hacs.json을 설치 직전에
    다시 읽습니다. 폴링 뒤 브랜치에 새 커밋이 올라왔거나 폴링 때 읽지 못한 경우도 여기서 확인된다.
    읽지 못하면 최신 버전 설치일 때만 폴링 때 읽은 값을 쓰고, 그것도 없으면 지금처럼 막지 않습니다.
    """
    try:
        min_version = parse_min_version(await github.get_min_ha_version(repo, download_ref))
    except ConfigEntryAuthFailed:
        raise
    except Exception as err:
        # 버전 선택 창에서 최신 태그를 고른 경우도 최신 버전 설치다
        is_latest = not ref or ref == (repo_data.get("latest") or {}).get("download_ref")
        min_version = repo_data.get("min_ha_version") if is_latest else None
        _LOGGER.warning(
            "%s@%s의 최소 HA 버전을 읽지 못했습니다(%s). %s",
            repo, download_ref, err,
            "폴링 때 읽은 값으로 확인합니다." if min_version else "확인 없이 설치합니다.",
        )
    if not is_ha_compatible(min_version):
        raise HomeAssistantError(
            f"이 버전은 Home Assistant {min_version} 이상이 필요합니다(지금 {current_ha_version()}). "
            "Home Assistant를 먼저 업데이트하세요."
        )


@_serialized
async def _do_uninstall(hass: HomeAssistant, component_id: str) -> None:
    """
    컴포넌트 파일을 삭제합니다.

    custom_components/{component_id}/ 디렉토리는 브랜치와 무관하게 하나이므로
    파일 삭제는 component_id 단위로 수행합니다.
    store의 설치 기록도 component_id 전체를 초기화합니다.
    저장소 등록(config entry의 repos)은 유지됩니다.
    """
    ed = _require_entry_data(hass)
    coordinator = ed["coordinator"]
    github = ed["github"]
    store = ed["store"]

    # component_id에 해당하는 entry를 찾아 repo_type을 확인
    matching_entry = next(
        (d for d in (coordinator.data or {}).values() if d.get("component_id") == component_id),
        None,
    )
    if matching_entry is None:
        raise HomeAssistantError(f"'{component_id}'를 찾을 수 없습니다.")

    repo_type = matching_entry.get("repo_type", REPO_TYPE_INTEGRATION)

    try:
        if repo_type == REPO_TYPE_PLUGIN:
            await github.uninstall_plugin(hass, component_id)
        else:
            await github.uninstall(hass, component_id)
    except Exception as exc:
        raise HomeAssistantError(f"삭제 실패: {exc}") from exc

    if repo_type == REPO_TYPE_PLUGIN:
        # 설치 시 등록한 Lovelace 리소스가 남아 삭제된 스크립트를 계속
        # 요청하지 않도록 함께 제거한다(best-effort).
        await _remove_lovelace_resources(hass, component_id)

    # 파일을 삭제했으므로 모든 브랜치의 설치 기록 초기화
    await store.async_remove(component_id)
    await coordinator.async_refresh()


async def _do_refresh(hass: HomeAssistant) -> None:
    ed = _get_entry_data(hass)
    if ed and ed.get("coordinator"):
        await ed["coordinator"].async_refresh()


@_serialized
async def _do_add_repo(
    hass: HomeAssistant, repo: str, name: str, component_id: str, branch: str,
    update_mode: str = "release",
    repo_type: str = REPO_TYPE_INTEGRATION,
) -> None:
    # 서비스 스키마를 거치지 않는 호출에 대비한 2차 방어
    if not is_valid_component_id(component_id):
        raise HomeAssistantError(
            f"잘못된 component_id입니다: {component_id!r} "
            "(영문, 숫자, '_', '-'만 사용할 수 있습니다)"
        )

    # 프론트엔드 카드(plugin)는 소스 브랜치에 빌드물이 없는 경우가 많아
    # 커밋 추적을 지원하지 않는다. 호출 측(UI, 서비스 호출 등)이 실수로
    # commit을 넘기더라도 항상 release로 강제한다.
    if repo_type == REPO_TYPE_PLUGIN and update_mode != "release":
        _LOGGER.info(
            "add_repo: repo_type=plugin은 커밋 추적을 지원하지 않아 "
            "update_mode를 release로 강제합니다 (%s)", component_id,
        )
        update_mode = "release"

    entry = _require_entry(hass)

    # 저장소 존재 여부 사전 검증
    ed = _get_entry_data(hass, entry)
    if ed:
        github = ed["github"]
        try:
            repo_info = await github.get_repo_info(repo)
        except Exception as exc:
            raise HomeAssistantError(f"저장소 조회 실패: {exc}") from exc
        if repo_info is None:
            raise HomeAssistantError(
                f"저장소 '{repo}'를 찾을 수 없습니다. "
                "주소가 올바른지, Private 저장소라면 토큰이 설정됐는지 확인하세요."
            )

    current_repos = _current_repos(entry)

    # 같은 component_id + branch 조합 중복 체크
    if any(r["component_id"] == component_id and r.get("branch", "main") == branch
           for r in current_repos):
        raise HomeAssistantError(
            f"'{component_id}' ({branch} 브랜치)는 이미 등록된 저장소입니다."
        )

    # 같은 component_id가 이미 있으면 새 브랜치는 비활성
    existing_same = [r for r in current_repos if r["component_id"] == component_id]
    new_active = len(existing_same) == 0

    # 같은 component_id에 서로 다른 repo_type을 섞어 등록하면, 설치 경로/
    # 설치 여부 조회(coordinator)와 삭제(_do_uninstall)가 component_id만으로
    # 첫 번째 일치 항목을 기준 삼기 때문에 실제 설치된 유형과 다르게 판단될
    # 수 있다. 이를 막기 위해 기존 항목과 다른 repo_type은 거부한다.
    if existing_same:
        existing_repo_type = existing_same[0].get("repo_type", REPO_TYPE_INTEGRATION)
        if existing_repo_type != repo_type:
            raise HomeAssistantError(
                f"'{component_id}'는 이미 '{existing_repo_type}' 유형으로 등록되어 "
                "있습니다. 같은 component_id에 다른 저장소 유형을 섞어 등록할 수 없습니다."
            )

    _LOGGER.info(
        "add_repo: %s@%s, existing_same=%d, new_active=%s",
        component_id, branch, len(existing_same), new_active,
    )

    new_repo_cfg = {
        "repo": repo, "name": name,
        "component_id": component_id, "branch": branch,
        "active": new_active,
        "update_mode": update_mode,
        "repo_type": repo_type,
    }
    current_repos.append(new_repo_cfg)

    ed = _save_repos(hass, entry, current_repos)
    if ed:
        coordinator = ed["coordinator"]

        if "async_add_entities" in ed:
            from .update import PrivateHacsUpdateEntity
            ed["async_add_entities"]([PrivateHacsUpdateEntity(coordinator, entry, new_repo_cfg)])

        await coordinator.async_refresh()


@_serialized
async def _do_remove_repo(hass: HomeAssistant, component_id: str, branch: str) -> None:
    entry = _require_entry(hass)
    current_repos = _current_repos(entry)

    # 삭제 대상 찾기
    target = next(
        (r for r in current_repos
         if r["component_id"] == component_id and r.get("branch", "main") == branch),
        None,
    )
    if target is None:
        raise HomeAssistantError(f"'{component_id}@{branch}'는 등록된 저장소가 아닙니다.")

    removing_active = target.get("active", True)
    new_repos = [r for r in current_repos if r is not target]

    # 활성 브랜치를 삭제하는데 같은 component_id의 다른 브랜치가 정확히 1개 남으면 자동 활성화
    siblings = [r for r in new_repos if r["component_id"] == component_id]
    if removing_active and len(siblings) == 1:
        auto_activate_branch = siblings[0].get("branch", "main")
        new_repos = [
            {**r, "active": True} if r["component_id"] == component_id else r
            for r in new_repos
        ]
        _LOGGER.info(
            "Auto-activating %s@%s after active branch %s@%s was removed",
            component_id, auto_activate_branch, component_id, branch,
        )
    else:
        auto_activate_branch = None

    ed = _save_repos(hass, entry, new_repos)
    if ed:
        coordinator = ed["coordinator"]

        entry_key = make_entry_key(component_id, branch)
        _drop_coordinator_data(coordinator, entry_key)
        # 자동 활성화 시 coordinator.data에도 즉시 반영
        patches = (
            {make_entry_key(component_id, auto_activate_branch): {"active": True}}
            if auto_activate_branch else {}
        )
        _patch_coordinator_data(coordinator, patches)

        entity = ed.get("update_entities", {}).get(entry_key)
        if entity:
            await entity.async_remove(force_remove=True)

    ent_reg = er.async_get(hass)
    uid = f"repo_{component_id}_{branch}"
    entity_id = ent_reg.async_get_entity_id("update", DOMAIN, uid)
    if entity_id:
        ent_reg.async_remove(entity_id)

    # 비활성 상태에서 계산한 값(has_update=False, manifest 감지 생략)이 남아 있으므로,
    # 자동 활성화한 브랜치는 toggle_branch처럼 즉시 다시 계산한다.
    if ed and auto_activate_branch:
        await ed["coordinator"].async_refresh()

    _LOGGER.info("Repo unregistered (store kept): %s@%s", component_id, branch)


@_serialized
async def _do_toggle_branch(
    hass: HomeAssistant, component_id: str, branch: str, active: bool
) -> None:
    """
    브랜치 활성/비활성 전환.
    활성화 시: 같은 component_id의 다른 모든 브랜치를 비활성화 후 설치.
    비활성화 시: 상태만 변경.
    """
    entry = _require_entry(hass)
    current_repos = _current_repos(entry)
    found = False
    new_repos = []
    for r in current_repos:
        if r["component_id"] == component_id and r.get("branch", "main") == branch:
            new_repos.append({**r, "active": active})
            found = True
        elif r["component_id"] == component_id and active:
            # 같은 component_id의 다른 브랜치는 모두 비활성화
            new_repos.append({**r, "active": False})
        else:
            new_repos.append(r)

    if not found:
        raise HomeAssistantError(f"'{component_id}@{branch}'를 찾을 수 없습니다.")

    ed = _save_repos(hass, entry, new_repos)
    if not ed:
        return

    coordinator = ed["coordinator"]

    # coordinator.data에 active 즉시 반영
    _patch_coordinator_data(coordinator, {
        make_entry_key(component_id, r.get("branch", "main")): {"active": r["active"]}
        for r in new_repos
        if r["component_id"] == component_id
    })
    _LOGGER.info(
        "Branch %s@%s set active=%s",
        component_id, branch, active,
    )

    # 활성화 시 refresh만 수행 — 실제 설치는 패널에서 별도 호출
    if active:
        await coordinator.async_refresh()


@_serialized
async def _do_set_update_mode(
    hass: HomeAssistant, component_id: str, branch: str, update_mode: str
) -> None:
    """브랜치의 update_mode(release/commit)를 변경합니다."""
    entry = _require_entry(hass)
    current_repos = _current_repos(entry)
    found = False
    target_repo_type = REPO_TYPE_INTEGRATION
    for r in current_repos:
        if r["component_id"] == component_id and r.get("branch", "main") == branch:
            found = True
            target_repo_type = r.get("repo_type", REPO_TYPE_INTEGRATION)
            break

    if not found:
        raise HomeAssistantError(f"'{component_id}@{branch}'를 찾을 수 없습니다.")

    if target_repo_type == REPO_TYPE_PLUGIN and update_mode == "commit":
        raise HomeAssistantError(
            "대시보드는 소스 브랜치에 빌드물이 없어 커밋 추적을 지원하지 않습니다."
        )

    new_repos = [
        {**r, "update_mode": update_mode}
        if r["component_id"] == component_id and r.get("branch", "main") == branch
        else r
        for r in current_repos
    ]

    ed = _save_repos(hass, entry, new_repos)
    if ed:
        coordinator = ed["coordinator"]
        _patch_coordinator_data(coordinator, {
            make_entry_key(component_id, branch): {"update_mode": update_mode}
        })
        # async_request_refresh()는 10초 디바운서를 거치므로, 직전에 다른
        # 갱신이 있었다면 이 호출이 아무 일도 하지 않고 즉시 반환할 수 있다
        # (release_url 등이 새 모드 기준으로 갱신되지 않은 채로 끝남).
        # 모드 변경은 사용자가 즉시 결과를 봐야 하므로 디바운서를 우회하는
        # async_refresh()로 강제 즉시 갱신한다.
        await coordinator.async_refresh()

    _LOGGER.info("update_mode for %s@%s set to %s", component_id, branch, update_mode)


@_serialized
async def _do_change_branch(
    hass: HomeAssistant, component_id: str, branch: str, new_branch: str
) -> None:
    """
    커밋 추적 중인 저장소의 추적 브랜치를 다른 브랜치로 전환합니다.

    릴리즈 모드(update_mode="release")는 지원하지 않는다 — 릴리즈/태그
    자산으로 설치되므로 "추적 브랜치"라는 개념 자체가 없다(add_repo의
    repo_type=plugin 강제 release 처리와 동일한 이유).

    전환 후에는 새 브랜치 기준으로 다시 설치해야 적용된다. 브랜치마다
    파일 내용이 다를 수 있으므로 기존 설치 상태(installed_version/sha)는
    그대로 유지하지 않고 초기화한다.

    전환 대상(new_branch)의 store 기록도 함께 초기화한다. remove_repo는
    "store는 보존"하므로, 과거에 같은 component_id로 new_branch를
    등록·설치했다가 등록 해제한 적이 있다면 그 installed_version이 store에
    남아있을 수 있다. 이를 지우지 않으면 실제로는 재설치 전인데도 과거
    기록 때문에 "최신"으로 잘못 표시된다.
    """
    new_branch = new_branch.strip()
    if not new_branch:
        raise HomeAssistantError("새 브랜치명을 입력해주세요.")

    entry = _require_entry(hass)
    current_repos = _current_repos(entry)
    target = next(
        (r for r in current_repos
         if r["component_id"] == component_id and r.get("branch", "main") == branch),
        None,
    )
    if target is None:
        raise HomeAssistantError(f"'{component_id}@{branch}'는 등록된 저장소가 아닙니다.")

    if target.get("update_mode") != "commit":
        raise HomeAssistantError(
            "브랜치 전환은 커밋 추적 모드로 등록된 저장소에서만 가능합니다."
        )

    if new_branch == branch:
        raise HomeAssistantError("이미 추적 중인 브랜치입니다.")

    if any(r["component_id"] == component_id and r.get("branch", "main") == new_branch
           for r in current_repos):
        raise HomeAssistantError(
            f"'{component_id}'는 이미 '{new_branch}' 브랜치로 등록되어 있습니다."
        )

    new_target = {**target, "branch": new_branch}
    new_repos = [new_target if r is target else r for r in current_repos]

    ed = _save_repos(hass, entry, new_repos)
    old_entry_key = make_entry_key(component_id, branch)

    if ed:
        store = ed["store"]
        await store.async_remove_branch(component_id, branch)
        await store.async_remove_branch(component_id, new_branch)
        # 디스크에는 아직 이전 브랜치 파일이 있으므로, 새 브랜치로 다시 설치하기 전까지
        # 그 manifest 버전을 새 브랜치의 설치 버전으로 감지하지 않게 한다.
        await store.async_set_branch(component_id, new_branch, {SKIP_MANIFEST_DETECT: True})

        coordinator = ed["coordinator"]
        _drop_coordinator_data(coordinator, old_entry_key)

        old_entity = ed.get("update_entities", {}).get(old_entry_key)
        if old_entity:
            await old_entity.async_remove(force_remove=True)

        if "async_add_entities" in ed:
            from .update import PrivateHacsUpdateEntity
            ed["async_add_entities"]([PrivateHacsUpdateEntity(coordinator, entry, new_target)])

    ent_reg = er.async_get(hass)
    uid = f"repo_{component_id}_{branch}"
    entity_id = ent_reg.async_get_entity_id("update", DOMAIN, uid)
    if entity_id:
        ent_reg.async_remove(entity_id)

    if ed:
        await ed["coordinator"].async_refresh()

    _LOGGER.info("Branch changed for %s: %s -> %s", component_id, branch, new_branch)


async def _do_get_repo_info(hass: HomeAssistant, repo: str) -> ServiceResponse:
    ed = _require_entry_data(hass)
    github = ed["github"]

    try:
        repo_info = await github.get_repo_info(repo)
    except Exception as exc:
        raise HomeAssistantError(f"저장소 조회 실패: {exc}") from exc

    if repo_info is None:
        raise HomeAssistantError(
            f"저장소 '{repo}'를 찾을 수 없습니다. "
            "주소가 올바른지, Private 저장소라면 토큰이 설정됐는지 확인하세요."
        )

    component_ids: list[str] = []
    try:
        contents = await github.get_contents(repo, "custom_components")
        if isinstance(contents, list):
            component_ids = [f["name"] for f in contents if f.get("type") == "dir"]
    except Exception as err:
        _LOGGER.debug("Could not list custom_components for %s: %s", repo, err)

    branches: list[str] = []
    try:
        branches = await github.get_branches(repo)
    except Exception as err:
        _LOGGER.debug("Could not list branches for %s: %s", repo, err)

    # 릴리즈 존재 여부 확인 (1개만 조회). 확인하지 못하면 '없음'(False)이 아니라 None이다:
    # False면 패널이 릴리즈 저장소를 커밋 추적으로 등록한다.
    has_releases: bool | None = None
    try:
        releases = await github.get_releases(repo, max_count=1)
        has_releases = len(releases) > 0
    except Exception as err:
        _LOGGER.debug("Could not check releases for %s: %s", repo, err)

    return {
        "name": repo_info.get("name", repo.split("/")[1]),
        "description": repo_info.get("description") or "",
        "default_branch": repo_info.get("default_branch", "main"),
        "full_name": repo_info.get("full_name", repo),
        "component_ids": component_ids,
        "branches": branches,
        "has_releases": has_releases,
    }


async def _do_get_readme(hass: HomeAssistant, repo: str, branch: str | None) -> ServiceResponse:
    ed = _require_entry_data(hass)
    github = ed["github"]
    try:
        readme = await github.get_readme(repo, branch)
    except Exception as exc:
        raise HomeAssistantError(f"README 조회 실패: {exc}") from exc
    if not readme or not readme["content"]:
        return {"content": "해당 저장소에 작성된 README가 없습니다.", "path": ""}
    # path: README가 docs/·.github/에 있을 수 있어 패널이 그 폴더 기준으로 상대 경로를 푼다.
    return {"content": readme["content"], "path": readme["path"]}


async def _do_get_readme_image(
    hass: HomeAssistant, repo: str, branch: str | None, path: str
) -> ServiceResponse:
    """README의 저장소 안 그림을 data URI로 돌려준다.

    비공개 저장소의 그림은 브라우저가 GitHub 로그인 없이 받을 수 없으므로, 저장된 토큰으로
    받아 패널에 넘긴다. 경로는 스키마가 그림 확장자와 저장소 안쪽으로 제한한다.
    """
    ed = _require_entry_data(hass)
    github = ed["github"]
    try:
        data = await github.get_file_bytes(repo, path, branch, README_IMAGE_MAX_BYTES)
    except Exception as exc:
        raise HomeAssistantError(f"README 그림 조회 실패: {exc}") from exc
    if data is None:
        raise HomeAssistantError(f"README 그림을 찾을 수 없습니다: {path}")
    encoded = base64.b64encode(data).decode("ascii")
    return {"data_uri": f"data:{readme_image_type(path)};base64,{encoded}"}


async def _do_get_releases(
    hass: HomeAssistant, component_id: str, branch: str
) -> ServiceResponse:
    ed = _require_entry_data(hass)
    coordinator = ed["coordinator"]
    github = ed["github"]

    entry_key = make_entry_key(component_id, branch)
    if coordinator.data is None or entry_key not in coordinator.data:
        raise HomeAssistantError(f"'{entry_key}'를 찾을 수 없습니다.")

    repo: str = coordinator.data[entry_key]["repo"]
    try:
        releases = await github.get_releases(repo, max_count=10, branch=branch)
        return {"releases": releases}
    except Exception as exc:
        raise HomeAssistantError(f"릴리즈 목록 조회 실패: {exc}") from exc
