"""README 안의 요소가 패널 동작을 실행하지 못하는지 (실제 Chrome) — Given/When/Then(BDD)

README는 등록된 외부 저장소가 정하는 내용인데, README 창은 패널 동작을 위임받는 루트
(bindPanelActions) 안에 있다. data-act/data-change-act 속성이 남으면 관리자의 클릭 한 번으로
설치 같은 동작이 확인 없이 실행된다. 두 겹으로 막는다: sanitize가 data-* 속성을 지우고,
위임 처리기는 #readmeContent 안의 요소를 무시한다.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from test_entity_id_slug import PANEL, _panel_function
from test_readme_sanitize_browser import (  # noqa: F401  (같은 건너뛰기 조건)
    CHROME,
    MARKED_STUB,
    OPTIONS,
    PURIFY,
    pytestmark,
)

HTML = PANEL.read_text(encoding="utf-8")

ACTION_MARKUP = (
    '<a id-x href="#" data-act="install" data-args="[&quot;my_comp&quot;,&quot;main&quot;]">README 링크</a>'
    '<p><label><input type="checkbox" data-change-act="toggleBranch" '
    'data-change-args="[&quot;my_comp&quot;,&quot;main&quot;]">README 체크</label></p>'
)

_RUNNER = r"""
import json, sys
from playwright.sync_api import sync_playwright

job = json.load(sys.stdin)
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    page = browser.new_page()
    page.set_content("<div id=host></div>")
    for code in job["scripts"]:
        page.add_script_tag(content=code)
    out = {}

    # 1) sanitize를 거치지 않고 그대로 넣은 속성 (위임 처리기 쪽 방어)
    page.evaluate("markup => setup(markup, false)", job["markup"])
    page.get_by_text("README 링크").click()
    page.locator("#host input[type=checkbox]").click()
    out["raw"] = page.evaluate("window.__calls")
    page.get_by_text("패널 버튼").click()
    out["panel_button"] = page.evaluate("window.__calls")

    # 2) 실제 README 표시 경로(renderMarkdownSafe)를 거친 뒤 클릭
    page.evaluate("markup => setup(markup, true)", job["markup"])
    out["rendered_html"] = page.evaluate(
        "() => window.__shadow.getElementById('readmeContent').innerHTML")
    page.get_by_text("README 링크").click()
    out["rendered"] = page.evaluate("window.__calls")
    browser.close()
print(json.dumps(out))
"""

_SETUP = """
const PANEL_ACTIONS = {
  install: (...a) => window.__calls.push(['install', a]),
  toggleBranch: (...a) => window.__calls.push(['toggleBranch', a]),
};
function setup(markup, sanitize) {
  window.__calls = [];
  const host = document.getElementById('host');
  if (!window.__shadow) window.__shadow = host.attachShadow({ mode: 'open' });
  const panel = document.createElement('div');
  window.__shadow.replaceChildren(panel);
  panel.innerHTML = '<button data-act="install" data-args="[&quot;panel&quot;]">패널 버튼</button>'
    + '<div id="readmeContent"></div>';
  panel.querySelector('#readmeContent').innerHTML = sanitize ? renderMarkdownSafe(markup) : markup;
  bindPanelActions(panel);
}
"""


@pytest.fixture(scope="module")
def result():
    code = "\n".join([
        _panel_function(HTML, "esc"),
        OPTIONS,
        _panel_function(HTML, "renderMarkdownSafe"),
        _panel_function(HTML, "runPanelAction"),
        _panel_function(HTML, "bindPanelActions"),
        _SETUP,
    ])
    job = {"chrome": CHROME, "scripts": [MARKED_STUB, PURIFY, code], "markup": ACTION_MARKUP}
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER],
        input=json.dumps(job), capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_given_action_attributes_inside_readme__when_clicked__then_no_panel_action_runs(result):
    """
    Given: README 영역 안에 data-act 링크와 data-change-act 체크박스가 남아 있는 상태
    When:  클릭한다
    Then:  어떤 패널 동작도 호출되지 않는다
    """
    assert result["raw"] == []


def test_given_panel_button_outside_readme__when_clicked__then_action_runs(result):
    """
    Given: README 영역 밖의 패널 버튼
    When:  클릭한다
    Then:  동작이 그대로 호출된다 (방어가 패널 버튼을 막지 않는다)
    """
    assert result["panel_button"] == [["install", ["panel"]]]


def test_given_readme_with_action_attributes__when_rendered__then_data_attributes_removed(result):
    """
    Given: data-act·data-args·data-change-act가 든 README
    When:  renderMarkdownSafe로 렌더링하고 링크를 클릭한다
    Then:  data-* 속성이 남지 않고 동작도 실행되지 않는다
    """
    assert "data-" not in result["rendered_html"]
    assert result["rendered"] == []
