"""주기 폴링과 변경 작업의 직렬화 (점검 이슈 #72) — Given/When/Then(BDD)

설치·삭제·저장소 변경은 _mutation_lock으로 한 번에 하나씩 실행된다. 주기 폴링도
store와 coordinator.data를 쓰므로 같은 락 안에서 실행돼야, GitHub 응답을 기다리는
사이에 끝난 설치·삭제 결과를 오래된 값으로 되돌리지 않는다. 변경 작업이 락을 잡은 채
coordinator.async_refresh()를 부르는 경우(같은 작업 안)는 기다리지 않고 바로 실행돼
교착하지 않아야 한다.
"""
from __future__ import annotations

import asyncio

import pytest
from unittest.mock import AsyncMock

from custom_components.private_hacs import services
from custom_components.private_hacs.helpers import mutation_lock
from test_coordinator import _make_coord, _release_latest
from conftest import make_repo_item


async def _yield_many(times: int = 20) -> None:
    for _ in range(times):
        await asyncio.sleep(0)


async def test_given_change_running__when_poll_starts__then_poll_waits_for_change(hass):
    """
    Given: 다른 작업이 변경 작업 락을 잡고 실행 중
    When:  주기 폴링(_async_update_data)이 시작된다
    Then:  락이 풀릴 때까지 GitHub 조회도 store 쓰기도 하지 않는다
    """
    github = AsyncMock()
    github.resolve_latest = AsyncMock(return_value=_release_latest())
    coord = _make_coord(hass, [make_repo_item()], github)
    lock = mutation_lock(hass)

    await lock.acquire()
    task = asyncio.ensure_future(coord._async_update_data())
    try:
        await _yield_many()
        assert not task.done()
        github.resolve_latest.assert_not_called()
        coord.store.async_set_branch.assert_not_called()
    finally:
        lock.release()
    await task
    github.resolve_latest.assert_awaited_once()


async def test_given_poll_waiting_on_github__when_change_called__then_change_waits_for_poll(hass):
    """
    Given: 주기 폴링이 GitHub 응답을 기다리는 중
    When:  변경 작업(_do_uninstall)이 호출된다
    Then:  폴링이 끝날 때까지 시작하지 않는다 (폴링이 삭제 결과를 덮어쓰지 못함)
    """
    gate = asyncio.Event()

    async def _slow_latest(*_args, **_kwargs):
        await gate.wait()
        return _release_latest()

    github = AsyncMock()
    github.resolve_latest = AsyncMock(side_effect=_slow_latest)
    coord = _make_coord(hass, [make_repo_item()], github)
    poll = asyncio.ensure_future(coord._async_update_data())
    await _yield_many()

    started = asyncio.Event()

    @services._serialized
    async def _change(_hass):
        started.set()

    change = asyncio.ensure_future(_change(hass))
    try:
        await _yield_many()
        assert not started.is_set(), "변경 작업이 진행 중인 폴링을 기다리지 않음"
    finally:
        gate.set()
    await poll
    await change
    assert started.is_set()


async def test_given_change_holds_lock__when_it_refreshes_coordinator__then_no_deadlock(hass):
    """
    Given: 변경 작업이 락을 잡고 실행 중
    When:  같은 작업 안에서 coordinator.async_refresh()를 부른다 (설치 직후 갱신 등)
    Then:  기다리지 않고 바로 갱신해 교착하지 않는다
    """
    github = AsyncMock()
    github.resolve_latest = AsyncMock(return_value=_release_latest())
    coord = _make_coord(hass, [make_repo_item()], github)

    @services._serialized
    async def _change(_hass):
        await coord.async_refresh()

    await asyncio.wait_for(_change(hass), timeout=5)
    github.resolve_latest.assert_awaited_once()
    assert not mutation_lock(hass).locked()


async def test_given_change_finished__when_lock_released__then_owner_cleared(hass):
    """
    Given: 변경 작업이 락을 잡았다가 끝남 (예외로 끝난 경우 포함)
    When:  다른 작업이 폴링을 시작한다
    Then:  이전 작업의 소유 기록이 남지 않아 폴링이 정상적으로 락을 잡는다
    """
    github = AsyncMock()
    github.resolve_latest = AsyncMock(return_value=_release_latest())
    coord = _make_coord(hass, [make_repo_item()], github)

    @services._serialized
    async def _failing(_hass):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await _failing(hass)

    await asyncio.wait_for(coord._async_update_data(), timeout=5)
    assert not mutation_lock(hass).locked()
