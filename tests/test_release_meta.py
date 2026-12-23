"""
tests/test_release_meta.py
릴리스 워크플로의 입력값 확인 — Given/When/Then(BDD) 형식

릴리스 워크플로(.github/workflows/release.yml)는 수동 실행 때 고른 단위
(patch·minor·major)로 manifest.json의 version을 올려 main에 커밋하고, 그 커밋에
태그와 GitHub Release를 만든다. 태그가 manifest.json의 version과 어긋나면
HACS가 보여 주는 버전과 설치되는 파일의 버전이 달라지므로, 새 버전 계산과
manifest.json 수정은 릴리스 전에 확인해야 한다.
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
MANIFEST_PATH = "custom_components/private_hacs/manifest.json"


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
# 지난 릴리스 고르기 (데이터 기반)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "tags, expected",
    [
        ([], None),                                     # 첫 릴리스
        (["v3.0.5"], "v3.0.5"),
        (["v3.0.4", "v3.0.10", "v3.0.9"], "v3.0.10"),   # 목록 순서가 아니라 버전 순
        (["v2.1.1", "v3.0.0"], "v3.0.0"),
        (["3.1.0", "v3.0.5"], "3.1.0"),                 # v 없는 태그도 버전으로 비교, 태그 이름은 그대로
        (["nightly", "v3.0.5", "v4.0", "v3.0.6-beta"], "v3.0.5"),  # 버전 형식이 아닌 태그는 무시
        (["", "  ", "v1.0.0"], "v1.0.0"),               # 빈 줄 무시
    ],
)
def test_given_release_tags__when_previous_picked__then_highest_semver_tag(tags, expected):
    """
    Given: 게시된 릴리스의 태그 목록 (GitHub가 만든 순서, 버전 형식이 아닌 태그 섞임)
    When:  지난 릴리스를 고름
    Then:  MAJOR.MINOR.PATCH 형식 태그 중 버전이 가장 높은 것, 없으면 None
    """
    assert release_meta.previous_tag(tags) == expected


# ══════════════════════════════════════════════════════════════════════
# 새 버전 계산 (데이터 기반)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "manifest_version, previous, bump, expected",
    [
        ("3.0.5", "v3.0.5", "patch", "3.0.6"),
        ("3.0.5", "v3.0.5", "minor", "3.1.0"),
        ("3.0.5", "v3.0.5", "major", "4.0.0"),
        ("3.0.4", "v3.0.5", "patch", "3.0.6"),    # 지난 릴리스가 더 높으면 거기서 올림
        ("3.1.0", "v3.0.5", "patch", "3.1.1"),    # manifest가 더 높으면 거기서 올림 (버전 PR을 먼저 머지한 경우)
        ("3.0.9", "v3.0.9", "patch", "3.0.10"),   # 자릿수가 늘어도 숫자로 계산
        ("3.0.5", None, "patch", "3.0.6"),        # 첫 릴리스는 manifest에서 올림
    ],
)
def test_given_versions_and_bump__when_next_computed__then_bumps_higher_base(manifest_version, previous, bump, expected):
    """
    Given: manifest.json 버전, 지난 릴리스 태그, 올릴 단위
    When:  새 버전을 계산
    Then:  둘 중 높은 버전에서 고른 단위만큼 올리고, 아래 자리는 0으로
    """
    assert release_meta.next_version(manifest_version, previous, bump) == expected


@pytest.mark.parametrize("bump", ["", "Patch", "build", "patch\nminor"])
def test_given_unknown_bump__when_next_computed__then_rejected(bump):
    """
    Given: patch·minor·major가 아닌 올릴 단위
    When:  새 버전을 계산
    Then:  ReleaseInputError로 거부
    """
    with pytest.raises(release_meta.ReleaseInputError, match="단위"):
        release_meta.next_version("3.0.5", "v3.0.5", bump)


@pytest.mark.parametrize(
    "manifest_version",
    ["", "3.0", "3.0.5.1", "3.0.x", "03.0.5", "3.0.5-beta", "３.0.5"],
)
def test_given_malformed_manifest_version__when_next_computed__then_rejected(manifest_version):
    """
    Given: MAJOR.MINOR.PATCH 형식이 아닌 manifest.json 버전
    When:  새 버전을 계산
    Then:  ReleaseInputError로 거부 (잘못된 버전에서 올리지 않음)
    """
    with pytest.raises(release_meta.ReleaseInputError, match="형식"):
        release_meta.next_version(manifest_version, "v3.0.5", "patch")


# ══════════════════════════════════════════════════════════════════════
# manifest.json 버전 바꾸기
# ══════════════════════════════════════════════════════════════════════

def test_given_manifest__when_version_set__then_only_version_value_changes(tmp_path):
    """
    Given: 들여쓰기와 키 순서가 있는 manifest.json
    When:  버전을 3.0.6으로 바꿈
    Then:  version 값만 바뀌고 나머지 글자는 그대로이며, 이전 버전을 돌려줌
    """
    original = (
        '{\n  "domain": "private_hacs",\n  "name": "Private HACS",\n'
        '  "version": "3.0.5",\n  "requirements": []\n}\n'
    )
    path = tmp_path / "manifest.json"
    path.write_text(original, encoding="utf-8")

    assert release_meta.set_manifest_version(path, "3.0.6") == "3.0.5"
    assert path.read_text(encoding="utf-8") == original.replace('"3.0.5"', '"3.0.6"')


@pytest.mark.parametrize(
    "content",
    [
        '{"domain": "private_hacs"}',             # version 없음
        '{"domain": "private_hacs", "version": 3}',  # 문자열이 아님
        '{"domain": ',                            # 깨진 JSON
    ],
    ids=["missing", "not-string", "broken-json"],
)
def test_given_unreadable_manifest_version__when_read__then_rejected_with_readable_error(tmp_path, content):
    """
    Given: manifest.json에 version이 없거나, 문자열이 아니거나, JSON이 깨짐
    When:  버전을 읽음
    Then:  트레이스백 대신 manifest.json을 가리키는 ReleaseInputError로 거부
    """
    path = tmp_path / "manifest.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(release_meta.ReleaseInputError, match="manifest.json"):
        release_meta.manifest_version(path)


def test_given_repository_manifest__when_read__then_version_is_semver():
    """
    Given: 저장소의 실제 manifest.json
    When:  버전을 읽음
    Then:  릴리스 워크플로가 올릴 수 있는 형식(MAJOR.MINOR.PATCH)과 같음
    """
    assert release_meta.SEMVER.fullmatch(release_meta.manifest_version(release_meta.MANIFEST))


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

def test_given_valid_inputs__when_main_runs__then_updates_manifest_and_writes_outputs(manifest, tmp_path, monkeypatch):
    """
    Given: manifest.json 3.0.4, 릴리스 v3.0.5·v3.0.4, 올릴 단위 patch, 요약이 환경 변수로 들어옴
    When:  스크립트를 실행
    Then:  manifest.json을 3.0.6으로 바꾸고, GITHUB_OUTPUT에 버전·태그·제목·지난 태그를 쓰고 0을 돌려줌
    """
    path = manifest("3.0.4")
    output = tmp_path / "out"
    monkeypatch.setenv("RELEASE_BUMP", "patch")
    monkeypatch.setenv("RELEASE_TAGS", "v3.0.4\nv3.0.5\n")
    monkeypatch.setenv("RELEASE_SUMMARY", "요약")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert release_meta.main(path) == 0
    assert release_meta.manifest_version(path) == "3.0.6"
    assert output.read_text(encoding="utf-8").splitlines() == [
        "version=3.0.6",
        "tag=v3.0.6",
        "title=v3.0.6 - 요약",
        "previous_tag=v3.0.5",
    ]


def test_given_first_release__when_main_runs__then_previous_tag_is_empty(manifest, tmp_path, monkeypatch):
    """
    Given: 게시된 릴리스가 없음 (RELEASE_TAGS 비어 있음)
    When:  스크립트를 실행
    Then:  manifest 버전에서 올리고, previous_tag는 빈 값
    """
    output = tmp_path / "out"
    monkeypatch.setenv("RELEASE_BUMP", "minor")
    monkeypatch.setenv("RELEASE_TAGS", "")
    monkeypatch.delenv("RELEASE_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert release_meta.main(manifest("3.0.5")) == 0
    assert output.read_text(encoding="utf-8").splitlines() == [
        "version=3.1.0", "tag=v3.1.0", "title=v3.1.0", "previous_tag=",
    ]


def test_given_invalid_inputs__when_main_runs__then_reports_error_and_changes_nothing(manifest, tmp_path, monkeypatch, capsys):
    """
    Given: 알 수 없는 올릴 단위
    When:  스크립트를 실행
    Then:  ::error:: 줄을 출력하고 1을 돌려주며, manifest.json과 출력값은 그대로
    """
    path = manifest("3.0.5")
    before = path.read_text(encoding="utf-8")
    output = tmp_path / "out"
    monkeypatch.setenv("RELEASE_BUMP", "build")
    monkeypatch.setenv("RELEASE_TAGS", "v3.0.5")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert release_meta.main(path) == 1
    assert capsys.readouterr().out.startswith("::error::")
    assert path.read_text(encoding="utf-8") == before
    assert not output.exists()


def test_given_multiline_summary__when_main_runs__then_manifest_is_not_changed(manifest, tmp_path, monkeypatch):
    """
    Given: 줄바꿈이 들어간 요약 (제목 만들기에서 거부됨)
    When:  스크립트를 실행
    Then:  1을 돌려주고 manifest.json은 그대로 (입력을 모두 확인한 뒤에만 파일을 바꿈)
    """
    path = manifest("3.0.5")
    before = path.read_text(encoding="utf-8")
    monkeypatch.setenv("RELEASE_BUMP", "patch")
    monkeypatch.setenv("RELEASE_TAGS", "v3.0.5")
    monkeypatch.setenv("RELEASE_SUMMARY", "첫 줄\n둘째 줄")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))

    assert release_meta.main(path) == 1
    assert path.read_text(encoding="utf-8") == before


def test_given_no_github_output__when_main_runs__then_reports_error(manifest, monkeypatch, capsys):
    """
    Given: GITHUB_OUTPUT 환경 변수가 없음 (Actions 밖에서 실행)
    When:  스크립트를 실행
    Then:  KeyError 대신 ::error:: 줄을 출력하고 1을 돌려줌
    """
    monkeypatch.setenv("RELEASE_BUMP", "patch")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    assert release_meta.main(manifest("3.0.5")) == 1
    assert "GITHUB_OUTPUT" in capsys.readouterr().out


# ══════════════════════════════════════════════════════════════════════
# 워크플로 보안 설정
# ══════════════════════════════════════════════════════════════════════

def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _step(name: str) -> dict:
    steps = {s.get("name"): s for s in _workflow()["jobs"]["release"]["steps"]}
    return steps[name]


def _run_step(tmp_path: Path, name: str, gh_body: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    """워크플로 단계의 run 스크립트를 가짜 gh(본문 gh_body)로 bash -eo pipefail 실행한다."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "gh"
    stub.write_text(f"#!/usr/bin/env bash\n{gh_body}\n", encoding="utf-8")
    stub.chmod(0o755)
    full_env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "Murianwind/private_hacs",
        "RUNNER_TEMP": str(tmp_path),
        **env,
    }
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", _step(name)["run"]],
        env=full_env, capture_output=True, text=True, check=False,
    )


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
    Then:  기본 권한은 없고, 릴리스 작업만 contents: write와 검사 읽기(checks: read, 시험 HA 버전)를 가짐
    """
    data = _workflow()
    assert data["permissions"] == {}
    assert data["jobs"]["release"]["permissions"] == {"contents": "write", "checks": "read"}


def test_given_release_workflow__when_inputs_read__then_bump_is_choice_defaulting_to_patch():
    """
    Given: 릴리스 워크플로
    When:  수동 실행 입력을 읽음
    Then:  버전을 적는 칸 대신 올릴 단위(patch·minor·major, 기본 patch)를 고름
    """
    inputs = _workflow()[True]["workflow_dispatch"]["inputs"]
    assert "version" not in inputs
    bump = inputs["bump"]
    assert bump["type"] == "choice"
    assert bump["options"] == ["patch", "minor", "major"]
    assert bump["default"] == "patch"
    assert bump["required"] is True


def test_given_release_workflow__when_steps_read__then_main_moves_only_after_release():
    """
    Given: 릴리스 워크플로
    When:  단계 순서를 읽음
    Then:  버전 커밋 → main 변경 확인 → 릴리스 → main 옮기기 순서이고, 릴리스는 버전 커밋에 만듦
           (릴리스가 실패하면 main은 그대로라 다시 실행할 수 있음)
    """
    steps = _workflow()["jobs"]["release"]["steps"]
    names = [s.get("name") for s in steps]
    order = [
        "Decide the new version and update manifest.json",
        "Stop if there are no new changes since the last release",
        "Stop if the tag already exists",
        "Create the version commit",
        "Stop if main moved during the run",
        "Create GitHub Release",
        "Move main to the version commit",
    ]
    assert [n for n in names if n in order] == order
    release = _step("Create GitHub Release")
    assert release["env"]["TARGET"] == "${{ steps.commit.outputs.sha }}"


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
    result = _run_step(
        tmp_path,
        "Stop if the tag already exists",
        gh_body=f"printf '%s\\n' {shlex.quote(gh_output)} >&2\nexit {gh_exit}",
        env={"TAG": "v3.0.5"},
    )

    assert result.returncode == expected_exit
    if expected_message:
        assert "::error::" in result.stdout
        assert expected_message in result.stdout
    else:
        assert "::error::" not in result.stdout


_PREV_MANIFEST = {"domain": "private_hacs", "version": "3.0.5", "requirements": []}


@pytest.mark.parametrize(
    "prev_tag, changed_files, current_manifest, expected_exit",
    [
        # 첫 릴리스: 비교하지 않음
        ("", None, None, 0),
        # 코드 변경 있음
        ("v3.0.5", ["custom_components/private_hacs/github.py"], None, 0),
        # manifest 말고도 바뀐 파일 있음
        ("v3.0.5", [MANIFEST_PATH, "README.md"], None, 0),
        # 새 커밋 없음 (실행한 커밋이 지난 태그의 조상: main 옮기기만 실패한 경우)
        ("v3.0.5", [], {**_PREV_MANIFEST, "version": "3.0.6"}, 1),
        # 버전 PR만 머지됨 (main 옮기기 실패 뒤 수동 복구): version 말고 같음
        ("v3.0.5", [MANIFEST_PATH], {**_PREV_MANIFEST, "version": "3.0.7"}, 1),
        # manifest.json의 requirements만 바뀜: 설치 동작이 달라지므로 릴리스
        ("v3.0.5", [MANIFEST_PATH], {**_PREV_MANIFEST, "version": "3.0.6", "requirements": ["x==1"]}, 0),
    ],
    ids=["first-release", "code-change", "manifest-and-more", "no-new-commits", "manifest-version-only", "manifest-requirements"],
)
def test_given_changes_since_last_release__when_check_step_runs__then_stops_without_real_changes(
    tmp_path, monkeypatch, prev_tag, changed_files, current_manifest, expected_exit
):
    """
    Given: 지난 릴리스 태그, 그 태그 이후 바뀐 파일 목록, (버전을 올린 뒤의) 지금 manifest.json
    When:  새 변경 확인 단계를 가짜 gh로 실행
    Then:  manifest.json 말고 바뀐 파일이 없고 manifest.json도 version 말고 같으면 ::error::를 남기고 멈춤
           (같은 내용으로 다음 버전을 또 내지 않되, manifest.json만 고친 실제 변경은 릴리스함)
    """
    monkeypatch.chdir(tmp_path)
    if current_manifest is not None:
        manifest_file = tmp_path / MANIFEST_PATH
        manifest_file.parent.mkdir(parents=True)
        manifest_file.write_text(json.dumps(current_manifest, indent=2), encoding="utf-8")
    # hacs.json은 지난 릴리스와 같다(바뀌는 경우는 test_release_min_ha.py가 확인)
    (tmp_path / "hacs.json").write_text('{"name": "Private Marketplace"}', encoding="utf-8")
    compare = json.dumps({"files": [{"filename": f} for f in (changed_files or [])]})
    prev_manifest = json.dumps(_PREV_MANIFEST)
    # gh api ... --jq FILTER 의 FILTER는 진짜 jq로 돌려 실제 필터를 확인한다.
    gh_body = f"""
