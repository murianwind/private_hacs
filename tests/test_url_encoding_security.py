"""
repo/ref URL 삽입 방지 테스트 — Given/When/Then(BDD)

repo, branch, ref는 서비스 입력에서 와서 GitHub API/archive URL에 f-string으로
들어간다. '?', '#', '..' 등이 인코딩 없이 들어가면 의도하지 않은 엔드포인트가
호출되고, 이때 토큰이 Authorization 헤더로 함께 전송된다.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol

from custom_components.private_hacs import services
from custom_components.private_hacs.github import GitHubClient
from custom_components.private_hacs.helpers import (
    is_valid_repo,
    ref_path,
    ref_query,
    valid_repo,
)

VALID_REPOS = ["Murianwind/private_hacs", "a-b/c.d", "o/r_1", "Murianwind/apexcharts-card"]
INVALID_REPOS = [
    "", "a", "a/b/c", "a/..", "../b", "./b", "a/.", "a/b?x=1", "a/b#c", "a b/c",
    "a/b\n", "/b", "a/", "a/b%2e", "a/b;x", None, 1,
]


class TestRepoValidation:
    @pytest.mark.parametrize("value", VALID_REPOS)
    def test_given_owner_name__when_validate__then_accepted(self, value):
        """Given: owner/name 형식 / When: 검증 / Then: 통과"""
        assert is_valid_repo(value) is True
        assert valid_repo(value) == value

    @pytest.mark.parametrize("value", INVALID_REPOS)
    def test_given_malformed_repo__when_validate__then_rejected(self, value):
        """Given: 쿼리/프래그먼트/상위 참조/세그먼트 수 불일치 / When: 검증 / Then: 거부"""
        assert is_valid_repo(value) is False
        with pytest.raises(vol.Invalid):
            valid_repo(value)


class TestRefEncoding:
    def test_given_slash_branch__when_path_encoded__then_slash_kept(self):
        """Given: feature/x y / When: 경로용 인코딩 / Then: '/'는 유지, 공백은 인코딩"""
        assert ref_path("feature/x y") == "feature/x%20y"

    def test_given_special_chars__when_path_encoded__then_escaped(self):
        """Given: '#', '?' 포함 / When: 경로용 인코딩 / Then: 쿼리/프래그먼트로 해석되지 않게 인코딩"""
        assert ref_path("a#b?c") == "a%23b%3Fc"

    def test_given_slash_branch__when_query_encoded__then_slash_escaped(self):
        """Given: feature/x / When: 쿼리용 인코딩 / Then: '/'도 인코딩"""
        assert ref_query("feature/x&y=1") == "feature%2Fx%26y%3D1"

    @pytest.mark.parametrize("value", ["", "..", "a/../b", "a..b", "/a", "a/", "a//b", None])
    @pytest.mark.parametrize("func", [ref_path, ref_query])
    def test_given_invalid_ref__when_encoded__then_value_error(self, func, value):
        """Given: 빈 값/'..'/앞뒤 슬래시/연속 슬래시 / When: 인코딩 / Then: ValueError (git 참조명으로 불가능)"""
        with pytest.raises(ValueError):
            func(value)


class TestServiceSchemas:
    @pytest.mark.parametrize("schema_name,extra", [
        ("_SCHEMA_ADD_REPO", {"name": "n", "component_id": "x"}),
        ("_SCHEMA_GET_REPO_INFO", {}),
        ("_SCHEMA_GET_README", {}),
    ])
    @pytest.mark.parametrize("value", ["a/b?x=1", "../x", "a/b/c", ""])
    def test_given_malformed_repo__when_service_called__then_schema_rejects(
        self, schema_name, extra, value
    ):
        """Given: 형식이 잘못된 repo / When: 스키마 검증 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            getattr(services, schema_name)({"repo": value, **extra})

    @pytest.mark.parametrize("schema_name,extra", [
        ("_SCHEMA_ADD_REPO", {"name": "n", "component_id": "x"}),
        ("_SCHEMA_GET_REPO_INFO", {}),
        ("_SCHEMA_GET_README", {}),
    ])
    def test_given_normal_repo__when_service_called__then_schema_accepts(self, schema_name, extra):
        """Given: 정상 repo / When: 스키마 검증 / Then: 통과"""
        out = getattr(services, schema_name)({"repo": "Murianwind/private_hacs", **extra})
        assert out["repo"] == "Murianwind/private_hacs"


def _recording_client(payload=None, status=200):
    """요청 URL을 기록하는 GitHubClient."""
    urls: list[str] = []
    session = MagicMock()

    @asynccontextmanager
    async def _get(url, **kwargs):
        urls.append(url)
        resp = MagicMock()
        resp.status = status
        resp.json = AsyncMock(return_value=payload if payload is not None else {})
        resp.read = AsyncMock(return_value=b"")
        resp.text = AsyncMock(return_value="")
        resp.headers = {}
        yield resp

    session.get = _get
    return GitHubClient(token="t", session=session), urls


