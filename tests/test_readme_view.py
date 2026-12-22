"""README 보기 개선 — Given/When/Then(BDD)

- 비공개 저장소의 그림은 브라우저가 GitHub 로그인 없이 받을 수 없다. 같은 저장소의 그림은
  HA가 저장된 토큰으로 받아(get_readme_image) data URI로 넘긴다.
- 그림 경로는 저장소 안쪽의 그림 파일로만 제한한다.
- 상대 링크·목차 바로가기·그림 주소 해석은 panel.html의 함수를 그대로 꺼내 node로 확인한다.
"""
from __future__ import annotations

import base64
import json
import subprocess
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol

from custom_components.private_hacs import services
from custom_components.private_hacs.const import README_IMAGE_MAX_BYTES
from custom_components.private_hacs.github import GitHubApiError, GitHubAuthError, GitHubClient
from custom_components.private_hacs.helpers import readme_image_type, valid_readme_image_path
from homeassistant.exceptions import HomeAssistantError
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function

_API = "https://api.github.com/repos/owner/repo"


# ── 그림 경로 검증 ────────────────────────────────────────────────

class TestReadmeImagePath:

    @pytest.mark.parametrize("path, mime", [
        ("docs/Header.png", "image/png"),
        ("img/a.JPG", "image/jpeg"),
        ("a.jpeg", "image/jpeg"),
        ("x/y/z.gif", "image/gif"),
        ("a.webp", "image/webp"),
        ("logo.svg", "image/svg+xml"),
    ])
    def test_given_image_in_repo__when_checked__then_mime_type(self, path, mime):
        """
        Given: 저장소 안쪽 그림 경로
        When:  readme_image_type으로 확인한다
        Then:  확장자에 맞는 MIME 형식을 돌려준다
        """
        assert readme_image_type(path) == mime
        assert valid_readme_image_path(path) == path

    @pytest.mark.parametrize("path", [
        "", "/etc/a.png", "../a.png", "docs/../../a.png", "docs//a.png", "./a.png",
        "a\\b.png", "a\x00.png", "README.md", "secrets.json", "png", "docs.png/x", 5, None,
    ])
    def test_given_unsafe_or_not_image__when_checked__then_rejected(self, path):
        """
        Given: 절대 경로, 상위 참조, 빈 구간, 역슬래시, 널 문자, 그림이 아닌 파일
        When:  확인한다
        Then:  None이고 서비스 스키마는 거부한다
        """
        assert readme_image_type(path) is None
        with pytest.raises(vol.Invalid):
            valid_readme_image_path(path)


# ── GitHub 파일 조회 ──────────────────────────────────────────────

class _Session:
    def __init__(self, status=200, body=b""):
        self.status = status
        self.body = body
        self.calls: list[tuple[str, dict]] = []

    @asynccontextmanager
    async def _get(self, url, headers=None):
        self.calls.append((url, headers or {}))
        resp = MagicMock()
        resp.status = self.status
        resp.content.iter_chunked = self._chunks
        yield resp

    def _chunks(self, _size):
        """실제 스트림처럼 3바이트씩 나눠 준다. 읽은 바이트 수를 기록한다."""
        async def gen():
            for i in range(0, len(self.body), 3):
                self.read_bytes = i + 3
                yield self.body[i:i + 3]
        self.read_bytes = 0
        return gen()

    def get(self, url, headers=None):
        return self._get(url, headers=headers)


