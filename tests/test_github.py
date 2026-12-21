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
# 3-1. 커밋 SHA를 대상으로 만든 릴리즈 (main 에서 도는 릴리스 워크플로가 --target <SHA>로 만듦)
#      SHA 릴리즈는 기본 브랜치의 릴리즈로 본다. 다른 브랜치는 지금처럼 이름이 같은 릴리즈만 본다.
# ══════════════════════════════════════════════════════════════════════

RELEASE_SHA = "a" * 40
REPO_INFO = (200, {"full_name": "Murianwind/private_hacs", "default_branch": "main"})


def _release(tag: str, target: str) -> dict:
    return {"tag_name": tag, "target_commitish": target,
            "html_url": f"https://github.com/x/releases/tag/{tag}", "body": "", "name": tag}


def _make_routed_client(routes: dict):
    """URL 끝(쿼리 제외)이 맞는 응답을 고르는 GitHubClient. 호출한 URL은 client.calls에 쌓인다.

    응답 자리에 목록을 두면 호출할 때마다 앞에서부터 하나씩 쓴다(폴링마다 다른 응답).
    """
    session = MagicMock()
    calls: list[str] = []

    @asynccontextmanager
    async def _get(url, *args, **kwargs):
        calls.append(url)
        path = url.split("?", 1)[0]
        found = next((resp for suffix, resp in routes.items() if path.endswith(suffix)), (404, {}))
        status, data = found.pop(0) if isinstance(found, list) else found
        resp = MagicMock()
        resp.status = status
        resp.json = AsyncMock(return_value=data)
        yield resp

    session.get = _get
    client = GitHubClient(token="test_token", session=session)
    client.calls = calls
    return client


def _repo_info_calls(client) -> int:
    return sum(url.split("?", 1)[0].endswith("/repos/Murianwind/private_hacs") for url in client.calls)


@pytest.mark.asyncio
async def test_resolve_latest__given_newest_release_targets_sha__when_default_branch__then_returns_that_release():
    """
    Given: 최신 릴리즈의 target_commitish가 커밋 SHA, 그 전 릴리즈는 "main" 대상, 기본 브랜치는 main
    When:  resolve_latest(branch="main") 호출
    Then:  최신 SHA 릴리즈를 type="release"로 돌려줌 (예전 "main" 릴리즈로 내려가지 않음)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA), _release("v3.0.4", "main")]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["type"] == "release"
    assert result["version"] == "v3.0.6"


@pytest.mark.asyncio
async def test_resolve_latest__given_newer_sha_release__when_other_branch__then_keeps_its_own_release():
    """
    Given: 최신 릴리즈는 SHA 대상(기본 브랜치 main 의 릴리즈), 그 전 릴리즈는 "test" 대상
    When:  resolve_latest(branch="test") 호출
    Then:  main 의 SHA 릴리즈는 고르지 않고 "test" 릴리즈를 돌려줌
           (test 가 main 에서 갈라졌거나 main 을 merge 해서 그 커밋을 품고 있어도 test 의 코드가 아님)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA), _release("v3.0.0-test", "test")]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result["type"] == "release"
    assert result["version"] == "v3.0.0-test"


@pytest.mark.asyncio
async def test_resolve_latest__given_only_sha_releases__when_other_branch__then_falls_through_to_tag():
    """
    Given: SHA 대상 릴리즈만 있음
    When:  resolve_latest(branch="test") 호출
    Then:  릴리즈로 고르지 않고 지금처럼 태그 단계로 넘어감
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA)]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
        "/tags": (200, [{"name": "v3.0.6"}]),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "test")

    assert result["type"] == "tag"


@pytest.mark.asyncio
async def test_resolve_latest__given_branch_release_first__when_called__then_does_not_look_up_default_branch():
    """
    Given: 최신 릴리즈의 target_commitish가 브랜치 이름 "main"
    When:  resolve_latest(branch="main") 호출
    Then:  저장소 정보(기본 브랜치)를 묻지 않고 바로 그 릴리즈를 돌려줌 (폴링마다 호출이 늘지 않음)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.5", "main"), _release("v3.0.4", RELEASE_SHA)]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["version"] == "v3.0.5"
    assert _repo_info_calls(client) == 0


