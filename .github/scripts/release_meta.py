"""릴리스 워크플로의 새 버전을 정하고 manifest.json의 version을 바꿉니다.

.github/workflows/release.yml이 실행합니다. 입력은 환경 변수로 받습니다.
- RELEASE_BUMP: 올릴 단위 (patch, minor, major)
- RELEASE_TAGS: 게시된 릴리스(초안·시험판 제외)의 태그, 한 줄에 하나
- RELEASE_SUMMARY: 제목에 붙일 한 줄 요약 (없으면 태그만)

새 버전은 지난 릴리스(버전이 가장 높은 태그)와 manifest.json의 version 중
높은 쪽에서 고른 단위만큼 올립니다. 입력을 모두 확인한 뒤에만 manifest.json의
version 값을 바꾸고 GITHUB_OUTPUT에 version, tag, title, previous_tag를 씁니다.
입력이 올바르지 않으면 ::error:: 줄을 출력하고 1로 끝나며 아무것도 바꾸지 않습니다.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

# \d는 전각 숫자 등 유니코드 숫자도 받으므로 ASCII 숫자만 쓴다.
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
BUMPS = ("patch", "minor", "major")
MANIFEST = (
    Path(__file__).resolve().parents[2]
    / "custom_components" / "private_hacs" / "manifest.json"
)


class ReleaseInputError(ValueError):
    """릴리스 입력값이 올바르지 않음."""


def _parse(version: str) -> tuple[int, int, int] | None:
    match = SEMVER.fullmatch(version)
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def previous_tag(tags: Iterable[str]) -> str | None:
    """버전 형식(앞의 v 허용) 태그 중 버전이 가장 높은 태그를 돌려줍니다."""
    versioned = [
        (parsed, tag)
        for tag in (raw.strip() for raw in tags)
        if (parsed := _parse(tag.removeprefix("v"))) is not None
    ]
    return max(versioned)[1] if versioned else None


def next_version(manifest_version: str, previous: str | None, bump: str) -> str:
    """지난 릴리스와 manifest 버전 중 높은 쪽에서 bump만큼 올린 버전을 돌려줍니다."""
    if bump not in BUMPS:
        raise ReleaseInputError(f"올릴 단위는 patch, minor, major 중 하나여야 합니다: {bump!r}")
    current = _parse(manifest_version)
    if current is None:
        raise ReleaseInputError(
            f"manifest.json의 version 형식이 올바르지 않습니다: {manifest_version!r} (예: 3.0.5)"
        )
    released = _parse(previous.removeprefix("v")) if previous else None
    major, minor, patch = max(current, released) if released else current
    if bump == "major":
        major, minor, patch = major + 1, 0, 0
    elif bump == "minor":
        minor, patch = minor + 1, 0
    else:
        patch += 1
    return f"{major}.{minor}.{patch}"


def manifest_version(manifest_path: Path) -> str:
    """manifest.json의 version 문자열을 읽습니다."""
    try:
        version = json.loads(manifest_path.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError) as err:
        raise ReleaseInputError(f"manifest.json을 읽을 수 없습니다: {err}") from err
    if not isinstance(version, str):
        raise ReleaseInputError(f"manifest.json의 version이 문자열이 아닙니다: {version!r}")
    return version


def set_manifest_version(manifest_path: Path, version: str) -> str:
    """manifest.json의 version 값만 바꾸고(나머지 글자는 그대로) 이전 버전을 돌려줍니다."""
    old = manifest_version(manifest_path)
    text = manifest_path.read_text(encoding="utf-8")
    pattern = re.compile(r'("version"\s*:\s*")' + re.escape(old) + '"')
    updated, count = pattern.subn(lambda m: f'{m.group(1)}{version}"', text)
    if count != 1 or manifest_version_from_text(updated) != version:
        raise ReleaseInputError(f"manifest.json의 version을 {version}(으)로 바꾸지 못했습니다.")
    manifest_path.write_text(updated, encoding="utf-8")
    return old


def manifest_version_from_text(text: str) -> object:
    """manifest.json 내용 문자열에서 version 값을 읽습니다(바꾼 결과 확인용)."""
    return json.loads(text).get("version")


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
        previous = previous_tag(os.environ.get("RELEASE_TAGS", "").splitlines())
        version = next_version(
            manifest_version(manifest_path), previous, os.environ.get("RELEASE_BUMP", "")
        )
        tag = f"v{version}"
        title = release_title(tag, os.environ.get("RELEASE_SUMMARY", ""))
        set_manifest_version(manifest_path, version)
    except ReleaseInputError as err:
        print(f"::error::{err}")
        return 1
    with open(output_path, "a", encoding="utf-8") as out:
        out.write(f"version={version}\ntag={tag}\ntitle={title}\nprevious_tag={previous or ''}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