class TestGetFileBytes:

    async def test_given_file__when_read__then_raw_bytes_from_contents_api(self):
        """
        Given: 저장소에 그림 파일이 있다
        When:  get_file_bytes로 브랜치를 지정해 읽는다
        Then:  contents API를 raw 형식으로 요청하고 여러 조각으로 온 내용을 모두 이어 돌려준다
        """
        session = _Session(body=b"\x89PNG")
        client = GitHubClient(token="t", session=session)

        data = await client.get_file_bytes("owner/repo", "docs/a b.png", "feature/x", 100)

        assert data == b"\x89PNG"
        url, headers = session.calls[0]
        assert url == f"{_API}/contents/docs/a%20b.png?ref=feature%2Fx"
        assert headers["Accept"] == "application/vnd.github.raw"
        assert headers["Authorization"] == "token t"

    async def test_given_no_ref__when_read__then_default_branch(self):
        """
        Given: ref 없음
        When:  읽는다
        Then:  ref 쿼리 없이 기본 브랜치에서 읽는다
        """
        session = _Session(body=b"x")
        await GitHubClient(token="t", session=session).get_file_bytes("owner/repo", "a.png", None, 10)
        assert session.calls[0][0] == f"{_API}/contents/a.png"

    async def test_given_404__when_read__then_none(self):
        """
        Given: 파일 없음(404)
        When:  읽는다
        Then:  None
        """
        client = GitHubClient(token="t", session=_Session(status=404))
        assert await client.get_file_bytes("owner/repo", "a.png", "main", 10) is None

    @pytest.mark.parametrize("status, exc", [(401, GitHubAuthError), (403, GitHubApiError),
                                             (500, GitHubApiError)])
    async def test_given_error_status__when_read__then_raises(self, status, exc):
        """
        Given: 401·403·500
        When:  읽는다
        Then:  '없음'과 구분되도록 예외를 던진다
        """
        client = GitHubClient(token="t", session=_Session(status=status))
        with pytest.raises(exc):
            await client.get_file_bytes("owner/repo", "a.png", "main", 10)

    async def test_given_file_over_limit__when_read__then_raises_without_reading_all(self):
        """
        Given: 한도(10바이트)보다 큰 파일
        When:  읽는다
        Then:  한도를 넘은 조각에서 멈추고(끝까지 읽지 않음) 예외를 던진다
        """
        session = _Session(body=b"x" * 50)
        client = GitHubClient(token="t", session=session)
        with pytest.raises(GitHubApiError):
            await client.get_file_bytes("owner/repo", "a.png", "main", 10)
        assert session.read_bytes == 12


# ── get_readme_image 서비스 ───────────────────────────────────────

async def _call_image(hass, github, data):
    with patch.object(services, "_require_entry_data", return_value={"github": github}):
        services.async_register_services(hass)
        return await hass.services.async_call(
            "private_hacs", "get_readme_image", data, blocking=True, return_response=True
        )


class TestReadmeImageService:

    async def test_given_png_in_private_repo__when_service__then_data_uri(self, hass):
        """
        Given: 비공개 저장소의 docs/Header.png
        When:  get_readme_image 서비스를 브랜치와 함께 부른다
        Then:  토큰으로 받은 내용을 image/png data URI로 돌려준다 (크기 한도 5MB)
        """
        github = MagicMock()
        github.get_file_bytes = AsyncMock(return_value=b"\x89PNG")

        result = await _call_image(hass, github, {"repo": "owner/repo", "branch": "main",
                                                   "path": "docs/Header.png"})

        assert result == {"data_uri": "data:image/png;base64," + base64.b64encode(b"\x89PNG").decode()}
        github.get_file_bytes.assert_awaited_once_with(
            "owner/repo", "docs/Header.png", "main", README_IMAGE_MAX_BYTES
        )
        assert README_IMAGE_MAX_BYTES == 5 * 1024 * 1024

    async def test_given_not_image_path__when_service__then_rejected_before_github(self, hass):
        """
        Given: 그림이 아니거나 저장소 밖을 가리키는 경로
        When:  서비스를 부른다
        Then:  스키마가 거부하고 GitHub를 부르지 않는다
        """
        github = MagicMock()
        github.get_file_bytes = AsyncMock()
        for path in ("secrets.yaml", "../x.png"):
            with pytest.raises(vol.Invalid):
                await _call_image(hass, github, {"repo": "owner/repo", "path": path})
        github.get_file_bytes.assert_not_called()

    @pytest.mark.parametrize("side_effect", [None, GitHubApiError("너무 큼")])
    async def test_given_missing_or_failed__when_service__then_error(self, hass, side_effect):
        """
        Given: 그림이 없음(None) 또는 조회 실패(한도 초과 등)
        When:  서비스를 부른다
        Then:  HomeAssistantError로 알린다 (패널은 대체 텍스트를 그대로 둔다)
        """
        github = MagicMock()
        github.get_file_bytes = AsyncMock(return_value=None, side_effect=side_effect)
        with pytest.raises(HomeAssistantError):
            await _call_image(hass, github, {"repo": "owner/repo", "path": "a.png"})


