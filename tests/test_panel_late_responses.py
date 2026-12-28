"""버전 선택·추적 브랜치 변경·README 창의 늦은 응답 — Given/When/Then(BDD), node 실행

세 창은 열릴 때 서버에 조회를 보낸다. 창을 닫거나 다른 대상으로 다시 연 뒤에 도착한 이전
조회의 응답(성공·실패 모두)은 버려야 한다. 버리지 않으면 지금 창에 다른 저장소의 목록이
보이고, 버전 선택 창에서는 다른 저장소의 태그를 골라 설치를 요청할 수 있다.
"""
from __future__ import annotations

import re

import pytest
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function
from test_panel_misc import _node

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")

HTML = PANEL.read_text(encoding="utf-8")

_HARNESS = r"""
const console_log = console.log;
console.log = () => {};
const repos = [];
const els = {};
function $el(id) {
  return els[id] || (els[id] = {
    textContent: '', innerHTML: '', disabled: false,
    classList: { add() {}, remove() {} }, querySelector: () => null, querySelectorAll: () => [],
  });
}
const waiting = [];
function wsSend() { return new Promise((resolve, reject) => waiting.push({ resolve, reject })); }
const flush = () => new Promise(r => setImmediate(r));
const answer = async (i, response) => { waiting[i].resolve({ result: { response } }); await flush(); };
const fail = async (i, message) => { waiting[i].reject(new Error(message)); await flush(); };
const print = value => console_log(JSON.stringify(value));
const README_MISSING_TEXT = 'README 없음';
function renderMarkdownSafe(t) { return t; }
function bindReadmeAnchors() {}
function decorateReadme() { return []; }
function loadReadmeImages() {}
"""

_FUNCTIONS = (
    "esc",
    "openReleaseModal", "renderReleaseList", "closeReleaseModal",
    "openBranchChangeModal", "renderBranchChangeList", "closeBranchChangeModal",
    "openReadmeModal",
)


def _run(body: str):
    declarations = re.findall(r"^let _(?:releaseModalState|branchChangeState|readmeRequest)\b[^\n]*\n", HTML, re.M)
    close_readme = re.search(r"^function closeReadmeModal\(\) \{(?:[^\n]*\}\n|.*?\n\}\n)", HTML, re.M | re.S)
    script = "\n".join([
        _HARNESS,
        "".join(declarations),
        *[_panel_function(HTML, name) for name in _FUNCTIONS],
        close_readme.group(0),
        "(async () => {" + body + "})();",
    ])
    return _node(script)


def _releases(tag):
    return "{ releases: [{ tag_name: '%s', name: '%s' }] }" % (tag, tag)


# ── 버전 선택 창 ───────────────────────────────────────────────

def test_given_another_repo_opened__when_old_release_list_arrives__then_ignored():
    """
    Given: a의 버전 선택 창을 연 뒤 닫지 않고 b의 창을 열었고 b의 목록이 먼저 도착
    When:  a의 목록이 늦게 도착한다
    Then:  창의 목록과 설치 대상은 b 그대로다
    """
    out = _run("""
      openReleaseModal('a', 'main', 'A', ''); openReleaseModal('b', 'main', 'B', '');
      await answer(1, %s); await answer(0, %s);
      const list = $el('releaseList').innerHTML;
      print({ id: _releaseModalState.componentId, tags: _releaseModalState.releases.map(r => r.tag_name),
              showsA: list.includes('a-1'), showsB: list.includes('b-1') });
    """ % (_releases("b-1"), _releases("a-1")))
    assert out == {"id": "b", "tags": ["b-1"], "showsA": False, "showsB": True}


def test_given_release_modal_closed__when_list_arrives__then_state_stays_empty():
    """
    Given: 버전 선택 창을 열었다가 닫음
    When:  목록이 도착한다
    Then:  설치 대상이 생기지 않는다
    """
    out = _run("""
      openReleaseModal('a', 'main', 'A', ''); closeReleaseModal();
      await answer(0, %s);
      print({ id: _releaseModalState.componentId, count: _releaseModalState.releases.length });
    """ % _releases("a-1"))
    assert out == {"id": None, "count": 0}


