"""
tests/test_github.py
GitHub API 클라이언트 단위 테스트

Given/When/Then(BDD Gherkin) 형식으로 작성.
모든 HTTP 호출은 aiohttp.ClientSession을 목업하여 실제 네트워크 없이 실행.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from contextlib import asynccontextmanager

from homeassistant.exceptions import ConfigEntryAuthFailed

# 테스트 대상
# sys.path는 conftest.py에서 설정됩니다.

from custom_components.private_hacs.github import GitHubClient, GitHubAuthError


# ──────────────────────────────────────────────
# 헬퍼: HTTP 응답 목업
# ──────────────────────────────────────────────

def _mock_response(status: int, json_data=None):
    """aiohttp 응답 목업 — async context manager 지원."""
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data or [])
    resp.read = AsyncMock(return_value=b"")

    @asynccontextmanager
    async def _cm(*args, **kwargs):
        yield resp

    return _cm


def _make_client(responses: list):
    """순서대로 responses를 반환하는 GitHubClient 생성."""
    session = MagicMock()
    call_count = [0]

    @asynccontextmanager
    async def _get(*args, **kwargs):
        idx = call_count[0]
        call_count[0] += 1
        status, data = responses[idx] if idx < len(responses) else (404, {})
        resp = MagicMock()
        resp.status = status
        resp.json = AsyncMock(return_value=data)
        yield resp

    session.get = _get
    return GitHubClient(token="test_token", session=session)


RELEASES_WITH_MAIN = [
    {"tag_name": "v2.0.0", "target_commitish": "main", "html_url": "https://github.com/x/releases/tag/v2.0.0",
     "body": "release note", "published_at": "2024-01-01T00:00:00Z", "prerelease": False, "name": "v2.0.0"},
    {"tag_name": "v1.0.0", "target_commitish": "main", "html_url": "https://github.com/x/releases/tag/v1.0.0",
     "body": "", "published_at": "2023-01-01T00:00:00Z", "prerelease": False, "name": "v1.0.0"},
]

RELEASES_WITH_TEST = [
    {"tag_name": "v2.0.0-test", "target_commitish": "test",
     "html_url": "https://github.com/x/releases/tag/v2.0.0-test",
     "body": "", "published_at": "2024-01-02T00:00:00Z", "prerelease": True, "name": "v2.0.0-test"},
    {"tag_name": "v2.0.0", "target_commitish": "main",
     "html_url": "https://github.com/x/releases/tag/v2.0.0",
     "body": "", "published_at": "2024-01-01T00:00:00Z", "prerelease": False, "name": "v2.0.0"},
]

SHA_MAIN = "aaabbbccc111"
SHA_TEST = "dddeeefff222"

BRANCH_MAIN_RESP = {"commit": {"sha": SHA_MAIN}, "name": "main"}
BRANCH_TEST_RESP = {"commit": {"sha": SHA_TEST}, "name": "test"}


# ══════════════════════════════════════════════════════════════════════
# 1. 릴리즈가 있는 저장소 — main 브랜치 (릴리즈 추적)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_repo_with_releases__when_main_branch__then_returns_release_info():
    """
    Given: main 브랜치 대상 릴리즈가 있는 저장소
    When:  resolve_latest(branch="main") 호출
    Then:  type="release", version=태그명, release_url 포함 반환
    """
    client = _make_client([(200, RELEASES_WITH_MAIN)])
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result is not None
    assert result["type"] == "release"
    assert result["version"] == "v2.0.0"
    assert "releases/tag/v2.0.0" in result["release_url"]
    assert result["commit_sha"] is None


@pytest.mark.asyncio
async def test_resolve_latest__given_repo_with_mixed_releases__when_test_branch__then_returns_only_test_release():
    """
    Given: main + test 브랜치 각각 대상 릴리즈가 있는 저장소
    When:  resolve_latest(branch="test") 호출
    Then:  test 브랜치 릴리즈만 반환 (main 릴리즈 간섭 없음)
    """
    client = _make_client([(200, RELEASES_WITH_TEST)])
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result is not None
    assert result["type"] == "release"
    assert result["version"] == "v2.0.0-test"


# ══════════════════════════════════════════════════════════════════════
# 2. 릴리즈 없는 저장소 — 브랜치 HEAD 커밋 추적
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_repo_without_releases_and_tags__when_main_branch__then_returns_branch_commit():
    """
    Given: 릴리즈도 태그도 없는 저장소
    When:  resolve_latest(branch="main") 호출
    Then:  type="branch", commit_sha 포함 반환
    """
    client = _make_client([
        (200, []),           # 릴리즈 없음
        (200, []),           # 태그 없음
        (200, BRANCH_MAIN_RESP),  # 브랜치 HEAD
    ])
    # _get_remote_manifest_version 목업
    client._get_remote_manifest_version = AsyncMock(return_value=None)

    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result is not None
    assert result["type"] == "branch"
    assert result["commit_sha"] == SHA_MAIN
    assert "commits/main" in result["release_url"]


@pytest.mark.asyncio
async def test_resolve_branch_latest__given_any_repo__when_test_branch__then_returns_branch_head_sha():
    """
    Given: 릴리즈 존재 여부와 무관한 저장소
    When:  resolve_branch_latest(branch="test") 호출 (커밋 추적 모드)
    Then:  test 브랜치 HEAD SHA 반환
    """
    client = _make_client([(200, BRANCH_TEST_RESP)])
    client._get_remote_manifest_version = AsyncMock(return_value=None)

    result = await client.resolve_branch_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result is not None
    assert result["type"] == "branch"
    assert result["commit_sha"] == SHA_TEST
    assert "commits/test" in result["release_url"]


# ══════════════════════════════════════════════════════════════════════
# 3. 브랜치 간 릴리즈 간섭 방지
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_only_main_releases__when_test_branch__then_falls_through_to_commit():
    """
    Given: main 브랜치 대상 릴리즈만 있는 저장소
    When:  resolve_latest(branch="test") 호출
    Then:  main 릴리즈 무시 → 태그 → 브랜치 HEAD 순 fallthrough
    """
    client = _make_client([
        (200, RELEASES_WITH_MAIN),  # main 릴리즈만 존재
        (200, []),                  # 태그 없음
        (200, BRANCH_TEST_RESP),    # test HEAD
    ])
    client._get_remote_manifest_version = AsyncMock(return_value=None)

    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result is not None
    assert result["type"] == "branch"
    assert result["commit_sha"] == SHA_TEST


# ══════════════════════════════════════════════════════════════════════
# 3-1. 커밋 SHA를 대상으로 만든 릴리즈 (릴리스 워크플로가 --target <SHA>로 만듦)
# ══════════════════════════════════════════════════════════════════════

RELEASE_SHA = "a" * 40
OTHER_SHA = "b" * 40


def _release(tag: str, target: str) -> dict:
    return {"tag_name": tag, "target_commitish": target,
            "html_url": f"https://github.com/x/releases/tag/{tag}", "body": "", "name": tag}


def _make_routed_client(routes: dict):
    """URL에 든 조각으로 응답을 고르는 GitHubClient. 호출한 URL은 client.calls에 쌓인다."""
    session = MagicMock()
    calls: list[str] = []

    @asynccontextmanager
    async def _get(url, *args, **kwargs):
        calls.append(url)
        status, data = next(
            (resp for fragment, resp in routes.items() if fragment in url), (404, {})
        )
        resp = MagicMock()
        resp.status = status
        resp.json = AsyncMock(return_value=data)
        yield resp

    session.get = _get
    client = GitHubClient(token="test_token", session=session)
    client.calls = calls
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("compare_status", ["ahead", "identical"])
async def test_resolve_latest__given_sha_release_in_branch_history__when_called__then_returns_that_release(compare_status):
    """
    Given: 최신 릴리즈의 target_commitish가 커밋 SHA이고, 그 커밋이 main 이력에 있음
           (compare SHA...main이 ahead=브랜치가 앞섬, identical=같은 커밋)
    When:  resolve_latest(branch="main") 호출
    Then:  그 릴리즈를 type="release"로 돌려줌
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA), _release("v3.0.4", "main")]),
        f"/compare/{RELEASE_SHA}...main": (200, {"status": compare_status}),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["type"] == "release"
    assert result["version"] == "v3.0.6"