class TestGitHubClientUrls:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method,args", [
        ("get_repo_info", ()),
        ("get_branches", ()),
        ("get_readme", ("main",)),
        ("get_tree", ("abc",)),
        ("resolve_branch_latest", ("x", "main")),
        ("get_release_assets", ("v1",)),
    ])
    async def test_given_malformed_repo__when_requested__then_value_error_and_no_request(
        self, method, args
    ):
        """
        Given: 'a/b?x=1' 같은 repo
        When:  각 조회 메서드 호출
        Then:  ValueError, 네트워크 요청은 하지 않는다 (토큰 유출 방지)
        """
        client, urls = _recording_client()
        with pytest.raises(ValueError):
            await getattr(client, method)("a/b?x=1", *args)
        assert urls == []

    @pytest.mark.asyncio
    async def test_given_branch_with_special_chars__when_branch_latest__then_path_encoded(self):
        """
        Given: 브랜치명 'fix/a#b?c'
        When:  resolve_branch_latest
        Then:  URL의 경로에 인코딩되어 들어가고 '/'는 유지된다
        """
        client, urls = _recording_client(
            {"commit": {"sha": "abcdef1234567"}}
        )
        await client.resolve_branch_latest("o/r", "x", "fix/a#b?c")
        assert urls[0] == "https://api.github.com/repos/o/r/branches/fix/a%23b%3Fc"

    @pytest.mark.asyncio
    async def test_given_ref_with_special_chars__when_readme__then_query_encoded(self):
        """
        Given: 브랜치명 'a&ref=evil'
        When:  get_readme
        Then:  쿼리 값으로 완전히 인코딩되어 다른 파라미터가 끼어들지 않는다
        """
        client, urls = _recording_client()
        await client.get_readme("o/r", "a&ref=evil")
        assert urls[0] == "https://api.github.com/repos/o/r/readme?ref=a%26ref%3Devil"

    @pytest.mark.asyncio
    async def test_given_traversal_ref__when_download_archive__then_value_error_before_request(self):
        """
        Given: ref='../../x'
        When:  _download_archive
        Then:  ValueError, 요청 없음
        """
        client, urls = _recording_client()
        with pytest.raises(ValueError):
            await client._download_archive("o/r", "../../x")
        assert urls == []

    @pytest.mark.asyncio
    async def test_given_ref_with_special_chars__when_download_archive__then_url_encoded(self):
        """
        Given: ref='a#b?c'
        When:  _download_archive (첫 번째 URL이 200이면 성공)
        Then:  archive URL의 ref가 인코딩된다
        """
        client, urls = _recording_client()
        await client._download_archive("o/r", "a#b?c")
        assert urls[0] == "https://github.com/o/r/archive/refs/heads/a%23b%3Fc.zip"


class TestRemoteManifestLookup:
    @pytest.mark.asyncio
    async def test_given_traversal_component_id__when_remote_manifest__then_none_without_request(self):
        """
        Given: component_id='../..' (contents API 경로에 들어가는 값)
        When:  _get_remote_manifest_version
        Then:  None, 요청은 하지 않는다
        """
        client, urls = _recording_client()
        assert await client._get_remote_manifest_version("o/r", "abc", "../..") is None
        assert urls == []


