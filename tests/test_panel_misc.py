"""패널 동작 수정 (점검 이슈 #73, #75, #81, #84) — Given/When/Then(BDD), node 실행

- #84: 검색은 이름뿐 아니라 component_id·브랜치도 대소문자 구분 없이 찾는다.
- #81: 활성 브랜치 등록 해제 확인창은 남는 브랜치 수에 맞게 안내한다.
- #73: README는 등록된(활성) 브랜치의 README를 요청한다.
- #75: WebSocket이 끊기면 대기 중인 요청을 실패로 끝내고 다음 요청 전에 다시 연결한다.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")

HTML = PANEL.read_text(encoding="utf-8")


def _node(script: str, *args: str):
    assert NODE, "CI에서 node를 찾을 수 없다 (패널 테스트 필수)"
    out = subprocess.run([NODE, "-e", script, *args], capture_output=True, text=True, check=True, timeout=30)
    return json.loads(out.stdout)


class TestSearch:

    @pytest.mark.parametrize("query, expected", [
        ("feature/x", True),     # 브랜치 소문자 검색
        ("FEATURE/X", True),     # 검색어 대문자 (입력은 소문자로 바뀜)
        ("my_comp", True),       # component_id
        ("my-comp-name", True),  # 이름
        ("nothing", False),
        ("", True),
    ])
    def test_given_mixed_case_ids__when_searched__then_case_insensitive(self, query, expected):
        """
        Given: component_id 'My_Comp', 브랜치 'Feature/X', 이름 'My-Comp-Name'
        When:  검색어로 거른다
        Then:  이름·component_id·브랜치 모두 대소문자 구분 없이 찾는다
        """
        script = _panel_function(HTML, "repoMatchesQuery") + """
        const [r, q] = JSON.parse(process.argv[1]);
        console.log(JSON.stringify(repoMatchesQuery(r, q.toLowerCase())));
        """
        repo = {"name": "My-Comp-Name", "component_id": "My_Comp", "branch": "Feature/X"}
        assert _node(script, json.dumps([repo, query])) is expected


class TestRemoveConfirmMessage:

    def _msg(self, is_active, siblings):
        script = _panel_function(HTML, "removeRepoConfirmMessage") + """
        const [a, s] = JSON.parse(process.argv[1]);
        console.log(JSON.stringify(removeRepoConfirmMessage('이름', 'main', a, s)));
        """
        return _node(script, json.dumps([is_active, siblings]))

    def test_given_active_and_one_sibling__when_removing__then_says_auto_activated(self):
        """
        Given: 활성 브랜치이고 다른 브랜치가 하나 남음
        When:  등록 해제 확인창 문구를 만든다
        Then:  남는 브랜치가 자동으로 활성화된다고 안내한다 (서버 동작과 같음)
        """
        msg = self._msg(True, ["dev"])
        assert "dev" in msg and "자동으로 활성화" in msg and "직접 활성화" not in msg

    def test_given_active_and_two_siblings__when_removing__then_says_activate_manually(self):
        """
        Given: 활성 브랜치이고 다른 브랜치가 둘 남음
        When:  확인창 문구를 만든다
        Then:  남은 브랜치 중 하나를 직접 활성화해야 한다고 안내한다
        """
        msg = self._msg(True, ["dev", "test"])
        assert "직접 활성화" in msg and "자동으로 활성화" not in msg

    def test_given_active_and_no_sibling__when_removing__then_says_no_active_branch(self):
        """
        Given: 활성 브랜치이고 다른 브랜치가 없음
        When:  확인창 문구를 만든다
        Then:  활성 브랜치가 없는 상태가 된다고 안내한다 (기존 문구 유지)
        """
        assert "활성 브랜치가 없는 상태" in self._msg(True, [])

    def test_given_inactive__when_removing__then_no_activation_note(self):
        """
        Given: 비활성 브랜치
        When:  확인창 문구를 만든다
        Then:  활성화 관련 안내를 붙이지 않는다
        """
        msg = self._msg(False, ["dev"])
        assert "활성화" not in msg


class TestReadmeBranch:

    def test_given_group_with_active_branch__when_rendered__then_readme_requests_that_branch(self):
        """
        Given: main(비활성)·master(활성) 두 브랜치가 있는 저장소 카드
        When:  카드를 그린다
        Then:  README 링크는 활성 브랜치(master)를 함께 넘긴다
        """
        script = "\n".join([
            _panel_function(HTML, "esc"), _panel_function(HTML, "actAttrs"),
            _panel_function(HTML, "changeActAttrs"), _panel_function(HTML, "branchRowHTML"),
            _panel_function(HTML, "groupHTML"),
            """
            const busyKeys = new Set();
            const base = { component_id: 'c', name: 'n', repo_url: 'o/r', entry_key: 'c@x',
                           is_installed: false, update_mode: 'release', repo_type: 'integration' };
            const repos = [Object.assign({}, base, {branch: 'main', active: false}),
                           Object.assign({}, base, {branch: 'master', active: true})];
            const html = groupHTML('c', repos);
            const m = html.match(/data-act="openReadmeModal" data-args="([^"]*)"/);
            console.log(JSON.stringify(JSON.parse(m[1].replace(/&quot;/g, '"'))));
            """,
        ])
        assert _node(script) == ["o/r", "n", "master"]

    def test_given_branch__when_readme_opened__then_service_called_with_branch(self):
        """
        Given: README 모달을 브랜치와 함께 연다
        When:  get_readme 서비스를 부른다
        Then:  service_data에 repo와 branch가 함께 들어간다
        """
        script = "\n".join([
            _panel_function(HTML, "openReadmeModal"),
            """
            let _readmeRequest = 0;
            const sent = [];
            const els = {};
            const $el = id => (els[id] = els[id] || { classList: { add() {} }, set textContent(v) {}, set innerHTML(v) {} });
            async function wsSend(msg) { sent.push(msg.service_data); return { result: { response: { content: 'x' } } }; }
            function renderMarkdownSafe(c) { return c; }
            function esc(s) { return s; }
            openReadmeModal('o/r', 'n', 'master').then(() => console.log(JSON.stringify(sent)));
            """,
        ])
        assert _node(script) == [{"repo": "o/r", "branch": "master"}]


class TestWebSocketReconnect:

    _HARNESS = """
    const created = [];
    class FakeWS {
      constructor(url) { this.url = url; this.sent = []; this.readyState = 0; created.push(this);
        setTimeout(() => { this.readyState = 1; this.onmessage({ data: JSON.stringify({ type: 'auth_required' }) }); }, 0); }
      send(raw) {
        const msg = JSON.parse(raw); this.sent.push(msg);
        if (msg.type !== 'auth' && !this.authed) throw new Error('인증 전에 명령을 보냄');
        if (msg.type === 'auth') setTimeout(() => { this.authed = true;
          this.onmessage({ data: JSON.stringify({ type: 'auth_ok' }) }); }, 5);
      }
      close() { this.readyState = 3; if (this.onclose) this.onclose({}); }
    }
    FakeWS.OPEN = 1;
    global.WebSocket = FakeWS;
    global.location = { protocol: 'http:', host: 'ha' };
    async function getAuthToken() { return 'tok'; }
    """

    def test_given_pending_request__when_socket_closes__then_request_rejected_and_next_call_reconnects(self):
        """
        Given: 연결된 WebSocket에 응답을 기다리는 요청이 있음
        When:  소켓이 닫히고(HA 재시작 등) 다음 요청을 보낸다
        Then:  기다리던 요청은 오류로 끝나 처리 중 상태가 풀리고, 다음 요청 전에 새로 연결한다
        """
        script = "\n".join([
            "let ws = null, msgId = 1, wsConnecting = null; const pendingRequests = {};",
            _panel_function(HTML, "disconnectedError"),
            _panel_function(HTML, "connectWS"),
            _panel_function(HTML, "wsSend"),
            self._HARNESS,
            """
            (async () => {
              await connectWS();
              const pending = wsSend({ type: 'get_states' });
              await new Promise(r => setTimeout(r, 5));
              created[0].close();
              let firstError = null;
              try { await pending; } catch (e) { firstError = e.message; }
              const second = wsSend({ type: 'get_states' });
              await new Promise(r => setTimeout(r, 20));
              const ws2 = created[1];
              const req = ws2 && ws2.sent.find(m => m.type === 'get_states');
              if (req) ws2.onmessage({ data: JSON.stringify({ id: req.id, type: 'result', success: true, result: [] }) });
              const res = await second;
              console.log(JSON.stringify({ firstError, sockets: created.length, secondOk: res.success === true }));
            })();
            """,
        ])
        out = _node(script)
        assert out["firstError"]
        assert out["sockets"] == 2
        assert out["secondOk"] is True


    def _run(self, body: str):
        script = "\n".join([
            "let ws = null, msgId = 1, wsConnecting = null; const pendingRequests = {};",
            _panel_function(HTML, "disconnectedError"),
            _panel_function(HTML, "connectWS"),
            _panel_function(HTML, "wsSend"),
            self._HARNESS,
            """
            function answer(sock) {
              for (const m of sock.sent) if (m.id && !m.answered) { m.answered = true;
                sock.onmessage({ data: JSON.stringify({ id: m.id, type: 'result', success: true, result: m.type }) }); }
            }
            (async () => {""" + body + """})().catch(e => console.log(JSON.stringify({ error: e.message })));
            """,
        ])
        return _node(script)

    def test_given_no_connection__when_two_requests_sent_together__then_one_socket_and_both_succeed(self):
        """
        Given: 연결이 없는 상태 (끊긴 뒤)
        When:  fetchRepos처럼 요청 두 개를 Promise.all로 함께 보낸다
        Then:  새 소켓은 하나만 만들고, 인증이 끝난 뒤 두 요청을 보내 둘 다 성공한다
        """
        out = self._run("""
              const both = Promise.all([wsSend({ type: 'get_states' }), wsSend({ type: 'config/entity_registry/list' })]);
              await new Promise(r => setTimeout(r, 30));
              answer(created[0]);
              const res = await both;
              console.log(JSON.stringify({ sockets: created.length, ok: res.map(r => r.success) }));
        """)
        assert out == {"sockets": 1, "ok": [True, True]}

    def test_given_socket_open_but_not_authenticated__when_request_sent__then_waits_for_auth(self):
        """
        Given: 소켓은 열렸지만 auth_ok를 받기 전
        When:  요청을 보낸다
        Then:  인증이 끝난 뒤에 명령을 보낸다 (FakeWS는 인증 전 명령에 예외를 낸다)
        """
        out = self._run("""
              const first = connectWS();
              await new Promise(r => setTimeout(r, 1));
              const req = wsSend({ type: 'get_states' });
              await new Promise(r => setTimeout(r, 30));
              answer(created[0]);
              await first; const res = await req;
              const order = created[0].sent.map(m => m.type);
              console.log(JSON.stringify({ sockets: created.length, order, ok: res.success }));
        """)
        assert out == {"sockets": 1, "order": ["auth", "get_states"], "ok": True}

    def test_given_open_authenticated_socket__when_connect_called_again__then_reused(self):
        """
        Given: 인증까지 끝난 연결
        When:  패널을 다시 열어 connectWS를 또 부른다
        Then:  새 소켓을 만들지 않고 지금 연결을 쓴다
        """
        out = self._run("""
              await connectWS(); await connectWS();
              console.log(JSON.stringify({ sockets: created.length }));
        """)
        assert out == {"sockets": 1}