@pytest.mark.asyncio
@pytest.mark.parametrize("compare", [(200, {"status": "diverged"}), (200, {"status": "behind"}), (404, {})],
                         ids=["diverged", "behind", "not-found"])
async def test_resolve_latest__given_sha_release_outside_branch__when_called__then_skips_to_next_branch_release(compare):
    """
    Given: 최신 릴리즈의 대상 커밋이 test 브랜치 이력에 없음(갈라짐·브랜치가 뒤처짐·커밋 없음),
           그다음 릴리즈는 target_commitish가 "test"
    When:  resolve_latest(branch="test") 호출
    Then:  SHA 릴리즈는 건너뛰고 test 대상 릴리즈를 돌려줌
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA), _release("v3.0.0-test", "test")]),
        f"/compare/{RELEASE_SHA}...test": compare,
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result["type"] == "release"
    assert result["version"] == "v3.0.0-test"


@pytest.mark.asyncio
async def test_resolve_latest__given_compare_rejects_token__when_called__then_raises_auth_error():
    """
    Given: SHA 릴리즈의 커밋 비교에서 토큰이 거부됨(401)
    When:  resolve_latest 호출
    Then:  다른 401과 같이 GitHubAuthError (재인증 흐름으로 이어짐)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA)]),
        "/compare/": (401, {}),
    })
    with pytest.raises(GitHubAuthError):
        await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")


