"""
오류 메시지 이스케이프 테스트 — Given/When/Then(BDD)

err.message와 toast 메시지는 서버/네트워크 응답에서 오는 값이라 HTML이 섞일 수 있다.
innerHTML에 그대로 넣으면 안 되고, esc()로 이스케이프하거나 textContent로 넣어야 한다.

브라우저 테스트는 별도 프로세스에서 한 번만 Chrome을 띄워 모든 시나리오를 실행한다
(동기 playwright의 이벤트 루프가 HA 테스트 플러그인 정리 단계와 충돌하기 때문).
CI(CI=true)에서는 playwright/Chrome이 없으면 skip 대신 명확한 메시지로 실패한다.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from custom_components.private_hacs.panel import _PANEL_JS

ROOT = Path(__file__).parent.parent / "custom_components" / "private_hacs" / "frontend"
HTML = (ROOT / "panel.html").read_text(encoding="utf-8")
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
IN_CI = os.environ.get("CI", "").lower() == "true"

# 브라우저 테스트만 도구 유무의 영향을 받는다. 정적 검사는 어디서든 실행된다.
# 도구가 없으면 로컬에서는 skip, CI에서는 아래 rendered 픽스처가 명확한 메시지로 실패시킨다.
_browser_mark = [
    pytest.mark.skipif(
        not IN_CI and not (HAS_PLAYWRIGHT and CHROME),
        reason="playwright 또는 Chrome/Chromium이 없다",
    )
]

PAYLOAD = '<img src=x onerror="window.__pwned_err=1">'


def _function_source(name: str) -> str:
    """panel.html에서 (async) function name(...) {...} 전체를 중괄호 균형으로 잘라낸다."""
    m = re.search(rf"(?:async\s+)?function {name}\(", HTML)
    assert m, name
    brace = HTML.index("{", m.start())
    depth = 0
    for i in range(brace, len(HTML)):
        depth += {"{": 1, "}": -1}.get(HTML[i], 0)
        if depth == 0:
            return HTML[m.start() : i + 1]
    raise AssertionError(name)


def _init_iife_source() -> str:
    m = re.search(r"\(async function\(\) \{\n\s*try \{ await connectWS\(\); await loadData\(\); \}.*?\n\}\)\(\);", HTML, re.S)
    assert m, "초기 연결 IIFE를 찾을 수 없다"
    return m.group(0)


def _innerhtml_statements() -> list[tuple[int, str]]:
    """innerHTML 대입문을 여러 줄에 걸친 것까지 문장(;로 줄이 끝나는 곳) 단위로 모은다."""
    out = []
    for m in re.finditer(r"innerHTML\s*\+?=", HTML):
        end = re.compile(r";[ \t]*(?:\n|$)").search(HTML, m.end())
        assert end, "문장 끝을 찾을 수 없다"
        out.append((HTML.count("\n", 0, m.start()) + 1, HTML[m.start() : end.end()]))
    return out


class TestStaticEscaping:
    def test_given_panel_html__when_innerhtml_statement_uses_error_message__then_always_escaped(self):
        """
        Given: panel.html의 innerHTML 대입문 (여러 줄에 걸친 문장 포함)
        When:  .message 를 쓰는 문장을 찾는다
        Then:  모두 esc(...) 안에서만 쓰인다
        """
        offenders = []
        for line_no, stmt in _innerhtml_statements():
            stripped = re.sub(r"esc\([^()]*(?:\([^()]*\)[^()]*)*\)", "", stmt)
            if re.search(r"\.message\b", stripped):
                offenders.append((line_no, stmt.strip().splitlines()[0]))
        assert offenders == []

    def test_given_statement_scanner__when_multiline_unescaped_message__then_detected(self):
        """
        Given: 줄이 나뉜 innerHTML 문장에서 .message를 이스케이프 없이 쓰는 이전 코드
        When:  문장 단위로 검사한다
        Then:  검출된다 (줄 단위 검사가 놓치던 경우)
        """
        sample = "x.innerHTML = '<div>'\n  + '<p>' + err.message + '</p></div>';\n"
        m = re.search(r"innerHTML\s*\+?=", sample)
        end = re.compile(r";[ \t]*(?:\n|$)").search(sample, m.end())
        stmt = sample[m.start() : end.end()]
        assert re.search(r"\.message\b", re.sub(r"esc\([^()]*\)", "", stmt))

    def test_given_toast__when_read__then_message_not_inserted_as_html(self):
        body = _function_source("toast")
        assert "innerHTML" not in body
        assert "textContent" in body

    def test_given_panel_loader__when_load_fails__then_message_not_concatenated_into_html(self):
        assert not re.search(r"innerHTML\s*=.*err\.message", _PANEL_JS)
        assert "textContent" in _PANEL_JS


_RUNNER = r"""
import json, sys
from playwright.sync_api import sync_playwright

