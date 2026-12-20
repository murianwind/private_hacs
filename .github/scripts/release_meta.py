"""릴리스 워크플로의 입력값을 확인하고 태그와 제목을 계산합니다.

.github/workflows/release.yml이 실행합니다. 입력은 환경 변수로 받습니다.
- RELEASE_VERSION: 릴리스할 버전 (예: 3.0.5, 앞의 v는 허용)
- RELEASE_SUMMARY: 제목에 붙일 한 줄 요약 (없으면 태그만)

버전이 MAJOR.MINOR.PATCH 형식이고 manifest.json의 version과 같을 때만
GITHUB_OUTPUT에 tag와 title을 씁니다. 그렇지 않으면 ::error:: 줄을 출력하고
1로 끝나 릴리스를 만들지 않습니다.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# \d는 전각 숫자 등 유니코드 숫자도 받으므로 ASCII 숫자만 쓴다.
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
MANIFEST = (
    Path(__file__).resolve().parents[2]
    / "custom_components" / "private_hacs" / "manifest.json"
)


class ReleaseInputError(ValueError):
    """릴리스 입력값이 올바르지 않음."""


def release_tag(version: str, manifest_path: Path = MANIFEST) -> str:
    """입력 버전을 확인하고 릴리스 태그(v버전)를 돌려줍니다."""
    normalized = version.strip().removeprefix("v")
    if not SEMVER.fullmatch(normalized):
        raise ReleaseInputError(
            f"버전 형식이 올바르지 않습니다: {version!r} (예: 3.0.5)"
        )
    manifest_version = _manifest_version(manifest_path)
    if manifest_version != normalized:
        raise ReleaseInputError(
            f"manifest.json의 version({manifest_version})과 입력한 버전({normalized})이 다릅니다. "
            "manifest.json의 버전을 먼저 올리고 main에 머지한 뒤 실행하세요."
        )
    return f"v{normalized}"


def _manifest_version(manifest_path: Path) -> str:
    """manifest.json의 version 문자열을 읽습니다."""
    try:
        version = json.loads(manifest_path.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError) as err:
        raise ReleaseInputError(f"manifest.json을 읽을 수 없습니다: {err}") from err
    if not isinstance(version, str):
        raise ReleaseInputError(f"manifest.json의 version이 문자열이 아닙니다: {version!r}")
    return version


def release_title(tag: str, summary: str) -> str:
    """기존 릴리스와 같은 "v버전 - 요약" 형식의 제목을 만듭니다."""
    if "\n" in summary or "\r" in summary:
        raise ReleaseInputError("릴리스 요약은 한 줄로 입력하세요.")
    summary = summary.strip()
    return f"{tag} - {summary}" if summary else tag


def main(manifest_path: Path = MANIFEST) -> int:
    output_path = os.environ.get("GITHUB_OUTPUT")
    try:
        if not output_path:
            raise ReleaseInputError("GITHUB_OUTPUT이 없습니다. GitHub Actions에서 실행하세요.")
        tag = release_tag(os.environ.get("RELEASE_VERSION", ""), manifest_path)
        title = release_title(tag, os.environ.get("RELEASE_SUMMARY", ""))
    except ReleaseInputError as err:
        print(f"::error::{err}")
        return 1
    with open(output_path, "a", encoding="utf-8") as out:
        out.write(f"tag={tag}\ntitle={title}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