args="$*"
filter=""; while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && filter="$2"; shift; done
case "$args" in
  *"/compare/{prev_tag}...{'a' * 40}"*) printf '%s' {shlex.quote(compare)} | jq -r "$filter" ;;
  *"/contents/{MANIFEST_PATH}?ref={prev_tag}"*) printf '%s' {shlex.quote(prev_manifest)} ;;
  *"/contents/hacs.json?ref={prev_tag}"*) printf '%s' '{{"name": "Private Marketplace"}}' ;;
  *) echo "unexpected: $args" >&2; exit 1 ;;
esac"""
    result = _run_step(
        tmp_path,
        "Stop if there are no new changes since the last release",
        gh_body=gh_body,
        env={"PREV_TAG": prev_tag, "SHA": "a" * 40, "MANIFEST": MANIFEST_PATH, "HACS_JSON": "hacs.json"},
    )
    assert result.returncode == expected_exit, result.stderr
    assert ("::error::" in result.stdout) == (expected_exit == 1)


def test_given_built_manifest__when_version_commit_step_runs__then_commits_manifest_on_run_commit(tmp_path, monkeypatch):
    """
    Given: 버전을 올린 manifest.json, 실행한 커밋 SHA
    When:  버전 커밋 만들기 단계를 가짜 gh로 실행
    Then:  실행한 커밋의 트리 위에 manifest.json과 hacs.json만 바꾼 트리를 만들고, 실행한 커밋을 부모로 한 커밋 SHA를 출력함
    """
    monkeypatch.chdir(tmp_path)
    manifest_file = tmp_path / MANIFEST_PATH
    manifest_file.parent.mkdir(parents=True)
    manifest_file.write_text('{\n  "version": "3.0.6"\n}\n', encoding="utf-8")
    hacs_file = tmp_path / "hacs.json"
    hacs_file.write_text('{\n  "name": "Private Marketplace",\n  "homeassistant": "2026.12.0"\n}\n', encoding="utf-8")
    run_sha = "a" * 40
    gh_body = f"""