job = json.load(sys.stdin)
out = {}
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    for name, case in job["cases"].items():
        page = browser.new_page()
        page.set_content(case["body"])
        page.add_script_tag(content=case["script"])
        page.wait_for_timeout(400)
        out[name] = {
            "pwned": page.evaluate("window.__pwned_err || 0"),
            "imgs": page.evaluate("document.querySelectorAll('img').length"),
            "text": page.evaluate("document.body.innerText"),
        }
        page.close()
    browser.close()
print(json.dumps(out))
"""

_BODY = (
    "<div id=toastContainer></div><div id=repoGrid></div><div id=stats></div><div id=filterBar></div>"
    "<div id=readmeTitle></div><div id=readmeContent></div><div id=readmeModal></div>"
)
_COMMON = (
    "const $el = id => document.getElementById(id);"
    + _function_source("esc")
    + _function_source("toast")
)
_P = json.dumps(PAYLOAD)
CASES = {
    "toast": {
        "body": _BODY,
        "script": _COMMON + f"toast({_P}, 'error');",
    },
    "load_data": {
        "body": _BODY,
        "script": _COMMON
        + "let repos = []; function renderAll() {} function bindPanelActions() {}"
        + f"async function fetchRepos() {{ throw new Error({_P}); }}"
        + _function_source("loadData")
        + "loadData();",
    },
    "readme": {
        "body": _BODY,
        "script": _COMMON
        + f"async function wsSend() {{ throw new Error({_P}); }}"
        + "function renderMarkdownSafe(c) { return c; }"
        + "let _readmeRequest = 0;"
        + _function_source("openReadmeModal")
        + "openReadmeModal('o/r', 'n');",
    },
    "init": {
        "body": _BODY,
        "script": _COMMON
        + f"async function connectWS() {{ throw new Error({_P}); }}"
        + "async function loadData() {}"
        + _init_iife_source(),
    },
    "panel_loader": {
        "body": "<div id=host></div>",
        "script": f"window.fetch = () => Promise.reject(new Error({_P}));"
        + _PANEL_JS
        + "document.getElementById('host').appendChild(document.createElement('private-hacs-panel'));",
    },
}


@pytest.fixture(scope="module")
def rendered():
    if IN_CI:
        assert HAS_PLAYWRIGHT, "CI에 playwright가 설치돼 있지 않다 (requirements-test.txt 확인)"
        assert CHROME, "CI에서 Chrome/Chromium을 찾을 수 없다"
    job = {"chrome": CHROME, "cases": CASES}
    proc = subprocess.run(
        [sys.executable, "-c", _RUNNER], input=json.dumps(job),
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("name", list(CASES))
class TestErrorPathsInBrowser:
    pytestmark = _browser_mark

    def test_given_html_in_error__when_shown__then_text_only_and_not_executed(self, rendered, name):
        """
        Given: <img onerror>가 든 오류 메시지 (toast / 데이터 로드 / README 조회 / 초기 연결 / 패널 로더)
        When:  각 경로가 오류를 화면에 표시한다
        Then:  img 요소가 만들어지지 않고 스크립트가 실행되지 않으며, 메시지는 텍스트로 보인다
        """
        out = rendered[name]

        assert out["pwned"] == 0
        assert out["imgs"] == 0
        assert "<img" in out["text"]
