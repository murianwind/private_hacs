"""
tests/test_github_extra.py
GitHubClient 추가 메서드 테스트 — Given/When/Then(BDD) 형식

get_branches, get_readme, get_releases, download_and_install,
_extract_component, uninstall, validate_token 커버리지 확보.
"""
from __future__ import annotations

import base64
import io
import os
import zipfile
import tempfile
import pytest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.private_hacs.github import GitHubClient, GitHubAuthError


def _make_client(responses: list):
    """순서대로 HTTP 응답을 반환하는 GitHubClient."""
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
        resp.read = AsyncMock(return_value=data if isinstance(data, bytes) else b"")
        resp.text = AsyncMock(
            return_value=data if isinstance(data, str) else str(data)
        )
        resp.headers = {}
        yield resp

    session.get = _get
    return GitHubClient(token="test_token", session=session)


# ══════════════════════════════════════════════════════════════════════
# get_branches
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_branches__given_valid_repo__when_called__then_returns_branch_names():
    """
    Given: 브랜치 목록 응답 있음
    When:  get_branches 호출
    Then:  브랜치 이름 목록 반환
    """
    client = _make_client([(200, [{"name": "main"}, {"name": "test"}, {"name": "dev"}])])
    result = await client.get_branches("Murianwind/private_hacs")
    assert result == ["main", "test", "dev"]


@pytest.mark.asyncio
async def test_get_branches__given_api_error__when_called__then_returns_empty_list():
    """
    Given: API 오류 (404)
    When:  get_branches 호출
    Then:  빈 목록 반환
    """
    client = _make_client([(404, {})])
    result = await client.get_branches("Murianwind/private_hacs")
    assert result == []


# ══════════════════════════════════════════════════════════════════════
# get_readme
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_readme__given_readme_exists__when_called__then_returns_decoded_content():
    """
    Given: README가 base64로 인코딩된 응답
    When:  get_readme 호출
    Then:  디코딩된 텍스트 반환
    """
    content = "# Private HACS\n테스트 README"
    encoded = base64.b64encode(content.encode()).decode()
    client = _make_client([(200, {"encoding": "base64", "content": encoded})])
    result = await client.get_readme("Murianwind/private_hacs", "main")
    assert result == {"content": content, "path": "README.md"}  # path가 없는 응답은 루트 README로 본다


@pytest.mark.asyncio
async def test_get_readme__given_no_readme__when_called__then_returns_none():
    """
    Given: README 없음 (404)
    When:  get_readme 호출
    Then:  None 반환
    """
    client = _make_client([(404, {})])
    result = await client.get_readme("Murianwind/private_hacs", "main")
    assert result is None


@pytest.mark.asyncio
async def test_get_readme__given_auth_error__when_called__then_raises():
    """
    Given: 인증 실패 (401)
    When:  get_readme 호출
    Then:  'README 없음'과 구분되도록 인증 오류를 던진다 (점검 이슈 #77)
    """
    client = _make_client([(401, {})])
    with pytest.raises(GitHubAuthError):
        await client.get_readme("Murianwind/private_hacs", "main")


# ══════════════════════════════════════════════════════════════════════
# get_releases
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_releases__given_releases_exist__when_called__then_returns_list():
    """
    Given: 릴리즈 목록 응답
    When:  get_releases 호출
    Then:  tag_name, target_commitish 포함한 목록 반환
    """
    releases = [
        {"tag_name": "v2.0.0", "name": "v2.0.0", "published_at": "2024-01-01T00:00:00Z",
         "html_url": "https://github.com/x/releases/tag/v2.0.0",
         "prerelease": False, "target_commitish": "main"},
        {"tag_name": "v1.0.0", "name": "v1.0.0", "published_at": "2023-01-01T00:00:00Z",
         "html_url": "https://github.com/x/releases/tag/v1.0.0",
         "prerelease": False, "target_commitish": "main"},
    ]
    client = _make_client([(200, releases)])
    result = await client.get_releases("Murianwind/private_hacs")
    assert len(result) == 2
    assert result[0]["tag_name"] == "v2.0.0"
    assert result[0]["target_commitish"] == "main"


@pytest.mark.asyncio
async def test_get_releases__given_no_releases__when_called__then_returns_empty():
    """
    Given: 릴리즈 없음
    When:  get_releases 호출
    Then:  빈 목록 반환
    """
    client = _make_client([(200, [])])
    result = await client.get_releases("Murianwind/private_hacs")
    assert result == []


@pytest.mark.asyncio
async def test_get_releases__given_auth_error__when_called__then_raises():
    """
    Given: 인증 실패 (401)
    When:  get_releases 호출
    Then:  '릴리즈가 없습니다'와 구분되도록 인증 오류를 던진다 (점검 이슈 #83)
    """
    client = _make_client([(401, {})])
    with pytest.raises(GitHubAuthError):
        await client.get_releases("Murianwind/private_hacs")


