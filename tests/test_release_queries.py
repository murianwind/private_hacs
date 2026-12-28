"""릴리즈 조회 수정 (점검 이슈 #104, #105, #106, #107) — Given/When/Then(BDD)

- #104: 버전 선택 목록은 그 브랜치를 대상으로 한 릴리즈만 페이지를 넘기며 모은다.
- #105: 저장소 추가 때 릴리즈 확인이 실패하면 '릴리즈 없음'(False)과 구분해 None을 돌려준다.
- #106: 대시보드 asset 조회는 404만 '없음'이고 그 밖의 오류는 예외로 알린다.
- #107: 초안(draft) 릴리즈만 있으면 '릴리즈가 있는 저장소'로 보지 않는다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import make_hass_for_services, make_repo_item, make_store
from custom_components.private_hacs.coordinator import make_entry_key
from custom_components.private_hacs.github import GitHubApiError, GitHubAuthError
from custom_components.private_hacs.services import _do_get_releases, _do_get_repo_info
from test_github_paging_errors import _API, _REPO, _client, _link_next, _rel

_FIRST = f"{_API}/releases?per_page=100"
_SECOND = f"{_API}/releases?per_page=100&page=2"


def _releases_service(client, branch):
    """실제 GitHubClient를 쓰는 get_releases 서비스 환경."""
    repos = [make_repo_item(repo=_REPO, component_id="comp", branch=branch)]
    coord = MagicMock()
    data = {make_entry_key("comp", branch): {"repo": _REPO}}
    hass, _, _, _ = make_hass_for_services(repos, make_store(), client, coord, data)
    return hass


def _tags(result):
    return [r["tag_name"] for r in result["releases"]]


class TestReleasePickerByBranch:

    async def test_given_releases_of_two_branches__when_picker_opened_for_dev__then_only_dev(self):
        """
        Given: main 릴리즈와 dev 릴리즈가 섞여 있음
        When:  dev 브랜치의 버전 선택 목록을 조회한다
        Then:  dev를 대상으로 한 릴리즈만 돌려준다
        """
        client, _session = _client({
            _FIRST: (200, [_rel("v2.0.0", "main"), _rel("v2.1.0-dev", "dev"), _rel("v1.0.0", "main")], {}),
        })

        result = await _do_get_releases(_releases_service(client, "dev"), "comp", "dev")

        assert _tags(result) == ["v2.1.0-dev"]

    async def test_given_branch_releases_only_on_second_page__when_listed__then_found(self):
        """
        Given: 첫 페이지는 모두 main 릴리즈이고 dev 릴리즈는 둘째 페이지에 있음
        When:  dev 목록을 조회한다
        Then:  다음 페이지까지 보고 dev 릴리즈를 돌려준다
        """
        client, _session = _client({
            _FIRST: (200, [_rel(f"m{i}", "main") for i in range(100)], _link_next(_SECOND)),
            _SECOND: (200, [_rel("d1", "dev")], {}),
        })

        result = await _do_get_releases(_releases_service(client, "dev"), "comp", "dev")

        assert _tags(result) == ["d1"]

    async def test_given_sha_target_release__when_listed_for_default_branch__then_included(self):
        """
        Given: 릴리스 워크플로가 커밋 SHA를 대상으로 만든 릴리즈, 기본 브랜치 main
        When:  main 목록과 dev 목록을 조회한다
        Then:  main 목록에만 들어간다 (최신 판정과 같은 규칙)
        """
        routes = {
            _FIRST: (200, [_rel("v3.0.0", "a" * 40)], {}),
            _API: (200, {"default_branch": "main"}, {}),
        }

        main = await _do_get_releases(_releases_service(_client(routes)[0], "main"), "comp", "main")
        dev = await _do_get_releases(_releases_service(_client(routes)[0], "dev"), "comp", "dev")

        assert _tags(main) == ["v3.0.0"]
        assert _tags(dev) == []

    async def test_given_more_than_ten_branch_releases__when_listed__then_newest_ten(self):
        """
        Given: main 릴리즈 12개
        When:  main 목록을 조회한다
        Then:  최신 10개만 돌려준다
        """
        client, _session = _client({_FIRST: (200, [_rel(f"m{i}", "main") for i in range(12)], {})})

        result = await _do_get_releases(_releases_service(client, "main"), "comp", "main")

        assert _tags(result) == [f"m{i}" for i in range(10)]

    async def test_given_second_page_fails__when_listed__then_error_not_partial_list(self):
        """
        Given: 둘째 페이지 조회가 503
        When:  dev 목록을 조회한다
        Then:  '릴리즈 없음'이 아니라 조회 실패로 알린다
        """
        client, _session = _client({
            _FIRST: (200, [_rel("m1", "main")], _link_next(_SECOND)),
            _SECOND: (503, {}, {}),
        })

        with pytest.raises(Exception, match="릴리즈 목록 조회 실패"):
            await _do_get_releases(_releases_service(client, "dev"), "comp", "dev")


class TestRepoInfoReleaseCheck:

    @pytest.mark.parametrize("error", [GitHubApiError("HTTP 429"), RuntimeError("연결 끊김")])
    async def test_given_release_check_fails__when_repo_info__then_has_releases_unknown(self, error):
        """
        Given: 릴리즈 확인이 호출 한도·서버 오류로 실패
        When:  저장소 정보를 조회한다
        Then:  has_releases는 False가 아니라 None(모름)이다
        """
        github = AsyncMock()
        github.get_repo_info = AsyncMock(return_value={"name": "repo", "default_branch": "main"})
        github.get_contents = AsyncMock(return_value=[])
        github.get_branches = AsyncMock(return_value=["main"])
        github.get_releases = AsyncMock(side_effect=error)
        hass, _, _, _ = make_hass_for_services([], make_store(), github)

        result = await _do_get_repo_info(hass, _REPO)

        assert result["has_releases"] is None


class TestReleaseAssetErrors:

    @pytest.mark.parametrize("status,exc", [(401, GitHubAuthError), (403, GitHubApiError),
                                            (429, GitHubApiError), (503, GitHubApiError)])
    async def test_given_error_status__when_assets_listed__then_raises(self, status, exc):
        """
        Given: 태그의 릴리즈 조회가 401·403·429·503
        When:  asset 목록을 조회한다
        Then:  '.js 파일 없음'이 되지 않도록 예외로 알린다
        """
        client, _session = _client({f"{_API}/releases/tags/v1": (status, {}, {})})

        with pytest.raises(exc):
            await client.get_release_assets(_REPO, "v1")

    async def test_given_404__when_assets_listed__then_empty(self):
        """
        Given: 태그에 릴리즈가 없음(404)
        When:  asset 목록을 조회한다
        Then:  빈 목록이다
        """
        client, _session = _client({})

        assert await client.get_release_assets(_REPO, "v1") == []


class TestDraftOnlyIsNotARelease:

    @staticmethod
    def _routes(releases, tags):
        return {
            f"{_API}/releases?per_page=1": (200, releases[:1], {}),
            _FIRST: (200, releases, {}),
            f"{_API}/tags?per_page=1": (200, tags, {}),
        }

    async def test_given_only_draft_releases_and_no_tags__when_checked__then_false(self):
        """
        Given: 초안 릴리즈만 있고 태그가 없음
        When:  릴리즈·태그 존재를 확인한다
        Then:  False
        """
        client, _session = _client(self._routes([_rel("v1", draft=True)], []))

        assert await client.has_any_release_or_tag(_REPO) is False

    async def test_given_draft_then_published__when_checked__then_true(self):
        """
        Given: 초안 뒤에 공개 릴리즈가 있음
        When:  존재를 확인한다
        Then:  True
        """
        client, _session = _client(self._routes([_rel("v2", draft=True), _rel("v1")], []))

        assert await client.has_any_release_or_tag(_REPO) is True

    async def test_given_only_drafts_but_tags__when_checked__then_true(self):
        """
        Given: 초안 릴리즈만 있지만 태그가 있음
        When:  존재를 확인한다
        Then:  태그 확인으로 넘어가 True
        """
        client, _session = _client(self._routes([_rel("v1", draft=True)], [{"name": "v0"}]))

        assert await client.has_any_release_or_tag(_REPO) is True
