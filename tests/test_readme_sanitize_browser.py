"""
README sanitize 동작 테스트 (실제 Chrome) — Given/When/Then(BDD)

panel.html의 renderMarkdownSafe를 그대로 꺼내 포함된 DOMPurify와 함께 브라우저에서
실행해, 악성 README가 스크립트를 실행하거나 UI를 변조하지 못하는지 확인한다.

marked 자리에는 입력을 그대로 돌려주는 대역(identity)을 쓴다. marked는 README의 raw
HTML을 그대로 통과시키므로 가장 불리한 경우와 같고, sanitize 단계만 순수하게 검증한다.
playwright 또는 Chrome이 없는 환경에서는 건너뛴다 (GitHub Actions ubuntu 러너에는 Chrome이 있다).

브라우저는 별도 프로세스에서 한 번만 띄워 모든 시나리오를 실행한다. 동기 playwright가 남기는
이벤트 루프가 HA 테스트 플러그인의 정리 단계와 충돌하기 때문이다.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).parent.parent / "custom_components" / "private_hacs" / "frontend"
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(CHROME is None, reason="Chrome/Chromium not found")

HTML = (ROOT / "panel.html").read_text(encoding="utf-8")
ESC = re.search(r"function esc\(s\) \{.*?\n\}\n", HTML, re.S).group(0)
OPTIONS = re.search(r"const README_SANITIZE_OPTIONS = \{.*?\n\};\n", HTML, re.S).group(0)
RENDER = re.search(r"function renderMarkdownSafe\(content\) \{.*?\n\}\n", HTML, re.S).group(0)
PURIFY = (ROOT / "js" / "purify.min.js").read_text(encoding="utf-8")
MARKED_STUB = "window.marked = { parse: function(s) { return s; }, setOptions: function() {} };"

SCRIPT_PAYLOAD = """
<img src=x onerror="window.__pwned_img=1">
<a href="javascript:window.__pwned_href=1" id=l>x</a>
<svg onload="window.__pwned_svg=1"></svg>
<script>window.__pwned_script=1</script>
<iframe srcdoc="<script>parent.__pwned_iframe=1</script>"></iframe>
"""
FLAGS = ["__pwned_img", "__pwned_href", "__pwned_svg", "__pwned_script", "__pwned_iframe"]


_RUNNER = r"""
import json, sys
from playwright.sync_api import sync_playwright

job = json.load(sys.stdin)
out = {}
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    for name, case in job["cases"].items():
        page = browser.new_page()
        page.set_content("<div id=o></div>")
        page.add_script_tag(content=job["marked_stub"])
        if case["with_purify"]:
            page.add_script_tag(content=job["purify"])
        page.add_script_tag(content=job["render"])
        page.evaluate("t => { document.getElementById('o').innerHTML = renderMarkdownSafe(t); }", case["markdown"])
        page.wait_for_timeout(300)
        flags = {f: page.evaluate("window." + f + " || 0") for f in job["flags"]}
        out[name] = {"html": page.inner_html("#o"), "flags": flags}
        page.close()
    browser.close()
print(json.dumps(out))
"""

UI_REDRESS = (
    "<style>body{display:none}</style>"
    '<form action="https://evil.example"><input name=t><button>go</button>'
    "<textarea></textarea><select><option>a</option></select></form>"
    '<div style="position:fixed;inset:0" class="modal open" id="repoGrid" name="x">가짜</div>'
)
NORMAL = (
    "<h1>Title</h1><table><tr><td>1</td></tr></table>"
    '<a href="https://example.com">link</a><img src="https://example.com/a.png">'
    "<pre><code>x</code></pre><ul><li><strong>b</strong></li></ul>"
)
CASES = {
    "script": {"markdown": SCRIPT_PAYLOAD, "with_purify": True},
    "redress": {"markdown": UI_REDRESS, "with_purify": True},
    "normal": {"markdown": NORMAL, "with_purify": True},
    "no_purify": {"markdown": SCRIPT_PAYLOAD, "with_purify": False},
}


@pytest.fixture(scope="module")
def rendered():
    """모든 시나리오를 한 번의 브라우저 실행으로 렌더링한다: {이름: {html, flags}}."""
    job = {
        "chrome": CHROME,
        "marked_stub": MARKED_STUB,
        "purify": PURIFY,
        "render": ESC + OPTIONS + RENDER,
        "flags": FLAGS,
        "cases": CASES,
    }
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER],
        input=json.dumps(job), capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class TestReadmeSanitizeInBrowser:
    def test_given_script_injection_readme__when_rendered__then_nothing_executes(self, rendered):
        """
        Given: onerror/javascript:/svg onload/<script>/iframe srcdoc가 든 README
        When:  renderMarkdownSafe로 렌더링해 DOM에 넣는다
        Then:  어떤 스크립트도 실행되지 않는다
        """
        assert rendered["script"]["flags"] == {f: 0 for f in FLAGS}

    def test_given_ui_redress_readme__when_rendered__then_style_and_form_elements_removed(self, rendered):
        """
        Given: <style>, <form><input><button>, style/class/id 속성으로 가짜 오버레이를 만드는 README
        When:  렌더링
        Then:  해당 태그와 속성이 모두 제거된다
        """
        html = rendered["redress"]["html"].replace('class="markdown-body"', "")

        for tag in ("<style", "<form", "<input", "<button", "<textarea", "<select", "<option"):
            assert tag not in html, tag
        for attr in ("style=", "class=", "id=", "name="):
            assert attr not in html, attr

    def test_given_normal_markdown_html__when_rendered__then_content_preserved(self, rendered):
        """
        Given: 제목/표/링크/이미지/코드/목록이 든 정상적인 README HTML
        When:  렌더링
        Then:  내용이 유지된다
        """
        html = rendered["normal"]["html"]

        for tag in ("<h1", "<table", "<a ", "<img", "<pre", "<code", "<li", "<strong"):
            assert tag in html, tag
        assert 'href="https://example.com"' in html

    def test_given_purify_not_loaded__when_rendered__then_escaped_text_only(self, rendered):
        """
        Given: DOMPurify가 로드되지 않은 상태
        When:  악성 README를 렌더링
        Then:  HTML로 해석하지 않고 이스케이프한 텍스트로만 보여준다 (스크립트 미실행)
        """
        case = rendered["no_purify"]

        assert case["html"].startswith("<pre")
        assert "<img" not in case["html"] and "<script" not in case["html"]
        assert case["flags"] == {f: 0 for f in FLAGS}
