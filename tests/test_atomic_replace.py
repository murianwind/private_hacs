"""
설치 시 임시 디렉터리 복사 후 교체 테스트 — Given/When/Then(BDD)

예전에는 기존 디렉터리를 먼저 rmtree한 뒤 복사/쓰기를 해서, 도중에 디스크 부족이나
권한 오류가 나면 동작하던 통합구성요소/카드가 지워진 채로 남았다.
"""
from __future__ import annotations

import io
import os
import tempfile
import time
import zipfile
from unittest.mock import patch

import pytest

from custom_components.private_hacs.github import GitHubClient


def _zip_with_component(component_id: str, files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(f"repo-main/custom_components/{component_id}/{name}", content)
    return buf.getvalue()


def _make_existing(dest_dir: str, files: dict[str, str]) -> None:
    os.makedirs(dest_dir)
    for name, content in files.items():
        with open(os.path.join(dest_dir, name), "w") as f:
            f.write(content)


def _read(path: str) -> str:
    with open(path) as f:
        return f.read()


@pytest.fixture
def base():
    with tempfile.TemporaryDirectory() as d:
        yield d


class TestWritePluginFiles:
    def test_given_existing_install__when_write_succeeds__then_replaced_without_leftovers(self, base):
        """
        Given: 기존 설치본(old.js)
        When:  새 파일(new.js)로 _write_plugin_files 성공
        Then:  new.js만 남고(old.js 제거), 부모 디렉터리에 스테이징/백업 잔여물이 없다
        """
        parent = os.path.join(base, "community")
        dest = os.path.join(parent, "card")
        _make_existing(dest, {"old.js": "old"})

        GitHubClient._write_plugin_files([("new.js", b"new")], dest)

        assert sorted(os.listdir(dest)) == ["new.js"]
        assert os.listdir(parent) == ["card"]

    def test_given_existing_install__when_write_fails_midway__then_old_install_kept(self, base):
        """
        Given: 기존 설치본(old.js)
        When:  두 번째 파일을 쓰는 중 OSError(디스크 부족 등)
        Then:  예외가 전파되고, 기존 설치본은 그대로이며 잔여물도 없다
        """
        parent = os.path.join(base, "community")
        dest = os.path.join(parent, "card")
        _make_existing(dest, {"old.js": "old"})

        real_open = open
        calls = {"n": 0}

        def flaky_open(path, mode="r", *a, **kw):
            if "w" in mode and str(path).endswith("b.js"):
                calls["n"] += 1
                raise OSError("No space left on device")
            return real_open(path, mode, *a, **kw)

        with patch("builtins.open", flaky_open):
            with pytest.raises(OSError):
                GitHubClient._write_plugin_files([("a.js", b"1"), ("b.js", b"2")], dest)

        assert calls["n"] == 1
        assert _read(os.path.join(dest, "old.js")) == "old"
        assert sorted(os.listdir(dest)) == ["old.js"]
        assert os.listdir(parent) == ["card"]

    def test_given_no_existing_install__when_write__then_created(self, base):
        """
        Given: 설치본이 없고 부모 디렉터리도 없음
        When:  _write_plugin_files
        Then:  디렉터리가 만들어지고 잔여물이 없다
        """
        parent = os.path.join(base, "www", "community")
        dest = os.path.join(parent, "card")

        GitHubClient._write_plugin_files([("a.js", b"1")], dest)

        assert sorted(os.listdir(dest)) == ["a.js"]
        assert os.listdir(parent) == ["card"]


class TestExtractComponent:
    def test_given_existing_install__when_extract_succeeds__then_replaced_without_leftovers(self, base):
        """
        Given: 기존 통합구성요소(old.py)
        When:  새 zip으로 _extract_component 성공
        Then:  새 파일만 남고 부모에 잔여물이 없다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        content = _zip_with_component("x", {"__init__.py": b"new", "sub/a.py": b"a"})

        GitHubClient._extract_component(content, "x", dest)

        assert sorted(os.listdir(dest)) == ["__init__.py", "sub"]
        assert os.listdir(parent) == ["x"]

    def test_given_existing_install__when_copy_fails__then_old_install_kept(self, base):
        """
        Given: 기존 통합구성요소(old.py)
        When:  복사 중 OSError(디스크 부족 등)
        Then:  예외가 전파되고, 기존 설치본은 그대로이며 잔여물도 없다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        content = _zip_with_component("x", {"__init__.py": b"new"})

        with patch("shutil.copytree", side_effect=OSError("No space left on device")):
            with pytest.raises(OSError):
                GitHubClient._extract_component(content, "x", dest)

        assert _read(os.path.join(dest, "old.py")) == "old"
        assert os.listdir(parent) == ["x"]

    def test_given_component_missing_in_archive__when_extract__then_old_install_kept(self, base):
        """
        Given: 기존 설치본, 그리고 archive에 해당 component가 없음
        When:  _extract_component
        Then:  RuntimeError, 기존 설치본은 그대로
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        content = _zip_with_component("other", {"__init__.py": b"new"})

        with pytest.raises(RuntimeError):
            GitHubClient._extract_component(content, "x", dest)

        assert _read(os.path.join(dest, "old.py")) == "old"


class TestReplaceDir:
    def test_given_final_rename_fails__when_replace__then_backup_restored(self, base):
        """
        Given: 기존 설치본, 스테이징 준비 완료
        When:  스테이징 → dest 이름 변경에서 OSError
        Then:  백업이 dest로 복구되고 스테이징/백업 잔여물이 없다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        real_rename = os.rename
        failed = {"done": False}

        def failing_rename(src, dst, *a, **kw):
            # 스테이징 → dest 교체만 한 번 실패시킨다 (백업 복구 호출은 통과)
            if dst == dest and not failed["done"]:
                failed["done"] = True
                raise OSError("rename failed")
            return real_rename(src, dst, *a, **kw)

        def populate(staging):
            with open(os.path.join(staging, "new.py"), "w") as f:
                f.write("new")

        with patch("os.rename", failing_rename):
            with pytest.raises(OSError):
                GitHubClient._replace_dir(dest, populate)

        assert _read(os.path.join(dest, "old.py")) == "old"
        assert os.listdir(parent) == ["x"]

    def test_given_stale_staging_dirs__when_replace__then_cleaned_up(self, base):
        """
        Given: 이전 설치가 비정상 종료되어 남은 스테이징/백업 디렉터리
        When:  _replace_dir
        Then:  같은 이름 규칙의 잔여물이 정리된다 (다른 이름의 디렉터리는 건드리지 않는다)
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        long_ago = time.time() - 2 * 3600
        stale_backup = f".x.old-{int(long_ago)}-abc"
        for name in (".x.new-stale", stale_backup, ".y.new-other"):
            os.makedirs(os.path.join(parent, name))
            os.utime(os.path.join(parent, name), (long_ago, long_ago))

        GitHubClient._replace_dir(dest, lambda staging: None)

        assert sorted(os.listdir(parent)) == [".y.new-other", "x"]

    def test_given_recent_staging_dir__when_replace__then_left_alone(self, base):
        """
        Given: 방금 만들어진 같은 이름 규칙의 스테이징 디렉터리 (다른 설치가 진행 중일 수 있음)
        When:  _replace_dir
        Then:  지우지 않는다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        os.makedirs(os.path.join(parent, ".x.new-inflight"))

        GitHubClient._replace_dir(dest, lambda staging: None)

        assert sorted(os.listdir(parent)) == [".x.new-inflight", "x"]

    def test_given_replace__when_done__then_dest_dir_is_traversable_by_others(self, base):
        """
        Given: 신규 설치
        When:  _replace_dir
        Then:  dest_dir 권한이 mkdtemp 기본(0700)이 아니라 일반 디렉터리(0755)다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")

        GitHubClient._replace_dir(dest, lambda staging: None)

        assert (os.stat(dest).st_mode & 0o777) == 0o755

    def test_given_staging_dir_name__when_created__then_not_discoverable_as_module(self, base):
        """
        Given: 교체 도중의 스테이징 디렉터리
        When:  populate 안에서 부모 디렉터리를 pkgutil로 스캔 (HA의 통합구성요소 탐색 방식)
        Then:  스테이징/백업 디렉터리는 모듈 후보로 나타나지 않는다 (이름에 '.' 포함)
        """
        import pkgutil

        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"__init__.py": "old"})
        seen = {}

        def populate(staging):
            with open(os.path.join(staging, "__init__.py"), "w") as f:
                f.write("new")
            seen["names"] = sorted(m.name for m in pkgutil.iter_modules([parent]))

        GitHubClient._replace_dir(dest, populate)

        assert seen["names"] == ["x"]

    def test_given_populate_raises__when_replace__then_staging_removed_and_old_kept(self, base):
        """
        Given: 기존 설치본
        When:  populate가 예외
        Then:  기존 설치본 유지, 스테이징 제거
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})

        def populate(staging):
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            GitHubClient._replace_dir(dest, populate)

        assert _read(os.path.join(dest, "old.py")) == "old"
        assert os.listdir(parent) == ["x"]


