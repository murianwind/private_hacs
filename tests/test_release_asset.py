"""릴리스에 설치용 zip 을 첨부한다 — Given/When/Then(BDD)

마켓플레이스의 다운로드 수는 릴리스 첨부 파일의 내려받은 횟수다. release.yml 이 통합 폴더의 내용물을
zip 으로 묶어 릴리스를 만드는 명령으로 첨부하고, hacs.json 이 그 zip 으로 설치하게 한다.
실제 release.yml 단계를 가짜 gh 로 bash 에서 실행한다(test_release_min_ha.py 의 도구를 쓴다).
"""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

from test_release_min_ha import MANIFEST, ROOT, _release, _run_step, _step, _steps

COMPONENT = ROOT / "custom_components" / "private_hacs"
ASSET = "private_hacs.zip"
PACKAGE_STEP = "Build the install zip"
RELEASE_STEP = "Create GitHub Release"


def _workspace(tmp_path: Path) -> Path:
    """통합 폴더 전체와, zip 에 들어가면 안 되는 캐시 파일을 작업 공간에 둔다."""
    target = tmp_path / "custom_components" / "private_hacs"
    shutil.copytree(COMPONENT, target, ignore=shutil.ignore_patterns("__pycache__"))
    (target / "__pycache__").mkdir()
    (target / "__pycache__" / "update.cpython-314.pyc").write_bytes(b"cache")
    (target / "stray.pyc").write_bytes(b"cache")
    return tmp_path


def _package(work: Path) -> Path:
    result = _run_step(work, PACKAGE_STEP, [])
    assert result.returncode == 0, result.stdout + result.stderr
    return work / ASSET


def test_given_zip__when_release_created__then_zip_is_attached_in_the_same_command(tmp_path):
    work = _workspace(tmp_path)
    archive = _package(work)
    result = _run_step(
        work, RELEASE_STEP, [("release create", "")],
        TAG="v3.2.0", TITLE="v3.2.0", TARGET="b" * 40, NOTES="- fixed",
        GITHUB_STEP_SUMMARY=str(work / "summary"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    call = (work / "gh-calls.log").read_text(encoding="utf-8")
    assert call.startswith(f"release create v3.2.0 {archive} ")
    assert archive.is_file()


def test_given_component_with_caches__when_zipped__then_files_are_at_top_level_without_caches(tmp_path):
    with zipfile.ZipFile(_package(_workspace(tmp_path))) as archive:
        names = {name for name in archive.namelist() if not name.endswith("/")}
    expected = {
        path.relative_to(COMPONENT).as_posix()
        for path in COMPONENT.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    assert {"manifest.json", "__init__.py"} <= names
    assert names == expected


def test_given_bumped_manifest__when_zipped__then_zip_has_the_new_version(tmp_path):
    work = _workspace(tmp_path)
    manifest = json.loads((work / MANIFEST).read_text(encoding="utf-8")) | {"version": "9.9.9"}
    (work / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    with zipfile.ZipFile(_package(work)) as archive:
        assert json.loads(archive.read("manifest.json"))["version"] == "9.9.9"


def test_given_nothing_to_zip__when_packaged__then_fails_before_the_release(tmp_path):
    (tmp_path / "custom_components" / "private_hacs").mkdir(parents=True)
    assert _run_step(tmp_path, PACKAGE_STEP, []).returncode != 0
    names = [step.get("name") for step in _steps()]
    assert names.index("Create the version commit") < names.index(PACKAGE_STEP) < names.index(RELEASE_STEP)
    assert "if" not in _step(RELEASE_STEP) and "continue-on-error" not in _step(PACKAGE_STEP)


def test_given_hacs_json__when_read__then_installs_the_attached_zip_and_hides_default_branch():
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert _release()["env"]["ASSET"] == ASSET
    assert hacs["zip_release"] is True
    assert hacs["filename"] == ASSET
    assert hacs["hide_default_branch"] is True
