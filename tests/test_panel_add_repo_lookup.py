"""저장소 추가 창의 조회 (점검 이슈 #105, #108) — Given/When/Then(BDD), node 실행

- #108: 입력을 고치거나 창을 닫은 뒤에 도착한 이전 조회 응답은 버린다.
- #105: 릴리즈 유무를 확인하지 못했으면(null) 커밋 추적이 아니라 릴리즈 방식으로 등록한다.
"""
from __future__ import annotations

import re

import pytest
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function
from test_panel_misc import _node

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")

HTML = PANEL.read_text(encoding="utf-8")

_HARNESS = r"""
function setTimeout() { return 0; }
function clearTimeout() {}
let _pendingRepoInfo = null, _repoLookupTimer = null;
const repos = [];
const els = {};
function $el(id) {
  return els[id] || (els[id] = {
    value: '', textContent: '', innerHTML: '', disabled: false, style: {},
    classList: { add() {}, remove() {} }, querySelector: () => null, querySelectorAll: () => [],
  });
}
const waiting = {};
function wsSend(msg) {
  return new Promise((resolve, reject) => { waiting[msg.service_data.repo] = { resolve, reject }; });
}
function renderBranchSelectList() {}
function selectRepoType() {}
function toast() {}
const flush = () => new Promise(r => setImmediate(r));
const answer = async (repo, extra) => {
  waiting[repo].resolve({ result: { response: Object.assign(
    { full_name: repo, name: repo.split('/')[1], branches: ['main'], default_branch: 'main' }, extra) } });
  await flush();
};
const state = () => ({ pending: _pendingRepoInfo && _pendingRepoInfo.repo,
                       preview: $el('previewName').textContent });
const type = value => handleRepoInput({ target: { value } });
"""


def _run(body: str):
    seq = re.search(r"^let _repoLookupSeq[^\n]*\n", HTML, re.M)
    script = "\n".join([
        _HARNESS,
        seq.group(0) if seq else "",
        _panel_function(HTML, "_parseRepoInput"),
        _panel_function(HTML, "handleRepoInput"),
        _panel_function(HTML, "lookupRepo"),
        _panel_function(HTML, "selectBranchItem"),
        _panel_function(HTML, "closeAddModal"),
        "(async () => {" + body + "})();",
    ])
    return _node(script)


def test_given_older_lookup_finishes_last__when_input_changed__then_newer_repo_kept():
    """
    Given: o/a 조회 중에 입력을 o/b로 바꿨고 o/b 응답이 먼저 도착
    When:  o/a 응답이 늦게 도착한다
    Then:  미리보기와 추가 대상은 o/b 그대로다
    """
    out = _run("""
      type('o/a'); lookupRepo('o/a');
      type('o/b'); lookupRepo('o/b');
      await answer('o/b'); await answer('o/a');
      console.log(JSON.stringify(state()));
    """)
    assert out == {"pending": "o/b", "preview": "o/b"}


def test_given_input_changed_before_new_lookup__when_old_answer_arrives__then_ignored():
    """
    Given: o/a 조회 중에 입력을 고쳤고 새 조회는 아직 시작하지 않음(입력 대기)
    When:  o/a 응답이 도착한다
    Then:  추가 대상이 생기지 않는다
    """
    out = _run("""
      type('o/a'); lookupRepo('o/a');
      type('o/ab');
      await answer('o/a');
      console.log(JSON.stringify({ pending: _pendingRepoInfo }));
    """)
    assert out == {"pending": None}


def test_given_modal_closed__when_old_answer_arrives__then_ignored():
    """
    Given: 조회 중에 추가 창을 닫음
    When:  응답이 도착한다
    Then:  추가 대상이 생기지 않는다
    """
    out = _run("""
      type('o/a'); lookupRepo('o/a');
      closeAddModal();
      await answer('o/a');
      console.log(JSON.stringify({ pending: _pendingRepoInfo }));
    """)
    assert out == {"pending": None}


def test_given_older_lookup_fails_late__when_newer_shown__then_preview_not_overwritten():
    """
    Given: o/b 결과가 보이는 상태
    When:  이전 o/a 조회가 늦게 실패한다
    Then:  '조회 실패' 안내로 덮어쓰지 않는다
    """
    out = _run("""
      type('o/a'); lookupRepo('o/a');
      type('o/b'); lookupRepo('o/b');
      await answer('o/b');
      waiting['o/a'].reject(new Error('시간 초과')); await flush();
      console.log(JSON.stringify(state()));
    """)
    assert out == {"pending": "o/b", "preview": "o/b"}


@pytest.mark.parametrize("has_releases,mode", [("null", "release"), ("true", "release"), ("false", "commit")])
def test_given_release_check_result__when_default_branch_selected__then_update_mode(has_releases, mode):
    """
    Given: 릴리즈 유무가 모름(null)·있음·없음
    When:  기본 브랜치를 고른다
    Then:  모름과 있음은 release, 없음만 commit 방식이 된다
    """
    out = _run("""
      type('o/a'); lookupRepo('o/a');
      await answer('o/a', { has_releases: %s });
      selectBranchItem({ dataset: { branch: 'main' }, classList: { add() {} } });
      console.log(JSON.stringify({ mode: _pendingRepoInfo.update_mode }));
    """ % has_releases)
    assert out == {"mode": mode}
