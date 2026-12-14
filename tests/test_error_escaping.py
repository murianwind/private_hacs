"""
오류 메시지 이스케이프 테스트 — Given/When/Then(BDD)

err.message와 toast 메시지는 서버/네트워크 응답에서 오는 값이라 HTML이 섞일 수 있다.
innerHTML에 그대로 넣으면 안 되고, esc()로 이스케이프하거나 textContent로 넣어야 한다.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import os
from pathlib import Path

import pytest

from custom_components.private_hacs.panel import _PANEL_JS

ROOT = Path(__file__).parent.parent / "custom_components" / "private_hacs" / "frontend"
HTML = (ROOT / "panel.html").read_text(encoding="utf-8")
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
IN_CI = os.environ.get("CI", "").lower() == "true"


def _function_body(name: str) -> str:
    start = HTML.index(f"function {name}(")
    brace = HTML.index("{", start)
    depth = 0
    for i in range(brace, len(HTML)):
        depth += {"{": 1, "}": -1}.get(HTML[i], 0)
        if depth == 0:
            return HTML[start : i + 1]
    raise AssertionError(name)


class TestStaticEscaping:
    def test_given_panel_html__when_innerhtml_uses_error_message__then_always_escaped(self):
        """
        Given: panel.html의 innerHTML 대입문
        When:  .message 를 쓰는 문장을 찾는다
        Then:  모두 esc(...) 안에서만 쓰인다
        """
        offenders = []
        for no, line in enumerate(HTML.splitlines(), 1):
            if "innerHTML" not in line:
                continue
            stripped = re.sub(r"esc\([^()]*(?:\([^()]*\)[^()]*)*\)", "", line)
            if re.search(r"\.message\b", stripped):
                offenders.append((no, line.strip()))
        assert offenders == []

    def test_given_toast__when_read__then_message_not_inserted_as_html(self):
        """
        Given: toast 함수
        When:  본문을 본다
        Then:  msg를 innerHTML로 넣지 않는다 (textContent 사용)
        """
        body = _function_body("toast")
        assert "innerHTML" not in body
        assert "textContent" in body

    def test_given_panel_loader__when_load_fails__then_message_not_concatenated_into_html(self):
        """
        Given: 패널 로더(_PANEL_JS)의 catch 블록
        When:  오류 메시지를 표시한다
        Then:  innerHTML 문자열에 err.message를 이어 붙이지 않는다
        """
        assert not re.search(r"innerHTML\s*=.*err\.message", _PANEL_JS)
        assert "textContent" in _PANEL_JS


@pytest.mark.skipif(
    not IN_CI and not (CHROME and importlib.util.find_spec("playwright")),
    reason="playwright 또는 Chrome/Chromium이 없다",
)
class TestToastInBrowser:
    def test_given_html_in_message__when_toast__then_shown_as_text_and_not_executed(self):
        """
        Given: <img onerror>가 든 오류 메시지
        When:  toast로 표시한다
        Then:  img 요소가 만들어지지 않고 스크립트가 실행되지 않으며 텍스트로 보인다
        """
        assert CHROME, "Chrome/Chromium을 찾을 수 없다"
        job = {
            "chrome": CHROME,
            "toast": _function_body("toast"),
            "msg": '<img src=x onerror="window.__pwned_toast=1"> 실패',
        }
        runner = r"""
import json, sys
from playwright.sync_api import sync_playwright
job = json.load(sys.stdin)
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=job["chrome"], args=["--no-sandbox"])
    page = b.new_page()
    page.set_content("<div id=toastContainer></div>")
    page.add_script_tag(content="const $el = id => document.getElementById(id);" + job["toast"])
    page.evaluate("m => toast(m, 'error')", job["msg"])
    page.wait_for_timeout(300)
    print(json.dumps({
        "pwned": page.evaluate("window.__pwned_toast || 0"),
        "imgs": page.evaluate("document.querySelectorAll('#toastContainer img').length"),
        "text": page.inner_text("#toastContainer"),
    }))
    b.close()
"""
        proc = subprocess.run(
            [sys.executable, "-c", runner], input=json.dumps(job),
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)

        assert out["pwned"] == 0
        assert out["imgs"] == 0
        assert "<img" in out["text"] and "실패" in out["text"]
