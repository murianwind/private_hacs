"""패널 버튼 동작과 서비스 호출 결과 처리 테스트 (node) — Given/When/Then(BDD)

panel.html의 함수를 그대로 꺼내 node로 실행한다.
- 브랜치·태그·표시 이름은 인라인 onclick의 JS 문자열이 아니라 data-* 속성(JSON)으로
  넘기고 이벤트 위임으로 호출한다. 작은따옴표가 든 값도 코드로 해석되지 않아야 한다.
- 서비스 호출이 실패 응답(success:false)을 받으면 성공 안내 대신 오류로 처리해야 한다.
"""
from __future__ import annotations

import json
import re
import subprocess

import pytest
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")

HTML = PANEL.read_text(encoding="utf-8")

# 작은따옴표·큰따옴표·꺾쇠·& 가 모두 든 값 (onclick JS 문자열 탈출 시도)
EVIL = "x');window.__pwned=1;('\"<b>&amp;"

# HTML 속성 값을 브라우저처럼 되돌리는 node 코드 (DOM 없이 dataset을 흉내 낸다)
_DECODE = r"""
function decodeAttr(v) {
  return v.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, '<')
          .replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
function datasetOf(html) {
  const out = [];
  const re = /<[a-z]+\b([^>]*)>/gi; let m;
  while ((m = re.exec(html)) !== null) {
    const attrs = {}; const are = /([a-zA-Z-]+)="([^"]*)"/g; let a;
    while ((a = are.exec(m[1])) !== null) attrs[a[1]] = decodeAttr(a[2]);
    out.push(attrs);
  }
  return out;
}
"""


def _node(script: str, *args: str) -> str:
    assert NODE, "CI에서 node를 찾을 수 없다 (패널 동작 테스트 필수)"
    out = subprocess.run(
        [NODE, "-e", script, *args], capture_output=True, text=True, check=True, timeout=30,
    )
    return out.stdout


def _render_row(repo: dict, siblings: int = 1) -> dict:
    """branchRowHTML과 groupHTML로 그린 HTML과 그 안의 속성 목록을 돌려준다."""
    script = "\n".join([
        _panel_function(HTML, "esc"),
        _panel_function(HTML, "actAttrs"),
        _panel_function(HTML, "changeActAttrs"),
        _panel_function(HTML, "branchRowHTML"),
        _panel_function(HTML, "groupHTML"),
        _DECODE,
        """
        const repo = JSON.parse(process.argv[1]);
        const busyKeys = new Set();
        const repos = Array.from({length: Number(process.argv[2])}, (_, i) =>
          i === 0 ? repo : Object.assign({}, repo, {branch: 'other' + i}));
        const html = groupHTML(repo.component_id, [repo]);
        console.log(JSON.stringify({html, attrs: datasetOf(html)}));
        """,
    ])
    return json.loads(_node(script, json.dumps(repo), str(siblings)))


def _repo(**kw) -> dict:
    base = {
        "component_id": "my_comp", "branch": EVIL, "name": EVIL, "entry_key": "my_comp@x",
        "repo_url": "owner/repo", "active": True, "is_installed": True, "has_update": False,
        "installed_version": EVIL, "latest_type": "release", "update_mode": "commit",
        "has_release_or_tag": True, "repo_type": "integration",
    }
    base.update(kw)
    return base