class TestBranchSchemas:
    """GitHub로 나가는 branch/ref 입력은 스키마에서 거부한다 (저장 후 폴링마다 실패하는 것 방지)."""

    BAD = ["..", "", "a//b", "a/../b", "/a", "a/"]

    @pytest.mark.parametrize("value", BAD)
    def test_given_bad_branch__when_add_repo__then_schema_rejects(self, value):
        """Given: 잘못된 branch / When: add_repo 스키마 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            services._SCHEMA_ADD_REPO(
                {"repo": "o/r", "name": "n", "component_id": "x", "branch": value}
            )

    @pytest.mark.parametrize("value", BAD)
    def test_given_bad_branch__when_get_readme__then_schema_rejects(self, value):
        """Given: 잘못된 branch / When: get_readme 스키마 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            services._SCHEMA_GET_README({"repo": "o/r", "branch": value})

    @pytest.mark.parametrize("value", BAD)
    def test_given_bad_new_branch__when_change_branch__then_schema_rejects(self, value):
        """Given: 잘못된 new_branch / When: change_branch 스키마 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            services._SCHEMA_CHANGE_BRANCH(
                {"component_id": "x", "branch": "main", "new_branch": value}
            )

    @pytest.mark.parametrize("value", BAD)
    def test_given_bad_ref__when_install__then_schema_rejects(self, value):
        """Given: 잘못된 ref / When: install 스키마 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            services._SCHEMA_INSTALL({"component_id": "x", "branch": "main", "ref": value})

    @pytest.mark.parametrize("value", ["main", "feature/x", "release-1.2", "fix/a#b", "v1.0.0"])
    def test_given_normal_branch__when_add_repo__then_schema_accepts(self, value):
        """Given: 정상 브랜치명(슬래시/#/점 포함) / When: 스키마 / Then: 통과"""
        out = services._SCHEMA_ADD_REPO(
            {"repo": "o/r", "name": "n", "component_id": "x", "branch": value}
        )
        assert out["branch"] == value

    # (스키마, branch 외 필수 입력) — branch를 받는 모든 서비스 스키마
    BRANCH_SCHEMAS = [
        ("_SCHEMA_INSTALL", {"component_id": "x"}),
        ("_SCHEMA_REMOVE_REPO", {"component_id": "x"}),
        ("_SCHEMA_TOGGLE_BRANCH", {"component_id": "x", "active": True}),
        ("_SCHEMA_SET_UPDATE_MODE", {"component_id": "x", "update_mode": "release"}),
        ("_SCHEMA_CHANGE_BRANCH", {"component_id": "x", "new_branch": "dev"}),
        ("_SCHEMA_GET_RELEASES", {"component_id": "x"}),
    ]

    @pytest.mark.parametrize("schema_name,extra", BRANCH_SCHEMAS)
    @pytest.mark.parametrize("value", BAD)
    def test_given_bad_branch__when_any_branch_service__then_schema_rejects(self, schema_name, extra, value):
        """
        Given: 잘못된 branch (식별자로 받는 서비스 포함)
        When:  install/remove_repo/toggle_branch/set_update_mode/change_branch/get_releases 스키마
        Then:  모두 vol.Invalid (저장소 키로 쓰이거나 GitHub 요청에 들어가기 전에 거부)
        """
        schema = getattr(services, schema_name)
        with pytest.raises(vol.Invalid):
            schema({**extra, "branch": value})

    @pytest.mark.parametrize("schema_name,extra", BRANCH_SCHEMAS)
    def test_given_unquoted_number_branch__when_any_branch_service__then_coerced_to_string(self, schema_name, extra):
        """
        Given: 자동화 YAML에서 따옴표 없이 쓴 숫자 branch (예: branch: 2024)
        When:  branch를 받는 모든 서비스 스키마 (이전에는 cv.string이 문자열로 변환했다)
        Then:  "2024"로 변환되어 통과한다 (기존 입력 호환 유지)
        """
        out = getattr(services, schema_name)({**extra, "branch": 2024})
        assert out["branch"] == "2024"

    @pytest.mark.parametrize("schema_name,extra", BRANCH_SCHEMAS)
    @pytest.mark.parametrize("value", [None, [], {}, ["main"]])
    def test_given_non_scalar_branch__when_any_branch_service__then_schema_rejects(self, schema_name, extra, value):
        """Given: None/리스트/딕셔너리 branch / When: 스키마 / Then: vol.Invalid"""
        with pytest.raises(vol.Invalid):
            getattr(services, schema_name)({**extra, "branch": value})

    @pytest.mark.parametrize("schema_name,extra", BRANCH_SCHEMAS)
    @pytest.mark.parametrize("value", ["main", "feature/x", "release-1.2", "fix/a#b", "v1.0.0"])
    def test_given_normal_branch__when_any_branch_service__then_schema_accepts(self, schema_name, extra, value):
        """Given: 정상 브랜치명 / When: branch를 받는 모든 서비스 스키마 / Then: 통과"""
        out = getattr(services, schema_name)({**extra, "branch": value})
        assert out["branch"] == value


class TestGetContentsPath:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["..", "a/../b", "/etc", "a//b"])
    async def test_given_traversal_path__when_get_contents__then_value_error_without_request(self, path):
        """
        Given: '..' 등이 포함된 path
        When:  get_contents
        Then:  ValueError, 요청 없음 (repo/ref와 같은 수준으로 방어)
        """
        client, urls = _recording_client()
        with pytest.raises(ValueError):
            await client.get_contents("o/r", path)
        assert urls == []

    @pytest.mark.asyncio
    async def test_given_normal_path__when_get_contents__then_requests_encoded_url(self):
        """Given: 'custom_components' / When: get_contents / Then: 그대로 요청"""
        client, urls = _recording_client([])
        await client.get_contents("o/r", "custom_components")
        assert urls == ["https://api.github.com/repos/o/r/contents/custom_components"]

    @pytest.mark.asyncio
    async def test_given_empty_path__when_get_contents__then_requests_root(self):
        """Given: 기본값 '' / When: get_contents / Then: 루트 contents 요청"""
        client, urls = _recording_client([])
        await client.get_contents("o/r")
        assert urls == ["https://api.github.com/repos/o/r/contents/"]
