"""패널: 낮은 HA 때문에 막힌 저장소 표시 (node) — Given/When/Then(BDD)

AC-6: 막히면 업데이트 버튼 대신 "HA X 이상 필요"를 보여 준다.
설치하지 않은 저장소도 같은 이유로 설치 버튼을 막는다.
"""
from __future__ import annotations

import json

import pytest
from test_entity_id_slug import IN_CI, NODE
from test_panel_actions import HTML, _node, _panel_function, _render_row

pytestmark = pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")


def _repo(**kw) -> dict:
    base = {
        "component_id": "my_comp", "branch": "main", "name": "My Comp", "entry_key": "my_comp@main",
        "repo_url": "owner/repo", "active": True, "is_installed": True, "has_update": False,
        "installed_version": "v1.0.0", "latest_type": "release", "update_mode": "release",
        "has_release_or_tag": True, "repo_type": "integration",
        "ha_blocked": False, "min_ha_version": None,
    }
    base.update(kw)
    return base


def _acts(out: dict) -> list[str]:
    return [a["data-act"] for a in out["attrs"] if "data-act" in a]


class TestPanelShowsHaBlock:

    def test_given_installed_and_blocked__when_rendered__then_requirement_shown(self):
        """
        Given: 설치된 저장소가 HA 2026.12.0 이상을 요구해 막혔다
        When:  패널이 카드를 그린다
        Then:  "HA 2026.12.0 이상 필요"가 보이고 업데이트 버튼은 없다
        """
        out = _render_row(_repo(ha_blocked=True, min_ha_version="2026.12.0"))

        assert "HA 2026.12.0 이상 필요" in out["html"]
        assert "⬆ 업데이트" not in out["html"]
        assert "✓ 최신" not in out["html"]   # 구버전이 설치돼 있으니 최신이 아니다

    def test_given_not_installed_and_blocked__when_rendered__then_install_not_offered(self):
        """
        Given: 설치하지 않은 저장소가 HA 2026.12.0 이상을 요구한다
        When:  패널이 카드를 그린다
        Then:  설치 동작 없이 요구 버전이 보이고, 등록 해제는 그대로 할 수 있다
        """
        out = _render_row(_repo(is_installed=False, installed_version=None,
                                ha_blocked=True, min_ha_version="2026.12.0"))

        assert "install" not in _acts(out)
        assert "removeRepo" in _acts(out)
        assert "HA 2026.12.0 이상 필요" in out["html"]

    def test_given_not_blocked__when_rendered__then_no_requirement_text(self):
        """
        Given: 막히지 않은 저장소 (AC-7)
        When:  패널이 카드를 그린다
        Then:  요구 버전 문구가 없다
        """
        out = _render_row(_repo())

        assert "이상 필요" not in out["html"]

    def test_given_version_with_markup__when_rendered__then_escaped(self):
        """
        Given: 최소 버전 값에 꺾쇠가 들어 있다
        When:  패널이 카드를 그린다
        Then:  글자로만 보이고 태그로 해석되지 않는다
        """
        out = _render_row(_repo(ha_blocked=True, min_ha_version="<b>x</b>"))

        assert "<b>x</b>" not in out["html"]
        assert "&lt;b&gt;x&lt;/b&gt;" in out["html"]


class TestPanelReadsBlockAttributes:

    def test_given_entity_attributes__when_fetched__then_block_fields_mapped(self):
        """
        Given: 업데이트 엔티티 속성에 ha_blocked와 min_ha_version이 있다
        When:  패널이 저장소 목록을 읽는다
        Then:  카드 데이터에 같은 값이 들어간다(없으면 막히지 않음)
        """
        states = [
            {"entity_id": "update.a_main_update", "state": "off",
             "attributes": {"component_id": "a", "branch": "main", "active": True,
                            "ha_blocked": True, "min_ha_version": "2026.12.0"}},
            {"entity_id": "update.b_main_update", "state": "off",
             "attributes": {"component_id": "b", "branch": "main", "active": True}},
        ]
        registry = [
            {"entity_id": s["entity_id"], "platform": "private_hacs", "unique_id": f"repo_{s['attributes']['component_id']}_main"}
            for s in states
        ]
        script = "\n".join([
            _panel_function(HTML, "parseEntityIdentity"),
            _panel_function(HTML, "fetchRepos"),
            """
            const fixtures = JSON.parse(process.argv[1]);
            async function wsSend(msg) {
              return { result: msg.type === 'get_states' ? fixtures.states : fixtures.registry };
            }
            fetchRepos().then(r => console.log(JSON.stringify(
              r.map(x => [x.component_id, x.ha_blocked, x.min_ha_version]))));
            """,
        ])

        rows = json.loads(_node(script, json.dumps({"states": states, "registry": registry})))

        assert sorted(rows) == [["a", True, "2026.12.0"], ["b", False, None]]
