"""GitHub 조회 수정 (점검 이슈 #74, #77, #78, #79, #83) — Given/When/Then(BDD)

- #79: 브랜치가 100개를 넘으면 Link 헤더를 따라 다음 페이지도 가져온다.
- #78: 최근 릴리즈 안에 이 브랜치 릴리즈가 없으면 제한된 페이지까지 더 찾는다.
- #74: 초안(draft) 릴리즈는 최신 판정과 버전 선택 목록에서 뺀다.
- #77: README 조회는 404만 '없음'이고 그 밖의 오류는 예외로 알린다.
- #83: 릴리즈 목록 조회는 404만 빈 목록이고 그 밖의 오류는 예외로 알린다.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.private_hacs.github import GitHubApiError, GitHubAuthError, GitHubClient

_REPO = "owner/repo"
_API = "https://api.github.com/repos/owner/repo"


class _Session:
    """URL별 응답을 돌려주는 가짜 세션. 받은 URL을 순서대로 기록한다."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.urls: list[str] = []

    @asynccontextmanager
    async def _get(self, url, **_kwargs):
        self.urls.append(url)
        status, data, headers = self.routes.get(url, (404, {}, {}))
        resp = MagicMock()
        resp.status = status
        resp.json = AsyncMock(return_value=data)
        resp.text = AsyncMock(return_value=str(data))
        resp.headers = headers
        yield resp

    def get(self, url, **kwargs):
        return self._get(url, **kwargs)


def _client(routes):
    session = _Session(routes)
    return GitHubClient(token="t", session=session), session


def _link_next(url: str) -> dict:
    return {"Link": f'<{url}>; rel="next", <{url}>; rel="last"'}


def _rel(tag, target="main", draft=False):
    return {"tag_name": tag, "name": tag, "html_url": f"https://github.com/owner/repo/releases/tag/{tag}",
            "target_commitish": target, "draft": draft, "prerelease": False,
            "published_at": "2026-01-01T00:00:00Z", "body": ""}


# ── #79 브랜치 페이지 ──────────────────────────────────────────────

class TestBranchPaging:

    async def test_given_more_than_100_branches__when_listed__then_all_pages_followed(self):
        """
        Given: 브랜치 첫 페이지 100개와 Link 헤더의 다음 페이지 1개
        When:  get_branches를 부른다
        Then:  두 페이지의 브랜치 101개를 모두 돌려준다
        """
        first = f"{_API}/branches?per_page=100"
        second = f"{_API}/branches?per_page=100&page=2"
        client, session = _client({
            first: (200, [{"name": f"b{i}"} for i in range(100)], _link_next(second)),
            second: (200, [{"name": "b100"}], {}),
        })

        names = await client.get_branches(_REPO)

        assert len(names) == 101 and names[-1] == "b100"
        assert session.urls == [first, second]

    async def test_given_next_link_to_other_host__when_listed__then_not_followed(self):
        """
        Given: Link 헤더가 api.github.com 밖을 가리킴
        When:  get_branches를 부른다
        Then:  첫 페이지만 돌려주고 다른 호스트로 토큰을 보내지 않는다
        """
        first = f"{_API}/branches?per_page=100"
        client, session = _client({
            first: (200, [{"name": "main"}], _link_next("https://evil.example/branches?page=2")),
        })

        assert await client.get_branches(_REPO) == ["main"]
        assert session.urls == [first]

    async def test_given_endless_next_links__when_listed__then_stops_at_page_limit(self):
        """
        Given: 다음 페이지가 끝없이 이어짐 (자기 자신을 가리키는 Link)
        When:  get_branches를 부른다
        Then:  페이지 상한에서 멈춘다
        """
        first = f"{_API}/branches?per_page=100"
        client, session = _client({first: (200, [{"name": "main"}], _link_next(first))})

        await client.get_branches(_REPO)

        assert 1 < len(session.urls) <= 10


# ── #78 #74 릴리즈 선택 ─────────────────────────────────────────────

class TestResolveLatestReleases:

    async def test_given_branch_release_on_second_page__when_resolved__then_found_without_tags(self):
        """
        Given: 첫 페이지 100개가 모두 다른 브랜치(dev) 릴리즈, 둘째 페이지에 main 릴리즈
        When:  main의 최신 버전을 찾는다
        Then:  둘째 페이지의 main 릴리즈를 고르고 태그 목록으로 넘어가지 않는다
        """
        first = f"{_API}/releases?per_page=100"
        second = f"{_API}/releases?per_page=100&page=2"
        client, session = _client({
            first: (200, [_rel(f"d{i}", "dev") for i in range(100)], _link_next(second)),
            second: (200, [_rel("v1.0.0", "main")], {}),
        })

        latest = await client.resolve_latest(_REPO, "comp", "main")

        assert latest["type"] == "release" and latest["version"] == "v1.0.0"
        assert not any("/tags" in u for u in session.urls)

    async def test_given_newest_release_is_draft__when_resolved__then_draft_skipped(self):
        """
        Given: 가장 최근 main 릴리즈가 초안(draft)
        When:  최신 버전을 찾는다
        Then:  초안을 건너뛰고 그다음 공개 릴리즈를 고른다
        """
        first = f"{_API}/releases?per_page=100"
        client, _session = _client({
            first: (200, [_rel("v2.0.0", "main", draft=True), _rel("v1.0.0", "main")], {}),
        })

        latest = await client.resolve_latest(_REPO, "comp", "main")

        assert latest["version"] == "v1.0.0"

    async def test_given_second_page_fails__when_resolved__then_none_not_tag(self):
        """
        Given: 첫 페이지에 main 릴리즈가 없고 둘째 페이지 조회가 503
        When:  최신 버전을 찾는다
        Then:  태그로 넘어가 다른 브랜치 버전을 고르지 않고 None (이전 값 유지)
        """
        first = f"{_API}/releases?per_page=100"
        second = f"{_API}/releases?per_page=100&page=2"
        client, session = _client({
            first: (200, [_rel("d1", "dev")], _link_next(second)),
            second: (503, {}, {}),
        })

        assert await client.resolve_latest(_REPO, "comp", "main") is None
        assert not any("/tags" in u for u in session.urls)


