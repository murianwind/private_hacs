"""
tests/test_entity_id_slug.py
업데이트 엔티티 entity_id 형식 테스트 (이슈 #45) — Given/When/Then(BDD) 형식

브랜치 이름에 '/', '.', 대문자가 있어도 entity_id는 HA 형식(소문자, 숫자, '_')을
지켜야 한다. 기존 레지스트리와의 호환을 위해 unique_id는 그대로 유지하고, 패널이
entity_id에 기대지 않고 component_id를 알 수 있도록 속성으로 노출한다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from homeassistant.core import valid_entity_id

from conftest import make_repo_item
from test_update import _make_entity

PANEL = (
    Path(__file__).parent.parent
    / "custom_components" / "private_hacs" / "frontend" / "panel.html"
)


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


class TestPanelUsesComponentIdAttribute:

    def test_given_panel__when_parse_entity__then_component_id_attribute_used_first(self):
        """
        Given: panel.html
        When:  엔티티 상태에서 component_id를 구하는 부분을 본다
        Then:  속성의 component_id를 먼저 쓰고, 없을 때만 entity_id를 해석한다
        """
        html = PANEL.read_text(encoding="utf-8")

        assert re.search(r"if\s*\(\s*a\.component_id\s*&&\s*branch\s*\)", html)
