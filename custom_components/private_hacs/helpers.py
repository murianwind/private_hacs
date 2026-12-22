"""Shared helper utilities for Private HACS."""
from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

import voluptuous as vol

from homeassistant.core import HomeAssistant

from .const import DOMAIN

# component_id는 custom_components/{id}/, www/community/{id}/ 경로에 그대로 쓰여
# rmtree/copytree의 대상이 된다. 통합구성요소 도메인(snake_case)과 카드 저장소
# 이름(apexcharts-card 등)만 허용하고, '.', '/', '\\' 는 구조적으로 배제한다.
_COMPONENT_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def is_valid_component_id(value: Any) -> bool:
    """경로 구성요소로 안전한 component_id인지 확인한다."""
    return isinstance(value, str) and _COMPONENT_ID_RE.fullmatch(value) is not None


def valid_component_id(value: Any) -> str:
    """서비스 스키마용 voluptuous 검증기."""
    if not is_valid_component_id(value):
        raise vol.Invalid(
            "component_id는 영문, 숫자, '_', '-'만 사용할 수 있습니다."
        )
    return value


# GitHub "owner/name". '.', '..' 세그먼트는 URL 경로 해석을 바꾸므로 별도로 거부한다.
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def is_valid_repo(value: Any) -> bool:
    """URL 경로에 그대로 넣어도 안전한 'owner/name' 형식인지 확인한다."""
    if not isinstance(value, str) or _REPO_RE.fullmatch(value) is None:
        return False
    return all(part not in (".", "..") for part in value.split("/"))


def valid_repo(value: Any) -> str:
    """서비스 스키마용 voluptuous 검증기."""
    if not is_valid_repo(value):
        raise vol.Invalid("repo는 'owner/name' 형식이어야 합니다.")
    return value


def _check_ref(ref: Any) -> str:
    """git 참조명(브랜치/태그/SHA)으로 불가능한 값은 ValueError."""
    if (
        not isinstance(ref, str)
        or not ref
        or ".." in ref
        or ref.startswith("/")
        or ref.endswith("/")
        or "//" in ref
    ):
        raise ValueError(f"잘못된 ref: {ref!r}")
    return ref


def valid_ref(value: Any) -> str:
    """서비스 스키마용 voluptuous 검증기 (브랜치/ref 입력)."""
    try:
        return _check_ref(value)
    except ValueError as err:
        raise vol.Invalid(str(err)) from err


def ref_path(ref: Any) -> str:
    """URL 경로 세그먼트용 인코딩. 'feature/x'처럼 '/'는 유지한다."""
    return quote(_check_ref(ref), safe="/")


def ref_query(ref: Any) -> str:
    """URL 쿼리 값용 인코딩. '/'를 포함해 모두 인코딩한다."""
    return quote(_check_ref(ref), safe="")


def is_safe_asset_name(name: Any) -> bool:
    """릴리즈 asset 이름이 dest_dir 바로 아래 .js 파일명으로 안전한지 확인한다.

    asset 이름은 외부 저장소가 정하는 값이므로 경로 구분자, 상위 참조,
    널 문자가 들어 있으면 거부한다.
    """
    if not isinstance(name, str) or not name.endswith(".js") or name == ".js":
        return False
    return not any(c in name for c in ("/", "\\", "\x00")) and name not in (".", "..")


# README에 보여 줄 수 있는 그림 파일 형식 (확장자 → MIME 형식)
_README_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}


def readme_image_type(path: Any) -> str | None:
    """저장소 루트 기준 그림 경로면 MIME 형식을, 아니면 None을 돌려준다.

    절대 경로, 상위 참조('..'), 빈 구간, 역슬래시, 널 문자는 거부한다.
    """
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):
        return None
    dot = path.rfind(".")
    return _README_IMAGE_TYPES.get(path[dot:].lower()) if dot > path.rfind("/") else None


def valid_readme_image_path(value: Any) -> str:
    """서비스 스키마용 검증기 (README 그림 경로)."""
    if readme_image_type(value) is None:
        raise vol.Invalid(f"README 그림 경로가 아닙니다: {value!r}")
    return value