@pytest.mark.asyncio
async def test_resolve_latest__given_branch_release_first__when_called__then_does_not_compare_commits():
    """
    Given: 최신 릴리즈의 target_commitish가 브랜치 이름 "main"
    When:  resolve_latest(branch="main") 호출
    Then:  커밋 비교 API를 부르지 않고 바로 그 릴리즈를 돌려줌 (폴링마다 호출이 늘지 않음)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.5", "main"), _release("v3.0.4", RELEASE_SHA)]),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["version"] == "v3.0.5"
    assert not any("/compare/" in url for url in client.calls)


@pytest.mark.asyncio
async def test_resolve_latest__given_many_sha_releases_outside_branch__when_called__then_compares_at_most_limit():
    """
    Given: 대상 커밋이 test 이력에 없는 SHA 릴리즈가 비교 한도보다 많음
    When:  resolve_latest(branch="test") 호출
    Then:  커밋 비교는 한도(_MAX_SHA_RELEASE_CHECKS)까지만 하고, 태그 단계로 넘어감
    """
    from custom_components.private_hacs.github import _MAX_SHA_RELEASE_CHECKS

    shas = [f"{i:040x}" for i in range(_MAX_SHA_RELEASE_CHECKS + 2)]
    client = _make_routed_client({
        "/releases": (200, [_release(f"v1.0.{i}", sha) for i, sha in enumerate(shas)]),
        "/compare/": (200, {"status": "diverged"}),
        "/tags": (200, [{"name": "v1.0.0"}]),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert sum("/compare/" in url for url in client.calls) == _MAX_SHA_RELEASE_CHECKS
    assert result["type"] == "tag"


@pytest.mark.asyncio
async def test_resolve_latest__given_non_sha_target_of_other_branch__when_called__then_does_not_compare():
    """
    Given: target_commitish가 다른 브랜치 이름("dev")인 릴리즈만 있음
    When:  resolve_latest(branch="main") 호출
    Then:  브랜치 이름은 커밋 비교 대상이 아님 → 비교 없이 태그 단계로 넘어감
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v2.0.0-dev", "dev")]),
        "/tags": (200, [{"name": "v1.0.0"}]),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["type"] == "tag"
    assert not any("/compare/" in url for url in client.calls)


# ══════════════════════════════════════════════════════════════════════
# 4. 인증 실패 (401)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_invalid_token__when_called__then_raises_auth_error():
    """
    Given: 만료된 GitHub 토큰
    When:  resolve_latest 호출
    Then:  GitHubAuthError(ConfigEntryAuthFailed) 발생
    """
    client = _make_client([(401, {})])

    with pytest.raises(GitHubAuthError):
        await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")