case "$*" in
  *"git/commits/{run_sha}"*) echo base-tree-sha ;;
  *"-X POST"*"git/trees"*) cp "$RUNNER_TEMP/tree.json" "$RUNNER_TEMP/sent-tree.json"; echo new-tree-sha ;;
  *"-X POST"*"git/commits"*) cp "$RUNNER_TEMP/commit.json" "$RUNNER_TEMP/sent-commit.json"; echo {"c" * 40} ;;
  *) echo "unexpected: $*" >&2; exit 1 ;;
esac"""
    output = tmp_path / "out"
    result = _run_step(
        tmp_path,
        "Create the version commit",
        gh_body=gh_body,
        env={"SHA": run_sha, "VERSION": "3.0.6", "MANIFEST": MANIFEST_PATH, "HACS_JSON": "hacs.json",
             "GITHUB_OUTPUT": str(output)},
    )

    assert result.returncode == 0, result.stderr
    tree = json.loads((tmp_path / "sent-tree.json").read_text(encoding="utf-8"))
    assert tree == {
        "base_tree": "base-tree-sha",
        "tree": [
            {"path": MANIFEST_PATH, "mode": "100644", "type": "blob",
             "content": manifest_file.read_text(encoding="utf-8")},
            {"path": "hacs.json", "mode": "100644", "type": "blob",
             "content": hacs_file.read_text(encoding="utf-8")},
        ],
    }
    commit = json.loads((tmp_path / "sent-commit.json").read_text(encoding="utf-8"))
    assert commit == {"message": "chore: 버전 3.0.6", "tree": "new-tree-sha", "parents": [run_sha]}
    assert output.read_text(encoding="utf-8") == f"sha={'c' * 40}\n"


@pytest.mark.parametrize(
    "main_sha, expected_exit",
    [("a" * 40, 0), ("b" * 40, 1)],
    ids=["unchanged", "moved"],
)
def test_given_main_head__when_main_check_step_runs__then_stops_if_main_moved(tmp_path, main_sha, expected_exit):
    """
    Given: 실행한 커밋과 지금 main의 커밋
    When:  main 변경 확인 단계를 가짜 gh로 실행
    Then:  main이 바뀌었으면 릴리스 전에 ::error::를 남기고 멈춤
    """
    result = _run_step(
        tmp_path,
        "Stop if main moved during the run",
        gh_body=f"echo {main_sha}",
        env={"SHA": "a" * 40},
    )
    assert result.returncode == expected_exit
    assert ("::error::" in result.stdout) == (expected_exit == 1)


def test_given_version_commit__when_main_move_step_runs__then_fast_forwards_only(tmp_path):
    """
    Given: 만든 버전 커밋
    When:  main 옮기기 단계를 가짜 gh로 실행
    Then:  force=false로 main 참조를 PATCH (그 사이 main이 바뀌었으면 덮어쓰지 않음)
    """
    log = tmp_path / "gh.log"
    result = _run_step(
        tmp_path,
        "Move main to the version commit",
        gh_body=f'printf "%s\\n" "$*" >> {shlex.quote(str(log))}',
        env={"TARGET": "c" * 40, "TAG": "v3.0.6"},
    )
    assert result.returncode == 0
    call = log.read_text(encoding="utf-8")
    assert "-X PATCH" in call
    assert "git/refs/heads/main" in call
    assert f"sha={'c' * 40}" in call
    assert "force=false" in call


def test_given_main_cannot_move__when_main_move_step_runs__then_reports_manual_follow_up(tmp_path):
    """
    Given: main을 옮기는 API 호출이 실패함 (main 변경, 보호 규칙, API 오류)
    When:  main 옮기기 단계를 실행
    Then:  릴리스는 만들어졌으니 버전 PR을 머지하라는 ::error::를 남기고 실패
    """
    result = _run_step(
        tmp_path,
        "Move main to the version commit",
        gh_body="exit 1",
        env={"TARGET": "c" * 40, "TAG": "v3.0.6"},
    )
    assert result.returncode == 1
    assert "::error::" in result.stdout
    assert "3.0.6" in result.stdout
