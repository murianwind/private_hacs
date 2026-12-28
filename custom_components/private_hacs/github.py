"""GitHub API client for Private HACS."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from urllib.parse import quote

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from .helpers import (
    component_path,
    is_safe_asset_name,
    is_valid_component_id,
    is_valid_repo,
    ref_path,
    ref_query,
)

_LOGGER = logging.getLogger(__name__)

_GITHUB_API = "https://api.github.com"
# 릴리스 워크플로가 --target 에 넘기는 전체 커밋 SHA (target_commitish 가 브랜치 이름이 아닌 경우)
_FULL_SHA = re.compile(r"[0-9a-f]{40}")

# 비정상 종료로 남은 설치 스테이징/백업 디렉터리를 정리하는 기준(초)
_STALE_STAGING_SECONDS = 3600

# 목록 조회 페이지 상한 (페이지당 100개). 무한히 이어지는 Link 헤더에도 멈추게 한다.
_MAX_BRANCH_PAGES = 10
# 이 브랜치의 릴리즈를 찾을 때 볼 릴리즈 목록 페이지 수 (최근 500개)
_MAX_RELEASE_PAGES = 5

_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


def _next_page_url(resp) -> str | None:
    """Link 헤더의 다음 페이지 주소. GitHub API 주소가 아니면 따르지 않는다(토큰 보호)."""
    link = resp.headers.get("Link")
    match = _LINK_NEXT_RE.search(link) if isinstance(link, str) else None
    if match and match.group(1).startswith(f"{_GITHUB_API}/"):
        return match.group(1)
    return None


def _api_error(what: str, repo: str, status: int) -> Exception:
    """HTTP 오류를 서비스가 사용자에게 전할 예외로 바꾼다 (401은 인증 오류)."""
    if status == 401:
        return GitHubAuthError(
            "GitHub 토큰이 만료되었거나 유효하지 않습니다. 토큰을 재설정해주세요."
        )
    if status == 403:
        return GitHubApiError(
            f"{repo} {what} 실패(HTTP 403): 접근이 거부됐거나 호출 한도를 넘었습니다. 토큰 권한을 확인하세요."
        )
    return GitHubApiError(f"{repo} {what} 실패(HTTP {status}). 잠시 후 다시 시도하세요.")


def _repo(repo: str) -> str:
    """URL에 넣기 전에 'owner/name' 형식을 확인한다 (토큰이 엉뚱한 엔드포인트로 가지 않게)."""
    if not is_valid_repo(repo):
        raise ValueError(f"잘못된 repo: {repo!r}")
    return repo


class GitHubAuthError(ConfigEntryAuthFailed):
    """GitHub 인증 실패 — 토큰이 만료되었거나 유효하지 않습니다."""


class GitHubApiError(Exception):
    """GitHub가 정상 응답을 주지 못함 (서버 오류, 호출 한도 등)."""


class GitHubClient:
    """Authenticated GitHub API client using HA's shared aiohttp session."""

    def __init__(self, token: str | None, session: aiohttp.ClientSession) -> None:
        self._token = token
        self._session = session
        self._default_branches: dict[str, str] = {}  # repo → 기본 브랜치 (드물게 바뀌므로 한 번만 조회)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "HomeAssistant-PrivateHACS",
        }
        if self._token:
            headers["Authorization"] = f"token {self._token}"
        return headers

    # ------------------------------------------------------------------
    # Repository info
    # ------------------------------------------------------------------

    async def get_repo_info(self, repo: str) -> dict | None:
        url = f"{_GITHUB_API}/repos/{_repo(repo)}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 200:
                return await resp.json()
            elif resp.status == 401:
                raise GitHubAuthError(
                    "GitHub 토큰이 만료되었거나 유효하지 않습니다. 토큰을 재설정해주세요."
                )
            elif resp.status == 403:
                _LOGGER.warning("get_repo_info %s — 접근 거부(403). 토큰 권한을 확인하세요.", repo)
            else:
                _LOGGER.debug("get_repo_info %s → %s", repo, resp.status)
            return None

    async def get_branches(self, repo: str) -> list[str]:
        """저장소의 브랜치 이름 목록. 100개가 넘으면 Link 헤더를 따라 다음 페이지도 가져옵니다.

        조회가 실패하면 그때까지 모은 목록을 돌려준다 (첫 페이지 실패면 빈 목록).
        """
        names: list[str] = []
        url: str | None = f"{_GITHUB_API}/repos/{_repo(repo)}/branches?per_page=100"
        for _ in range(_MAX_BRANCH_PAGES):
            async with self._session.get(url, headers=self._headers()) as resp:
                if resp.status != 200:
                    break
                data = await resp.json()
                names.extend(b["name"] for b in data if isinstance(b, dict) and "name" in b)
                url = _next_page_url(resp)
            if not url:
                break
        return names

    async def get_contents(self, repo: str, path: str = "") -> list | dict | None:
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/contents/{ref_path(path) if path else ''}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 200:
                return await resp.json()
            return None

    # ------------------------------------------------------------------
    # 설치된 SHA를 모를 때, 로컬 파일을 원격 HEAD와 비교해 확정 시도
    # ------------------------------------------------------------------

    @staticmethod
    def _git_blob_sha(content: bytes) -> str:
        """Git이 사용하는 blob SHA-1을 계산합니다 (git hash-object와 동일한 결과)."""
        header = f"blob {len(content)}\0".encode()
        return hashlib.sha1(header + content).hexdigest()

    async def get_tree(self, repo: str, ref: str) -> dict[str, str] | None:
        """
        ref(브랜치/커밋)의 전체 파일 트리를 {경로: blob_sha} 형태로 반환합니다.
        Git Trees API(recursive=1) 한 번으로 전체 구조를 가져옵니다.
        조회 실패이거나 응답이 잘린(truncated) 경우에는 None을 반환합니다.
        """
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/git/trees/{ref_path(ref)}?recursive=1"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if data.get("truncated"):
                # 일부 파일이 누락된 목록으로 verify_installed_sha가 '일치'를 확정하지
                # 않도록, 불완전한 응답은 조회 실패(None)로 취급한다.
                _LOGGER.warning(
                    "get_tree %s@%s: 응답이 잘려(truncated) 전체 파일 목록을 얻지 못해 "
                    "설치된 파일을 검증할 수 없습니다. 재설치하면 설치 기록으로 "
                    "커밋 SHA가 확정됩니다.",
                    repo, ref,
                )
                return None
            return {
                item["path"]: item["sha"]
                for item in data.get("tree", [])
                if item.get("type") == "blob"
            }

    async def verify_installed_sha(
        self, hass: HomeAssistant, repo: str, component_id: str, head_sha: str
    ) -> bool:
        """
        디스크에 설치된 컴포넌트 파일들이 원격 head_sha 커밋과
        100% 동일한지 확인합니다.

        방법: head_sha 커밋의 git tree에서 custom_components/{component_id}/
        하위 파일들의 blob SHA 목록을 가져오고, 로컬 파일의 blob SHA를
        직접 계산(git hash-object 알고리즘)해서 전부 일치하는지 비교합니다.

        전부 일치하면 True — 이 경우에만 installed_commit_sha를 head_sha로
        안전하게 확정할 수 있습니다. 하나라도 다르거나 파일이 없으면 False를
        반환하여, 호출 측이 "알 수 없음" 상태를 유지하고 업데이트로 표시하게
        합니다. 즉, 모호할 때는 항상 "업데이트 필요"로 안전하게 처리합니다.
        """
        # 저장된 옵션에 잘못된 component_id가 남아 있어도 폴링이 중단되지 않도록
        # 네트워크 요청 전에 "검증 불가(False)"로 처리한다.
        try:
            local_dir = component_path(hass, "custom_components", component_id)
        except ValueError as err:
            _LOGGER.warning("SHA 검증을 건너뜁니다: %s", err)
            return False

        remote_tree = await self.get_tree(repo, head_sha)
        if remote_tree is None:
            return False

        prefix = f"custom_components/{component_id}/"
        remote_files = {
            path[len(prefix):]: sha
            for path, sha in remote_tree.items()
            if path.startswith(prefix)
        }
        if not remote_files:
            return False

        def _read_and_hash_all() -> dict[str, str] | None:
            local_hashes: dict[str, str] = {}
            for rel_path in remote_files:
                full_path = os.path.join(local_dir, *rel_path.split("/"))
                if not os.path.isfile(full_path):
                    return None
                try:
                    with open(full_path, "rb") as f:
                        content = f.read()
                except OSError:
                    return None
                local_hashes[rel_path] = self._git_blob_sha(content)
            return local_hashes

        local_hashes = await hass.async_add_executor_job(_read_and_hash_all)
        if local_hashes is None:
            return False

        return all(
            local_hashes.get(rel_path) == sha
            for rel_path, sha in remote_files.items()
        )

    async def get_readme(self, repo: str, branch: str | None = None) -> dict | None:
        """README 내용(base64 디코딩)과 저장소 안 경로를 {"content", "path"}로 돌려줍니다.

        branch가 없으면 ref 없이 저장소 기본 브랜치의 README를 조회한다. GitHub는 루트뿐 아니라
        docs/·.github/의 README도 돌려주므로 경로를 함께 넘긴다. README가 없으면(404)
        None이고, 인증·권한·서버 오류는 '내용 없음'과 구분되도록 예외로 알린다.
        """
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/readme"
        if branch:
            url += f"?ref={ref_query(branch)}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                raise _api_error("README 조회", repo, resp.status)
            data = await resp.json()
            if data.get("encoding") == "base64":
                return {
                    "content": base64.b64decode(data["content"]).decode("utf-8"),
                    "path": data.get("path") or "README.md",
                }
            return None

    async def get_file_bytes(
        self, repo: str, path: str, ref: str | None, max_bytes: int
    ) -> bytes | None:
        """저장소 파일 하나의 내용을 돌려줍니다 (최대 max_bytes).

        ref가 없으면 저장소 기본 브랜치에서 읽는다. 파일이 없으면(404) None이고,
        max_bytes보다 크거나 인증·권한·서버 오류면 예외로 알린다.
        """
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/contents/{quote(path, safe='/')}"
        if ref:
            url += f"?ref={ref_query(ref)}"
        headers = {**self._headers(), "Accept": "application/vnd.github.raw"}
        async with self._session.get(url, headers=headers) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                raise _api_error("파일 조회", repo, resp.status)
            data = bytearray()
            # read(n)은 n바이트보다 적게 돌려줄 수 있어 끝까지 조각으로 읽되, 한도를 넘으면 멈춘다.
            async for chunk in resp.content.iter_chunked(64 * 1024):
                data += chunk
                if len(data) > max_bytes:
                    raise GitHubApiError(
                        f"{repo} {path}: 파일이 {max_bytes // (1024 * 1024)}MB보다 커서 읽지 않았습니다."
                    )
            return bytes(data)

    async def get_releases(
        self, repo: str, max_count: int = 10, branch: str | None = None
    ) -> list[dict]:
        """최근 릴리즈(최대 max_count개, 초안 제외)를 돌려줍니다.

        branch 를 주면 최신 버전 판정(_pick_branch_release)과 같은 규칙으로 그 브랜치의
        릴리즈만, 다음 페이지를 넘기며(최대 _MAX_RELEASE_PAGES) 모읍니다.

        릴리즈 목록이 없으면(404) 빈 목록이고, 인증·권한·호출 한도·서버 오류는 '릴리즈가
        없습니다'로 잘못 안내하지 않도록 예외로 알린다. 초안(draft)은 태그가 아직 없어
        설치할 수 없으므로 뺀다.
        """
        # 초안을 거른 뒤 max_count개를 남기도록 넉넉히(100개) 받는다. max_count만 받으면
        # 최신 항목이 초안일 때 공개 릴리즈가 있어도 빈 목록이 된다.
        url: str | None = f"{_GITHUB_API}/repos/{_repo(repo)}/releases?per_page=100"
        picked: list[dict] = []
        for page in range(_MAX_RELEASE_PAGES):
            async with self._session.get(url, headers=self._headers()) as resp:
                if resp.status == 404 and page == 0:
                    return []
                if resp.status != 200:
                    raise _api_error("릴리즈 목록 조회", repo, resp.status)
                releases = await resp.json()
                url = _next_page_url(resp)
            for r in releases:
                if not isinstance(r, dict) or r.get("draft"):
                    continue
                if branch is not None and not await self._release_targets(repo, r, branch):
                    continue
                picked.append(
                    {
                        "tag_name": r["tag_name"],
                        "name": r.get("name") or r["tag_name"],
                        "published_at": (r.get("published_at") or "")[:10],
                        "html_url": r.get("html_url", ""),
                        "prerelease": r.get("prerelease", False),
                        "target_commitish": r.get("target_commitish"),
                    }
                )
            # 브랜치를 가리지 않으면 첫 페이지(최근 100개)로 충분하다
            if branch is None or len(picked) >= max_count or not url:
                break
        return picked[:max_count]

    # ------------------------------------------------------------------
    # Version resolution: release → tag → branch
    # ------------------------------------------------------------------

    async def resolve_branch_latest(
        self, repo: str, component_id: str, branch: str
    ) -> dict | None:
        """
        Branch HEAD만 조회합니다 (update_mode=commit 전용).
        릴리즈/태그를 건너뛰고 바로 브랜치 커밋 SHA를 반환합니다.
        """
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/branches/{ref_path(branch)}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 200:
                data = await resp.json()
                commit_sha: str = data["commit"]["sha"]
                remote_version = await self._get_remote_manifest_version(
                    repo, commit_sha, component_id
                )
                return {
                    "type": "branch",
                    "version": remote_version or commit_sha[:7],
                    "download_ref": branch,
                    "release_url": f"https://github.com/{_repo(repo)}/commits/{ref_path(branch)}",
                    "release_summary": None,
                    "commit_sha": commit_sha,
                    "remote_manifest_version": remote_version,
                }
            elif resp.status == 401:
                raise GitHubAuthError(
                    "GitHub 토큰이 만료되었거나 유효하지 않습니다. 토큰을 재설정해주세요."
                )
            # debug 레벨은 HA 기본 로그 설정에서 보이지 않아 실패가 조용히
            # 묻히고, 화면에는 예전 값이 "최신"인 것처럼 남는다. rate limit(403)
            # 등 원인을 확인할 수 있도록 warning으로 승격하고 응답 본문을 남긴다.
            if 500 <= resp.status < 600:
                # GitHub 쪽 일시적 장애(예: 503 "Unicorn!" 페이지)는 HTML
                # 전체를 로그에 남기면 너무 장황하므로 상태 코드만 짧게 기록.
                # 호출 측(coordinator)이 이전 값을 유지하도록 None을 반환한다.
                _LOGGER.warning(
                    "resolve_branch_latest %s@%s — GitHub 서버 오류(HTTP %s), "
                    "일시적 장애로 보고 이번 폴링은 건너뜁니다.",
                    repo, branch, resp.status,
                )
                return None
            try:
                body = await resp.text()
            except Exception:
                body = "<응답 본문 읽기 실패>"
            if resp.status == 403:
                remaining = resp.headers.get("X-RateLimit-Remaining")
                reset = resp.headers.get("X-RateLimit-Reset")
                _LOGGER.warning(
                    "resolve_branch_latest %s@%s — 접근 거부(403). "
                    "RateLimit-Remaining=%s RateLimit-Reset=%s: %s",
                    repo, branch, remaining, reset, body[:300],
                )
            else:
                _LOGGER.warning(
                    "resolve_branch_latest %s@%s → HTTP %s: %s",
                    repo, branch, resp.status, body[:300],
                )
            return None

    async def has_any_release_or_tag(self, repo: str) -> bool:
        """
        저장소에 공개 릴리즈 또는 태그가 하나라도 있는지 확인합니다.
        결과는 한 번 확인되면 store에 캐시되어 재사용되므로(coordinator 참고),
        이 메서드 자체는 폴링마다 호출되지 않는다 — 캐시가 없을 때만 호출된다.
        """
        # 초안(draft)은 태그가 없어 설치할 수 없으므로 릴리즈로 세지 않는다. 최신 항목이
        # 초안일 수 있어 1개가 아니라 100개를 받아 확인한다.
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/releases?per_page=100"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 200:
                data = await resp.json()
                if any(isinstance(r, dict) and not r.get("draft") for r in data):
                    return True
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/tags?per_page=1"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 200:
                data = await resp.json()
                return bool(data)
        return False

    async def resolve_latest(
        self, repo: str, component_id: str, branch: str = "main"
    ) -> dict | None:
        """
        Resolve the latest available version for the given branch.

        Priority:
          1. GitHub Release targeting this branch (target_commitish == branch,
             또는 target_commitish가 커밋 SHA이고 branch 가 저장소의 기본 브랜치)
          2. Git Tag (브랜치 무관 — 태그는 저장소 전체의 버전으로 간주)
          3. Branch HEAD → type="branch"
        """
        def _check_auth(status: int) -> None:
            if status == 401:
                raise GitHubAuthError("GitHub 토큰이 유효하지 않습니다. 토큰을 재설정해주세요.")

        try:
            # 1. Release — 현재 브랜치를 타겟으로 하는 최신 릴리즈 필터링.
            # 다른 브랜치 릴리즈가 많이 쌓여 첫 페이지에 이 브랜치 릴리즈가 없을 수 있으므로
            # 정해진 페이지 수까지 다음 페이지를 본다.
            url: str | None = f"{_GITHUB_API}/repos/{_repo(repo)}/releases?per_page=100"
            for page in range(_MAX_RELEASE_PAGES):
                async with self._session.get(url, headers=self._headers()) as resp:
                    _check_auth(resp.status)
                    if resp.status == 403:
                        _LOGGER.warning("resolve_latest %s — Rate Limit 또는 접근 거부(403).", repo)
                        return None
                    if resp.status == 404 and page == 0:
                        break  # 릴리즈 기능을 쓰지 않는 저장소 → 태그로
                    if resp.status != 200:
                        # 호출 한도(429)·서버 오류(5xx): 태그로 넘어가면 첫 태그가 최신으로 잘못 골리므로 멈춘다
                        _LOGGER.warning("resolve_latest %s — 릴리즈 목록 조회 실패(%s).", repo, resp.status)
                        return None
                    releases = await resp.json()
                    data = await self._pick_branch_release(repo, releases, branch)
                    if data is not None:
                        return {
                            "type": "release",
                            "version": data["tag_name"],
                            "download_ref": data["tag_name"],
                            "release_url": data["html_url"],
                            "release_summary": (data.get("body") or "")[:255] or None,
                            "commit_sha": None,
                            "remote_manifest_version": None,
                        }
                    url = _next_page_url(resp)
                if not url:
                    break

            # 2. Tag (브랜치 무관)
            url = f"{_GITHUB_API}/repos/{_repo(repo)}/tags"
            async with self._session.get(url, headers=self._headers()) as resp:
                _check_auth(resp.status)
                if resp.status == 403:
                    _LOGGER.warning("resolve_latest(tags) %s — 접근 거부(403).", repo)
                    return None
                if resp.status not in (200, 404):
                    # 일시 오류에 브랜치 HEAD 로 넘어가면 release 모드가 commit 모드로 바뀌어 저장되므로 멈춘다
                    _LOGGER.warning("resolve_latest(tags) %s — 태그 목록 조회 실패(%s).", repo, resp.status)
                    return None
                if resp.status == 200:
                    tags = await resp.json()
                    if tags:
                        tag_name = tags[0]["name"]
                        return {
                            "type": "tag",
                            "version": tag_name,
                            "download_ref": tag_name,
                            "release_url": f"https://github.com/{_repo(repo)}/releases/tag/{quote(tag_name, safe='/')}",
                            "release_summary": None,
                            "commit_sha": None,
                            "remote_manifest_version": None,
                        }

            # 3. Branch HEAD
            url = f"{_GITHUB_API}/repos/{_repo(repo)}/branches/{ref_path(branch)}"
            async with self._session.get(url, headers=self._headers()) as resp:
                _check_auth(resp.status)
                if resp.status == 200:
                    data = await resp.json()
                    commit_sha: str = data["commit"]["sha"]
                    remote_version = await self._get_remote_manifest_version(
                        repo, commit_sha, component_id
                    )
                    return {
                        "type": "branch",
                        "version": remote_version or commit_sha[:7],
                        "download_ref": branch,
                        "release_url": f"https://github.com/{_repo(repo)}/commits/{ref_path(branch)}",
                        "release_summary": None,
                        "commit_sha": commit_sha,
                        "remote_manifest_version": remote_version,
                    }

        except GitHubAuthError:
            raise
        except Exception as err:
            _LOGGER.warning("Error resolving latest for %s@%s: %s", repo, branch, err)

        _LOGGER.warning("resolve_latest: no version info found for %s@%s", repo, branch)
        return None

    async def _pick_branch_release(
        self, repo: str, releases: list, branch: str
    ) -> dict | None:
        """releases(최신순) 중 branch 를 대상으로 한 첫 릴리즈를 고릅니다 (_release_targets 참고)."""
        for release in releases:
            # 초안(draft)은 태그가 아직 없어 다운로드할 수 없으므로 최신으로 고르지 않는다.
            if not isinstance(release, dict) or release.get("draft"):
                continue
            if await self._release_targets(repo, release, branch):
                return release
        return None

    async def _release_targets(self, repo: str, release: dict, branch: str) -> bool:
        """릴리즈가 branch 를 대상으로 하는지 판정합니다.

        target_commitish 가 branch 이름이면 그 릴리즈입니다. 릴리스 워크플로처럼 커밋 SHA를
        대상으로 만든 릴리즈는 GitHub 가 브랜치를 기록하지 않으므로, 워크플로가 도는 기본 브랜치의
        릴리즈로 봅니다. 다른 브랜치는 그 커밋을 이력에 품고 있어도 고르지 않습니다(그 브랜치의 코드가 아님).
        """
        target = release.get("target_commitish")
        if target == branch:
            return True
        return bool(
            isinstance(target, str)
            and _FULL_SHA.fullmatch(target)
            and await self._default_branch(repo) == branch
        )

    async def _default_branch(self, repo: str) -> str:
        """저장소의 기본 브랜치. 한 번 조회하면 이 클라이언트가 기억합니다.

        조회하지 못하면(호출 한도·서버 오류) GitHubApiError 를 던집니다. resolve_latest 가 None 을
        돌려주게 해서, 예전 릴리즈나 태그가 최신으로 잘못 골리지 않고 코디네이터가 이전 값을 유지합니다.
        """
        if repo not in self._default_branches:
            info = await self.get_repo_info(repo)  # 401 은 GitHubAuthError
            default = info.get("default_branch") if isinstance(info, dict) else None
            if not isinstance(default, str) or not default:
                raise GitHubApiError(f"{repo}의 기본 브랜치를 확인하지 못했습니다.")
            self._default_branches[repo] = default
        return self._default_branches[repo]

    async def _get_remote_manifest_version(
        self, repo: str, ref: str, component_id: str
    ) -> str | None:
        """Return version from remote manifest.json at the given ref."""
        if not is_valid_component_id(component_id):
            return None
        url = (
            f"{_GITHUB_API}/repos/{_repo(repo)}/contents"
            f"/custom_components/{component_id}/manifest.json?ref={ref_query(ref)}"
        )
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if data.get("encoding") != "base64":
                return None
            try:
                manifest = json.loads(base64.b64decode(data["content"]).decode("utf-8"))
                version = manifest.get("version")
                return str(version) if version else None
            except Exception as err:
                _LOGGER.debug("Could not parse remote manifest for %s: %s", repo, err)
                return None

    async def get_min_ha_version(self, repo: str, ref: str) -> str | None:
        """ref의 hacs.json에 적힌 최소 Home Assistant 버전(homeassistant 키) 원문을 돌려줍니다.

        파일이 없거나(404), 키가 없거나, 내용을 해석할 수 없으면 None(제한 없음)입니다.
        401은 GitHubAuthError, 그 밖의 오류(호출 한도·서버 오류)는 GitHubApiError로 알려
        '값 없음'과 '일시적으로 못 읽음'을 호출부가 구분하게 합니다.
        버전 형식인지는 호출부가 판단합니다(ha_version.parse_min_version).
        """
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/contents/hacs.json?ref={ref_query(ref)}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                raise _api_error("hacs.json 조회", repo, resp.status)   # 401은 GitHubAuthError
            data = await resp.json()
        if not isinstance(data, dict) or data.get("encoding") != "base64":
            return None
        try:
            hacs = json.loads(base64.b64decode(data["content"]).decode("utf-8"))
        except (KeyError, ValueError) as err:
            _LOGGER.warning("%s@%s의 hacs.json을 해석하지 못했습니다: %s", repo, ref, err)
            return None
        if not isinstance(hacs, dict):
            return None
        return hacs.get("homeassistant")

    # ------------------------------------------------------------------
    # Install / uninstall
    # ------------------------------------------------------------------

    async def download_and_install(
        self, hass: HomeAssistant, repo: str, component_id: str, ref: str
    ) -> None:
        """
        Download the repo archive for `ref` and extract
        custom_components/<component_id>/ into HA's config directory.

        Tries /archive/refs/heads/<ref>.zip first (branch),
        then /archive/refs/tags/<ref>.zip (tag/release).
        """
        # 잘못된 component_id는 네트워크 요청 전에 거부한다
        dest_dir = component_path(hass, "custom_components", component_id)
        content = await self._download_archive(repo, ref)

        await hass.async_add_executor_job(
            self._extract_component, content, component_id, dest_dir
        )

    async def _download_archive(self, repo: str, ref: str) -> bytes:
        """Download zip archive, trying branch URL then tag URL."""
        urls = [
            f"https://github.com/{_repo(repo)}/archive/refs/heads/{ref_path(ref)}.zip",
            f"https://github.com/{_repo(repo)}/archive/refs/tags/{ref_path(ref)}.zip",
        ]
        for url in urls:
            async with self._session.get(
                url, headers=self._headers(), allow_redirects=True
            ) as resp:
                if resp.status == 200:
                    return await resp.read()
        raise RuntimeError(
            f"Could not download archive for {repo}@{ref} "
            f"(tried branch and tag URLs)"
        )

    @staticmethod
    def _extract_component(content: bytes, component_id: str, dest_dir: str) -> None:
        """Extract custom_components/<component_id>/ from zip to dest_dir (blocking)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, "repo.zip")
            with open(zip_path, "wb") as f:
                f.write(content)

            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(tmp_dir)

            # GitHub archives have a single top-level directory
            extracted_roots = [
                d for d in os.listdir(tmp_dir)
                if os.path.isdir(os.path.join(tmp_dir, d)) and d != "__MACOSX"
            ]
            if not extracted_roots:
                raise RuntimeError("No extracted directory found in archive")

            source_dir = os.path.join(
                tmp_dir, extracted_roots[0], "custom_components", component_id
            )
            if not os.path.isdir(source_dir):
                raise RuntimeError(
                    f"custom_components/{component_id}/ not found in archive"
                )

            # 기존 설치본을 먼저 지우지 않고, 새 내용을 임시 디렉터리에 완성한 뒤
            # 교체한다 (복사 도중 실패해도 동작하던 설치본이 남는다).
            GitHubClient._replace_dir(
                dest_dir,
                lambda staging: shutil.copytree(source_dir, staging, dirs_exist_ok=True),
            )

    @staticmethod
    def _replace_dir(dest_dir: str, populate: Callable[[str], None]) -> None:
        """dest_dir을 populate가 채운 새 내용으로 교체합니다 (blocking).

        1. dest_dir와 같은 파일시스템(부모 디렉터리)의 숨김 스테이징 디렉터리에
           populate로 새 내용을 먼저 완성한다. 여기서 실패하면 기존 설치본은
           그대로다.
        2. 기존 dest_dir을 백업 이름으로 옮기고 스테이징을 dest_dir로 옮긴다.
           이 교체가 실패하면(취소·인터럽트 포함) 백업을 되돌린다.
        3. 성공하면 백업을 지운다.

        스테이징/백업 이름에는 '.'를 넣어 HA가 통합구성요소 후보로 스캔하지
        않게 한다(pkgutil은 이름에 '.'가 있는 디렉터리를 건너뛴다).
        """
        dest_dir = os.path.normpath(dest_dir)
        parent, base = os.path.split(dest_dir)
        os.makedirs(parent, exist_ok=True)

        GitHubClient._cleanup_stale(parent, base)

        staging = tempfile.mkdtemp(prefix=f".{base}.new-", dir=parent)
        os.chmod(staging, 0o755)  # mkdtemp의 기본 0700 대신 일반 디렉터리 권한
        backup: str | None = None
        try:
            populate(staging)
            if os.path.lexists(dest_dir):
                # 생성 시각을 이름에 넣는다 (rename은 디렉터리 mtime을 바꾸지 않으므로
                # mtime으로는 백업이 만들어진 시점을 알 수 없다).
                backup = os.path.join(
                    parent, f".{base}.old-{int(time.time())}-{uuid.uuid4().hex}"
                )
                os.rename(dest_dir, backup)
            try:
                os.rename(staging, dest_dir)
            except BaseException:  # CancelledError/KeyboardInterrupt에도 복구한다
                if backup is not None:
                    try:
                        os.rename(backup, dest_dir)
                    except OSError:
                        # 복구도 실패하면 백업이 유일한 이전 설치본이므로 위치를 남긴다
                        # (정리 루프는 dest가 없을 때 백업을 지우지 않는다).
                        _LOGGER.error(
                            "설치 교체와 복구에 모두 실패했습니다. 이전 설치본이 %s 에 보존되어 있습니다.",
                            backup,
                        )
                        backup = None
                        raise
                    backup = None
                raise
        finally:
            GitHubClient._remove_path(staging)  # 교체에 성공했다면 이미 없다
        if backup is not None:
            GitHubClient._remove_path(backup)

    @staticmethod
    def _cleanup_stale(parent: str, base: str) -> None:
        """이전 설치가 비정상 종료되어 남은 스테이징/백업을 정리한다 (best-effort).

        진행 중인 다른 설치를 지우지 않도록 오래된 것만 대상으로 한다.
        - 스테이징(.<base>.new-*): 디렉터리 mtime 기준
        - 백업(.<base>.old-<생성시각>-*): 이름에 든 생성 시각 기준. dest가 없으면
          유일한 복구본일 수 있으므로 지우지 않는다.
        정리 실패(경쟁 조건 포함)는 설치를 막지 않는다.
        """
        now = time.time()
        dest_exists = os.path.lexists(os.path.join(parent, base))
        new_prefix = f".{base}.new-"
        old_prefix = f".{base}.old-"
        try:
            entries = os.listdir(parent)
        except OSError:
            return
        for entry in entries:
            path = os.path.join(parent, entry)
            try:
                if entry.startswith(new_prefix):
                    created = os.path.getmtime(path)
                elif entry.startswith(old_prefix) and dest_exists:
                    created = float(entry[len(old_prefix):].split("-", 1)[0])
                else:
                    continue
                if now - created > _STALE_STAGING_SECONDS:
                    GitHubClient._remove_path(path)
            except (OSError, ValueError):
                continue

    @staticmethod
    def _remove_path(path: str) -> None:
        """디렉터리(또는 심볼릭 링크)를 오류 없이 제거한다."""
        if os.path.islink(path):
            os.unlink(path)
        else:
            shutil.rmtree(path, ignore_errors=True)

    async def uninstall(self, hass: HomeAssistant, component_id: str) -> None:
        """Remove custom_components/<component_id>/ from HA config (blocking-safe)."""
        dest_dir = component_path(hass, "custom_components", component_id)
        await hass.async_add_executor_job(self._remove_dir, dest_dir)

    @staticmethod
    def _remove_dir(path: str) -> None:
        if os.path.isdir(path):
            shutil.rmtree(path)
            _LOGGER.info("Uninstalled component at %s", path)

    # ------------------------------------------------------------------
    # Install / uninstall — 프론트엔드 카드(plugin)
    #
    # 통합구성요소와 달리, 프론트엔드 카드는 빌드된 .js 파일이 GitHub
    # Release 자산(asset)으로만 제공되고 소스 브랜치 zip에는 들어있지
    # 않은 경우가 많다(예: semantic-release + dist/*.js). 그래서 소스
    # zip을 내려받는 download_and_install과는 완전히 다른 경로를 쓴다:
    # 릴리즈 asset을 직접 다운로드해서 config/www/community/{component_id}/
    # 에 저장한다 (HA가 config/www/ 를 자동으로 /local/ 에 매핑하므로
    # 별도 static path 등록 없이 바로 서빙된다).
    # ------------------------------------------------------------------

    async def get_release_assets(self, repo: str, tag: str) -> list[dict]:
        """
        주어진 릴리즈 태그에 첨부된 .js asset 목록을 반환합니다.
        각 항목은 {"name": 파일명, "url": REST API asset 엔드포인트}.

        asset의 browser_download_url(예: github.com/.../releases/download/...)은
        의도적으로 쓰지 않는다. 업로드 직후 CDN 전파가 늦어 한동안 404를
        반환하는 경우가 실제로 있었다(apexcharts-card v1.0.0에서 확인됨).
        대신 GitHub가 권장하는 REST API asset 엔드포인트
        (.../releases/assets/{id}, Accept: application/octet-stream)는
        업로드 직후부터 바로 사용 가능하고 비공개 저장소에서도 동일하게
        동작한다.
        """
        # 태그 이름에 '/'가 포함될 수 있으므로(예: "releases/2024-01-15") 하나의
        # 경로 세그먼트로 인코딩한다. 그대로 삽입하면 GitHub가 {tag} 파라미터를
        # 매칭하지 못해 릴리즈가 실제로 존재해도 404가 반환된다.
        url = f"{_GITHUB_API}/repos/{_repo(repo)}/releases/tags/{quote(tag, safe='')}"
        async with self._session.get(url, headers=self._headers()) as resp:
            # 404만 '릴리즈 없음'이다. 인증·한도·서버 오류를 빈 목록으로 돌려주면
            # '.js 파일이 없다'고 잘못 안내한다.
            if resp.status == 404:
                return []
            if resp.status != 200:
                raise _api_error("릴리즈 asset 조회", repo, resp.status)
            data = await resp.json()
            assets = []
            for a in data.get("assets", []):
                if not isinstance(a, dict) or not str(a.get("name", "")).endswith(".js"):
                    continue
                # asset 이름은 외부 저장소가 정하므로 경로 탈출 이름은 제외한다
                if not is_safe_asset_name(a["name"]):
                    _LOGGER.warning(
                        "%s@%s: 안전하지 않은 asset 이름을 건너뜁니다: %r", repo, tag, a["name"]
                    )
                    continue
                assets.append({"name": a["name"], "url": a["url"]})
            return assets

    async def download_and_install_plugin(
        self, hass: HomeAssistant, repo: str, component_id: str, ref: str
    ) -> list[str]:
        """
        프론트엔드 카드(Lovelace 플러그인) 설치.

        ref(릴리즈 태그)에 첨부된 .js asset들을 다운로드해서
        config/www/community/{component_id}/ 에 저장합니다.

        반환값: 저장된 파일명 목록 (Lovelace 리소스 자동 등록에 사용).
        """
        # 잘못된 component_id는 네트워크 요청 전에 거부한다
        dest_dir = component_path(hass, "www", "community", component_id)

        assets = await self.get_release_assets(repo, ref)
        if not assets:
            raise RuntimeError(
                f"{repo}@{ref} 릴리즈에서 설치 가능한 .js 파일(asset)을 찾을 수 없습니다. "
                "이 저장소가 빌드된 파일을 릴리즈 asset으로 첨부하는지 확인하세요."
            )

        # REST API asset 엔드포인트에서 바이너리를 받으려면 Accept를
        # application/octet-stream으로 지정해야 한다(기본 _headers()의
        # application/vnd.github.v3+json이면 asset 메타데이터 JSON이 온다).
        download_headers = {**self._headers(), "Accept": "application/octet-stream"}

        downloaded: list[tuple[str, bytes]] = []
        for asset in assets:
            async with self._session.get(
                asset["url"], headers=download_headers, allow_redirects=True
            ) as resp:
                if resp.status != 200:
                    raise RuntimeError(
                        f"asset 다운로드 실패: {asset['name']} (HTTP {resp.status})"
                    )
                downloaded.append((asset["name"], await resp.read()))

        await hass.async_add_executor_job(self._write_plugin_files, downloaded, dest_dir)
        return [name for name, _content in downloaded]

    @staticmethod
    def _write_plugin_files(files: list[tuple[str, bytes]], dest_dir: str) -> None:
        """다운로드한 js 파일들로 dest_dir 내용을 교체합니다 (blocking).

        업그레이드 시 새 릴리즈의 asset 이름이 바뀌거나 일부가 사라지면
        이전 릴리즈가 남긴 파일이 dest_dir에 그대로 남아 새 파일과 함께
        로드될 수 있으므로, 이번 릴리즈의 파일만 담긴 새 디렉토리로 통째로 교체한다.
        새 디렉토리를 먼저 완성한 뒤 교체하므로 쓰기 도중 실패해도 기존 설치본이 남는다.
        """
        # 기존 설치본을 지우기 전에 모든 이름을 검증한다 (2차 방어)
        names = [name for name, _content in files]
        for name in names:
            if not is_safe_asset_name(name):
                raise ValueError(f"안전하지 않은 asset 이름: {name!r}")
        if len(set(names)) != len(names):
            raise ValueError(f"중복된 asset 이름: {sorted(names)!r}")

        def _populate(staging: str) -> None:
            for name, content in files:
                with open(os.path.join(staging, name), "wb") as f:
                    f.write(content)

        GitHubClient._replace_dir(dest_dir, _populate)

    async def uninstall_plugin(self, hass: HomeAssistant, component_id: str) -> None:
        """www/community/<component_id>/ 삭제 (blocking-safe)."""
        dest_dir = component_path(hass, "www", "community", component_id)
        await hass.async_add_executor_job(self._remove_dir, dest_dir)

    # ------------------------------------------------------------------
    # Token validation
    # ------------------------------------------------------------------

    async def validate_token(self) -> bool:
        """Return True if the token is valid (or no token is set).

        401만 토큰이 유효하지 않은 것으로 본다. 그 밖의 응답(서버 오류,
        호출 한도 초과 등)은 토큰 문제가 아니므로 GitHubApiError를 낸다.
        """
        if not self._token:
            return True  # Public-only mode — always valid
        async with self._session.get(
            f"{_GITHUB_API}/user", headers=self._headers()
        ) as resp:
            if resp.status == 200:
                return True
            if resp.status == 401:
                return False
            raise GitHubApiError(f"HTTP {resp.status}")