# ══════════════════════════════════════════════════════════════════════
# _extract_component (동기 메서드 직접 테스트)
# ══════════════════════════════════════════════════════════════════════

def _make_test_zip(component_id: str = "private_hacs") -> bytes:
    """테스트용 zip 파일 생성 — GitHub archive 구조 재현."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"repo-main/custom_components/{component_id}/__init__.py", "# test")
        zf.writestr(f"repo-main/custom_components/{component_id}/manifest.json",
                    '{"domain": "private_hacs", "version": "2.0.0"}')
    return buf.getvalue()


def test_extract_component__given_valid_zip__when_extracted__then_files_copied():
    """
    Given: 올바른 GitHub archive zip
    When:  _extract_component 호출
    Then:  custom_components/private_hacs/ 파일이 dest_dir에 복사됨
    """
    with tempfile.TemporaryDirectory() as dest_dir:
        content = _make_test_zip("private_hacs")
        GitHubClient._extract_component(content, "private_hacs", dest_dir)
        assert os.path.isfile(os.path.join(dest_dir, "__init__.py"))
        assert os.path.isfile(os.path.join(dest_dir, "manifest.json"))


def test_extract_component__given_missing_component_dir__when_extracted__then_raises():
    """
    Given: zip 안에 custom_components/wrong_id/ 경로 없음
    When:  _extract_component 호출
    Then:  RuntimeError 발생
    """
    with tempfile.TemporaryDirectory() as dest_dir:
        content = _make_test_zip("private_hacs")
        with pytest.raises(RuntimeError, match="not found in archive"):
            GitHubClient._extract_component(content, "wrong_id", dest_dir)


def test_extract_component__given_existing_dest__when_extracted__then_replaced():
    """
    Given: dest_dir에 이미 파일 존재
    When:  _extract_component 호출
    Then:  기존 파일 삭제 후 새 파일로 교체
    """
    with tempfile.TemporaryDirectory() as base:
        dest_dir = os.path.join(base, "private_hacs")
        os.makedirs(dest_dir)
        old_file = os.path.join(dest_dir, "old_file.py")
        with open(old_file, "w") as f:
            f.write("old")

        content = _make_test_zip("private_hacs")
        GitHubClient._extract_component(content, "private_hacs", dest_dir)

        assert not os.path.isfile(old_file)
        assert os.path.isfile(os.path.join(dest_dir, "__init__.py"))


# ══════════════════════════════════════════════════════════════════════
# download_and_install
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_download_and_install__given_branch_zip__when_installed__then_extract_called():
    """
    Given: 브랜치 zip 다운로드 성공
    When:  download_and_install 호출
    Then:  _extract_component가 executor로 호출됨
    """
    content = _make_test_zip()
    client = _make_client([(200, content)])

    hass = MagicMock()
    hass.config.path = MagicMock(return_value="/tmp/custom_components/private_hacs")
    hass.async_add_executor_job = AsyncMock()

    await client.download_and_install(hass, "Murianwind/private_hacs", "private_hacs", "main")

    hass.async_add_executor_job.assert_called_once()


@pytest.mark.asyncio
async def test_download_and_install__given_both_urls_fail__when_installed__then_raises():
    """
    Given: branch URL + tag URL 모두 실패
    When:  download_and_install 호출
    Then:  RuntimeError 발생
    """
    client = _make_client([(404, b""), (404, b"")])

    hass = MagicMock()
    hass.config.path = MagicMock(return_value="/tmp/custom_components/private_hacs")
    hass.async_add_executor_job = AsyncMock()

    with pytest.raises(RuntimeError, match="Could not download"):
        await client.download_and_install(hass, "Murianwind/private_hacs", "private_hacs", "main")


# ══════════════════════════════════════════════════════════════════════
# uninstall / _remove_dir
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_uninstall__given_installed_component__when_called__then_remove_dir_called():
    """
    Given: 컴포넌트 설치됨
    When:  uninstall 호출
    Then:  _remove_dir이 executor로 호출됨
    """
    client = GitHubClient(token="test", session=MagicMock())
    hass = MagicMock()
    hass.config.path = MagicMock(return_value="/tmp/custom_components/private_hacs")
    hass.async_add_executor_job = AsyncMock()

    await client.uninstall(hass, "private_hacs")

    hass.async_add_executor_job.assert_called_once()


def test_remove_dir__given_existing_dir__when_called__then_removed():
    """
    Given: 디렉토리 존재
    When:  _remove_dir 호출
    Then:  디렉토리 삭제됨
    """
    with tempfile.TemporaryDirectory() as base:
        target = os.path.join(base, "component")
        os.makedirs(target)
        assert os.path.isdir(target)

        GitHubClient._remove_dir(target)

        assert not os.path.isdir(target)


def test_remove_dir__given_nonexistent_dir__when_called__then_no_error():
    """
    Given: 존재하지 않는 경로
    When:  _remove_dir 호출
    Then:  에러 없이 통과
    """
    GitHubClient._remove_dir("/tmp/nonexistent_private_hacs_test_dir")


# ══════════════════════════════════════════════════════════════════════
# validate_token
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_validate_token__given_valid_token__when_called__then_returns_true():
    """
    Given: 유효한 토큰 (200 응답)
    When:  validate_token 호출
    Then:  True 반환
    """
    client = _make_client([(200, {"login": "Murianwind"})])
    result = await client.validate_token()
    assert result is True


@pytest.mark.asyncio
async def test_validate_token__given_invalid_token__when_called__then_returns_false():
    """
    Given: 만료된 토큰 (401 응답)
    When:  validate_token 호출
    Then:  False 반환
    """
    client = _make_client([(401, {})])
    result = await client.validate_token()
    assert result is False


# ══════════════════════════════════════════════════════════════════════
# get_tree / verify_installed_sha — SHA를 모를 때 파일 비교로 확정
# ══════════════════════════════════════════════════════════════════════

class TestGetTree:

    @pytest.mark.asyncio
    async def test_given_valid_ref__when_called__then_returns_path_to_sha_map(self):
        """
        Given: 정상적인 git tree 응답 (custom_components/private_hacs/ 하위 파일들)
        When:  get_tree 호출
        Then:  {경로: blob_sha} 딕셔너리 반환 (blob만, tree/dir 제외)
        """
        tree_response = {
            "tree": [
                {"path": "custom_components", "type": "tree", "sha": "dirsha1"},
                {"path": "custom_components/private_hacs", "type": "tree", "sha": "dirsha2"},
                {"path": "custom_components/private_hacs/__init__.py", "type": "blob", "sha": "blobsha1"},
                {"path": "custom_components/private_hacs/manifest.json", "type": "blob", "sha": "blobsha2"},
            ],
            "truncated": False,
        }
        client = _make_client([(200, tree_response)])
        result = await client.get_tree("Murianwind/private_hacs", "abc123")

        assert result == {
            "custom_components/private_hacs/__init__.py": "blobsha1",
            "custom_components/private_hacs/manifest.json": "blobsha2",
        }

    @pytest.mark.asyncio
    async def test_given_truncated_response__when_called__then_returns_none(self):
        """
        Given: GitHub가 tree 응답을 잘라서 반환 (truncated=True, 일부 파일 누락)
        When:  get_tree 호출
        Then:  None 반환 — 불완전한 목록을 완전한 것으로 취급하지 않는다
        """
        tree_response = {
            "tree": [
                {"path": "custom_components/private_hacs/__init__.py", "type": "blob", "sha": "blobsha1"},
            ],
            "truncated": True,
        }
        client = _make_client([(200, tree_response)])

        assert await client.get_tree("Murianwind/private_hacs", "abc123") is None

    @pytest.mark.asyncio
    async def test_given_truncated_response__when_called__then_warning_explains_how_to_resolve(self, caplog):
        """
        Given: 잘린 tree 응답
        When:  get_tree 호출
        Then:  경고 로그에 검증 불가 사유와 조치(재설치로 SHA 확정)가 안내된다
        """
        import logging
        client = _make_client([(200, {"tree": [], "truncated": True})])

        with caplog.at_level(logging.WARNING):
            await client.get_tree("Murianwind/private_hacs", "abc123")

        assert any("재설치" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)

    @pytest.mark.asyncio
    async def test_given_response_without_truncated_key__when_called__then_returns_tree(self):
        """
        Given: 'truncated' 키가 없는 정상 응답
        When:  get_tree 호출
        Then:  기존처럼 {경로: blob_sha} 반환 (키 부재를 잘림으로 오인하지 않는다)
        """
        tree_response = {
            "tree": [{"path": "a.py", "type": "blob", "sha": "s1"}],
        }
        client = _make_client([(200, tree_response)])

        assert await client.get_tree("Murianwind/private_hacs", "abc123") == {"a.py": "s1"}

    @pytest.mark.asyncio
    async def test_given_api_error__when_called__then_returns_none(self):
        """
        Given: API 오류 (404 — ref 없음)
        When:  get_tree 호출
        Then:  None 반환
        """
        client = _make_client([(404, {})])
        result = await client.get_tree("Murianwind/private_hacs", "nonexistent")
        assert result is None


class TestGitBlobSha:

    def test_given_known_content__when_hashed__then_matches_git_hash_object(self):
        """
        Given: 알려진 내용 ("test content\n")
        When:  _git_blob_sha 호출
        Then:  실제 git hash-object 결과와 동일한 SHA-1 반환
              (이 값은 `echo -n "test content" | git hash-object --stdin` 등으로 검증 가능한 표준 git blob SHA)
        """
        # "test content\n" 의 잘 알려진 git blob SHA
        content = b"test content\n"
        result = GitHubClient._git_blob_sha(content)
        assert result == "d670460b4b4aece5915caf5c68d12f560a9fe3e4"
        assert len(result) == 40

    def test_given_empty_content__when_hashed__then_returns_known_empty_blob_sha(self):
        """
        Given: 빈 파일
        When:  _git_blob_sha 호출
        Then:  git의 잘 알려진 빈 blob SHA 반환
        """
        result = GitHubClient._git_blob_sha(b"")
        assert result == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


class TestVerifyInstalledSha:

    def _make_client_for_verify(self, tree_response):
        return _make_client([(200, tree_response)])

    @pytest.mark.asyncio
    async def test_given_truncated_tree_with_matching_listed_files__when_verified__then_returns_false(self):
        """
        Given: tree 응답이 잘렸고(truncated=True), 목록에 있는 파일은 로컬과 모두 일치
               (누락된 파일은 검증할 수 없음)
        When:  verify_installed_sha 호출
        Then:  False — 검증하지 못한 채 '일치'로 확정하면 안 된다
        """
        content = b"# init\n"
        tree_response = {
            "tree": [
                {
                    "path": "custom_components/private_hacs/__init__.py",
                    "type": "blob", "sha": GitHubClient._git_blob_sha(content),
                },
            ],
            "truncated": True,
        }
        client = self._make_client_for_verify(tree_response)

        with tempfile.TemporaryDirectory() as comp_dir:
            with open(os.path.join(comp_dir, "__init__.py"), "wb") as f:
                f.write(content)
            hass = MagicMock()
            hass.config.path = MagicMock(return_value=comp_dir)
            hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))

            assert await client.verify_installed_sha(
                hass, "Murianwind/private_hacs", "private_hacs", "abc123"
            ) is False

    @pytest.mark.asyncio
    async def test_given_local_files_match_remote_tree__when_verified__then_returns_true(self):
        """
        Given: 로컬 파일 내용이 원격 HEAD의 blob SHA와 정확히 일치
        When:  verify_installed_sha 호출
        Then:  True 반환 (SHA를 안전하게 확정할 수 있음)
        """
        content_init = b"# init\n"
        content_manifest = b'{"domain": "private_hacs"}\n'
        sha_init = GitHubClient._git_blob_sha(content_init)
        sha_manifest = GitHubClient._git_blob_sha(content_manifest)

        tree_response = {
            "tree": [
                {"path": "custom_components/private_hacs/__init__.py", "type": "blob", "sha": sha_init},
                {"path": "custom_components/private_hacs/manifest.json", "type": "blob", "sha": sha_manifest},
            ],
            "truncated": False,
        }
        client = self._make_client_for_verify(tree_response)

        with tempfile.TemporaryDirectory() as base:
            comp_dir = os.path.join(base, "private_hacs")
            os.makedirs(comp_dir)
            with open(os.path.join(comp_dir, "__init__.py"), "wb") as f:
                f.write(content_init)
            with open(os.path.join(comp_dir, "manifest.json"), "wb") as f:
                f.write(content_manifest)

            hass = MagicMock()
            hass.config.path = MagicMock(return_value=comp_dir)
            hass.async_add_executor_job = AsyncMock(
                side_effect=lambda fn, *a: fn(*a)
            )

            result = await client.verify_installed_sha(
                hass, "Murianwind/private_hacs", "private_hacs", "abc123"
            )

        assert result is True

    @pytest.mark.asyncio
    async def test_given_local_file_differs__when_verified__then_returns_false(self):
        """
        Given: 로컬 파일 내용이 원격 HEAD와 다름 (로컬이 더 오래된 버전)
        When:  verify_installed_sha 호출
        Then:  False 반환 (SHA를 확정할 수 없음 — 안전하게 모름 상태 유지)
        """
        remote_sha = "remoteblobsha1234567890"
        tree_response = {
            "tree": [
                {"path": "custom_components/private_hacs/__init__.py", "type": "blob", "sha": remote_sha},
            ],
            "truncated": False,
        }
        client = self._make_client_for_verify(tree_response)

        with tempfile.TemporaryDirectory() as base:
            comp_dir = os.path.join(base, "private_hacs")
            os.makedirs(comp_dir)
            with open(os.path.join(comp_dir, "__init__.py"), "wb") as f:
                f.write(b"# old content, different from remote\n")

            hass = MagicMock()
            hass.config.path = MagicMock(return_value=comp_dir)
            hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))

            result = await client.verify_installed_sha(
                hass, "Murianwind/private_hacs", "private_hacs", "abc123"
            )

        assert result is False

    @pytest.mark.asyncio
    async def test_given_local_file_missing__when_verified__then_returns_false(self):
        """
        Given: 원격 트리에는 있는 파일이 로컬 디스크에 없음
        When:  verify_installed_sha 호출
        Then:  False 반환
        """
        tree_response = {
            "tree": [
                {"path": "custom_components/private_hacs/__init__.py", "type": "blob", "sha": "somesha"},
                {"path": "custom_components/private_hacs/missing_file.py", "type": "blob", "sha": "anothersha"},
            ],
            "truncated": False,
        }
        client = self._make_client_for_verify(tree_response)

        with tempfile.TemporaryDirectory() as base:
            comp_dir = os.path.join(base, "private_hacs")
            os.makedirs(comp_dir)
            # __init__.py만 만들고 missing_file.py는 만들지 않음
            with open(os.path.join(comp_dir, "__init__.py"), "wb") as f:
                f.write(b"x")

            hass = MagicMock()
            hass.config.path = MagicMock(return_value=comp_dir)
            hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))

            result = await client.verify_installed_sha(
                hass, "Murianwind/private_hacs", "private_hacs", "abc123"
            )

        assert result is False

    @pytest.mark.asyncio
    async def test_given_get_tree_fails__when_verified__then_returns_false(self):
        """
        Given: get_tree가 None 반환 (API 오류)
        When:  verify_installed_sha 호출
        Then:  False 반환 (검증 불가 — 모름 상태 유지)
        """
        client = _make_client([(404, {})])
        hass = MagicMock()

        result = await client.verify_installed_sha(
            hass, "Murianwind/private_hacs", "private_hacs", "abc123"
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_given_no_files_for_component__when_verified__then_returns_false(self):
        """
        Given: 원격 트리에 해당 component_id 경로가 전혀 없음
        When:  verify_installed_sha 호출
        Then:  False 반환
        """
        tree_response = {
            "tree": [
                {"path": "README.md", "type": "blob", "sha": "somesha"},
            ],
            "truncated": False,
        }
        client = self._make_client_for_verify(tree_response)
        hass = MagicMock()

        result = await client.verify_installed_sha(
            hass, "Murianwind/private_hacs", "private_hacs", "abc123"
        )
        assert result is False


# ══════════════════════════════════════════════════════════════════════
# has_any_release_or_tag — commit 모드에서 릴리즈/태그 존재 여부 확인
# ══════════════════════════════════════════════════════════════════════

class TestHasAnyReleaseOrTag:

    @pytest.mark.asyncio
    async def test_given_releases_exist__when_checked__then_returns_true(self):
        """
        Given: 릴리즈가 1개 이상 존재
        When:  has_any_release_or_tag 호출
        Then:  True 반환 (태그 API는 호출할 필요 없이 바로 확정)
        """
        client = _make_client([(200, [{"tag_name": "v1.0.0"}])])
        result = await client.has_any_release_or_tag("Murianwind/private_hacs")
        assert result is True

    @pytest.mark.asyncio
    async def test_given_no_releases_but_tags_exist__when_checked__then_returns_true(self):
        """
        Given: 릴리즈는 없지만 태그는 존재
        When:  has_any_release_or_tag 호출
        Then:  True 반환 (릴리즈 확인 후 태그까지 확인)
        """
        client = _make_client([(200, []), (200, [{"name": "v1.0.0"}])])
        result = await client.has_any_release_or_tag("Murianwind/private_hacs")
        assert result is True

    @pytest.mark.asyncio
    async def test_given_no_releases_and_no_tags__when_checked__then_returns_false(self):
        """
        Given: 릴리즈도 태그도 없음
        When:  has_any_release_or_tag 호출
        Then:  False 반환
        """
        client = _make_client([(200, []), (200, [])])
        result = await client.has_any_release_or_tag("Murianwind/private_hacs")
        assert result is False

    @pytest.mark.asyncio
    async def test_given_api_errors__when_checked__then_returns_false(self):
        """
        Given: 릴리즈/태그 API 모두 오류 응답
        When:  has_any_release_or_tag 호출
        Then:  False 반환 (안전한 기본값)
        """
        client = _make_client([(404, {}), (404, {})])
        result = await client.has_any_release_or_tag("Murianwind/private_hacs")
        assert result is False


# ══════════════════════════════════════════════════════════════════════
# resolve_branch_latest — 실패 응답 처리 (rate limit 등 조용히 묻히지 않도록)
# ══════════════════════════════════════════════════════════════════════

class TestResolveBranchLatest:

    @pytest.mark.asyncio
    async def test_given_valid_branch__when_resolved__then_returns_branch_info(self):
        """
        Given: 정상적인 브랜치 응답
        When:  resolve_branch_latest 호출
        Then:  type="branch"와 commit_sha 포함한 dict 반환
        """
        branch_response = {"commit": {"sha": "abc123abc123def"}}
        manifest_response = {"encoding": "base64", "content": base64.b64encode(b'{}').decode()}
        client = _make_client([(200, branch_response), (200, manifest_response)])
        result = await client.resolve_branch_latest("Murianwind/my_lg", "my_lg", "main")

        assert result["type"] == "branch"
        assert result["commit_sha"] == "abc123abc123def"

    @pytest.mark.asyncio
    async def test_given_rate_limited_403__when_resolved__then_returns_none_and_logs_warning(self, caplog):
        """
        Given: GitHub API가 403(rate limit)으로 응답
        When:  resolve_branch_latest 호출
        Then:  None 반환 (예외 없이). warning 레벨로 로그가 남아야 함
               (debug 레벨은 HA 기본 설정에서 안 보여 실패가 조용히 묻히고
                화면에 예전 값이 "최신"인 것처럼 남는 문제의 재발 방지)
        """
        client = _make_client([(403, {"message": "API rate limit exceeded"})])
        with caplog.at_level("WARNING"):
            result = await client.resolve_branch_latest("Murianwind/my_lg", "my_lg", "main")

        assert result is None
        assert any("resolve_branch_latest" in rec.message and "403" in rec.message for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_given_404_branch_not_found__when_resolved__then_returns_none_and_logs_warning(self, caplog):
        """
        Given: 브랜치를 찾을 수 없음 (404)
        When:  resolve_branch_latest 호출
        Then:  None 반환, warning 레벨 로그 남음
        """
        client = _make_client([(404, {"message": "Branch not found"})])
        with caplog.at_level("WARNING"):
            result = await client.resolve_branch_latest("Murianwind/my_lg", "my_lg", "nonexistent")

        assert result is None
        assert any("resolve_branch_latest" in rec.message for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_given_401_auth_error__when_resolved__then_raises_github_auth_error(self):
        """
        Given: 인증 실패 (401)
        When:  resolve_branch_latest 호출
        Then:  GitHubAuthError 발생 (None 반환이 아니라 명시적 예외)
        """
        client = _make_client([(401, {})])
        with pytest.raises(GitHubAuthError):
            await client.resolve_branch_latest("Murianwind/my_lg", "my_lg", "main")


# ══════════════════════════════════════════════════════════════════════
# get_release_assets — 프론트엔드 카드(plugin)용 릴리즈 asset 조회
# ══════════════════════════════════════════════════════════════════════

class TestGetReleaseAssets:

    @pytest.mark.asyncio
    async def test_given_release_with_js_asset__when_called__then_returns_js_assets_only(self):
        """
        Given: 릴리즈에 .js 파일과 다른 파일(.txt)이 함께 첨부됨
        When:  get_release_assets 호출
        Then:  .js 파일만 {name, url} 형태로 반환한다. 여기서 url은 asset의
               browser_download_url이 아니라 REST API asset 엔드포인트
               (.../releases/assets/{id})다 — browser_download_url은 CDN에
               막 업로드된 asset이 즉시 반영되지 않아 한동안 404를 반환할 수
               있는 반면, API 엔드포인트는 업로드 직후부터 바로 사용 가능하다.
        """
        release_response = {
            "tag_name": "v2.2.4",
            "assets": [
                {
                    "name": "apexcharts-card.js",
                    "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111",
                    "browser_download_url": "https://github.com/x/releases/download/v2.2.4/apexcharts-card.js",
                },
                {
                    "name": "checksum.txt",
                    "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/222",
                    "browser_download_url": "https://github.com/x/releases/download/v2.2.4/checksum.txt",
                },
            ],
        }
        client = _make_client([(200, release_response)])
        result = await client.get_release_assets("murianwind/apexcharts-card", "v2.2.4")

        assert result == [
            {
                "name": "apexcharts-card.js",
                "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111",
            }
        ]

    @pytest.mark.asyncio
    async def test_given_tag_containing_slash__when_called__then_tag_url_encoded(self):
        """
        Given: 릴리즈 태그 이름에 '/'가 포함됨 (예: "releases/2024-01-15")
        When:  get_release_assets 호출
        Then:  요청 URL에 태그가 그대로 여러 경로 세그먼트로 삽입되지 않고
               하나의 경로 세그먼트로 인코딩되어 전달됨 (그렇지 않으면 GitHub가
               {tag} 파라미터를 매칭하지 못해 릴리즈가 실제로 존재해도 404가
               반환됨)
        """
        session = MagicMock()
        requested_urls: list[str] = []

        @asynccontextmanager
        async def _get(url, *args, **kwargs):
            requested_urls.append(url)
            resp = MagicMock()
            resp.status = 200
            resp.json = AsyncMock(return_value={"tag_name": "releases/2024-01-15", "assets": []})
            yield resp

        session.get = _get
        client = GitHubClient(token="test_token", session=session)

        await client.get_release_assets("murianwind/apexcharts-card", "releases/2024-01-15")

        assert len(requested_urls) == 1
        assert requested_urls[0] == (
            "https://api.github.com/repos/murianwind/apexcharts-card/"
            "releases/tags/releases%2F2024-01-15"
        )

    @pytest.mark.asyncio
    async def test_given_release_without_assets__when_called__then_returns_empty_list(self):
        """
        Given: 릴리즈에 asset이 전혀 없음
        When:  get_release_assets 호출
        Then:  빈 목록 반환
        """
        client = _make_client([(200, {"tag_name": "v1.0.0", "assets": []})])
        result = await client.get_release_assets("murianwind/apexcharts-card", "v1.0.0")
        assert result == []

    @pytest.mark.asyncio
    async def test_given_tag_not_found__when_called__then_returns_empty_list(self):
        """
        Given: 해당 태그의 릴리즈가 없음 (404)
        When:  get_release_assets 호출
        Then:  빈 목록 반환 (예외 없이)
        """
        client = _make_client([(404, {})])
        result = await client.get_release_assets("murianwind/apexcharts-card", "nonexistent")
        assert result == []


# ══════════════════════════════════════════════════════════════════════
# download_and_install_plugin / uninstall_plugin — 프론트엔드 카드 설치
# ══════════════════════════════════════════════════════════════════════

class TestDownloadAndInstallPlugin:

    @pytest.mark.asyncio
    async def test_given_release_with_js_asset__when_installed__then_asset_downloaded_and_saved(self):
        """
        Given: 릴리즈에 apexcharts-card.js asset이 하나 존재
        When:  download_and_install_plugin 호출
        Then:  release API 조회 → asset 다운로드 → www/community/{id}/ 에 저장(executor)
        """
        release_response = {
            "tag_name": "v2.2.4",
            "assets": [
                {
                    "name": "apexcharts-card.js",
                    "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111",
                },
            ],
        }
        js_content = b"console.log('apexcharts-card');"
        client = _make_client([(200, release_response), (200, js_content)])

        hass = MagicMock()
        hass.config.path = MagicMock(return_value="/config/www/community/apexcharts-card")
        hass.async_add_executor_job = AsyncMock()

        await client.download_and_install_plugin(
            hass, "murianwind/apexcharts-card", "apexcharts-card", "v2.2.4"
        )

        hass.config.path.assert_called_once_with("www", "community", "apexcharts-card")
        hass.async_add_executor_job.assert_called_once()
        files_arg = hass.async_add_executor_job.call_args[0][1]
        assert files_arg == [("apexcharts-card.js", js_content)]

    @pytest.mark.asyncio
    async def test_given_release_with_js_asset__when_installed__then_returns_saved_filenames(self):
        """
        Given: 릴리즈에 apexcharts-card.js asset이 하나 존재
        When:  download_and_install_plugin 호출
        Then:  저장된 파일명 목록을 반환 (Lovelace 리소스 자동 등록에 사용됨)
        """
        release_response = {
            "tag_name": "v2.2.4",
            "assets": [
                {
                    "name": "apexcharts-card.js",
                    "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111",
                },
            ],
        }
        client = _make_client([(200, release_response), (200, b"console.log(1);")])
        hass = MagicMock()
        hass.config.path = MagicMock(return_value="/config/www/community/apexcharts-card")
        hass.async_add_executor_job = AsyncMock()

        result = await client.download_and_install_plugin(
            hass, "murianwind/apexcharts-card", "apexcharts-card", "v2.2.4"
        )

        assert result == ["apexcharts-card.js"]

    @pytest.mark.asyncio
    async def test_given_asset__when_downloaded__then_uses_api_asset_url_with_octet_stream_accept(self):
        """
        Given: 릴리즈에 apexcharts-card.js asset이 하나 존재
        When:  download_and_install_plugin 호출
        Then:  asset의 browser_download_url이 아니라 REST API asset
               엔드포인트(asset["url"])로 요청하며, Accept 헤더를
               "application/octet-stream"으로 보낸다. browser_download_url은
               asset 업로드 직후 CDN 전파 지연으로 한동안 404를 반환할 수 있어
               실제 운영 환경에서 재현된 문제이고, GitHub가 공식적으로 권장하는
               방식은 API asset 엔드포인트 + Accept: application/octet-stream이다.
        """
        asset_api_url = "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111"
        release_response = {
            "tag_name": "v2.2.4",
            "assets": [{"name": "apexcharts-card.js", "url": asset_api_url}],
        }

        session = MagicMock()
        requests: list[tuple[str, dict]] = []

        @asynccontextmanager
        async def _get(url, headers=None, **kwargs):
            requests.append((url, headers or {}))
            resp = MagicMock()
            resp.status = 200
            resp.json = AsyncMock(return_value=release_response)
            resp.read = AsyncMock(return_value=b"console.log(1);")
            yield resp

        session.get = _get
        client = GitHubClient(token="test_token", session=session)
        hass = MagicMock()
        hass.config.path = MagicMock(return_value="/config/www/community/apexcharts-card")
        hass.async_add_executor_job = AsyncMock()

        await client.download_and_install_plugin(
            hass, "murianwind/apexcharts-card", "apexcharts-card", "v2.2.4"
        )

        assert len(requests) == 2
        download_url, download_headers = requests[1]
        assert download_url == asset_api_url
        assert download_headers.get("Accept") == "application/octet-stream"

    @pytest.mark.asyncio
    async def test_given_release_without_js_asset__when_installed__then_raises(self):
        """
        Given: 릴리즈는 있지만 .js asset이 없음
        When:  download_and_install_plugin 호출
        Then:  RuntimeError 발생 (소스 zip으로는 대체 설치 불가)
        """
        client = _make_client([(200, {"tag_name": "v1.0.0", "assets": []})])
        hass = MagicMock()

        with pytest.raises(RuntimeError, match="asset"):
            await client.download_and_install_plugin(
                hass, "murianwind/apexcharts-card", "apexcharts-card", "v1.0.0"
            )

    @pytest.mark.asyncio
    async def test_given_asset_download_fails__when_installed__then_raises(self):
        """
        Given: asset 목록 조회는 성공하지만 실제 다운로드가 실패(404)
        When:  download_and_install_plugin 호출
        Then:  RuntimeError 발생
        """
        release_response = {
            "tag_name": "v2.2.4",
            "assets": [
                {
                    "name": "apexcharts-card.js",
                    "url": "https://api.github.com/repos/murianwind/apexcharts-card/releases/assets/111",
                },
            ],
        }
        client = _make_client([(200, release_response), (404, b"")])
        hass = MagicMock()

        with pytest.raises(RuntimeError, match="다운로드 실패"):
            await client.download_and_install_plugin(
                hass, "murianwind/apexcharts-card", "apexcharts-card", "v2.2.4"
            )


class TestWritePluginFiles:

    def test_given_files__when_written__then_saved_to_dest_dir(self):
        """
        Given: (파일명, 내용) 목록
        When:  _write_plugin_files 호출
        Then:  dest_dir가 생성되고 각 파일이 저장됨
        """
        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "community", "apexcharts-card")
            GitHubClient._write_plugin_files(
                [("apexcharts-card.js", b"console.log(1);")], dest_dir
            )
            saved = os.path.join(dest_dir, "apexcharts-card.js")
            assert os.path.isfile(saved)
            with open(saved, "rb") as f:
                assert f.read() == b"console.log(1);"

    def test_given_stale_asset_from_previous_release__when_upgraded__then_removed(self):
        """
        Given: 이전 릴리즈가 남긴 파일(apexcharts-card-old.js)이 dest_dir에 이미 있음
        When:  새 릴리즈 asset(apexcharts-card.js)만으로 _write_plugin_files 재호출
        Then:  새 파일만 남고 이전 릴리즈의 파일은 제거됨 (업그레이드 시 asset 이름이
               바뀌거나 사라져도 오래된 파일이 남아 중복 로드되지 않도록)
        """
        with tempfile.TemporaryDirectory() as base:
            dest_dir = os.path.join(base, "community", "apexcharts-card")
            os.makedirs(dest_dir)
            stale_path = os.path.join(dest_dir, "apexcharts-card-old.js")
            with open(stale_path, "wb") as f:
                f.write(b"console.log('old');")

            GitHubClient._write_plugin_files(
                [("apexcharts-card.js", b"console.log('new');")], dest_dir
            )

            assert not os.path.exists(stale_path)
            new_path = os.path.join(dest_dir, "apexcharts-card.js")
            assert os.path.isfile(new_path)
            with open(new_path, "rb") as f:
                assert f.read() == b"console.log('new');"


class TestUninstallPlugin:

    @pytest.mark.asyncio
    async def test_given_installed_plugin__when_uninstalled__then_remove_dir_called(self):
        """
        Given: 프론트엔드 카드가 설치되어 있음
        When:  uninstall_plugin 호출
        Then:  www/community/{component_id} 경로로 _remove_dir이 executor 호출됨
        """
        client = GitHubClient(token="test", session=MagicMock())
        hass = MagicMock()
        hass.config.path = MagicMock(return_value="/config/www/community/apexcharts-card")
        hass.async_add_executor_job = AsyncMock()

        await client.uninstall_plugin(hass, "apexcharts-card")

        hass.config.path.assert_called_once_with("www", "community", "apexcharts-card")
        hass.async_add_executor_job.assert_called_once()
