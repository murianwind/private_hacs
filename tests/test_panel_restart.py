"""패널의 HA 재시작 안내 — Given/When/Then(BDD), node 실행

HA는 재시작 요청에 응답하기 전에 WebSocket 연결부터 끊는다. 끊기면 기다리던 요청을
오류로 끝내므로(점검 이슈 #75), 재시작 요청은 그 오류를 "재시작 중"으로 봐야 한다.
재시작 뒤에는 다시 연결될 때까지 기다렸다가 목록을 새로 불러온다.
"""
from __future__ import annotations

import json
import re

import pytest
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function
import test_panel_misc
from test_panel_misc import _node

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")

HTML = PANEL.read_text(encoding="utf-8")


def _consts() -> str:
    """재시작 대기 상수 (panel.html에 있는 그대로)."""
    return re.search(r"const RESTART_RETRY_MS = [^\n]*\nconst RESTART_WAIT_MS = [^\n]*\n", HTML).group(0)


class TestDisconnectError:

    def test_given_pending_request__when_socket_closes__then_error_marked_disconnected(self):
        """
        Given: 응답을 기다리는 요청
        When:  소켓이 닫힌다
        Then:  요청은 '연결 끊김' 표시(disconnected)가 붙은 오류로 끝난다
        """
        script = "\n".join([
            "let ws = null, msgId = 1, wsConnecting = null; const pendingRequests = {};",
            _panel_function(HTML, "disconnectedError"),
            _panel_function(HTML, "connectWS"),
            _panel_function(HTML, "wsSend"),
            test_panel_misc.TestWebSocketReconnect._HARNESS,
            """
            (async () => {
              await connectWS();
              const pending = wsSend({ type: 'call_service', domain: 'homeassistant', service: 'restart' });
              await new Promise(r => setTimeout(r, 5));
              created[0].close();
              try { await pending; } catch (e) { console.log(JSON.stringify({ disconnected: e.disconnected === true })); }
            })();
            """,
        ])
        assert _node(script) == {"disconnected": True}


def _restart(call_error: str | None, wait_result: str):
    """restartHomeAssistant를 실행하고 안내(toast)와 목록 새로고침 여부를 돌려준다."""
    script = "\n".join([
        _panel_function(HTML, "disconnectedError"),
        _panel_function(HTML, "restartHomeAssistant"),
        """
        const [callError, waitResult] = JSON.parse(process.argv[1]);
        const toasts = []; let reloaded = false, waited = false;
        function toast(msg, type) { toasts.push([type, msg]); }
        async function callService() {
          if (callError === 'disconnected') throw disconnectedError('Home Assistant와의 연결이 끊겼습니다.');
          if (callError) throw new Error(callError);
          return { success: true };
        }
        async function waitForRestart() { waited = true; return waitResult; }
        async function loadData() { reloaded = true; }
        restartHomeAssistant().then(() => console.log(JSON.stringify({ toasts, reloaded, waited })));
        """,
    ])
    return _node(script, json.dumps([call_error, wait_result]))


RESTARTING = "Home Assistant를 재시작하는 중입니다. 다시 연결되면 목록을 새로 불러옵니다."


class TestRestartHomeAssistant:

    @pytest.mark.parametrize("call_error", ["disconnected", None])
    def test_given_restart_started__when_reconnected__then_restarting_then_restarted_and_reload(self, call_error):
        """
        Given: 재시작 요청 중 연결이 끊김(HA가 응답 전에 끊는 정상 동작) 또는 응답이 먼저 옴
        When:  HA에 다시 연결된다
        Then:  실패가 아니라 '재시작 중' 안내 뒤 '다시 시작됐습니다'를 띄우고 목록을 새로 불러온다
        """
        out = _restart(call_error, "restarted")
        assert out["toasts"] == [["info", RESTARTING], ["success", "Home Assistant가 다시 시작됐습니다."]]
        assert out["reloaded"] is True

    def test_given_restart_not_observed__when_reconnected__then_unconfirmed_guidance(self):
        """
        Given: 재시작 요청 중 연결이 끊겼지만, 다시 연결할 때까지 HA가 내려가거나 시작 중인 것을 보지 못함
               (요청이 HA에 닿기 전에 네트워크가 끊긴 경우일 수 있다)
        When:  다시 연결된다
        Then:  '다시 시작됐습니다'로 단정하지 않고 확인을 권한 뒤 목록을 새로 불러온다
        """
        out = _restart("disconnected", "unconfirmed")
        assert out["toasts"] == [["info", RESTARTING],
                                 ["info", "다시 연결됐습니다. 재시작됐는지 확인해 주세요."]]
        assert out["reloaded"] is True

    def test_given_restart_started__when_not_reconnected_in_time__then_refresh_guidance(self):
        """
        Given: 재시작 요청 중 연결이 끊김
        When:  기다리는 시간(5분) 안에 다시 연결되지 않는다
        Then:  '재시작 중' 안내 뒤 새로고침 안내를 띄우고 목록은 그대로 둔다
        """
        out = _restart("disconnected", "timeout")
        assert out["toasts"] == [["info", RESTARTING],
                                 ["warning", "아직 다시 연결되지 않았습니다. 잠시 후 새로고침해 주세요."]]
        assert out["reloaded"] is False

    def test_given_ha_rejects_restart__when_requested__then_failure_shown_without_waiting(self):
        """
        Given: HA가 재시작을 거부함(권한 없음 등, 연결은 그대로)
        When:  재시작을 요청한다
        Then:  지금처럼 실패로 안내하고 다시 연결을 기다리지 않는다
        """
        out = _restart("권한이 없습니다", "restarted")
        assert out["toasts"] == [["error", "재시작 실패: 권한이 없습니다"]]
        assert out["waited"] is False and out["reloaded"] is False


