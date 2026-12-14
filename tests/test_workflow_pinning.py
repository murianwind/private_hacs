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

import yaml

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
SHA_RE = re.compile(r"[0-9a-f]{40}")


def _uses(workflow: Path) -> list[str]:
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    return [
        step["uses"]
        for job in data["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step
    ]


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
        Then:  모두 버전 태그가 아닌 40자리 커밋 SHA로 고정돼 있다
        """
        unpinned = [
            f"{workflow.name}: {u}"
            for workflow in sorted(WORKFLOWS.glob("*.y*ml"))
            for u in _uses(workflow)
            if not u.startswith("./") and not SHA_RE.fullmatch(u.split("@", 1)[-1])
        ]

        assert unpinned == []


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