class TestPanelActionsUseDataAttributes:

    @pytest.mark.parametrize(
        "state",
        [
            {},                                              # 설치됨, 최신 (재설치 모달)
            {"has_update": True},                            # 업데이트 있음
            {"is_installed": False},                         # 미설치
            {"active": False},                               # 비활성
            {"update_mode": "release", "latest_type": "commit"},  # 릴리즈 모드, 재설치 확인
        ],
    )
    def test_given_quoted_values__when_row_rendered__then_no_inline_handler_carries_them(self, state):
        """
        Given: 브랜치·이름·설치 버전에 작은따옴표 등이 든 저장소
        When:  패널이 저장소 카드를 그린다
        Then:  on* 속성에는 그 값이 들어가지 않고, data-args를 JSON으로 읽으면 원래 값이 그대로 나온다
        """
        out = _render_row(_repo(**state), siblings=2)

        for attrs in out["attrs"]:
            for name, value in attrs.items():
                if name.lower().startswith("on"):
                    assert EVIL not in value and "__pwned" not in value, (name, value)

        acts = [a for a in out["attrs"] if "data-act" in a or "data-change-act" in a]
        assert acts, "data-act 동작이 하나도 없다"
        for a in acts:
            args = json.loads(a.get("data-args") or a.get("data-change-args"))
            assert isinstance(args, list)
            if a.get("data-act") in ("install", "uninstall", "reinstall", "removeRepo"):
                assert args == ["my_comp", EVIL, EVIL]

    @pytest.mark.parametrize("latest_type,action", [("release", "openReleaseModal"), ("tag", "reinstall")])
    def test_given_up_to_date_install__when_row_rendered__then_reinstall_action_matches_latest_type(
        self, latest_type, action
    ):
        """
        Given: 설치본이 최신이고 최신 버전이 릴리즈 또는 태그인 release 모드 브랜치
        When:  패널이 브랜치 행을 그린다
        Then:  릴리즈면 버전 선택 창, 태그면 최신 ref 재설치 확인(reinstall)이 연결된다
               (태그인 브랜치는 대상 릴리즈가 없어 버전 선택 창이 비어 재설치할 수 없다)
        """
        out = _render_row(_repo(update_mode="release", latest_type=latest_type), siblings=2)

        acts = [a.get("data-act") for a in out["attrs"]]
        assert [x for x in acts if x in ("openReleaseModal", "reinstall")] == [action]

    def test_given_readme_link__when_rendered__then_name_passed_as_data(self):
        """
        Given: 표시 이름에 작은따옴표가 든 저장소
        When:  카드 머리의 README 링크와 저장소 열기를 그린다
        Then:  각각 openReadmeModal / openRepoPage 동작으로, 값은 data-args에 담긴다
        """
        out = _render_row(_repo())

        readme = [a for a in out["attrs"] if a.get("data-act") == "openReadmeModal"]
        assert readme and json.loads(readme[0]["data-args"]) == ["owner/repo", EVIL, EVIL]  # 저장소, 이름, 브랜치
        assert any(a.get("data-act") == "openRepoPage" for a in out["attrs"])

    def test_given_panel__when_scanned__then_no_inline_handler_uses_esc_value(self):
        """
        Given: panel.html 원본
        When:  인라인 on* 핸들러 안에 esc(...)로 값을 넣는 곳을 찾는다
        Then:  하나도 없다 (값은 data-* 속성과 이벤트 위임으로만 넘긴다)
        """
        assert not re.search(r"""on[a-z]+=\\?["'][^"']*'\s*\+\s*esc\(""", HTML)
        assert not re.search(r"onclick=\\'[^']*esc\(", HTML)


class TestRunPanelAction:

    def _run(self, name, args_json, extra=None):
        script = "\n".join([
            _panel_function(HTML, "runPanelAction"),
            """
            const calls = [];
            const actions = { install: (...a) => calls.push(['install', a]) };
            const [name, argsJson, extra] = JSON.parse(process.argv[1]);
            runPanelAction(name, argsJson, actions, extra || []);
            console.log(JSON.stringify(calls));
            """,
        ])
        return json.loads(_node(script, json.dumps([name, args_json, extra])))

    def test_given_known_action__when_run__then_called_with_exact_args(self):
        """
        Given: install 동작과 따옴표가 든 인자 JSON
        When:  runPanelAction으로 실행한다
        Then:  install이 원래 값 그대로 한 번 호출된다
        """
        assert self._run("install", json.dumps(["c", EVIL, EVIL])) == [["install", ["c", EVIL, EVIL]]]

    def test_given_change_event__when_run__then_extra_args_appended(self):
        """
        Given: 체크박스 change 동작(추가 인자로 checked 값)
        When:  runPanelAction으로 실행한다
        Then:  data-args 뒤에 checked 값이 붙어서 호출된다
        """
        assert self._run("install", json.dumps(["c", "b"]), [True]) == [["install", ["c", "b", True]]]

    @pytest.mark.parametrize(
        "name, args_json",
        [
            ("constructor", "[]"),     # 객체 기본 속성 이름
            ("toString", "[]"),
            ("unknown", "[]"),
            ("install", "not json"),   # 깨진 JSON
            ("install", '{"a": 1}'),   # 배열이 아님
        ],
    )
    def test_given_unknown_action_or_bad_args__when_run__then_nothing_called(self, name, args_json):
        """
        Given: 등록되지 않은 동작 이름이나 잘못된 인자
        When:  runPanelAction으로 실행한다
        Then:  아무 동작도 호출하지 않는다
        """
        assert self._run(name, args_json) == []


class TestCallServiceFailure:

    def _call(self, response: dict) -> dict:
        script = "\n".join([
            _panel_function(HTML, "callService"),
            """
            const response = JSON.parse(process.argv[1]);
            async function wsSend(msg) { return response; }
            callService('private_hacs', 'install', {})
              .then(r => console.log(JSON.stringify({ok: true})))
              .catch(e => console.log(JSON.stringify({ok: false, message: e.message})));
            """,
        ])
        return json.loads(_node(script, json.dumps(response)))

    def test_given_failed_response__when_call_service__then_rejects_with_server_message(self):
        """
        Given: HA가 success:false와 오류 메시지를 돌려준다
        When:  패널이 callService를 호출한다
        Then:  성공으로 처리하지 않고 그 메시지로 오류를 낸다 (catch의 실패 안내가 뜬다)
        """
        out = self._call({"id": 1, "type": "result", "success": False,
                          "error": {"code": "home_assistant_error", "message": "설치 실패 이유"}})
        assert out == {"ok": False, "message": "설치 실패 이유"}

    def test_given_failed_response_without_message__when_call_service__then_rejects(self):
        """
        Given: success:false이지만 오류 메시지가 없다
        When:  callService를 호출한다
        Then:  기본 문구로 오류를 낸다
        """
        out = self._call({"id": 1, "type": "result", "success": False})
        assert out["ok"] is False and out["message"]

    def test_given_success_response__when_call_service__then_resolves(self):
        """
        Given: HA가 success:true를 돌려준다
        When:  callService를 호출한다
        Then:  정상 완료된다
        """
        assert self._call({"id": 1, "type": "result", "success": True, "result": None}) == {"ok": True}