class TestGetReleasesForPicker:

    async def test_given_draft_release__when_listed__then_excluded(self):
        """
        Given: 초안 1개와 공개 릴리즈 1개
        When:  재설치 모달용 get_releases를 부른다
        Then:  초안은 목록에 없다
        """
        url = f"{_API}/releases?per_page=100"
        client, _session = _client({url: (200, [_rel("v2.0.0", draft=True), _rel("v1.0.0")], {})})

        result = await client.get_releases(_REPO, max_count=10)

        assert [r["tag_name"] for r in result] == ["v1.0.0"]

    async def test_given_newest_is_draft__when_one_requested__then_public_release_returned(self):
        """
        Given: 최신 릴리즈는 초안이고 그다음은 공개 릴리즈 (GitHub는 per_page만큼만 돌려줌)
        When:  릴리즈 유무 확인처럼 get_releases(max_count=1)를 부른다
        Then:  초안을 뺀 뒤 공개 릴리즈 1개를 돌려준다 (초안 때문에 '릴리즈 없음'이 되지 않음)
        """
        url = f"{_API}/releases?per_page=100"
        client, _session = _client({url: (200, [_rel("v2.0.0", draft=True), _rel("v1.0.0"), _rel("v0.9.0")], {})})

        result = await client.get_releases(_REPO, max_count=1)

        assert [r["tag_name"] for r in result] == ["v1.0.0"]

    async def test_given_no_releases_404__when_listed__then_empty(self):
        """
        Given: 릴리즈 목록 404
        When:  get_releases를 부른다
        Then:  빈 목록 (릴리즈 없음)
        """
        client, _session = _client({})
        assert await client.get_releases(_REPO) == []

    @pytest.mark.parametrize("status, exc", [(401, GitHubAuthError), (403, GitHubApiError),
                                             (429, GitHubApiError), (500, GitHubApiError)])
    async def test_given_error_status__when_listed__then_raises(self, status, exc):
        """
        Given: 릴리즈 목록 조회가 401·403·429·500
        When:  get_releases를 부른다
        Then:  빈 목록 대신 예외를 던져 '릴리즈가 없습니다'로 잘못 안내하지 않는다
        """
        url = f"{_API}/releases?per_page=100"
        client, _session = _client({url: (status, {}, {})})
        with pytest.raises(exc):
            await client.get_releases(_REPO)


# ── #77 #73 README ──────────────────────────────────────────────────

class TestGetReadme:

    async def test_given_404__when_read__then_none(self):
        """
        Given: README 404
        When:  get_readme
        Then:  None (README 없음)
        """
        client, _session = _client({})
        assert await client.get_readme(_REPO, "main") is None

    @pytest.mark.parametrize("status, exc", [(401, GitHubAuthError), (403, GitHubApiError),
                                             (500, GitHubApiError)])
    async def test_given_error_status__when_read__then_raises(self, status, exc):
        """
        Given: README 조회가 401·403·500
        When:  get_readme
        Then:  '내용 없음' 대신 예외를 던진다
        """
        url = f"{_API}/readme?ref=main"
        client, _session = _client({url: (status, {}, {})})
        with pytest.raises(exc):
            await client.get_readme(_REPO, "main")

    async def test_given_no_branch__when_read__then_default_branch_readme_requested(self):
        """
        Given: 브랜치를 넘기지 않음
        When:  get_readme
        Then:  ref 쿼리 없이 저장소 기본 브랜치의 README를 요청한다
        """
        client, session = _client({})
        await client.get_readme(_REPO)
        assert session.urls == [f"{_API}/readme"]


class TestReadmeService:

    async def test_given_no_branch__when_get_readme_service__then_default_branch_requested(self, hass):
        """
        Given: get_readme 서비스를 branch 없이 호출 (예전 패널·자동화)
        When:  서비스가 실행된다
        Then:  main을 강제하지 않고 branch 없이 조회해 저장소 기본 브랜치의 README를 받는다
        """
        from custom_components.private_hacs import services

        github = MagicMock()
        github.get_readme = AsyncMock(return_value={"content": "# x", "path": "README.md"})
        with patch.object(services, "_require_entry_data", return_value={"github": github}):
            services.async_register_services(hass)
            await hass.services.async_call("private_hacs", "get_readme", {"repo": "owner/repo"},
                                           blocking=True, return_response=True)
        github.get_readme.assert_awaited_once_with("owner/repo", None)
