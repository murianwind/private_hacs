"""CI 테스트 버전 테스트.

Feature: CI가 늘 최신 Home Assistant로 테스트한다
  Scenario: 테스트 도구는 하한만 두고 상한을 두지 않는다
    Given requirements-test.txt
    When pytest-homeassistant 줄을 읽으면
    Then 하한(>=)만 있고 상한(<)이나 고정(==, ~=)이 없다
    And 업데이트가 멈춘 pytest-homeassistant-custom-component는 쓰지 않는다

  Scenario: 테스트 워크플로가 최신 HA가 요구하는 Python을 쓴다
    Given .github/workflows/pytest.yml
    When setup-python의 python-version을 읽으면
    Then 3.14 이상이다
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements-test.txt"
TESTS_WORKFLOW = ROOT / ".github" / "workflows" / "pytest.yml"
HA_TEST_PLUGIN = "pytest-homeassistant"
MIN_TEST_PYTHON = (3, 14)  # 공식 pytest-homeassistant가 요구하는 가장 낮은 Python
PYTHON_VERSION = re.compile(r"^(\d+)\.(\d+)(\.\d+)?$")


def _find_requirement(name: str, lines: list[str]) -> str | None:
    """요구 줄 목록에서 이름이 name인 줄(주석 제외, [추가 묶음] 표기 허용)을 찾는다."""
    pattern = re.compile(rf"^{re.escape(name)}(\[[^\]]*\])?\s*([<>=!~].*)?$", re.IGNORECASE)
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if pattern.match(line):
            return line
    return None


def _requirement(name: str) -> str | None:
    return _find_requirement(name, REQUIREMENTS.read_text(encoding="utf-8").splitlines())


def _python_major_minor(version: str) -> tuple[int, int]:
    match = PYTHON_VERSION.match(version)
    assert match, f"python-version을 숫자 버전으로 읽을 수 없습니다: {version}"
    return int(match.group(1)), int(match.group(2))


def test_test_plugin_has_lower_bound_only():
    line = _requirement(HA_TEST_PLUGIN)
    assert line, f"{HA_TEST_PLUGIN}이 requirements-test.txt에 있어야 합니다"
    assert ">=" in line, f"하한이 없습니다: {line}"
    assert not re.search(r"<|==|~=", line), f"상한이나 고정이 있습니다: {line}"
    assert _requirement("pytest-homeassistant-custom-component") is None


def test_tests_workflow_python_is_new_enough():
    workflow = yaml.safe_load(TESTS_WORKFLOW.read_text(encoding="utf-8"))
    versions = [
        str(step["with"]["python-version"])
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "python-version" in step.get("with", {})
    ]
    assert versions, "python-version을 정한 단계가 있어야 합니다"
    for version in versions:
        assert _python_major_minor(version) >= MIN_TEST_PYTHON, version


@pytest.mark.parametrize(
    "line", ["pytest-homeassistant>=2026.12.0", "pytest-homeassistant[bluetooth]>=2026.12.0  # 주석"]
)
def test_requirement_found_with_or_without_extras(line):
    lines = ["pytest-homeassistant-custom-component==0.13.316", line]
    assert _find_requirement(HA_TEST_PLUGIN, lines) == line.split("#", 1)[0].strip()


@pytest.mark.parametrize("version", ["${{ matrix.python }}", "3.x"])
def test_unreadable_python_version_fails_with_clear_message(version):
    with pytest.raises(AssertionError, match="python-version"):
        _python_major_minor(version)