def component_path(hass: Any, *parts: str) -> str:
    """hass.config.path(*parts)를 반환하되 마지막 요소(component_id)를 먼저 검증한다.

    예: component_path(hass, "custom_components", component_id)
    잘못된 ID면 경로를 만들기 전에 ValueError를 던져, 호출 측의
    rmtree/copytree가 설정 디렉터리 밖을 건드리지 않게 한다.
    """
    component_id = parts[-1]
    if not is_valid_component_id(component_id):
        raise ValueError(f"잘못된 component_id: {component_id!r}")
    return hass.config.path(*parts)



def normalize_repo_config(repos: list[dict]) -> list[dict]:
    """
    active 필드가 없는 항목에 active=True를 명시적으로 추가.

    __init__.py(시작 시 정규화)와 services.py(서비스 호출 시 정규화)
    양쪽에서 사용하므로 순환 import를 피하기 위해 helpers.py에 위치.
    """
    result = []
    for r in repos:
        item = dict(r)
        if "active" not in item:
            item["active"] = True
        result.append(item)
    return result


def drop_invalid_branch_entries(repos: list[dict]) -> tuple[list[dict], list[dict]]:
    """branch가 git 참조명으로 불가능한 항목을 걸러 (남은 항목, 제거된 항목)을 돌려준다.

    모든 서비스 스키마가 비정상 branch를 거부하므로, 예전에 저장된 이런 항목은
    서비스로 지울 수 없다. branch 키가 없는 오래된 항목은 기본값 "main"으로 본다.
    같은 component_id에서 활성 항목이 제거되고 정상 항목이 정확히 1개 남으면
    remove_repo와 같게 그 항목을 활성화한다. 입력은 변경하지 않는다.
    """
    kept: list[dict] = []
    dropped: list[dict] = []
    for r in repos:
        try:
            _check_ref(r.get("branch", "main"))
        except ValueError:
            dropped.append(r)
        else:
            kept.append(dict(r))

    for bad in dropped:
        component_id = bad.get("component_id")
        if component_id is None or not bad.get("active", True):
            continue
        siblings = [r for r in kept if r.get("component_id") == component_id]
        if len(siblings) == 1:
            siblings[0]["active"] = True
    return kept, dropped


# ------------------------------------------------------------------
# 변경 작업 직렬화 락
# ------------------------------------------------------------------

# hass.data[DOMAIN]은 entry_id → entry_data 구조이므로 락은 별도 키에 둔다.
_MUTATION_LOCK_KEY = f"{DOMAIN}_mutation_lock"
_MUTATION_OWNER_KEY = f"{DOMAIN}_mutation_lock_owner"


def mutation_lock(hass: HomeAssistant) -> asyncio.Lock:
    """설치·삭제·저장소 변경 작업과 주기 폴링이 함께 쓰는 락을 돌려줍니다.

    이 작업들은 await 사이에 entry.data, store, 설치 디렉터리를 읽고 쓰므로
    한 번에 하나씩만 실행해야 한다. 서비스 호출, update 엔티티의 설치, coordinator
    폴링이 같은 락을 쓰도록 hass 단위로 하나만 만든다. 통합을 다시 불러오는 동안
    실행 중인 작업이 있을 수 있으므로 언로드 때 지우지 않는다.
    """
    lock = hass.data.get(_MUTATION_LOCK_KEY)
    if lock is None:
        lock = hass.data[_MUTATION_LOCK_KEY] = asyncio.Lock()
    return lock


@asynccontextmanager
async def hold_mutation_lock(hass: HomeAssistant) -> AsyncIterator[None]:
    """변경 작업 락을 잡습니다. 지금 작업(task)이 이미 잡고 있으면 그대로 진행합니다.

    asyncio.Lock은 재진입되지 않으므로, 변경 작업이 락을 잡은 채 같은 작업 안에서
    coordinator.async_refresh()를 부르면 폴링이 락을 기다리며 교착한다. 그래서 락을
    잡은 작업을 기록해 두고, 같은 작업에서 다시 들어오면 기다리지 않는다. 다른
    작업(주기 폴링 등)은 락이 풀릴 때까지 기다린다.
    """
    task = asyncio.current_task()
    lock = mutation_lock(hass)
    if lock.locked() and hass.data.get(_MUTATION_OWNER_KEY) is task:
        yield
        return
    async with lock:
        hass.data[_MUTATION_OWNER_KEY] = task
        try:
            yield
        finally:
            hass.data.pop(_MUTATION_OWNER_KEY, None)