@pytest.mark.asyncio
async def test_resolve_branch_latest__given_invalid_token__when_called__then_raises_auth_error():
    """
    Given: 만료된 GitHub 토큰
    When:  resolve_branch_latest 호출
    Then:  GitHubAuthError 발생
    """
    client = _make_client([(401, {})])

    with pytest.raises(GitHubAuthError):
        await client.resolve_branch_latest("Murianwind/private_hacs", "private_hacs", "main")


# ══════════════════════════════════════════════════════════════════════
# 5. Rate Limit (403)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_rate_limited__when_called__then_returns_none_immediately():
    """
    Given: GitHub API Rate Limit 초과 (403)
    When:  resolve_latest 호출
    Then:  None 반환 (태그/브랜치 추가 호출 없음)
    """
    client = _make_client([(403, {})])
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result is None


# ══════════════════════════════════════════════════════════════════════
# 6. 저장소 없음 (404)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_nonexistent_repo__when_called__then_returns_none():
    """
    Given: 존재하지 않는 저장소
    When:  resolve_latest 호출
    Then:  None 반환 + 경고 로그
    """
    client = _make_client([
        (404, {}),  # 릴리즈 없음
        (404, {}),  # 태그 없음
        (404, {}),  # 브랜치 없음
    ])

    result = await client.resolve_latest("Murianwind/nonexistent", "nonexistent", "main")

    assert result is None


# ══════════════════════════════════════════════════════════════════════
# 7. 태그만 있는 저장소
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_resolve_latest__given_repo_with_tags_only__when_called__then_returns_tag_info():
    """
    Given: 릴리즈는 없고 태그만 있는 저장소
    When:  resolve_latest 호출
    Then:  type="tag", 최신 태그명 반환
    """
    client = _make_client([
        (200, []),                          # 릴리즈 없음
        (200, [{"name": "v1.5.0"}, {"name": "v1.0.0"}]),  # 태그 있음
    ])

    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result is not None
    assert result["type"] == "tag"
    assert result["version"] == "v1.5.0"


# ══════════════════════════════════════════════════════════════════════
# 8. get_releases — target_commitish 포함 반환
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_releases__given_releases_exist__when_called__then_returns_with_target_commitish():
    """
    Given: 여러 릴리즈가 있는 저장소
    When:  get_releases 호출
    Then:  tag_name, target_commitish 포함한 목록 반환
    """
    client = _make_client([(200, RELEASES_WITH_TEST)])

    releases = await client.get_releases("Murianwind/private_hacs")

    assert len(releases) == 2
    assert releases[0]["tag_name"] == "v2.0.0-test"
    assert releases[0]["target_commitish"] == "test"
    assert releases[1]["tag_name"] == "v2.0.0"
    assert releases[1]["target_commitish"] == "main"


# ══════════════════════════════════════════════════════════════════════
# 9. get_repo_info — 인증 실패
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_repo_info__given_invalid_token__when_called__then_raises_auth_error():
    """
    Given: 만료된 GitHub 토큰
    When:  get_repo_info 호출
    Then:  GitHubAuthError 발생
    """
    client = _make_client([(401, {})])

    with pytest.raises(GitHubAuthError):
        await client.get_repo_info("Murianwind/private_hacs")


@pytest.mark.asyncio
async def test_get_repo_info__given_valid_token__when_called__then_returns_repo_data():
    """
    Given: 유효한 토큰, 존재하는 저장소
    When:  get_repo_info 호출
    Then:  저장소 메타데이터 반환
    """
    repo_data = {
        "name": "private_hacs",
        "description": "Private HACS",
        "default_branch": "main",
        "full_name": "Murianwind/private_hacs",
    }
    client = _make_client([(200, repo_data)])

    result = await client.get_repo_info("Murianwind/private_hacs")

    assert result is not None
    assert result["name"] == "private_hacs"
    assert result["default_branch"] == "main"
