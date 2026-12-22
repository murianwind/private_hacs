"""문서·설정 정리 (점검 이슈 #85, #86, #87, #89, #90, #91) — Given/When/Then(BDD)

코드 동작이 아니라 설정·문서가 코드와 맞는지 확인하는 정적 테스트다.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import yaml
from homeassistant.util import slugify

from custom_components.private_hacs import services

ROOT = Path(__file__).parent.parent
PKG = ROOT / "custom_components" / "private_hacs"
MANIFEST = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))


def test_given_manifest__when_read_links__then_point_to_real_repository():
    """
    Given: manifest.json
    When:  문서·이슈 링크를 본다 (#89)
    Then:  README가 안내하는 실제 저장소(Murianwind/private_hacs)를 가리킨다
    """
    assert MANIFEST["documentation"] == "https://github.com/Murianwind/private_hacs"
    assert MANIFEST["issue_tracker"] == "https://github.com/Murianwind/private_hacs/issues"
    assert "https://github.com/Murianwind/private_hacs" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_given_manifest__when_read_dependencies__then_used_integrations_declared():
    """
    Given: 패널(http·frontend·panel_custom)과 Lovelace 리소스 등록을 쓰는 통합
    When:  manifest의 의존성을 본다 (#87)
    Then:  http·frontend·panel_custom은 dependencies, lovelace는 after_dependencies에 있다
    """
    assert {"http", "frontend", "panel_custom"} <= set(MANIFEST["dependencies"])
    assert "lovelace" in MANIFEST.get("after_dependencies", [])


def test_given_add_repo_schema__when_services_yaml_read__then_every_field_described_with_select():
    """
    Given: add_repo 서비스 스키마 (update_mode, repo_type 포함)
    When:  services.yaml의 add_repo 필드를 본다 (#86)
    Then:  스키마의 모든 필드가 있고, update_mode·repo_type은 스키마 값과 같은 select 선택기다
    """
    doc = yaml.safe_load((PKG / "services.yaml").read_text(encoding="utf-8"))["add_repo"]["fields"]
    schema_keys = {str(k) for k in services._SCHEMA_ADD_REPO.schema}
    assert schema_keys <= set(doc)
    for field, values in (("update_mode", {"release", "commit"}), ("repo_type", {"integration", "plugin"})):
        options = doc[field]["selector"]["select"]["options"]
        assert {o["value"] if isinstance(o, dict) else o for o in options} == values


def test_given_readme__when_entity_id_examples_read__then_match_generated_ids():
    """
    Given: README의 '생성되는 엔티티' 예시
    When:  코드의 생성 규칙(update.<slug(component_id_branch)>_update)과 비교한다 (#85)
    Then:  예시가 규칙과 같다
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## 생성되는 엔티티", 1)[1].split("##", 1)[0]
    examples = re.findall(r"^update\.[a-z0-9_]+$", section, re.M)
    assert examples
    expected = {f"update.{slugify(f'my_integration_{b}')}_update" for b in ("main", "dev")}
    assert set(examples) == expected


def test_given_const_module__when_scanned__then_every_constant_is_used():
    """
    Given: const.py의 상수들
    When:  통합 코드에서 쓰이는지 찾는다 (#90)
    Then:  정의만 있고 쓰이지 않는 상수가 없다
    """
    tree = ast.parse((PKG / "const.py").read_text(encoding="utf-8"))
    names = [t.id for node in tree.body if isinstance(node, ast.Assign) for t in node.targets
             if isinstance(t, ast.Name)]
    code = "\n".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.py") if p.name != "const.py")
    unused = [n for n in names if not re.search(rf"\b{n}\b", code)]
    assert unused == []


def test_given_pytest_workflow__when_summary_built__then_test_files_not_hardcoded():
    """
    Given: pytest.yml의 파일별 결과 요약
    When:  어떤 테스트 파일을 요약하는지 본다 (#91)
    Then:  파일 이름을 적어 두지 않고 tests/test_*.py를 순회한다
    """
    wf = (ROOT / ".github" / "workflows" / "pytest.yml").read_text(encoding="utf-8")
    assert "for f in test_github test_github_extra" not in wf
    assert re.search(r"for \w+ in tests/test_\*\.py", wf)
