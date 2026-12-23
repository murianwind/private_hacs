"""릴리스가 시험한 HA 버전을 hacs.json 최소 버전에 적는다 — Given/When/Then(BDD)

테스트 워크플로(pytest.yml)가 설치된 HA 버전을 ha-tested-version notice 로 남기고,
release.yml 의 'Record the tested HA version in hacs.json' 단계가 이 커밋에서 성공한 test 검사의 기록 중
가장 낮은 버전의 그 달 .0을 hacs.json homeassistant 에 적는다(더 높은 기존 값은 그대로).
기록이 없으면 아무것도 바꾸지 않고 멈춘다. 버전 커밋에는 manifest.json 과 hacs.json 이 함께 들어간다.
실제 release.yml 단계를 가짜 gh 로 bash 에서 실행한다(kma_weather·custom_calendar 와 같은 스크립트).
인수 기준: AC-1 기록, AC-2 높은 기존 값 유지, AC-3 낮은 기존 값 올림, AC-4 기록 없으면 멈춤,
AC-5 여러 버전이면 가장 낮은 것. (설계: ha-min-version-design/design.md)
"""
from __future__ import annotations

import importlib.metadata
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
REPO = "Murianwind/private_hacs"
SHA = "a" * 40
MANIFEST = "custom_components/private_hacs/manifest.json"
HACS = {"name": "Private Marketplace"}
MIN_HA_STEP = "Record the tested HA version in hacs.json"


def _release():
    return yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))


def _steps():
    return _release()["jobs"]["release"]["steps"]


def _step(name):
    matches = [step for step in _steps() if step.get("name") == name]
    assert len(matches) == 1, f"release.yml 에 '{name}' 단계가 {len(matches)}개 있다"
    return matches[0]


def _gh(routes: list[tuple[str, str]]) -> str:
    """인자에 맞는 응답(JSON)을 돌려주는 가짜 gh. --jq 가 있으면 진짜 jq -r 로 거른다. 호출은 gh-calls.log 에 남긴다."""
    lines = [
        'args="$*"; filter=""',
        'while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && filter="$2"; shift; done',
        'printf "%s\\n" "$args" >> "$RUNNER_TEMP/gh-calls.log"',
        'case "$args" in',
        *[f"  *{shlex.quote(pattern)}*) body={shlex.quote(body)} ;;" for pattern, body in routes],
        '  *) echo "unexpected: $args" >&2; exit 1 ;;',
        "esac",
        'if [ "$body" = "__fail__" ]; then exit 1; fi',
        'if [ -n "$filter" ]; then printf %s "$body" | jq -r "$filter"; else printf %s "$body"; fi',
    ]
    return "\n".join(lines)


def _run_step(work: Path, name: str, routes, **env):
    bin_dir = work / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text("#!/usr/bin/env bash\n" + _gh(routes) + "\n", encoding="utf-8")
    gh.chmod(0o755)
    full_env = {
        **{key: str(value) for key, value in _release().get("env", {}).items()},
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_WORKSPACE": str(ROOT),
        "GITHUB_REPOSITORY": REPO,
        "RUNNER_TEMP": str(work),
        "GITHUB_OUTPUT": str(work / "github_output"),
        **env,
    }
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", _step(name)["run"]],
        cwd=work, env=full_env, capture_output=True, text=True, check=False,
    )


def _outputs(work: Path) -> dict:
    path = work / "github_output"
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if line)


def _write_hacs(work: Path, data: dict) -> Path:
    path = work / "hacs.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _checks_routes(checks):
    """checks: [(검사 이름, 결론, 시험 버전 또는 None)]. 다른 제목의 annotation 도 늘 함께 둔다."""
    runs, routes = [], []
    for run_id, (name, conclusion, version) in enumerate(checks, start=1):
        status = "in_progress" if conclusion is None else "completed"
        runs.append({"id": run_id, "name": name, "status": status, "conclusion": conclusion})
        notes = [{"title": "Coverage", "message": "2020.1.0", "annotation_level": "warning"}]
        if version is not None:
            notes.append({"title": "ha-tested-version", "message": version, "annotation_level": "notice"})
        routes.append((f"check-runs/{run_id}/annotations", json.dumps(notes)))
    routes.insert(0, (f"commits/{SHA}/check-runs", json.dumps({"check_runs": runs})))
    return routes


