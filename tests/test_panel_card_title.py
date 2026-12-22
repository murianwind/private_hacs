"""패널 카드 제목은 저장소 이름 (표시 이름 변경 뒤 회귀) — Given/When/Then(BDD)

HA는 업데이트 엔티티의 friendly_name 앞에 기기 이름을 붙인다. 기기 이름이
Private HACS에서 Private Marketplace로 바뀐 뒤, 패널이 예전 이름만 잘라 내고 있어
카드 제목이 "Private Marketplace korea_gasapp"처럼 보였다. 카드 제목은 기기 이름과
상관없이 저장소 이름이어야 한다.
"""
from __future__ import annotations

import json
import subprocess
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockEntityPlatform

from conftest import make_repo_item, make_store
from custom_components.private_hacs.const import DOMAIN
from custom_components.private_hacs.coordinator import PrivateHacsCoordinator
from custom_components.private_hacs.update import PrivateHacsUpdateEntity
from test_entity_id_slug import IN_CI, NODE, PANEL, _panel_function


async def _real_state(hass, component_id: str, name: str, branch: str = "main") -> dict:
    """실제 HA 엔티티 플랫폼에 엔티티를 올리고, 패널이 받는 상태 그대로 돌려준다."""
    entry = MockConfigEntry(domain=DOMAIN, data={"repos": []}, entry_id="e1")
    entry.add_to_hass(hass)
    repo = make_repo_item(component_id=component_id, branch=branch, name=name)
    coord = PrivateHacsCoordinator(
        hass=hass, repos=[repo], github=AsyncMock(), store=make_store()
    )
    hass.data.setdefault(DOMAIN, {})["e1"] = {"update_entities": {}}
    entity = PrivateHacsUpdateEntity(coord, entry, repo)
    platform = MockEntityPlatform(hass, domain="update", platform_name=DOMAIN)
    platform.config_entry = entry
    await platform.async_add_entities([entity])
    await hass.async_block_till_done()
    state = hass.states.get(entity.entity_id)
    return {
        "entity_id": state.entity_id,
        "state": state.state,
        "attributes": {k: v for k, v in state.attributes.items() if isinstance(v, (str, bool, int, type(None)))},
        "unique_id": entity.unique_id,
    }


def _panel_names(states: list[dict]) -> list[str]:
    """panel.html의 fetchRepos를 그대로 꺼내 node로 실행하고 카드 제목(name)을 돌려준다."""
    html = PANEL.read_text(encoding="utf-8")
    script = "\n".join([
        _panel_function(html, "parseEntityIdentity"),
        _panel_function(html, "fetchRepos"),
        """
        const fixtures = JSON.parse(process.argv[1]);
        async function wsSend(msg) {
          return { result: msg.type === 'get_states' ? fixtures.states : fixtures.registry };
        }
        fetchRepos().then(r => console.log(JSON.stringify(r.map(x => x.name))));
        """,
    ])
    fixtures = {
        "states": [{k: s[k] for k in ("entity_id", "state", "attributes")} for s in states],
        "registry": [
            {"entity_id": s["entity_id"], "platform": DOMAIN, "unique_id": s["unique_id"]}
            for s in states
        ],
    }
    out = subprocess.run(
        [NODE, "-e", script, json.dumps(fixtures)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")
class TestPanelCardTitle:

    async def test_given_device_name_private_marketplace__when_panel_lists__then_title_is_repo_name(self, hass):
        """
        Given: 기기 이름이 Private Marketplace인 실제 HA 업데이트 엔티티(저장소 korea_gasapp)
               (HA가 friendly_name을 "Private Marketplace korea_gasapp (main)"으로 만든다)
        When:  패널이 목록을 만든다
        Then:  카드 제목은 "korea_gasapp"이다 (기기 이름이 붙지 않는다)
        """
        assert NODE, "CI에서 node를 찾을 수 없다 (패널 제목 테스트 필수)"
        state = await _real_state(hass, "korea_gasapp", "korea_gasapp")
        assert state["attributes"]["friendly_name"].startswith("Private Marketplace ")

        assert _panel_names([state]) == ["korea_gasapp"]

    def test_given_state_without_title__when_panel_lists__then_title_is_component_id(self):
        """
        Given: title 속성이 없는 상태 (friendly_name에는 기기 이름이 붙어 있다)
        When:  패널이 목록을 만든다
        Then:  카드 제목은 기기 이름 없이 component_id다
        """
        assert NODE, "CI에서 node를 찾을 수 없다 (패널 제목 테스트 필수)"
        state = {
            "entity_id": "update.my_comp_main_update", "state": "off",
            "attributes": {"component_id": "my_comp", "branch": "main",
                           "friendly_name": "Private Marketplace my_comp (main)"},
            "unique_id": "repo_my_comp_main",
        }

        assert _panel_names([state]) == ["my_comp"]
