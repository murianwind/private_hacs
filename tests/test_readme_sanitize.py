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

# npm dompurify@3.5.1 의 dist/purify.min.js에서 마지막 줄의 소스맵 참조
# (`//# sourceMappingURL=purify.min.js.map`, 맵 파일을 포함하지 않아 404가 난다)만 지운 파일.
# 재현: `npm pack dompurify@3.5.1` → dist/purify.min.js의 마지막 줄 삭제 → sha256.
# (tarball integrity는 npm 레지스트리 기록과 대조해 확인했다)
PURIFY_VERSION = "3.5.1"
PURIFY_SHA256 = "e2b2eb392a362df483ef5e198d55357c566c9e201091e05d84bd60547edd2f35"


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

    def test_given_vendored_purify__when_read__then_no_dangling_sourcemap_reference(self):
        """
        Given: 포함된 purify.min.js
        When:  소스맵 참조를 찾는다
        Then:  없다 (맵 파일을 포함하지 않으므로 개발자 도구에서 404가 나면 안 된다)
        """
        assert "sourceMappingURL" not in PURIFY.read_text(encoding="utf-8")

    def test_given_panel__when_loaded_by_panel_loader__then_purify_script_is_picked_up(self):
        """
        Given: panel.html과 panel.py가 쓰는 스크립트 추출 정규식
        When:  패널 로더가 하는 것처럼 <script> 태그를 추출한다
        Then:  purify.min.js가 추출 대상에 있다

        panel.py의 로더는 이 태그들을 document.head에 동적으로 추가하므로 src 스크립트의
        실행 순서는 보장되지 않는다. 그래서 순서에 기대지 않고 renderMarkdownSafe가 호출
        시점에 window.DOMPurify를 검사하고, 없으면 텍스트로 대체한다(아래 폴백 테스트).
        """
        scripts = re.findall(r"<script\b([^>]*)>([\s\S]*?)</script>", _html(), re.I)
        srcs = [m.group(1) for a, _ in scripts if (m := re.search(r"src=[\"']([^\"']+)[\"']", a))]
        assert "/private_hacs_panel/js/purify.min.js" in srcs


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


class TestSanitizeOptions:
    def test_given_safe_renderer__when_read__then_ui_redress_tags_and_attrs_forbidden(self):
        """
        Given: renderMarkdownSafe
        When:  sanitize 옵션을 본다
        Then:  <style>/<form>/<input> 등 폼 요소와 style/class/id 속성을 금지한다
               (패널은 Shadow DOM 없이 삽입되므로 UI 변조·피싱에 쓰일 수 있다)
        """
        html = _html()
        assert re.search(
            r"DOMPurify\.sanitize\([^;]*README_SANITIZE_OPTIONS\)",
            _function_body(html, "renderMarkdownSafe"),
        ), "sanitize 호출이 옵션을 쓰지 않는다"
        forbid_tags = re.search(r"FORBID_TAGS:\s*\[([^\]]*)\]", html)
        forbid_attr = re.search(r"FORBID_ATTR:\s*\[([^\]]*)\]", html)
        assert forbid_tags and forbid_attr, "sanitize 옵션이 없다"
        for tag in ("style", "form", "input", "button", "textarea", "select", "option", "video", "audio", "source", "dialog"):
            assert f"'{tag}'" in forbid_tags.group(1), tag
        for attr in ("style", "class", "id", "name"):
            assert f"'{attr}'" in forbid_attr.group(1), attr