class TestBindPanelActions:
    """bindPanelActions: 패널 요소(루트)에만 처리기를 달고, 그 안의 요소만 처리한다.

    change 이벤트는 shadow root를 넘지 않으므로(composed:false) document가 아니라 패널
    루트에 처리기를 단다. 실제 브라우저 동작은 test_panel_actions_browser.py가 확인한다.
    """

    def _run(self, events: list[dict]) -> dict:
        script = "\n".join([
            _panel_function(HTML, "runPanelAction"),
            _panel_function(HTML, "bindPanelActions"),
            """
            const calls = [];
            const PANEL_ACTIONS = {
              install: (...a) => calls.push(['install', a]),
              toggleBranch: (...a) => calls.push(['toggleBranch', a]),
            };
            function makeEl(dataset, inside, extra) {
              const el = Object.assign({ dataset, inside }, extra || {});
              el.closest = sel => {
                if (sel === '#readmeContent') return null;  // 이 가짜 요소들은 README 밖에 있다
                const key = sel === '[data-act]' ? 'act' : 'changeAct';
                return dataset[key] !== undefined ? el : null;
              };
              return el;
            }
            const handlers = {};
            let added = 0;
            const root = {
              addEventListener: (type, fn) => { added += 1; (handlers[type] = handlers[type] || []).push(fn); },
              contains: el => el.inside,
            };
            bindPanelActions(root);
            bindPanelActions(root);  // 두 번 불러도 한 번만 단다
            let prevented = 0;
            for (const ev of JSON.parse(process.argv[1])) {
              const target = makeEl(ev.dataset, ev.inside, ev.checked === undefined ? {} : { checked: ev.checked });
              for (const fn of handlers[ev.type] || []) fn({ target, preventDefault: () => { prevented += 1; } });
            }
            console.log(JSON.stringify({ calls, added, prevented, types: Object.keys(handlers).sort() }));
            """,
        ])
        return json.loads(_node(script, json.dumps(events)))

    def test_given_panel_root__when_bound_twice__then_click_and_change_handlers_added_once(self):
        """
        Given: 패널 루트 요소
        When:  bindPanelActions를 두 번 부른다 (패널을 다시 열 때마다 부름)
        Then:  click과 change 처리기가 한 번씩만 붙는다
        """
        out = self._run([])
        assert out["added"] == 2 and out["types"] == ["change", "click"]

    def test_given_install_button__when_clicked__then_install_called_with_args(self):
        """
        Given: 패널 안의 설치 버튼 (data-act=install)
        When:  클릭한다
        Then:  install이 원래 인자로 한 번 호출된다
        """
        out = self._run([{"type": "click", "inside": True,
                          "dataset": {"act": "install", "args": json.dumps(["c", EVIL, EVIL])}}])
        assert out["calls"] == [["install", ["c", EVIL, EVIL]]] and out["prevented"] == 1

    def test_given_branch_toggle__when_changed__then_toggle_branch_called_with_checked(self):
        """
        Given: 패널 안의 브랜치 토글 (data-change-act=toggleBranch)
        When:  체크를 바꾼다
        Then:  toggleBranch가 인자 끝에 checked 값을 붙여 호출된다
        """
        out = self._run([{"type": "change", "inside": True, "checked": False,
                          "dataset": {"changeAct": "toggleBranch", "changeArgs": json.dumps(["c", "dev"])}}])
        assert out["calls"] == [["toggleBranch", ["c", "dev", False]]]

    def test_given_element_outside_panel__when_clicked__then_ignored(self):
        """
        Given: 패널 밖의 data-act 요소 (HA의 다른 화면 등)
        When:  클릭한다
        Then:  아무 동작도 호출하지 않고 기본 동작도 막지 않는다
        """
        out = self._run([{"type": "click", "inside": False,
                          "dataset": {"act": "install", "args": "[]"}}])
        assert out["calls"] == [] and out["prevented"] == 0

    def test_given_panel__when_scanned__then_no_document_level_action_listener(self):
        """
        Given: panel.html 원본
        When:  동작 처리기를 어디에 다는지 본다
        Then:  document에 click/change 동작 처리기를 달지 않는다 (패널 밖 요소에 반응하지 않도록)
        """
        assert not re.search(r"document\.addEventListener\('(click|change)'", HTML)
        assert "bindPanelActions(" in _panel_function(HTML, "loadData")
