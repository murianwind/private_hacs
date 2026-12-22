"""
tests/test_service_serialization.py
설치·삭제·저장소 변경 작업의 직렬화 (이슈 #59)

설치, 삭제, 저장소 목록 변경은 await 사이에 entry.data, store, 설치 디렉터리를
읽고 쓴다. 두 작업이 동시에 실행되면 스테이징·백업 교체가 겹치거나 저장소
목록 변경이 서로를 덮어쓸 수 있으므로, 이 작업들은 한 번에 하나씩만 실행돼야 한다.
조회 작업(get_*, refresh)은 막히지 않아야 한다.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from unittest.mock import AsyncMock, MagicMock

from custom_components.private_hacs import services
from custom_components.private_hacs.helpers import mutation_lock
from custom_components.private_hacs.const import CONF_REPOS
from custom_components.private_hacs.coordinator import make_entry_key
from custom_components.private_hacs.update import PrivateHacsUpdateEntity
from conftest import make_hass_for_services, make_repo_item, make_store


_COMPONENT = "korea_gasapp"
_REPO = "Murianwind/korea_gasapp"


def _latest_release(version="v1.0.0"):
    return {
        "type": "release", "version": version, "download_ref": version,
        "release_url": f"https://github.com/x/releases/tag/{version}",
        "release_summary": None, "commit_sha": None, "remote_manifest_version": None,
    }


def _make_setup(with_entry: bool = False):
    """동시 실행을 관찰할 수 있는 설치·삭제 목업을 가진 hass를 만든다."""
    repos = [make_repo_item(repo=_REPO, component_id=_COMPONENT)]
    store = make_store()
    github = AsyncMock()

    coord = MagicMock()
    coord.data = {
        make_entry_key(_COMPONENT, "main"): {
            "repo": _REPO,
            "component_id": _COMPONENT,
            "repo_type": "integration",
            "active": True,
            "latest": _latest_release(),
        }
    }
    hass, entry, _, coord = make_hass_for_services(repos, store, github, coord, coord.data)
    if with_entry:
        return hass, github, entry, coord
    return hass, github


class _OverlapProbe:
    """파일 작업이 동시에 몇 개 실행되는지 기록한다."""

    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.order: list[str] = []

    def file_op(self, name: str, fail: bool = False):
        async def _op(*_args, **_kwargs):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.order.append(f"{name}:start")
            try:
                # 다른 작업이 끼어들 기회를 여러 번 준다
                for _ in range(5):
                    await asyncio.sleep(0)
                if fail:
                    raise RuntimeError("network down")
            finally:
                self.order.append(f"{name}:end")
                self.active -= 1
        return _op


# ══════════════════════════════════════════════════════════════════════
# 동작: 실제 작업이 겹치지 않는다
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_given_same_component__when_installed_twice_concurrently__then_downloads_do_not_overlap():
    """
    Given: 같은 component_id의 설치 서비스가 두 번 동시에 호출됨 (패널 더블 클릭 등)
    When:  두 설치를 동시에 실행
    Then:  두 번째 다운로드·교체는 첫 번째가 끝난 뒤에 시작됨
    """
    hass, github = _make_setup()
    probe = _OverlapProbe()
    github.download_and_install = AsyncMock(side_effect=probe.file_op("install"))

    await asyncio.gather(
        services._do_install(hass, _COMPONENT, "main"),
        services._do_install(hass, _COMPONENT, "main"),
    )

    assert probe.max_active == 1
    assert probe.order == ["install:start", "install:end", "install:start", "install:end"]


@pytest.mark.asyncio
async def test_given_install_in_progress__when_uninstall_called__then_uninstall_waits_for_install():
    """
    Given: 설치가 진행 중
    When:  같은 component_id의 삭제가 끼어듦
    Then:  삭제는 설치가 끝난 뒤에 시작됨
    """
    hass, github = _make_setup()
    probe = _OverlapProbe()
    github.download_and_install = AsyncMock(side_effect=probe.file_op("install"))
    github.uninstall = AsyncMock(side_effect=probe.file_op("uninstall"))

    await asyncio.gather(
        services._do_install(hass, _COMPONENT, "main"),
        services._do_uninstall(hass, _COMPONENT),
    )

    assert probe.max_active == 1
    assert probe.order == ["install:start", "install:end", "uninstall:start", "uninstall:end"]


@pytest.mark.asyncio
async def test_given_first_install_fails__when_second_install_waits__then_second_still_runs():
    """
    Given: 먼저 시작한 설치가 실패함
    When:  뒤이어 기다리던 설치가 있음
    Then:  실패한 작업이 직렬화를 풀어 두 번째 설치가 실행됨 (교착 없음)
    """
    hass, github = _make_setup()
    probe = _OverlapProbe()
    ops = iter([probe.file_op("first", fail=True), probe.file_op("second")])

    async def _download(*args, **kwargs):
        await next(ops)(*args, **kwargs)

    github.download_and_install = AsyncMock(side_effect=_download)

    results = await asyncio.gather(
        services._do_install(hass, _COMPONENT, "main"),
        services._do_install(hass, _COMPONENT, "main"),
        return_exceptions=True,
    )

    assert isinstance(results[0], services.HomeAssistantError)
    assert results[1] is None
    assert probe.order == ["first:start", "first:end", "second:start", "second:end"]


@pytest.mark.asyncio
async def test_given_running_install_cancelled__when_another_install_waits__then_it_runs_and_lock_is_released():
    """
    Given: 설치가 진행 중이고 다른 설치가 기다리는 중
    When:  진행 중인 설치가 취소됨 (HA 종료, 서비스 호출 취소 등)
    Then:  기다리던 설치가 실행되고, 끝난 뒤 락이 풀려 있음
    """
    hass, github = _make_setup()
    started = asyncio.Event()
    calls = 0

    async def _download(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await asyncio.Event().wait()  # 취소될 때까지 멈춤

    github.download_and_install = AsyncMock(side_effect=_download)

    first = asyncio.ensure_future(services._do_install(hass, _COMPONENT, "main"))
    await started.wait()
    second = asyncio.ensure_future(services._do_install(hass, _COMPONENT, "main"))
    await _yield_many()
    assert not second.done()

    first.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await first
    await second

    assert calls == 2
    assert not mutation_lock(hass).locked()


@pytest.mark.asyncio
async def test_given_two_add_repo_calls__when_run_concurrently__then_run_in_turn_and_both_repos_kept():
    """
    Given: 서로 다른 component_id의 저장소 추가가 동시에 호출됨
    When:  두 추가를 동시에 실행
    Then:  두 번째 추가는 첫 번째의 조회·저장·새로고침이 끝난 뒤 시작되고,
           저장된 저장소 목록에 두 저장소가 모두 남음
    """
    hass, github, entry, coord = _make_setup(with_entry=True)
    order: list[str] = []

    async def _repo_info(repo):
        order.append(f"info:{repo}")
        await _yield_many(5)
        return {"name": repo.split("/")[1], "full_name": repo}

    async def _refresh():
        order.append("refresh")
        await _yield_many(5)

    github.get_repo_info = AsyncMock(side_effect=_repo_info)
    coord.async_refresh = AsyncMock(side_effect=_refresh)

    def _add(component_id):
        return services._do_add_repo(
            hass, repo=f"Murianwind/{component_id}", name=component_id,
            component_id=component_id, branch="main",
        )

    await asyncio.gather(_add("alpha"), _add("beta"))

    assert order == ["info:Murianwind/alpha", "refresh", "info:Murianwind/beta", "refresh"]
    saved = {r["component_id"] for r in entry.data[CONF_REPOS]}
    assert {"alpha", "beta"} <= saved


@pytest.mark.asyncio
async def test_given_change_running__when_update_entity_installs__then_it_waits():
    """
    Given: 다른 변경 작업이 직렬화를 잡고 실행 중
    When:  HA 업데이트 엔티티의 설치(async_install)가 호출됨
    Then:  앞선 작업이 끝날 때까지 기다렸다가 설치함
    """
    hass, github = _make_setup()
    entity = MagicMock()
    entity.hass = hass
    entity._component_id = _COMPONENT
    entity._branch = "main"
    entity._context = None  # 사용자 정보 없는 호출(자동화) — 관리자 확인 대상 아님
    lock = mutation_lock(hass)

    await lock.acquire()
    task = asyncio.ensure_future(PrivateHacsUpdateEntity.async_install(entity, None, False))
    try:
        await _yield_many()
        assert not task.done()
        github.download_and_install.assert_not_called()
    finally:
        lock.release()
    await task
    github.download_and_install.assert_awaited_once()


# ══════════════════════════════════════════════════════════════════════
# 범위: 어떤 작업이 직렬화 대상인지 (데이터 기반)
# ══════════════════════════════════════════════════════════════════════

_MUTATING_CALLS = [
    ("install", lambda h: services._do_install(h, _COMPONENT, "main")),
    ("uninstall", lambda h: services._do_uninstall(h, _COMPONENT)),
    ("add_repo", lambda h: services._do_add_repo(
        h, repo="Murianwind/other", name="Other", component_id="other",
        branch="main", update_mode="release", repo_type="integration",
    )),
    ("remove_repo", lambda h: services._do_remove_repo(h, _COMPONENT, "main")),
    ("toggle_branch", lambda h: services._do_toggle_branch(h, _COMPONENT, "main", False)),
    ("set_update_mode", lambda h: services._do_set_update_mode(h, _COMPONENT, "main", "commit")),
    ("change_branch", lambda h: services._do_change_branch(h, _COMPONENT, "main", "dev")),
]

_READ_ONLY_CALLS = [
    ("refresh", lambda h: services._do_refresh(h)),
    ("get_readme", lambda h: services._do_get_readme(h, _REPO, "main")),
    ("get_releases", lambda h: services._do_get_releases(h, _COMPONENT, "main")),
]


async def _yield_many(times: int = 20) -> None:
    for _ in range(times):
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("name, call", _MUTATING_CALLS, ids=[c[0] for c in _MUTATING_CALLS])
async def test_given_another_change_running__when_mutating_service_called__then_it_waits(name, call):
    """
    Given: 다른 변경 작업이 직렬화를 잡고 실행 중
    When:  설치·삭제·저장소 변경 서비스를 호출
    Then:  앞선 작업이 끝날 때까지 시작하지 않고 기다림
    """
    hass, _ = _make_setup()
    lock = mutation_lock(hass)

    await lock.acquire()
    task = asyncio.ensure_future(call(hass))
    try:
        await _yield_many()
        assert not task.done(), f"{name}이(가) 앞선 변경 작업을 기다리지 않음"
    finally:
        lock.release()
        with contextlib.suppress(Exception):
            await task


@pytest.mark.asyncio
@pytest.mark.parametrize("name, call", _READ_ONLY_CALLS, ids=[c[0] for c in _READ_ONLY_CALLS])
async def test_given_change_running__when_read_only_service_called__then_it_is_not_blocked(name, call):
    """
    Given: 변경 작업이 직렬화를 잡고 실행 중
    When:  조회 서비스(get_*, refresh)를 호출
    Then:  기다리지 않고 바로 끝남
    """
    hass, github = _make_setup()
    github.get_readme = AsyncMock(return_value={"content": "# README", "path": "README.md"})
    github.get_releases = AsyncMock(return_value=[])
    lock = mutation_lock(hass)

    await lock.acquire()
    try:
        task = asyncio.ensure_future(call(hass))
        await _yield_many()
        assert task.done(), f"{name}이(가) 변경 작업 때문에 막힘"
        task.result()
    finally:
        lock.release()


def test_given_same_hass__when_lock_requested_twice__then_same_lock_is_shared():
    """
    Given: 같은 hass
    When:  직렬화 락을 두 번 요청 (서비스 호출과 update 엔티티 설치 경로)
    Then:  같은 락을 돌려받아 두 경로가 함께 직렬화됨
    """
    hass, _ = _make_setup()
    assert mutation_lock(hass) is mutation_lock(hass)
