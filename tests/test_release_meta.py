"""
tests/test_release_meta.py
릴리스 워크플로의 입력값 확인 — Given/When/Then(BDD) 형식

릴리스 워크플로(.github/workflows/release.yml)는 수동 실행 때 받은 버전과
제목으로 태그와 GitHub Release를 만든다. 태그가 manifest.json의 version과
어긋나면 HACS가 보여 주는 버전과 설치되는 파일의 버전이 달라지므로,
입력값은 릴리스 전에 확인해야 한다.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "release_meta.py"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def _load_script():
    spec = importlib.util.spec_from_file_location("release_meta", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_meta = _load_script()


@pytest.fixture
def manifest(tmp_path):
    def _write(version: str) -> Path:
        path = tmp_path / "manifest.json"
        path.write_text(json.dumps({"domain": "private_hacs", "version": version}), encoding="utf-8")
        return path
    return _write


# ══════════════════════════════════════════════════════════════════════
# 버전 확인 (데이터 기반)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "given, expected_tag",
    [
        ("3.0.5", "v3.0.5"),
        ("v3.0.5", "v3.0.5"),      # 앞의 v는 허용
        (" 3.0.5 ", "v3.0.5"),     # 앞뒤 공백 무시
        ("10.0.0", "v10.0.0"),
    ],
)
def test_given_version_matching_manifest__when_checked__then_returns_tag(manifest, given, expected_tag):
    """
    Given: manifest.json의 version과 같은 버전 입력
    When:  릴리스 태그를 계산
    Then:  v를 붙인 태그를 돌려줌
    """
    path = manifest(expected_tag[1:])
    assert release_meta.release_tag(given, path) == expected_tag


@pytest.mark.parametrize(
    "given",
    ["", "3.0", "3.0.5.1", "3.0.x", "03.0.5", "3.0.5-beta", "3.0.5\n3.0.6", "latest", "３.0.5", "3.0.1５"],
)
def test_given_malformed_version__when_checked__then_rejected(manifest, given):
    """
    Given: MAJOR.MINOR.PATCH 형식이 아닌 버전 입력
    When:  릴리스 태그를 계산
    Then:  ReleaseInputError로 거부
    """
    with pytest.raises(release_meta.ReleaseInputError, match="형식"):
        release_meta.release_tag(given, manifest("3.0.5"))


def test_given_version_differs_from_manifest__when_checked__then_rejected(manifest):
    """
    Given: manifest.json은 3.0.4인데 3.0.5로 릴리스하려 함 (버전 올리기를 잊음)
    When:  릴리스 태그를 계산
    Then:  두 버전을 함께 알려 주며 거부
    """
    with pytest.raises(release_meta.ReleaseInputError, match=r"3\.0\.4.*3\.0\.5|3\.0\.5.*3\.0\.4"):
        release_meta.release_tag("3.0.5", manifest("3.0.4"))


@pytest.mark.parametrize(
    "content",
    [
        '{"domain": "private_hacs"}',             # version 없음
        '{"domain": "private_hacs", "version": 3}',  # 문자열이 아님
        '{"domain": ',                            # 깨진 JSON
    ],
    ids=["missing", "not-string", "broken-json"],
)
def test_given_unreadable_manifest_version__when_checked__then_rejected_with_readable_error(tmp_path, content):
    """
    Given: manifest.json에 version이 없거나, 문자열이 아니거나, JSON이 깨짐
    When:  릴리스 태그를 계산
    Then:  트레이스백 대신 manifest.json을 가리키는 ReleaseInputError로 거부
    """
    path = tmp_path / "manifest.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(release_meta.ReleaseInputError, match="manifest.json"):
        release_meta.release_tag("3.0.5", path)


def test_given_repository_manifest__when_read__then_version_is_semver():
    """
    Given: 저장소의 실제 manifest.json
    When:  버전을 읽음
    Then:  릴리스 워크플로가 받는 형식(MAJOR.MINOR.PATCH)과 같음
    """
    data = json.loads(release_meta.MANIFEST.read_text(encoding="utf-8"))
    assert release_meta.SEMVER.fullmatch(data["version"])


# ══════════════════════════════════════════════════════════════════════
# 제목 확인
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "summary, expected",
    [
        ("", "v3.0.5"),
        ("   ", "v3.0.5"),
        ("점검 이슈 수정", "v3.0.5 - 점검 이슈 수정"),
        ("  앞뒤 공백  ", "v3.0.5 - 앞뒤 공백"),
    ],
)
def test_given_summary__when_title_built__then_follows_existing_release_format(summary, expected):
    """
    Given: 릴리스 요약 입력 (비어 있을 수 있음)
    When:  릴리스 제목을 만듦
    Then:  기존 릴리스와 같은 "v버전 - 요약" 형식, 요약이 없으면 태그만
    """
    assert release_meta.release_title("v3.0.5", summary) == expected


@pytest.mark.parametrize("summary", ["첫 줄\n둘째 줄", "a\rb"])
def test_given_multiline_summary__when_title_built__then_rejected(summary):
    """
    Given: 줄바꿈이 들어간 요약
    When:  릴리스 제목을 만듦
    Then:  거부 (GITHUB_OUTPUT에 다른 출력값을 끼워 넣지 못하게)
    """
    with pytest.raises(release_meta.ReleaseInputError, match="한 줄"):
        release_meta.release_title("v3.0.5", summary)


# ══════════════════════════════════════════════════════════════════════
# 워크플로에 출력 전달
# ══════════════════════════════════════════════════════════════════════

def test_given_valid_inputs__when_main_runs__then_writes_tag_and_title_outputs(manifest, tmp_path, monkeypatch):
    """
    Given: 올바른 버전과 요약이 환경 변수로 들어옴
    When:  스크립트를 실행
    Then:  GITHUB_OUTPUT에 tag와 title을 쓰고 0을 돌려줌
    """
    output = tmp_path / "out"
    monkeypatch.setenv("RELEASE_VERSION", "3.0.5")
    monkeypatch.setenv("RELEASE_SUMMARY", "요약")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert release_meta.main(manifest("3.0.5")) == 0
    assert output.read_text(encoding="utf-8").splitlines() == ["tag=v3.0.5", "title=v3.0.5 - 요약"]


def test_given_invalid_inputs__when_main_runs__then_reports_error_and_writes_nothing(manifest, tmp_path, monkeypatch, capsys):
    """
    Given: manifest와 다른 버전
    When:  스크립트를 실행
    Then:  ::error:: 줄을 출력하고 1을 돌려주며, 출력값은 쓰지 않음
    """
    output = tmp_path / "out"
    monkeypatch.setenv("RELEASE_VERSION", "9.9.9")
    monkeypatch.delenv("RELEASE_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert release_meta.main(manifest("3.0.5")) == 1
    assert capsys.readouterr().out.startswith("::error::")
    assert not output.exists()


def test_given_no_github_output__when_main_runs__then_reports_error(manifest, monkeypatch, capsys):
    """
    Given: GITHUB_OUTPUT 환경 변수가 없음 (Actions 밖에서 실행)
    When:  스크립트를 실행
    Then:  KeyError 대신 ::error:: 줄을 출력하고 1을 돌려줌
    """
    monkeypatch.setenv("RELEASE_VERSION", "3.0.5")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    assert release_meta.main(manifest("3.0.5")) == 1
    assert "GITHUB_OUTPUT" in capsys.readouterr().out


# ══════════════════════════════════════════════════════════════════════
# 워크플로 보안 설정
# ══════════════════════════════════════════════════════════════════════

def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_given_release_workflow__when_read__then_runs_manually_from_main_only():
    """
    Given: 릴리스 워크플로
    When:  실행 조건을 읽음
    Then:  수동 실행(workflow_dispatch)만 받고, main에서만 작업이 돎
    """
    data = _workflow()
    triggers = data[True]  # YAML 1.1에서 키 on은 True로 읽힌다
    assert set(triggers) == {"workflow_dispatch"}
    job = data["jobs"]["release"]
    assert job["if"] == "github.ref == 'refs/heads/main'"


def test_given_release_workflow__when_read__then_permissions_are_minimal():
    """
    Given: 릴리스 워크플로
    When:  권한을 읽음
    Then:  기본 권한은 없고, 릴리스 작업만 contents: write를 가짐
    """
    data = _workflow()
    assert data["permissions"] == {}
    assert data["jobs"]["release"]["permissions"] == {"contents": "write"}


def test_given_release_workflow__when_read__then_inputs_are_not_interpolated_into_scripts():
    """
    Given: 릴리스 워크플로
    When:  run 스크립트를 읽음
    Then:  ${{ inputs.* }}나 ${{ github.event.inputs.* }}를 스크립트에 직접 넣지 않음 (env로만 전달)
    """
    data = _workflow()
    scripts = [s["run"] for s in data["jobs"]["release"]["steps"] if "run" in s]
    assert scripts
    for script in scripts:
        assert "${{ inputs." not in script
        assert "${{ github.event.inputs." not in script
        assert "${{ steps." not in script


@pytest.mark.parametrize(
    "gh_output, gh_exit, expected_exit, expected_message",
    [
        ('{"ref": "refs/tags/v3.0.5"}', 0, 1, "이미 있습니다"),
        ("gh: Not Found (HTTP 404)", 1, 0, None),
        ("gh: Resource not accessible by integration (HTTP 403)", 1, 1, "확인하지 못했습니다"),
        ("error connecting to api.github.com", 1, 1, "확인하지 못했습니다"),
    ],
    ids=["tag-exists", "not-found", "forbidden", "network"],
)
def test_given_gh_result__when_tag_check_step_runs__then_continues_only_on_404(
    tmp_path, gh_output, gh_exit, expected_exit, expected_message
):
    """
    Given: 태그 조회(gh api)의 결과 (있음, 404, 권한 오류, 네트워크 오류)
    When:  워크플로의 태그 확인 단계 셸 스크립트를 gh 스텁으로 실행
    Then:  404일 때만 계속하고(종료 0), 나머지는 ::error::를 남기고 멈춤(종료 1)
    """
    steps = {s["name"]: s for s in _workflow()["jobs"]["release"]["steps"]}
    script = steps["Stop if the tag already exists"]["run"]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' {shlex.quote(gh_output)} >&2\n"
        f"exit {gh_exit}\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)

    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "TAG": "v3.0.5",
        "GITHUB_REPOSITORY": "Murianwind/private_hacs",
    }
    result = subprocess.run(
        ["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False
    )

    assert result.returncode == expected_exit
    if expected_message:
        assert "::error::" in result.stdout
        assert expected_message in result.stdout
    else:
        assert "::error::" not in result.stdout
