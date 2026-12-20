"""
tests/test_helpers_and_store_extra.py
helpers.py와 store.py 추가 커버리지
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from custom_components.private_hacs.helpers import normalize_repo_config
from custom_components.private_hacs.store import RepositoryStore


# ══════════════════════════════════════════════════════════════════════
# normalize_repo_config
# ══════════════════════════════════════════════════════════════════════

def test_normalize_repo_config__given_missing_active__when_called__then_defaults_to_true():
    """
    Given: active 필드 없는 레거시 설정
    When:  normalize_repo_config 호출
    Then:  active=True 자동 추가
    """
    repos = [{"repo": "x/y", "component_id": "y", "branch": "main"}]
    result = normalize_repo_config(repos)
    assert result[0]["active"] is True


def test_normalize_repo_config__given_active_false__when_called__then_preserved():
    """
    Given: active=False 명시된 항목
    When:  normalize_repo_config 호출
    Then:  active=False 유지
    """
    repos = [{"repo": "x/y", "component_id": "y", "branch": "main", "active": False}]
    result = normalize_repo_config(repos)
    assert result[0]["active"] is False


def test_normalize_repo_config__given_empty_list__when_called__then_returns_empty():
    """
    Given: 빈 목록
    When:  normalize_repo_config 호출
    Then:  빈 목록 반환
    """
    assert normalize_repo_config([]) == []


def test_normalize_repo_config__given_mixed_list__when_called__then_all_normalized():
    """
    Given: active 있는 항목과 없는 항목 혼재
    When:  normalize_repo_config 호출
    Then:  모두 active 필드 보유
    """
    repos = [
        {"repo": "x/a", "component_id": "a"},
        {"repo": "x/b", "component_id": "b", "active": False},
        {"repo": "x/c", "component_id": "c", "active": True},
    ]
    result = normalize_repo_config(repos)
    assert all("active" in r for r in result)
    assert result[0]["active"] is True
    assert result[1]["active"] is False
    assert result[2]["active"] is True


# ══════════════════════════════════════════════════════════════════════
# RepositoryStore 추가 테스트
# ══════════════════════════════════════════════════════════════════════

def _make_store(data: dict) -> RepositoryStore:
    hass = MagicMock()
    store = RepositoryStore(hass)
    store._data = data
    store._store = MagicMock()
    store._store.async_save = AsyncMock()
    store._store.async_load = AsyncMock(return_value=data)
    return store


def test_store_legacy_accessors__given_store__when_inspected__then_get_and_all_are_removed():
    """
    Given: RepositoryStore (사용처가 없던 레거시 get()/all() 접근자, 이슈 #60)
    When:  공개 메서드를 확인
    Then:  get과 all이 없고, 브랜치 단위 접근자(get_branch)만 남아 있음
    """
    assert not hasattr(RepositoryStore, "get")
    assert not hasattr(RepositoryStore, "all")
    assert callable(getattr(RepositoryStore, "get_branch", None))


@pytest.mark.asyncio
async def test_store_async_load__given_legacy_data__when_loaded__then_migrated():
    """
    Given: 레거시 flat 구조 데이터
    When:  async_load 호출
    Then:  main 브랜치로 마이그레이션
    """
    legacy = {"private_hacs": {"installed_version": "1.0.4"}}
    hass = MagicMock()
    store = RepositoryStore(hass)
    store._store = MagicMock()
    store._store.async_load = AsyncMock(return_value=legacy)

    await store.async_load()

    assert "main" in store._data["private_hacs"]
    assert store._data["private_hacs"]["main"]["installed_version"] == "1.0.4"


@pytest.mark.asyncio
async def test_store_async_load__given_none_data__when_loaded__then_empty():
    """
    Given: 저장된 데이터 없음 (첫 실행)
    When:  async_load 호출
    Then:  _data 빈 dict 유지
    """
    hass = MagicMock()
    store = RepositoryStore(hass)
    store._store = MagicMock()
    store._store.async_load = AsyncMock(return_value=None)

    await store.async_load()

    assert store._data == {}