class TestReadmeServicesLifecycle:

    async def test_given_registered__when_unregistered__then_readme_image_service_removed(self, hass):
        """
        Given: 서비스를 모두 등록했다
        When:  통합을 내리며 async_unregister_services를 부른다
        Then:  get_readme_image를 포함해 private_hacs 서비스가 하나도 남지 않는다
        """
        services.async_register_services(hass)
        assert hass.services.has_service("private_hacs", "get_readme_image")

        services.async_unregister_services(hass)

        assert hass.services.async_services().get("private_hacs", {}) == {}

    async def test_given_readme_in_docs__when_get_readme__then_path_returned(self, hass):
        """
        Given: README가 docs/README.md에 있다 (GitHub /readme API는 docs/·.github/의 README도 준다)
        When:  get_readme 서비스를 부른다
        Then:  내용과 함께 README 경로를 돌려줘 패널이 그 폴더 기준으로 상대 경로를 푼다
        """
        github = MagicMock()
        github.get_readme = AsyncMock(return_value={"content": "# x", "path": "docs/README.md"})
        with patch.object(services, "_require_entry_data", return_value={"github": github}):
            services.async_register_services(hass)
            result = await hass.services.async_call(
                "private_hacs", "get_readme", {"repo": "owner/repo"},
                blocking=True, return_response=True,
            )
        assert result == {"content": "# x", "path": "docs/README.md"}

    async def test_given_github_readme_response__when_read__then_content_and_path(self):
        """
        Given: GitHub /readme 응답(base64 내용과 path)
        When:  get_readme
        Then:  디코딩한 내용과 README 경로를 함께 돌려준다
        """
        body = {"encoding": "base64", "content": base64.b64encode("# 제목".encode()).decode(),
                "path": "docs/README.md"}

        class _JsonSession:
            @asynccontextmanager
            async def _get(self, url, headers=None):
                resp = MagicMock()
                resp.status = 200
                resp.json = AsyncMock(return_value=body)
                yield resp

            def get(self, url, headers=None):
                return self._get(url, headers=headers)

        readme = await GitHubClient(token="t", session=_JsonSession()).get_readme("owner/repo", "main")
        assert readme == {"content": "# 제목", "path": "docs/README.md"}


# ── 패널 함수 (node) ──────────────────────────────────────────────

_FUNCS = ("hasUrlScheme", "readmeRepoPath", "readmeImageTarget", "readmeLinkHref", "githubSlug")


def _run_panel(expr_cases: list) -> list:
    """panel.html의 README 함수를 그대로 꺼내 node로 각 식을 계산한다."""
    html = PANEL.read_text(encoding="utf-8")
    consts = "const README_IMAGE_EXT = /\\.(png|jpe?g|gif|webp|svg)$/i;"
    assert consts in html
    script = "\n".join([consts, *(_panel_function(html, f) for f in _FUNCS), """
        const cases = JSON.parse(process.argv[1]);
        console.log(JSON.stringify(cases.map(c => eval(c))));
    """])
    out = subprocess.run([NODE, "-e", script, json.dumps(expr_cases)],
                         capture_output=True, text=True, check=True, timeout=30)
    return json.loads(out.stdout)


REPO = "murianwind/apexcharts-card"


def _with_absolute(expected: dict | None) -> dict | None:
    """절대 주소(ref가 주소에 있음)인지 표시를 붙인다. 절대 주소는 조회 실패 시 원래 주소로 되돌린다."""
    return None if expected is None else {**expected, "absolute": expected["ref"] is not None}


@pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")
class TestPanelReadmeFunctions:

    @pytest.mark.parametrize("src, expected", [
        # 같은 저장소의 절대 주소 (github.com raw/blob, raw.githubusercontent.com, 대소문자 무관)
        ("https://github.com/murianwind/apexcharts-card/raw/main/docs/Header.png",
         {"ref": "main", "path": "docs/Header.png"}),
        ("https://github.com/Murianwind/apexcharts-card/blob/dev/img/a.png?raw=true",
         {"ref": "dev", "path": "img/a.png"}),
        ("https://raw.githubusercontent.com/murianwind/apexcharts-card/main/a%20b.svg",
         {"ref": "main", "path": "a b.svg"}),
        # 상대 경로: README와 같은 브랜치(ref=null)
        ("docs/now-marker.png", {"ref": None, "path": "docs/now-marker.png"}),
        ("./docs/x.gif", {"ref": None, "path": "docs/x.gif"}),
        ("/docs/x.webp", {"ref": None, "path": "docs/x.webp"}),
        # 그 밖에는 브라우저가 그대로 받는다
        ("https://github.com/miumida/kweather/blob/master/img/Screenshot_1.png?raw=true", None),
        ("https://img.shields.io/badge/HACS-Supported-green.svg", None),
        # refs/heads/, refs/tags/ 접두어가 붙은 주소
        ("https://raw.githubusercontent.com/murianwind/apexcharts-card/refs/heads/main/a.png",
         {"ref": "main", "path": "a.png"}),
        ("https://github.com/murianwind/apexcharts-card/raw/refs/tags/v1.0/docs/b.png",
         {"ref": "v1.0", "path": "docs/b.png"}),
        ("http://github.com/murianwind/apexcharts-card/raw/main/a.png", None),
        ("docs/readme.md", None),
        ("../outside.png", None),
        ("data:image/png;base64,AAAA", None),
    ])
    def test_given_image_src__when_resolved__then_only_same_repo_images(self, src, expected):
        """
        Given: README 그림 주소
        When:  readmeImageTarget으로 해석한다
        Then:  같은 저장소의 그림만 {ref, path}로, 나머지는 null
        """
        assert _run_panel([f"readmeImageTarget({json.dumps(src)}, {json.dumps(REPO)}, '')"]) == [
            _with_absolute(expected)]

    @pytest.mark.parametrize("src, expected", [
        ("img/a.png", {"ref": None, "path": "docs/img/a.png"}),
        ("../logo.svg", {"ref": None, "path": "logo.svg"}),
        ("/root.png", {"ref": None, "path": "root.png"}),
        ("../../out.png", None),
        ("https://github.com/murianwind/apexcharts-card/raw/main/x.png", {"ref": "main", "path": "x.png"}),
    ])
    def test_given_readme_in_docs__when_image_resolved__then_relative_to_readme_folder(self, src, expected):
        """
        Given: docs/README.md의 그림 주소
        When:  README 폴더(docs)를 기준으로 해석한다
        Then:  상대 경로는 docs 기준, '/'로 시작하면 저장소 루트 기준, 절대 주소는 그대로 푼다
        """
        assert _run_panel([f"readmeImageTarget({json.dumps(src)}, {json.dumps(REPO)}, 'docs')"]) == [
            _with_absolute(expected)]

    @pytest.mark.parametrize("href, branch, expected", [
        ("src/apex-layouts.ts", "main",
         "https://github.com/murianwind/apexcharts-card/blob/main/src/apex-layouts.ts"),
        ("./docs/a b.md#sec", "feature/x",
         "https://github.com/murianwind/apexcharts-card/blob/feature/x/docs/a%20b.md#sec"),
        ("LICENSE", None, "https://github.com/murianwind/apexcharts-card/blob/HEAD/LICENSE"),
        ("https://www.home-assistant.io", "main", "https://www.home-assistant.io"),
        ("mailto:a@example.com", "main", "mailto:a@example.com"),
        ("../x.md", "main", None),
    ])
    def test_given_link__when_resolved__then_relative_goes_to_github(self, href, branch, expected):
        """
        Given: README 링크
        When:  readmeLinkHref로 바꾼다
        Then:  상대 링크는 그 저장소·브랜치의 GitHub 주소, 절대 주소는 그대로, 저장소 밖이면 null
        """
        expr = f"readmeLinkHref({json.dumps(href)}, {json.dumps(REPO)}, {json.dumps(branch)}, '')"
        assert _run_panel([expr]) == [expected]

    def test_given_readme_in_github_folder__when_link_resolved__then_relative_to_readme_folder(self):
        """
        Given: .github/README.md의 상대 링크 '../LICENSE'
        When:  README 폴더(.github)를 기준으로 바꾼다
        Then:  저장소 루트의 LICENSE GitHub 주소가 된다 (버리지 않는다)
        """
        expr = f"readmeLinkHref('../LICENSE', {json.dumps(REPO)}, 'main', '.github')"
        assert _run_panel([expr]) == ["https://github.com/murianwind/apexcharts-card/blob/main/LICENSE"]

    def test_given_headings__when_slugged__then_same_as_github_toc_anchors(self):
        """
        Given: apexcharts-card README의 제목들 (주석이 빠진 끝 공백, 기호, 코드, 한글, 같은 제목 반복)
        When:  githubSlug로 앵커를 만든다
        Then:  GitHub 목차 링크와 같은 앵커가 나온다
        """
        titles = ["ApexCharts Card ", "HACS (recommended)", "series' show Options",
                  "*_action options", "header_actions or title_actions options",
                  "설치 방법", "Example", "Example", "Example-1"]
        expr = "(() => { const seen = new Map(); return %s.map(t => githubSlug(t, seen)); })()" % (
            json.dumps(titles))
        assert _run_panel([expr]) == [[
            "apexcharts-card-", "hacs-recommended", "series-show-options", "_action-options",
            "header_actions-or-title_actions-options", "설치-방법", "example", "example-1",
            "example-1-1",
        ]]
