"""
tests/test_helpers_and_store_extra.py
helpers.py와 store.py 추가 커버리지
"""
from __future__ import annotations

import ast
from pathlib import Path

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


def _attribute_call_names(source: str) -> set[str]:
    """소스 코드에서 `<무엇이든>.이름(...)` 형태로 호출한 메서드 이름을 모은다.

    수신자는 가리지 않는다(`store.x()`, `ed["store"].x()`, `self.x()` 모두 센다).
    이름이 같은 다른 객체의 메서드도 함께 세므로, 사용처가 없는데 통과할 수는
    있어도 사용 중인 메서드를 "사용처 없음"으로 잘못 실패시키지는 않는다.
    """
    return {
        node.func.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }


def _integration_call_names() -> set[str]:
    pkg = Path(RepositoryStore.__module__.replace(".", "/")).parent
    root = Path(__file__).resolve().parents[1] / pkg
    names: set[str] = set()
    for path in root.glob("*.py"):
        names |= _attribute_call_names(path.read_text(encoding="utf-8"))
    return names


@pytest.mark.parametrize(
    "source, expected",
    [
        ("store.async_remove(x)", "async_remove"),
        ('ed["store"].async_remove(x)', "async_remove"),
        ("self.store.get_branch(a, b)", "get_branch"),
        ("await self.async_save()", "async_save"),
    ],
)
def test_attribute_call_names__given_any_receiver__when_scanned__then_method_name_collected(source, expected):
    """
    Given: 변수에 담거나 dict에서 바로 꺼내는 등 여러 형태의 메서드 호출
    When:  호출 이름을 모음
    Then:  수신자 형태와 관계없이 메서드 이름이 잡힘
    """
    assert expected in _attribute_call_names(source)


def test_store_public_methods__given_integration_code__when_scanned__then_every_method_has_a_caller():
    """
    Given: RepositoryStore의 공개 메서드 (사용처 없던 get()/all() 삭제, 이슈 #60)
    When:  통합 코드의 메서드 호출 이름을 모음
    Then:  모든 공개 메서드에 호출하는 곳이 있음 (사용처 없는 접근자가 다시 남지 않음)
    """
    public = {
        name for name, value in vars(RepositoryStore).items()
        if callable(value) and not name.startswith("_")
    }
    assert public - _integration_call_names() == set()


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