class TestReviewFollowUps:
    def test_given_old_install_renamed_to_backup__when_other_cleanup_runs__then_backup_kept(self, base):
        """
        Given: 30일 전에 만든 설치본 (rename은 mtime을 바꾸지 않는다)
        When:  dest → 백업 이동 직후 다른 설치의 정리 루프가 실행됨 (동시 설치)
        Then:  진행 중인 백업은 지워지지 않는다 (롤백 대상 보존)
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        month_ago = time.time() - 30 * 86400
        os.utime(dest, (month_ago, month_ago))
        real_rename = os.rename
        seen = {}

        def rename_then_cleanup(src, dst, *a, **kw):
            real_rename(src, dst, *a, **kw)
            if src == dest:  # 방금 백업이 만들어졌다 → 다른 설치가 정리 실행
                GitHubClient._cleanup_stale(parent, "x")
                seen["backup_exists"] = any(
                    n.startswith(".x.old-") for n in os.listdir(parent)
                )

        with patch("os.rename", rename_then_cleanup):
            GitHubClient._replace_dir(dest, lambda staging: None)

        assert seen["backup_exists"] is True

    def test_given_dest_missing_and_old_backup__when_cleanup__then_backup_kept(self, base):
        """
        Given: dest가 없고 오래된 백업만 남음 (백업 후 프로세스가 죽은 상태)
        When:  정리 루프
        Then:  유일한 복구본인 백업을 지우지 않는다
        """
        parent = os.path.join(base, "custom_components")
        os.makedirs(parent)
        backup = os.path.join(parent, f".x.old-{int(time.time() - 7200)}-abc")
        os.makedirs(backup)

        GitHubClient._cleanup_stale(parent, "x")

        assert os.path.isdir(backup)

    def test_given_stale_entry_vanishes_during_cleanup__when_replace__then_install_succeeds(self, base):
        """
        Given: listdir 이후 정리 대상이 사라짐 (다른 설치가 지움)
        When:  _replace_dir
        Then:  FileNotFoundError 없이 설치가 완료된다 (정리는 best-effort)
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        os.makedirs(os.path.join(parent, ".x.new-gone"))

        def vanished(path):
            raise FileNotFoundError(path)

        with patch("os.path.getmtime", vanished):
            GitHubClient._replace_dir(dest, lambda staging: None)

        assert os.path.isdir(dest)
        assert os.path.isdir(os.path.join(parent, ".x.new-gone"))  # 건너뛰었을 뿐 설치는 성공

    def test_given_interrupt_during_final_rename__when_replace__then_backup_restored(self, base):
        """
        Given: 기존 설치본
        When:  스테이징 → dest 이동 중 KeyboardInterrupt/CancelledError(BaseException)
        Then:  백업이 dest로 복구된다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        real_rename = os.rename
        failed = {"done": False}

        def interrupted(src, dst, *a, **kw):
            if dst == dest and not failed["done"]:
                failed["done"] = True
                raise KeyboardInterrupt()
            return real_rename(src, dst, *a, **kw)

        with patch("os.rename", interrupted):
            with pytest.raises(KeyboardInterrupt):
                GitHubClient._replace_dir(dest, lambda staging: None)

        assert _read(os.path.join(dest, "old.py")) == "old"
        assert os.listdir(parent) == ["x"]

    def test_given_backup_rename_fails__when_replace__then_old_kept_and_staging_removed(self, base):
        """
        Given: 기존 설치본
        When:  dest → 백업 이름 변경이 실패
        Then:  예외가 전파되고 기존본 유지, 스테이징 제거
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        real_rename = os.rename

        def failing(src, dst, *a, **kw):
            if src == dest:
                raise OSError("busy")
            return real_rename(src, dst, *a, **kw)

        with patch("os.rename", failing):
            with pytest.raises(OSError):
                GitHubClient._replace_dir(dest, lambda staging: None)

        assert _read(os.path.join(dest, "old.py")) == "old"
        assert os.listdir(parent) == ["x"]

    def test_given_restore_rename_also_fails__when_replace__then_backup_kept_and_logged(self, base, caplog):
        """
        Given: 기존 설치본
        When:  최종 rename과 백업 복구 rename이 모두 실패
        Then:  예외가 전파되고, 백업은 보존되며 스테이징은 제거되고, 백업 위치가 로그에 남는다
        """
        import logging

        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        _make_existing(dest, {"old.py": "old"})
        real_rename = os.rename

        def failing(src, dst, *a, **kw):
            if dst == dest:  # 최종 교체와 복구 모두 실패
                raise OSError("rename failed")
            return real_rename(src, dst, *a, **kw)

        with caplog.at_level(logging.ERROR):
            with patch("os.rename", failing):
                with pytest.raises(OSError):
                    GitHubClient._replace_dir(dest, lambda staging: None)

        remaining = os.listdir(parent)
        backups = [n for n in remaining if n.startswith(".x.old-")]
        assert len(backups) == 1 and len(remaining) == 1  # 백업만 남고 스테이징은 제거
        assert backups[0] in caplog.text  # 복구 실패한 백업 위치가 로그에 있다

    def test_given_dest_missing_and_old_backup__when_install__then_succeeds_and_next_cleans(self, base):
        """
        Given: dest가 없고 1시간 넘은 백업만 있음
        When:  새로 설치 → 이어서 한 번 더 설치
        Then:  첫 설치는 성공하고 백업은 보존, 다음 설치에서 정리된다
        """
        parent = os.path.join(base, "custom_components")
        dest = os.path.join(parent, "x")
        os.makedirs(parent)
        backup = os.path.join(parent, f".x.old-{int(time.time() - 7200)}-abc")
        os.makedirs(backup)

        GitHubClient._replace_dir(dest, lambda staging: None)
        assert sorted(os.listdir(parent)) == [os.path.basename(backup), "x"]

        GitHubClient._replace_dir(dest, lambda staging: None)
        assert os.listdir(parent) == ["x"]
