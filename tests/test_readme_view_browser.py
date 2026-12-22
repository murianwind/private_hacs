"""README 보기 동작 (실제 Chrome) — Given/When/Then(BDD)

panel.html의 README 함수와 포함된 marked·DOMPurify를 그대로 브라우저에서 실행해,
렌더링된 README의 그림·링크·목차 바로가기·배지 줄바꿈을 확인한다.
playwright 또는 Chrome이 없는 환경에서는 건너뛴다 (CI에서는 반드시 실행).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest
from test_entity_id_slug import PANEL, _panel_function
from test_readme_sanitize_browser import (  # noqa: F401  (같은 건너뛰기 조건)
    CHROME,
    MARKED_REAL,
    PURIFY,
    pytestmark,
)

HTML = PANEL.read_text(encoding="utf-8")
_FUNCS = ("esc", "renderMarkdownSafe", "hasUrlScheme", "readmeRepoPath", "readmeImageTarget",
          "readmeLinkHref", "githubSlug", "decorateReadme", "loadReadmeImages", "bindReadmeAnchors")
CODE = "\n".join([
    re.search(r"const README_SANITIZE_OPTIONS = \{.*?\n\};\n", HTML, re.S).group(0),
    re.search(r"const README_MISSING_TEXT = .*?const README_HEADINGS = [^\n]*\n", HTML, re.S).group(0),
    *(_panel_function(HTML, f) for f in _FUNCS),
    """
    window.__calls = [];
    async function wsSend(msg) {
      window.__calls.push(msg.service_data);
      if (msg.service_data.path === 'docs/missing.png') return { error: { message: 'x' } };
      return { result: { response: { data_uri: 'data:image/png;base64,AAAA' } } };
    }
    async function run(md) {
      const box = document.getElementById('box');
      box.innerHTML = renderMarkdownSafe(md);
      bindReadmeAnchors(box);
      await loadReadmeImages('owner/repo', decorateReadme(box, 'owner/repo', 'dev'));
      let scrolled = null;
      HTMLElement.prototype.scrollIntoView = function () { scrolled = this.getAttribute('data-readme-anchor'); };
      box.querySelector('a[href="#series-show-options"]').click();
      const img = alt => box.querySelector('img[alt="' + alt + '"]');
      const link = text => Array.from(box.querySelectorAll('a')).find(a => a.textContent === text);
      return {
        calls: window.__calls,
        header: img('Header').getAttribute('src'),
        rel: img('rel').getAttribute('src'),
        missing: img('missing').getAttribute('src'),
        badge: img('badge').getAttribute('src'),
        badgeBr: !!img('badge').parentElement.querySelector('br'),
        scrolled,
        location: location.hash,
        doc: [link('doc').getAttribute('href'), link('doc').getAttribute('target'), link('doc').getAttribute('rel')],
        ext: [link('ext').getAttribute('href'), link('ext').getAttribute('target')],
        toc: link('toc').getAttribute('target'),
        ids: box.querySelectorAll('[id]').length,
      };
    }
    """,
])

MD = """# Card <!-- omit in toc -->

![badge](https://img.shields.io/badge/a-b-green.svg)
![badge2](https://img.shields.io/badge/c-d-green.svg)

![Header](https://github.com/owner/repo/raw/main/docs/Header.png)
![rel](docs/rel.png)
![missing](docs/missing.png)

- [toc](#series-show-options)
- [doc](docs/guide.md)
- [ext](https://example.com)

## series' `show` Options
"""

_RUNNER = r"""
import json, sys
from playwright.sync_api import sync_playwright

job = json.load(sys.stdin)
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    page = browser.new_page()
    page.set_content("<div id=box></div>")
    for code in (job["marked"], job["purify"], job["code"]):
        page.add_script_tag(content=code)
    out = page.evaluate("md => run(md)", job["md"])
    browser.close()
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def result():
    job = {"chrome": CHROME, "marked": MARKED_REAL, "purify": PURIFY, "code": CODE, "md": MD}
    proc = subprocess.run([sys.executable, "-c", _RUNNER], input=json.dumps(job),
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class TestReadmeViewInBrowser:

    def test_given_repo_images__when_rendered__then_loaded_through_ha(self, result):
        """
        Given: 같은 저장소의 절대 주소 그림, 상대 경로 그림, 없는 그림, 다른 사이트 배지
        When:  README 창에 렌더링한다
        Then:  같은 저장소 그림만 HA 서비스로 받아 data URI로 보이고(주소의 브랜치, 상대 경로는
               README 브랜치), 받지 못한 그림은 주소 없이 대체 텍스트로, 배지는 원래 주소 그대로다
        """
        assert sorted(result["calls"], key=lambda c: c["path"]) == [
            {"repo": "owner/repo", "branch": "main", "path": "docs/Header.png"},
            {"repo": "owner/repo", "branch": "dev", "path": "docs/missing.png"},
            {"repo": "owner/repo", "branch": "dev", "path": "docs/rel.png"},
        ]
        assert result["header"] == result["rel"] == "data:image/png;base64,AAAA"
        assert result["missing"] is None
        assert result["badge"] == "https://img.shields.io/badge/a-b-green.svg"

    def test_given_badges_on_separate_lines__when_rendered__then_same_line(self, result):
        """
        Given: 줄마다 하나씩 쓴 배지 두 개 (빈 줄 없이)
        When:  렌더링한다
        Then:  GitHub처럼 줄바꿈(<br>) 없이 한 줄에 이어진다
        """
        assert result["badgeBr"] is False

    def test_given_toc_link__when_clicked__then_scrolls_to_heading_in_modal(self, result):
        """
        Given: 목차의 #series-show-options 링크와 "series' `show` Options" 제목
        When:  링크를 누른다
        Then:  그 제목으로 스크롤하고, 페이지 주소(#)는 바뀌지 않으며, id 속성은 쓰지 않는다
        """
        assert result["scrolled"] == "series-show-options"
        assert result["location"] == ""
        assert result["toc"] is None
        assert result["ids"] == 0

    def test_given_links__when_rendered__then_open_github_in_new_tab(self, result):
        """
        Given: 상대 링크와 외부 링크
        When:  렌더링한다
        Then:  상대 링크는 저장소 README 브랜치의 GitHub 주소로 바뀌고, 둘 다 새 탭에서 열린다
        """
        assert result["doc"] == ["https://github.com/owner/repo/blob/dev/docs/guide.md",
                                 "_blank", "noopener noreferrer"]
        assert result["ext"] == ["https://example.com", "_blank"]