def _wait(connect_fail: int, states: list[str], close_after_checks: int | None = None):
    """waitForRestart를 가짜 시계로 실행한다. 돌려받는 값: 결과, 연결 시도 수, 흐른 시간(ms)."""
    script = "\n".join([
        _consts(),
        _panel_function(HTML, "waitForRestart"),
        """
        const [connectFail, states, closeAfter] = JSON.parse(process.argv[1]);
        let now = 0, attempts = 0, checks = 0;
        const WebSocket = { OPEN: 1 };
        let ws = closeAfter === null ? null : { readyState: 1 };
        Date.now = () => now;
        async function sleep(ms) {
          now += ms;
          if (closeAfter !== null && ws && ++checks >= closeAfter) ws = null;   // 응답 뒤 HA가 연결을 끊는다
        }
        async function connectWS() {
          if (ws && ws.readyState === 1) return;   // 실제 connectWS처럼 열린 연결은 그대로 쓴다
          attempts++;
          if (attempts <= connectFail) throw new Error('연결 오류');
          ws = { readyState: 1 };
        }
        async function wsSend(msg) {
          return { success: true, result: { state: states.length > 1 ? states.shift() : states[0] } };
        }
        waitForRestart().then(ok => console.log(JSON.stringify({ ok, attempts, elapsed: now })));
        """,
    ])
    return _node(script, json.dumps([connect_fail, states, close_after_checks]))


class TestWaitForRestart:

    def test_given_ha_down_then_starting__when_waiting__then_true_once_running(self):
        """
        Given: 연결이 두 번 실패한 뒤 붙고, HA 상태가 STARTING 다음 RUNNING
        When:  재시작을 기다린다
        Then:  5초 간격으로 다시 연결하고, HA가 RUNNING이 된 뒤에 'restarted'를 돌려준다
        """
        out = _wait(2, ["STARTING", "RUNNING"])
        assert out["ok"] == "restarted"
        assert out["attempts"] == 3
        assert out["elapsed"] == 4 * 5000

    def test_given_one_connect_failure_then_running__when_waiting__then_restarted(self):
        """
        Given: 끊긴 뒤 첫 연결은 실패하고(HA가 내려감), 다음 연결에서 바로 RUNNING
        When:  재시작을 기다린다
        Then:  연결 실패를 보았으므로 'restarted'를 돌려준다
        """
        out = _wait(1, ["RUNNING"])
        assert out["ok"] == "restarted"
        assert out["attempts"] == 2

    def test_given_connected_starting_then_running__when_waiting__then_restarted(self):
        """
        Given: 끊긴 뒤 첫 시도에 바로 연결되고, HA 상태가 STARTING 다음 RUNNING
        When:  재시작을 기다린다
        Then:  시작 중인 것을 보았으므로 'restarted'를 돌려준다
        """
        out = _wait(0, ["STARTING", "RUNNING"])
        assert out["ok"] == "restarted"
        assert out["attempts"] == 1

    def test_given_ha_never_comes_back__when_waiting__then_false_after_five_minutes(self):
        """
        Given: 계속 연결되지 않음
        When:  재시작을 기다린다
        Then:  5분이 지나면 'timeout'을 돌려준다
        """
        out = _wait(10**6, ["RUNNING"])
        assert out["ok"] == "timeout"
        assert out["elapsed"] >= 5 * 60 * 1000

    def test_given_socket_still_open_after_reply__when_waiting__then_waits_for_close_first(self):
        """
        Given: HA가 재시작 응답을 먼저 보내 연결이 아직 열려 있음(두 번 확인한 뒤 끊김)
        When:  재시작을 기다린다
        Then:  열린 연결을 '다시 시작됨'으로 보지 않고, 끊긴 뒤 다시 연결한다. 바로 RUNNING이면
               내려간 것을 보지 못했으므로 'unconfirmed'를 돌려준다
        """
        out = _wait(0, ["RUNNING"], close_after_checks=2)
        assert out["ok"] == "unconfirmed"
        assert out["attempts"] == 1

    def test_given_socket_never_closes__when_waiting__then_timeout_without_reconnecting(self):
        """
        Given: 연결이 계속 열려 있음 (재시작이 시작되지 않음)
        When:  재시작을 기다린다
        Then:  5분 뒤 'timeout'을 돌려주고 다시 연결을 시도하지 않는다
        """
        out = _wait(0, ["RUNNING"], close_after_checks=10**9)
        assert out == {"ok": "timeout", "attempts": 0, "elapsed": 5 * 60 * 1000}

    def test_given_ha_stays_starting__when_waiting__then_timeout(self):
        """
        Given: 다시 연결은 되지만 HA가 계속 STARTING
        When:  재시작을 기다린다
        Then:  5분 뒤 'timeout'을 돌려준다
        """
        out = _wait(0, ["STARTING"])
        assert out["ok"] == "timeout"
        assert out["elapsed"] >= 5 * 60 * 1000

    def test_given_reconnected_running_without_down__when_waiting__then_unconfirmed(self):
        """
        Given: 끊긴 뒤 첫 시도에 바로 연결되고 HA가 RUNNING (내려가거나 시작 중인 것을 보지 못함)
        When:  재시작을 기다린다
        Then:  'unconfirmed'를 돌려준다
        """
        out = _wait(0, ["RUNNING"])
        assert out["ok"] == "unconfirmed"