def test_given_newer_release_list_shown__when_old_lookup_fails__then_not_overwritten():
    """
    Given: b의 목록이 보이는 상태
    When:  이전 a 조회가 늦게 실패한다
    Then:  a의 오류 안내로 덮어쓰지 않는다
    """
    out = _run("""
      openReleaseModal('a', 'main', 'A', ''); openReleaseModal('b', 'main', 'B', '');
      await answer(1, %s); await fail(0, 'A 시간 초과');
      const list = $el('releaseList').innerHTML;
      print({ showsError: list.includes('A 시간 초과'), showsB: list.includes('b-1') });
    """ % _releases("b-1"))
    assert out == {"showsError": False, "showsB": True}


# ── 추적 브랜치 변경 창 ─────────────────────────────────────────

def test_given_another_repo_opened__when_old_branch_list_arrives__then_ignored():
    """
    Given: a의 브랜치 변경 창을 연 뒤 b의 창을 열었고 b의 브랜치가 먼저 도착
    When:  a의 브랜치가 늦게 도착한다
    Then:  b의 브랜치 목록이 그대로다
    """
    out = _run("""
      openBranchChangeModal('a', 'main', 'A', 'o/a'); openBranchChangeModal('b', 'main', 'B', 'o/b');
      await answer(1, { branches: ['b-dev'] }); await answer(0, { branches: ['a-dev'] });
      const list = $el('branchChangeList').innerHTML;
      print({ showsA: list.includes('a-dev'), showsB: list.includes('b-dev') });
    """)
    assert out == {"showsA": False, "showsB": True}


@pytest.mark.parametrize("late", ["await answer(0, { branches: ['a-dev'] });", "await fail(0, 'A 시간 초과');"])
def test_given_branch_modal_closed__when_late_result_arrives__then_list_untouched(late):
    """
    Given: 브랜치 변경 창을 열었다가 닫음
    When:  늦은 응답이나 실패가 도착한다
    Then:  창의 목록을 건드리지 않는다
    """
    out = _run("""
      openBranchChangeModal('a', 'main', 'A', 'o/a'); closeBranchChangeModal();
      $el('branchChangeList').innerHTML = '닫힘';
      %s
      print({ list: $el('branchChangeList').innerHTML });
    """ % late)
    assert out == {"list": "닫힘"}


# ── README 창 ──────────────────────────────────────────────────

@pytest.mark.parametrize("late", ["await answer(0, { content: 'A 문서' });", "await fail(0, 'A 시간 초과');"])
def test_given_another_readme_shown__when_old_result_arrives__then_not_overwritten(late):
    """
    Given: a의 README를 연 뒤 b의 README를 열었고 b의 내용이 보임
    When:  a의 응답이나 실패가 늦게 도착한다
    Then:  b의 내용이 그대로다
    """
    out = _run("""
      openReadmeModal('o/a', 'A', 'main'); openReadmeModal('o/b', 'B', 'main');
      await answer(1, { content: 'B 문서' });
      %s
      print({ content: $el('readmeContent').innerHTML });
    """ % late)
    assert out == {"content": "B 문서"}


def test_given_readme_modal_closed__when_content_arrives__then_not_rendered():
    """
    Given: README 창을 열었다가 닫음
    When:  내용이 도착한다
    Then:  닫힌 창에 그리지 않는다 (그림 조회도 시작하지 않는다)
    """
    out = _run("""
      openReadmeModal('o/a', 'A', 'main'); closeReadmeModal();
      $el('readmeContent').innerHTML = '닫힘';
      await answer(0, { content: 'A 문서' });
      print({ content: $el('readmeContent').innerHTML });
    """)
    assert out == {"content": "닫힘"}


def test_given_single_open__when_result_arrives__then_rendered():
    """
    Given: README 창과 버전 선택 창을 한 번씩 연 상태 (다시 열거나 닫지 않음)
    When:  응답이 도착한다
    Then:  내용이 그려진다 (정상 흐름 유지)
    """
    out = _run("""
      openReadmeModal('o/a', 'A', 'main'); openReleaseModal('a', 'main', 'A', '');
      await answer(0, { content: 'A 문서' }); await answer(1, %s);
      print({ content: $el('readmeContent').innerHTML, tags: _releaseModalState.releases.map(r => r.tag_name) });
    """ % _releases("a-1"))
    assert out == {"content": "A 문서", "tags": ["a-1"]}