def _record(tmp_path, checks, existing=None, **env):
    path = _write_hacs(tmp_path, HACS if existing is None else {**HACS, "homeassistant": existing})
    return path, _run_step(tmp_path, MIN_HA_STEP, _checks_routes(checks), SHA=SHA, **env)


# ---------- 워크플로 구성 ----------

def test_tests_workflow_records_installed_ha_version():
    """Given 테스트 워크플로의 test 작업
    When 단계를 읽고 'Record the tested HA version' 단계를 실행하면
    Then 의존성을 설치한 뒤에 있고, 설치된 homeassistant 버전을 ha-tested-version notice 로 남긴다."""
    steps = yaml.safe_load((WORKFLOWS / "pytest.yml").read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    names = [step.get("name") for step in steps]
    assert names.index("Record the tested HA version") > names.index("Install Python dependencies"), names
    step = steps[names.index("Record the tested HA version")]
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"::notice title=ha-tested-version::{importlib.metadata.version('homeassistant')}"


def test_release_reads_test_checks_with_read_only_permission():
    """Given 릴리스 작업
    When 단계 순서와 권한을 읽으면
    Then 최소 HA 기록은 manifest 수정 다음, 버전 커밋 전에 있고, 검사 결과는 읽기 권한만 받는다."""
    names = [step.get("name") for step in _steps()]
    assert (
        names.index("Decide the new version and update manifest.json")
        < names.index(MIN_HA_STEP)
        < names.index("Create the version commit")
    ), names
    assert _release()["jobs"]["release"]["permissions"] == {"contents": "write", "checks": "read"}
    assert _release()["env"]["TEST_CHECKS"] == "test"
    assert _release()["env"]["HACS_JSON"] == "hacs.json"


# ---------- 최소 버전 규칙 ----------

@pytest.mark.parametrize(
    "checks, existing, expected",
    [
        ([("test", "success", "2026.12.3")], None, "2026.12.0"),                  # AC-1 그 달의 .0
        ([("test", "success", "2026.12.0")], None, "2026.12.0"),                  # 이미 .0
        ([("test", "success", "2026.12.3")], "2027.1.0", "2027.1.0"),             # AC-2 높은 기존 값 유지
        ([("test", "success", "2026.12.3")], "2024.1.0", "2026.12.0"),            # AC-3 낮은 기존 값 올림
        ([("test", "success", "2026.12.3")], "2026.12", "2026.12"),               # 같은 달이면 기존 글자 그대로
        ([("test (a)", "success", "2026.11.4"), ("test (b)", "success", "2026.12.3")], None, "2026.11.0"),  # AC-5
        ([("test", "success", "2026.10.0"), ("test (b)", "success", "2026.9.10")], None, "2026.9.0"),       # 숫자로 비교
        ([("test", "success", "2026.12.3")], "latest", "2026.12.0"),              # 형식 아닌 기존 값
        ([("test", "success", "x"), ("test (b)", "success", "2026.12.3")], None, "2026.12.0"),             # 형식 아닌 기록은 건너뜀
        ([("test", "success", "2026.12.3"), ("test", "success", "2026.12.3")], None, "2026.12.0"),         # push·PR 두 번 실행
    ],
    ids=["기록", "이미-0", "높은-기존값", "낮은-기존값", "같은-달", "매트릭스-최솟값", "두자리-달",
         "형식아닌-기존값", "형식아닌-기록", "같은-검사-두번"],
)
def test_min_version_is_written(tmp_path, checks, existing, expected):
    """Given 이 커밋의 검사 기록과 hacs.json 기존 값
    When 최소 HA 기록 단계를 실행하면
    Then hacs.json homeassistant 가 기대값이 되고 GITHUB_OUTPUT 에 같은 값이 적힌다."""
    path, result = _record(tmp_path, checks, existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(path.read_text(encoding="utf-8"))["homeassistant"] == expected
    assert _outputs(tmp_path) == {"min_ha_version": expected}


@pytest.mark.parametrize(
    "checks, hint",
    [
        ([("test", "failure", "2026.12.3")], "통과하지 못했습니다"),
        ([("test", None, None)], "아직 끝나지 않았거나"),                        # 머지 직후: 테스트 진행 중
        ([("validate", "success", "2026.12.3")], "통과하지 못했습니다"),
        ([("tester", "success", "2026.12.3")], "통과하지 못했습니다"),
        ([("test", "success", None)], "다시 실행"),                            # 통과했지만 기록이 없다
    ],
    ids=["실패한-검사", "진행-중", "다른-검사", "비슷한-이름", "기록-없음"],
)
def test_release_stops_without_tested_version(tmp_path, checks, hint):
    """Given 성공한 test 검사에 시험 버전 기록이 없다 (AC-4)
    When 최소 HA 기록 단계를 실행하면
    Then 이유에 맞는 안내(진행 중·실패면 기다리거나 고치기, 기록만 없으면 다시 실행)와 함께 멈추고
         hacs.json 과 GITHUB_OUTPUT 을 바꾸지 않는다."""
    path = _write_hacs(tmp_path, {**HACS, "homeassistant": "2024.1.0"})
    before = path.read_text(encoding="utf-8")
    result = _run_step(tmp_path, MIN_HA_STEP, _checks_routes(checks), SHA=SHA)
    assert result.returncode != 0
    assert "::error::" in result.stdout and hint in result.stdout, result.stdout
    assert path.read_text(encoding="utf-8") == before
    assert _outputs(tmp_path) == {}


def test_pre_release_only_asks_for_a_stable_ha(tmp_path):
    """Given 성공한 test 검사의 기록이 시험판 HA(2026.12.0b1)뿐이다
    When 최소 HA 기록 단계를 실행하면
    Then 다시 실행이 아니라 정식판 HA 로 테스트하라고 안내하고 멈춘다."""
    path, result = _record(tmp_path, [("test", "success", "2026.12.0b1")], "2024.1.0")
    assert result.returncode != 0
    assert "정식판" in result.stdout and "다시 실행" not in result.stdout
    assert json.loads(path.read_text(encoding="utf-8"))["homeassistant"] == "2024.1.0"


def test_other_keys_are_kept_and_summary_written(tmp_path):
    """Given 다른 키가 있는 hacs.json
    When 최소 버전을 적으면
    Then 다른 키와 순서는 그대로이고, 실행 요약에 시험한 버전과 새 값이 한 줄로 남는다."""
    summary = tmp_path / "summary.md"
    data = {"name": "Private Marketplace", "render_readme": True}
    path = _write_hacs(tmp_path, data)
    result = _run_step(tmp_path, MIN_HA_STEP, _checks_routes([("test", "success", "2026.12.3")]),
                       SHA=SHA, GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode == 0, result.stdout + result.stderr
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved) == ["name", "render_readme", "homeassistant"]
    assert summary.read_text(encoding="utf-8") == "시험한 HA 2026.12.3 → hacs.json homeassistant 2026.12.0 (기존 없음, 바꿈)\n"


# ---------- 버전 커밋 ----------

def test_version_commit_contains_manifest_and_hacs_json(tmp_path):
    """Given 버전을 고친 manifest.json 과 최소 버전을 적은 hacs.json
    When 버전 커밋 만들기 단계를 실행하면
    Then 실행한 커밋의 트리 위에 두 파일을 넣은 트리로 커밋을 만든다."""
    (tmp_path / MANIFEST).parent.mkdir(parents=True)
    manifest_text = '{\n  "domain": "private_hacs",\n  "version": "3.1.0"\n}\n'
    (tmp_path / MANIFEST).write_text(manifest_text, encoding="utf-8")
    hacs_text = _write_hacs(tmp_path, {**HACS, "homeassistant": "2026.12.0"}).read_text(encoding="utf-8")
    routes = [
        (f"git/commits/{SHA}", json.dumps({"tree": {"sha": "base-tree"}})),
        ("git/trees", json.dumps({"sha": "new-tree"})),
        ("-X POST repos/Murianwind/private_hacs/git/commits", json.dumps({"sha": "c" * 40})),
    ]

    result = _run_step(tmp_path, "Create the version commit", routes, SHA=SHA, VERSION="3.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    tree = json.loads((tmp_path / "tree.json").read_text(encoding="utf-8"))
    assert tree == {
        "base_tree": "base-tree",
        "tree": [
            {"path": MANIFEST, "mode": "100644", "type": "blob", "content": manifest_text},
            {"path": "hacs.json", "mode": "100644", "type": "blob", "content": hacs_text},
        ],
    }
    assert _outputs(tmp_path) == {"sha": "c" * 40}


# ---------- 복구 PR 과 바뀐 내용 확인 ----------

CHANGES_STEP = "Stop if there are no new changes since the last release"


def _changes_since_tag(tmp_path, hacs_at_tag, hacs_now, files):
    """지난 릴리스(v3.0.9, 그 태그의 hacs.json 은 hacs_at_tag) 뒤 files 만 바뀌었고 지금 hacs.json 은 hacs_now 다.
    manifest.json 은 version 말고 같다."""
    (tmp_path / MANIFEST).parent.mkdir(parents=True)
    (tmp_path / MANIFEST).write_text(json.dumps({"domain": "private_hacs", "version": "3.1.0"}), encoding="utf-8")
    _write_hacs(tmp_path, hacs_now)
    routes = [
        (f"compare/v3.0.9...{SHA}", json.dumps({"files": [{"filename": name} for name in files]})),
        (f"contents/{MANIFEST}?ref=v3.0.9", json.dumps({"domain": "private_hacs", "version": "3.0.9"})),
        ("contents/hacs.json?ref=v3.0.9", json.dumps(hacs_at_tag)),
    ]
    return _run_step(tmp_path, CHANGES_STEP, routes, SHA=SHA, PREV_TAG="v3.0.9")


@pytest.mark.parametrize(
    "at_tag, now, files, stops",
    [
        # 복구 PR: 태그의 버전 커밋과 같은 값(manifest version, hacs.json homeassistant)을 main 에 넣었다
        ({**HACS, "homeassistant": "2026.12.0"}, {**HACS, "homeassistant": "2026.12.0"}, (MANIFEST, "hacs.json"), True),
        # main 옮기기만 실패: 바뀐 파일이 없고 main 의 hacs.json 에는 아직 값이 없다
        ({**HACS, "homeassistant": "2026.12.0"}, dict(HACS), (), True),
        # main 옮기기만 실패: main 의 값이 태그보다 낮다
        ({**HACS, "homeassistant": "2026.12.0"}, {**HACS, "homeassistant": "2026.11.0"}, (), True),
        # 최소 HA 만 손으로 지난 릴리스보다 올렸다(코드 변경 없이 낮은 HA 업데이트 막기)
        ({**HACS, "homeassistant": "2026.11.0"}, {**HACS, "homeassistant": "2026.12.0"}, ("hacs.json",), False),
        # 지난 릴리스엔 값이 없었는데 손으로 넣었다
        (dict(HACS), {**HACS, "homeassistant": "2026.12.0"}, ("hacs.json",), False),
        # homeassistant 말고 다른 값(name)도 바뀌었다
        ({**HACS, "homeassistant": "2026.12.0"}, {"name": "Marketplace", "homeassistant": "2026.12.0"},
         (MANIFEST, "hacs.json"), False),
    ],
    ids=["복구-PR", "main-이동만-실패-값없음", "main-이동만-실패-낮은값", "최소HA만-올림", "최소HA-처음-넣음", "다른-값-바뀜"],
)
def test_hacs_json_change_counts_only_when_meaningful(tmp_path, at_tag, now, files, stops):
    """Given 지난 릴리스 뒤 manifest.json·hacs.json 만 바뀌었거나 바뀐 파일이 없다
    When 바뀐 내용 확인 단계를 실행하면
    Then 복구 PR·main 옮기기 실패처럼 같은 내용이면 멈추고, 최소 HA 를 올렸거나 다른 값이 바뀌었으면 통과한다."""
    result = _changes_since_tag(tmp_path, at_tag, now, files)
    if stops:
        assert result.returncode != 0
        assert "바뀐 내용이 없습니다" in result.stdout
    else:
        assert result.returncode == 0, result.stdout + result.stderr


def test_main_move_failure_asks_to_update_hacs_json_too(tmp_path):
    """Given main 이 그 사이 바뀌어 빨리 감기가 안 된다
    When main 옮기기 단계를 실행하면
    Then 버전 PR 에서 hacs.json 의 homeassistant 도 함께 바꾸라고 알려 준다."""
    result = _run_step(tmp_path, "Move main to the version commit", [("git/refs/heads/main", "__fail__")],
                       TARGET="b" * 40, TAG="v3.1.0", MIN_HA="2026.12.0")
    assert result.returncode != 0
    assert "3.1.0" in result.stdout
    assert "hacs.json의 homeassistant도 2026.12.0(으)로 바꾸세요" in result.stdout
