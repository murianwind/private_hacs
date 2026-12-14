"""
README 렌더링 sanitize 정적 검증 — Given/When/Then(BDD)

README는 등록된 외부 저장소가 정하는 내용이다. marked는 README 안의 raw HTML
(<img onerror> 등)을 그대로 통과시키므로, 렌더링 결과를 DOMPurify로 sanitize한
뒤에만 DOM에 넣어야 한다 (관리자 권한 패널에서 실행되는 스크립트 주입 방지).
"""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent / "custom_components" / "private_hacs" / "frontend"
PANEL = ROOT / "panel.html"
PURIFY = ROOT / "js" / "purify.min.js"

# npm dompurify@3.5.1 dist/purify.min.js (tarball integrity는 npm 레지스트리 기록과 대조해 확인)
PURIFY_VERSION = "3.5.1"
PURIFY_SHA256 = "a13be6d8a4a810f42894a3112b219d642e403146100afee22d923a0ae9476d64"


def _html() -> str:
    return PANEL.read_text(encoding="utf-8")


def _function_body(html: str, name: str) -> str:
    """`function name(...) { ... }` 본문을 중괄호 균형으로 추출한다 (없으면 빈 문자열)."""
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", html)
    if not m:
        return ""
    depth, i = 1, m.end()
    while i < len(html) and depth:
        depth += {"{": 1, "}": -1}.get(html[i], 0)
        i += 1
    return html[m.end():i - 1]


class TestVendoredDomPurify:
    def test_given_repo__when_check_purify__then_vendored_file_exists_with_pinned_version(self):
        """
        Given: 저장소
        When:  frontend/js/purify.min.js를 본다
        Then:  파일이 포함되어 있고 고정된 버전 헤더를 가진다 (런타임 다운로드 아님)
        """
        assert PURIFY.is_file()
        head = PURIFY.read_text(encoding="utf-8")[:200]
        assert f"DOMPurify {PURIFY_VERSION}" in head

    def test_given_vendored_purify__when_hashed__then_matches_pinned_sha256(self):
        """
        Given: 포함된 purify.min.js
        When:  SHA-256을 계산한다
        Then:  고정된 해시와 같다 (의도하지 않은 변경 감지)
        """
        digest = hashlib.sha256(PURIFY.read_bytes()).hexdigest()
        assert digest == PURIFY_SHA256

    def test_given_panel__when_read_head__then_purify_loaded_before_inline_script(self):
        """
        Given: panel.html
        When:  스크립트 태그 순서를 본다
        Then:  purify.min.js가 인라인 스크립트보다 먼저 로드된다
        """
        html = _html()
        tag = html.find('src="/private_hacs_panel/js/purify.min.js"')
        inline = html.find("<script>")
        assert tag != -1, "purify 로드 태그가 없다"
        assert inline == -1 or tag < inline


class TestReadmeRendering:
    def test_given_panel__when_search_marked_parse__then_only_inside_safe_renderer(self):
        """
        Given: panel.html
        When:  marked.parse 사용 위치를 찾는다
        Then:  renderMarkdownSafe 안에서만 호출한다 (sanitize 없이 쓰는 곳이 없다)
        """
        html = _html()
        body = _function_body(html, "renderMarkdownSafe")
        assert body, "renderMarkdownSafe 함수가 없다"
        assert html.count("marked.parse(") == body.count("marked.parse(") >= 1

    def test_given_safe_renderer__when_read__then_parse_output_is_sanitized(self):
        """
        Given: renderMarkdownSafe
        When:  본문을 본다
        Then:  marked.parse 결과가 DOMPurify.sanitize의 인자로 바로 전달된다
        """
        body = _function_body(_html(), "renderMarkdownSafe")
        assert re.search(r"DOMPurify\.sanitize\(\s*marked\.parse\(", body)

    def test_given_safe_renderer__when_purify_missing__then_falls_back_to_escaped_text(self):
        """
        Given: renderMarkdownSafe
        When:  DOMPurify 또는 marked가 로드되지 않은 경우의 분기를 본다
        Then:  esc()로 이스케이프한 텍스트만 반환한다 (sanitize 없는 HTML을 쓰지 않는다)
        """
        body = _function_body(_html(), "renderMarkdownSafe")
        assert re.search(r"window\.DOMPurify", body)
        assert re.search(r"return\s+'<pre[^']*'\s*\+\s*esc\(", body)

    def test_given_readme_modal__when_read__then_uses_safe_renderer(self):
        """
        Given: openReadmeModal
        When:  본문을 본다
        Then:  renderMarkdownSafe로 렌더링하고 marked를 직접 부르지 않는다
        """
        body = _function_body(_html(), "openReadmeModal")
        assert "renderMarkdownSafe(" in body
        assert "marked." not in body
