"""
tests/test_workflow_pinning.py
워크플로 외부 액션 고정 테스트 (이슈 #49) — Given/When/Then(BDD) 형식

hacs/action을 움직이는 브랜치(@main)로 참조하면 검증 규칙이 예고 없이 바뀌고,
외부 액션의 변경이 그대로 실행된다. 버전 태그(@v4 등)도 옮겨질 수 있으므로
모든 외부 액션을 커밋 SHA로 고정하고 Dependabot으로 갱신한다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
SHA_RE = re.compile(r"[0-9a-f]{40}")
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")


def _uses(workflow: Path) -> list[str]:
    """워크플로의 uses 참조를 모은다 (job 수준 재사용 워크플로와 step 액션)."""
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    refs: list[str] = []
    for job in data["jobs"].values():
        if "uses" in job:
            refs.append(job["uses"])
        refs.extend(step["uses"] for step in job.get("steps", []) if "uses" in step)
    return refs


def _is_pinned(ref: str) -> bool:
    """참조가 바뀌지 않는 값으로 고정됐는지 본다.

    저장소 안 액션(./)은 대상이 아니다. docker 이미지는 다이제스트로,
    그 밖의 액션과 재사용 워크플로는 40자리 커밋 SHA로 고정해야 한다.
    """
    if ref.startswith("./"):
        return True
    if ref.startswith("docker://"):
        return bool(DIGEST_RE.search(ref))
    return bool(SHA_RE.fullmatch(ref.rpartition("@")[2]))


class TestHacsActionPinned:

    def test_given_all_workflows__when_read_hacs_action__then_pinned_to_commit_sha(self):
        """
        Given: 저장소의 모든 워크플로
        When:  hacs/action 참조를 모두 읽는다
        Then:  어느 파일에서든 브랜치가 아닌 40자리 커밋 SHA로 고정돼 있다
        """
        refs = [
            u.split("@", 1)[1]
            for workflow in sorted(WORKFLOWS.glob("*.y*ml"))
            for u in _uses(workflow)
            if u.startswith("hacs/action@")
        ]

        assert refs, "hacs/action 단계가 없다"
        assert all(SHA_RE.fullmatch(ref) for ref in refs), refs


class TestAllActionsPinned:

    def test_given_all_workflows__when_read_external_actions__then_pinned_to_commit_sha(self):
        """
        Given: 저장소의 모든 워크플로
        When:  외부 액션 참조를 모두 읽는다 (저장소 안의 ./ 액션은 제외)
        Then:  모두 버전 태그가 아닌 커밋 SHA(docker는 다이제스트)로 고정돼 있다
        """
        unpinned = [
            f"{workflow.name}: {u}"
            for workflow in sorted(WORKFLOWS.glob("*.y*ml"))
            for u in _uses(workflow)
            if not _is_pinned(u)
        ]

        assert unpinned == []


class TestPinCheckLogic:
    """고정 검사 로직 자체가 미고정 참조를 놓치지 않는지 확인한다."""

    @pytest.mark.parametrize(
        ("ref", "pinned"),
        [
            ("foo/bar@v1", False),
            ("foo/bar@main", False),
            ("foo/bar@" + "a" * 40, True),
            ("./.github/actions/local", True),
            ("docker://alpine:3.20", False),
            ("docker://alpine@sha256:" + "b" * 64, True),
        ],
    )
    def test_given_reference__when_check_pinned__then_only_sha_pins_pass(self, ref, pinned):
        """
        Given: 워크플로의 uses 참조 하나
        When:  고정 여부를 검사한다
        Then:  커밋 SHA(액션)나 다이제스트(docker)로 고정된 것과 저장소 안 액션만 통과한다
        """
        assert _is_pinned(ref) is pinned

    def test_given_job_level_reusable_workflow__when_collect_uses__then_included(self, tmp_path):
        """
        Given: job 수준에서 재사용 워크플로를 부르는 워크플로
        When:  uses 참조를 모은다
        Then:  step의 액션과 함께 job 수준 참조도 모인다
        """
        workflow = tmp_path / "ci.yml"
        workflow.write_text(
            "on: push\n"
            "jobs:\n"
            "  call:\n"
            "    uses: foo/shared/.github/workflows/ci.yml@v1\n"
            "  build:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: foo/bar@v2\n",
            encoding="utf-8",
        )

        assert sorted(_uses(workflow)) == [
            "foo/bar@v2",
            "foo/shared/.github/workflows/ci.yml@v1",
        ]


class TestDependabot:

    def test_given_repo__when_read_dependabot_config__then_github_actions_updated(self):
        """
        Given: 저장소
        When:  .github/dependabot.yml을 읽는다
        Then:  루트 디렉터리의 github-actions 생태계를 주기적으로 갱신한다
        """
        config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))

        assert config["version"] == 2
        actions = [u for u in config["updates"] if u["package-ecosystem"] == "github-actions"]
        assert len(actions) == 1
        assert actions[0]["directory"] == "/"
        assert actions[0]["schedule"]["interval"] in {"daily", "weekly", "monthly"}

    def test_given_repo__when_read_dependabot_config__then_pinned_test_requirements_updated(self):
        """
        Given: 저장소
        When:  .github/dependabot.yml의 pip 항목을 읽는다
        Then:  루트의 requirements-test.txt 고정 버전을 주기적으로 갱신하고,
               늘 최신을 받는 HA 테스트 도구는 추가 묶음 표기([bluetooth])까지 맞는 이름으로 뺀다
        """
        config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))

        pip = [u for u in config["updates"] if u["package-ecosystem"] == "pip"]
        assert len(pip) == 1
        assert pip[0]["directory"] == "/"
        assert pip[0]["schedule"]["interval"] in {"daily", "weekly", "monthly"}
        assert {"dependency-name": "pytest-homeassistant*"} in pip[0].get("ignore", [])