@pytest.mark.asyncio
async def test_resolve_latest__given_sha_releases__when_polled_twice__then_looks_up_default_branch_once():
    """
    Given: SHA 대상 릴리즈 여러 개
    When:  resolve_latest 를 두 번(두 번의 폴링) 호출
    Then:  기본 브랜치는 저장소마다 한 번만 조회함 (같은 클라이언트가 기억)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.7", "b" * 40), _release("v3.0.6", RELEASE_SHA)]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
    })
    for _ in range(2):
        result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")
        assert result["version"] == "v3.0.7"

    assert _repo_info_calls(client) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429, 500, 503])
async def test_resolve_latest__given_default_branch_lookup_fails__when_called__then_returns_none(status):
    """
    Given: SHA 릴리즈를 판단하려고 저장소 정보를 물었는데 일시 오류(호출 한도·서버 오류)
    When:  resolve_latest 호출
    Then:  예전 릴리즈나 태그로 넘어가지 않고 None (코디네이터가 이전 값을 유지해 다운그레이드가 업데이트로 보이지 않음)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA), _release("v3.0.4", "main")]),
        "/repos/Murianwind/private_hacs": (status, {}),
        "/tags": (200, [{"name": "v3.0.4"}]),
    })
    assert await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main") is None


@pytest.mark.asyncio
async def test_resolve_latest__given_default_branch_lookup_fails_once__when_polled_again__then_retries_and_returns_release():
    """
    Given: 첫 폴링에서는 기본 브랜치 조회가 503, 다음 폴링에서는 200
    When:  같은 클라이언트로 resolve_latest 를 두 번 호출
    Then:  첫 번째는 None, 두 번째는 SHA 릴리즈 (실패는 기억하지 않고 다시 조회)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA)]),
        "/repos/Murianwind/private_hacs": [(503, {}), REPO_INFO],
    })
    assert await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main") is None
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["version"] == "v3.0.6"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 502, 503])
async def test_resolve_latest__given_release_list_temporarily_fails__when_called__then_returns_none(status):
    """
    Given: 릴리즈 목록 조회만 일시 오류(호출 한도·서버 오류)이고 태그 조회는 성공
    When:  resolve_latest 호출
    Then:  태그로 넘어가지 않고 None (첫 태그가 최신 릴리즈처럼 골리지 않고 이전 값 유지)
    """
    client = _make_routed_client({
        "/releases": (status, {}),
        "/tags": (200, [{"name": "v1.0.0"}]),
    })
    assert await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_resolve_latest__given_tag_list_temporarily_fails__when_called__then_returns_none(status):
    """
    Given: 고를 릴리즈가 없고(빈 목록) 태그 조회가 일시 오류, 브랜치 조회는 성공
    When:  resolve_latest 호출
    Then:  type="branch"가 아니라 None (release 모드가 commit 모드로 바뀌어 저장되지 않게 이전 값 유지)
    """
    client = _make_routed_client({
        "/releases": (200, []),
        "/tags": (status, {}),
        "/branches/main": (200, BRANCH_MAIN_RESP),
    })
    assert await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main") is None


@pytest.mark.asyncio
async def test_resolve_latest__given_default_branch_lookup_rejects_token__when_called__then_raises_auth_error():
    """
    Given: 저장소 정보 조회에서 토큰이 거부됨(401)
    When:  resolve_latest 호출
    Then:  다른 401과 같이 GitHubAuthError (재인증 흐름으로 이어짐)
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v3.0.6", RELEASE_SHA)]),
        "/repos/Murianwind/private_hacs": (401, {}),
    })
    with pytest.raises(GitHubAuthError):
        await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")


@pytest.mark.asyncio
async def test_resolve_latest__given_non_sha_target_of_other_branch__when_called__then_does_not_look_up_default_branch():
    """
    Given: target_commitish가 다른 브랜치 이름("dev")인 릴리즈만 있음
    When:  resolve_latest(branch="main") 호출
    Then:  브랜치 이름은 SHA가 아니므로 저장소 정보를 묻지 않고 태그 단계로 넘어감
    """
    client = _make_routed_client({
        "/releases": (200, [_release("v2.0.0-dev", "dev")]),
        "/repos/Murianwind/private_hacs": REPO_INFO,
        "/tags": (200, [{"name": "v1.0.0"}]),
    })
    result = await client.resolve_latest("Murianwind/private_hacs", "private_hacs", "main")

    assert result["type"] == "tag"
    assert _repo_info_calls(client) == 0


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
