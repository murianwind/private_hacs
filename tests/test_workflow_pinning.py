"""
tests/test_workflow_pinning.py
워크플로 외부 액션 고정 테스트 (이슈 #49) — Given/When/Then(BDD) 형식

hacs/action을 움직이는 브랜치(@main)로 참조하면 검증 규칙이 예고 없이 바뀌고,
외부 액션의 변경이 그대로 실행된다. 커밋 SHA로 고정하고 Dependabot으로 갱신한다.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
HACS_WORKFLOW = ROOT / ".github" / "workflows" / "hacs.yml"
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

    def test_given_hacs_workflow__when_read_hacs_action__then_pinned_to_commit_sha(self):
        """
        Given: HACS 검증 워크플로
        When:  hacs/action 참조를 읽는다
        Then:  브랜치가 아닌 40자리 커밋 SHA로 고정돼 있다
        """
        refs = [u.split("@", 1)[1] for u in _uses(HACS_WORKFLOW) if u.startswith("hacs/action@")]

        assert refs, "hacs/action 단계가 없다"
        assert all(SHA_RE.fullmatch(ref) for ref in refs), refs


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
