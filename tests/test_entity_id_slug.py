"""
tests/test_entity_id_slug.py
업데이트 엔티티 entity_id 형식 테스트 (이슈 #45) — Given/When/Then(BDD) 형식

브랜치 이름에 '/', '.', 대문자가 있어도 entity_id는 HA 형식(소문자, 숫자, '_')을
지켜야 한다. 기존 레지스트리와의 호환을 위해 unique_id는 그대로 유지하고, 패널이
entity_id에 기대지 않고 component_id를 알 수 있도록 속성으로 노출한다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import valid_entity_id
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockEntityPlatform

import custom_components.private_hacs as integration
from custom_components.private_hacs.const import DOMAIN
from conftest import make_repo_item
from test_update import _make_entity

PANEL = (
    Path(__file__).parent.parent
    / "custom_components" / "private_hacs" / "frontend" / "panel.html"
)
NODE = shutil.which("node")
# CI(GitHub Actions는 CI=true)에서는 node가 없을 때 건너뛰지 않고 실패시킨다.
IN_CI = os.environ.get("CI", "").lower() == "true"


class TestEntityIdSlug:

    @pytest.mark.parametrize(
        "component_id, branch, expected",
        [
            ("my_comp", "main", "update.my_comp_main_update"),
            ("my_comp", "feature/x", "update.my_comp_feature_x_update"),
            ("my_comp", "release-1.2", "update.my_comp_release_1_2_update"),
            ("My-Comp", "Dev", "update.my_comp_dev_update"),
        ],
    )
    def test_given_branch__when_entity_created__then_entity_id_is_valid_slug(
        self, hass, component_id, branch, expected
    ):
        """
        Given: component_id와 브랜치 이름('/', '.', '-', 대문자 포함)
        When:  업데이트 엔티티를 만든다
        Then:  entity_id는 HA 형식에 맞고, 기존 이름 규칙(update.{id}_{branch}_update)을 따른다
        """
        entity = _make_entity(hass, make_repo_item(component_id=component_id, branch=branch))

        assert entity.entity_id == expected
        assert valid_entity_id(entity.entity_id)

    def test_given_branch_with_slash__when_entity_created__then_unique_id_kept_as_is(self, hass):
        """
        Given: 'feature/x' 브랜치
        When:  업데이트 엔티티를 만든다
        Then:  unique_id는 기존 형식(repo_{component_id}_{branch}) 그대로다 (레지스트리 호환)
        """
        entity = _make_entity(hass, make_repo_item(component_id="my_comp", branch="feature/x"))

        assert entity.unique_id == "repo_my_comp_feature/x"

    def test_given_entity__when_read_attributes__then_component_id_is_exposed(self, hass):
        """
        Given: 'feature/x' 브랜치 엔티티
        When:  extra_state_attributes를 읽는다
        Then:  원래 component_id와 branch가 그대로 들어 있다 (패널이 entity_id를 해석하지 않아도 됨)
        """
        entity = _make_entity(hass, make_repo_item(component_id="My-Comp", branch="feature/x"))

        attrs = entity.extra_state_attributes

        assert attrs["component_id"] == "My-Comp"
        assert attrs["branch"] == "feature/x"


class TestRegistry:
    """실제 엔티티 플랫폼과 레지스트리를 거쳐 추가할 때의 동작."""

    async def test_given_registered_entity__when_added_again__then_existing_entity_id_kept(self, hass):
        """
        Given: 같은 unique_id가 예전 entity_id로 레지스트리에 이미 등록돼 있다
        When:  새 코드로 엔티티를 추가한다
        Then:  레지스트리의 기존 entity_id가 그대로 쓰인다
        """
        ent_reg = er.async_get(hass)
        old = ent_reg.async_get_or_create(
            "update", DOMAIN, "repo_my_comp_dev", suggested_object_id="my_comp_dev_update_old"
        )
        entity = _make_entity(hass, make_repo_item(component_id="my_comp", branch="dev"))
        platform = MockEntityPlatform(hass, domain="update", platform_name=DOMAIN)

        await platform.async_add_entities([entity])

        assert entity.entity_id == old.entity_id == "update.my_comp_dev_update_old"

    async def test_given_branches_with_same_slug__when_added__then_both_added_with_distinct_ids(self, hass):
        """
        Given: 같은 component_id에 slug가 같아지는 두 브랜치('feature/x', 'feature_x')
        When:  두 엔티티를 플랫폼에 추가한다
        Then:  둘 다 추가되고 entity_id는 서로 다르며 unique_id는 원래 값 그대로다
        """
        first = _make_entity(hass, make_repo_item(component_id="my_comp", branch="feature/x"))
        second = _make_entity(hass, make_repo_item(component_id="my_comp", branch="feature_x"))
        platform = MockEntityPlatform(hass, domain="update", platform_name=DOMAIN)

        await platform.async_add_entities([first, second])

        ent_reg = er.async_get(hass)
        assert first.entity_id != second.entity_id
        assert ent_reg.async_get_entity_id("update", DOMAIN, "repo_my_comp_feature/x") == first.entity_id
        assert ent_reg.async_get_entity_id("update", DOMAIN, "repo_my_comp_feature_x") == second.entity_id
        assert hass.states.get(first.entity_id).attributes["component_id"] == "my_comp"
        assert hass.states.get(second.entity_id).attributes["branch"] == "feature_x"


def _panel_function(html: str, name: str) -> str:
    """panel.html에서 최상위 함수 하나의 소스를 꺼낸다.

    시작은 줄 맨 앞의 함수 선언으로 찾으므로 주석 속 같은 이름에 걸리지 않는다.
    끝은 그 뒤 첫 번째 '줄 맨 앞의 }'이다. 함수 안에 그런 줄(예: 템플릿 리터럴)이
    생겨 중간에서 잘리면 중괄호 수가 맞지 않으므로 바로 실패시킨다.
    """
    match = re.search(rf"^(?:async\s+)?function\s+{re.escape(name)}\s*\(", html, re.M)
    assert match, f"panel.html에서 함수 {name}의 선언을 찾을 수 없다"
    end = html.find("\n}\n", match.start())
    assert end != -1, f"panel.html에서 {name}의 끝을 찾을 수 없다"
    source = html[match.start():end + 3]
    assert source.count("{") == source.count("}"), (
        f"{name}를 꺼낸 범위의 중괄호 수가 맞지 않는다 (함수가 중간에서 잘렸을 수 있다)"
    )
    return source


def _run_panel_parser(cases: list[dict]) -> list:
    """panel.html의 parseEntityIdentity를 그대로 꺼내 node로 실행한다."""
    html = PANEL.read_text(encoding="utf-8")
    start = html.find("function parseEntityIdentity(")
    end = html.find("// END parseEntityIdentity")
    assert start != -1 and end > start, (
        "panel.html에서 parseEntityIdentity 함수나 '// END parseEntityIdentity' 주석을 찾을 수 없다"
    )
    script = (
        html[start:end]
        + "\nconst cases = JSON.parse(process.argv[1]);"
        + "\nconsole.log(JSON.stringify(cases.map(c => parseEntityIdentity(c.attrs, c.uid))));"
    )
    out = subprocess.run(
        [NODE, "-e", script, json.dumps(cases)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")
class TestPanelParseEntityIdentity:

    @pytest.mark.parametrize(
        "attrs, uid, expected",
        [
            # 새 속성이 있으면 entity_id나 unique_id와 무관하게 그 값을 쓴다
            ({"component_id": "My-Comp", "branch": "feature/x"}, "repo_My-Comp_feature/x",
             {"component_id": "My-Comp", "branch": "feature/x"}),
            ({"component_id": "my_comp", "branch": "main"}, "",
             {"component_id": "my_comp", "branch": "main"}),
            # component_id 속성이 없는 이전 상태: unique_id에서 branch 접미사를 잘라 낸다
            ({"branch": "feature/x"}, "repo_my_comp_feature/x",
             {"component_id": "my_comp", "branch": "feature/x"}),
            ({"branch": "feature_x"}, "repo_my_comp_feature_x",
             {"component_id": "my_comp", "branch": "feature_x"}),
            # branch 속성이 없으면 branch를 정확히 알 수 없으므로 null
            ({}, "repo_my_comp_main", None),
            ({}, "repo_my_comp_feature_x", None),
            # 해석할 수 없으면 null
            ({"branch": "dev"}, "repo_my_comp_main", None),
            ({"branch": "main"}, "", None),
            ({}, "other_id", None),
        ],
    )
    def test_given_entity_state__when_parsed__then_component_id_and_branch_correct(
        self, attrs, uid, expected
    ):
        """
        Given: 엔티티 속성과 unique_id
        When:  패널의 parseEntityIdentity로 해석한다
        Then:  component_id@branch가 올바르게 나오고, 해석할 수 없으면 null이다
        """
        assert NODE, "CI에서 node를 찾을 수 없다 (패널 파싱 테스트 필수)"

        assert _run_panel_parser([{"attrs": attrs, "uid": uid}]) == [expected]


@pytest.mark.skipif(not NODE and not IN_CI, reason="node가 없다")
class TestPanelFetchRepos:

    def test_given_entity_without_attributes__when_fetch_repos__then_only_that_entity_excluded(self):
        """
        Given: 정상 엔티티 하나와 속성이 비어 있는 엔티티 하나(같은 통합)
        When:  패널의 fetchRepos 전체 흐름으로 목록을 만든다
        Then:  속성이 없는 엔티티만 빠지고, 정상 엔티티는 component_id@branch로 표시된다
        """
        assert NODE, "CI에서 node를 찾을 수 없다 (패널 목록 테스트 필수)"
        html = PANEL.read_text(encoding="utf-8")
        script = "\n".join([
            _panel_function(html, "parseEntityIdentity"),
            _panel_function(html, "fetchRepos"),
            """
            const fixtures = JSON.parse(process.argv[1]);
            async function wsSend(msg) {
              return { result: msg.type === 'get_states' ? fixtures.states : fixtures.registry };
            }
            fetchRepos().then(r => console.log(JSON.stringify(r.map(x => x.entry_key))));
            """,
        ])
        fixtures = {
            "states": [
                {"entity_id": "update.my_comp_feature_x_update", "state": "off",
                 "attributes": {"component_id": "my_comp", "branch": "feature/x", "active": True}},
                {"entity_id": "update.my_comp_main_update", "state": "unavailable",
                 "attributes": {}},
            ],
            "registry": [
                {"entity_id": "update.my_comp_feature_x_update", "platform": DOMAIN,
                 "unique_id": "repo_my_comp_feature/x"},
                {"entity_id": "update.my_comp_main_update", "platform": DOMAIN,
                 "unique_id": "repo_my_comp_main"},
            ],
        }

        out = subprocess.run(
            [NODE, "-e", script, json.dumps(fixtures)],
            capture_output=True, text=True, check=True, timeout=30,
        )

        assert json.loads(out.stdout) == ["my_comp@feature/x"]


class TestPanelRegisteredAfterEntities:

    async def test_given_setup_entry__when_run__then_panel_registered_after_platforms(self, hass):
        """
        Given: 통합 설정(async_setup_entry)
        When:  설정을 실행한다
        Then:  플랫폼 설정(async_forward_entry_setups)을 먼저 호출하고
               그다음에 패널을 등록한다 (호출 순서만 확인한다)
        """
        order: list[str] = []
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.data = {"repos": []}
        hass.config_entries.async_forward_entry_setups = AsyncMock(
            side_effect=lambda *a: order.append("platforms")
        )
        coordinator = MagicMock()
        coordinator.async_config_entry_first_refresh = AsyncMock()
        store = MagicMock()
        store.async_load = AsyncMock()

        with patch.object(integration, "PrivateHacsCoordinator", return_value=coordinator), \
             patch.object(integration, "RepositoryStore", return_value=store), \
             patch.object(integration, "async_register_services"), \
             patch.object(integration, "_async_cleanup_legacy_entities"), \
             patch.object(integration, "async_setup_panel",
                          AsyncMock(side_effect=lambda *a: order.append("panel"))):
            await integration.async_setup_entry(hass, entry)

        assert order == ["platforms", "panel"]
