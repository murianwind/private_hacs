"""패널 버튼·토글 동작 테스트 (실제 Chrome, shadow DOM) — Given/When/Then(BDD)

HA는 패널을 shadow DOM 안에 띄운다. change 이벤트는 shadow root를 넘지 않으므로
(composed:false) 처리기가 패널 루트에 붙어 있어야 토글이 동작한다. panel.html의 함수를
그대로 꺼내, open shadow root 안의 패널 요소에 카드를 그린 뒤 실제로 클릭한다.
playwright 또는 Chrome이 없는 환경에서는 건너뛴다 (CI에서는 반드시 실행).
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from test_entity_id_slug import PANEL, _panel_function
from test_readme_sanitize_browser import (  # noqa: F401  (같은 건너뛰기 조건)
    CHROME,
    pytestmark,
)

HTML = PANEL.read_text(encoding="utf-8")
EVIL = "x');window.__pwned=1;('\"<b>"

_RUNNER = r"""
import json, sys
from playwright.sync_api import sync_playwright

job = json.load(sys.stdin)
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    page = browser.new_page()
    page.set_content("<div id=host></div>")
    page.add_script_tag(content=job["code"])
    page.evaluate("repo => setup(repo)", job["repo"])
    page.locator("button.btn-success").click()
    page.locator("label.toggle").click()
    out = page.evaluate("() => ({ calls: window.__calls, pwned: window.__pwned || 0 })")
    browser.close()
print(json.dumps(out))
"""

_SETUP = """
window.__calls = [];
const busyKeys = new Set();
let repos = [];
const PANEL_ACTIONS = {
  install: (...a) => window.__calls.push(['install', a]),
  removeRepo: (...a) => window.__calls.push(['removeRepo', a]),
  toggleBranch: (...a) => window.__calls.push(['toggleBranch', a]),
};
function setup(repo) {
  repos = [repo, Object.assign({}, repo, { branch: 'other', active: false })];
  const host = document.getElementById('host');
  const shadow = host.attachShadow({ mode: 'open' });
  const panel = document.createElement('div');
  panel.id = 'panelRoot';
  shadow.appendChild(panel);
  panel.innerHTML = groupHTML(repo.component_id, [repo]);
  bindPanelActions(panel);
}
"""


@pytest.fixture(scope="module")
def result():
    code = "\n".join([
        _panel_function(HTML, "esc"),
        _panel_function(HTML, "actAttrs"),
        _panel_function(HTML, "changeActAttrs"),
        _panel_function(HTML, "runPanelAction"),
        _panel_function(HTML, "bindPanelActions"),
        _panel_function(HTML, "branchRowHTML"),
        _panel_function(HTML, "groupHTML"),
        _SETUP,
    ])
    repo = {
        "component_id": "my_comp", "branch": EVIL, "name": EVIL, "entry_key": "my_comp@x",
        "repo_url": "owner/repo", "active": True, "is_installed": False, "has_update": False,
        "update_mode": "release", "has_release_or_tag": True, "repo_type": "integration",
    }
    job = {"chrome": CHROME, "code": code, "repo": repo}
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER],
        input=json.dumps(job), capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_given_panel_in_shadow_dom__when_install_clicked__then_install_called_with_exact_args(result):
    """
    Given: shadow DOM 안의 패널, 브랜치·이름에 작은따옴표가 든 미설치 저장소
    When:  설치 버튼을 클릭한다
    Then:  install이 원래 값으로 한 번 호출되고 주입 코드는 실행되지 않는다
    """
    assert ["install", ["my_comp", EVIL, EVIL]] in result["calls"]
    assert result["pwned"] == 0


def test_given_panel_in_shadow_dom__when_branch_toggle_clicked__then_toggle_branch_called(result):
    """
    Given: shadow DOM 안의 패널, 활성 브랜치 토글
    When:  토글을 클릭한다
    Then:  toggleBranch가 checked=false와 함께 한 번 호출된다 (change 이벤트가 패널 루트에서 처리됨)
    """
    assert [c for c in result["calls"] if c[0] == "toggleBranch"] == [["toggleBranch", ["my_comp", EVIL, False]]]
