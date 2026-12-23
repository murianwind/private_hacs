"""DataUpdateCoordinator for Private HACS."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_REPOS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    REPO_TYPE_INTEGRATION,
    REPO_TYPE_PLUGIN,
)
from .github import GitHubClient
from .ha_version import is_ha_compatible, parse_min_version
from .helpers import component_path, hold_mutation_lock, is_valid_component_id
from .store import RepositoryStore

_LOGGER = logging.getLogger(__name__)

# update_mode 값
UPDATE_MODE_RELEASE = "release"   # 릴리즈/태그 기준 (기본값)
UPDATE_MODE_COMMIT  = "commit"    # 브랜치 HEAD 커밋 기준

# store의 브랜치 기록 키: 디스크(custom_components/{id}/)의 파일이 다른 브랜치 것이라
# manifest.json 버전을 이 브랜치의 설치 버전으로 자동 감지하면 안 된다는 표시.
# 다른 브랜치를 설치하거나 추적 브랜치를 바꿀 때 붙이고, 이 브랜치를 설치하면 지운다.
SKIP_MANIFEST_DETECT = "skip_manifest_detect"


_V_PREFIX_RE = re.compile(r"^v(?=\d)")


def _strip_v(v: str) -> str:
    """버전 문자열에서 숫자 앞의 선행 'v' 하나를 제거하여 정규화합니다. (예: v1.0 → 1.0)

    str.lstrip('v')는 'vv1'이나 'version'처럼 버전이 아닌 값까지 변형하고
    'v'만 있는 값을 빈 문자열로 만들므로 쓰지 않는다.
    """
    return _V_PREFIX_RE.sub("", v, count=1) if v else v


def make_entry_key(component_id: str, branch: str) -> str:
    """Return the internal dict key for a (component_id, branch) pair."""
    return f"{component_id}@{branch}"


def min_ha_ref(latest: dict | None) -> str | None:
    """최소 HA 버전을 읽을 ref. 릴리즈·태그는 태그, 커밋 추적은 최신 커밋(브랜치 이름이 아니라)."""
    if not latest:
        return None
    if latest.get("type") == "branch":
        return latest.get("commit_sha")
    return latest.get("download_ref")


class PrivateHacsCoordinator(DataUpdateCoordinator):
    """Polls GitHub for the latest version of every registered repository."""

    def __init__(
        self,
        hass: HomeAssistant,
        repos: list[dict],
        github: GitHubClient,
        store: RepositoryStore,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=DEFAULT_SCAN_INTERVAL_HOURS),
        )
        self.repos = repos
        self.github = github
        self.store = store
        # entry_key → (repo, ref, 최소 HA 버전): 같은 저장소·ref의 hacs.json은 한 번만 읽는다
        self._min_ha_cache: dict[str, tuple[str, str, str | None]] = {}

    async def _async_update_data(self) -> dict[str, dict]:
        # 폴링도 store와 상태를 쓰므로 설치·삭제·저장소 변경과 같은 락 안에서 실행한다.
        # 그렇지 않으면 GitHub 응답을 기다리는 사이에 끝난 변경 결과를 오래된 값으로
        # 되돌릴 수 있다. 변경 작업이 락을 잡은 채 부른 갱신은 기다리지 않는다.
        async with hold_mutation_lock(self.hass):
            return await self._collect_states()

    async def _collect_states(self) -> dict[str, dict]:
        """등록된 모든 저장소의 상태를 계산합니다."""
        results: dict[str, dict] = {}

        # component_id별 설치 여부 / has_icon을 한 번만 확인
        installed_cache: dict[str, bool] = {}
        has_icon_cache: dict[str, bool] = {}

        for item in self.repos:
            state = await self._build_entry_state(item, installed_cache, has_icon_cache)
            results[state["entry_key"]] = state

        return results

    async def _build_entry_state(
        self,
        item: dict,
        installed_cache: dict[str, bool],
        has_icon_cache: dict[str, bool],
    ) -> dict:
        """저장소 한 건(component_id@branch)의 상태를 계산합니다."""
        repo: str = item["repo"]
        component_id: str = item["component_id"]
        branch: str = item.get("branch", "main")
        active: bool = item.get("active", True)
        repo_type: str = item.get("repo_type", REPO_TYPE_INTEGRATION)
        update_mode: str = item.get("update_mode", UPDATE_MODE_RELEASE)
        # 프론트엔드 카드(plugin)는 소스 브랜치에 빌드물이 없는 경우가
        # 많아 커밋 추적을 지원하지 않는다. 설정값이 잘못 저장되어
        # 있더라도(예: 과거 데이터, 수동 편집) 항상 release 모드로
        # 동작하도록 방어적으로 강제한다.
        if repo_type == REPO_TYPE_PLUGIN:
            update_mode = UPDATE_MODE_RELEASE
        entry_key = make_entry_key(component_id, branch)

        # 설치 여부: 캐시 활용
        if component_id not in installed_cache:
            installed_cache[component_id] = await self._check_installed(
                component_id, repo_type
            )
        is_installed = installed_cache[component_id]

        if component_id not in has_icon_cache:
            has_icon_cache[component_id] = await self._check_has_icon(
                component_id, repo_type
            )

        latest = await self._fetch_latest(repo, component_id, branch, update_mode, entry_key)

        installed_version, version_source = await self._resolve_installed_version(
            component_id, branch, active, repo_type
        )
        store_entry = self.store.get_branch(component_id, branch)
        installed_commit_sha = store_entry.get("installed_commit_sha")

        if version_source == "manifest" and installed_version:
            await self.store.async_set_branch(
                component_id, branch, {"installed_version": installed_version}
            )
            _LOGGER.debug(
                "Auto-detected %s@%s v%s from manifest.json — persisted to store",
                component_id, branch, installed_version,
            )
            version_source = "store"

        installed_version, installed_commit_sha, has_update = await self._confirm_installed_state(
            repo, component_id, branch, repo_type, is_installed,
            latest, installed_version, installed_commit_sha,
        )

        # latest가 branch 타입인데 update_mode가 release인 경우
        # → 릴리즈/태그가 없는 저장소 확인 — config entry에 commit으로 영구 저장
        # 프론트엔드 카드(plugin)는 커밋 추적을 지원하지 않으므로 이
        # 자동 전환 대상에서 제외한다 — 릴리즈가 없으면 그냥 설치 불가
        # 상태(latest.type == "branch")로 남겨두고 사용자가 릴리즈를
        # 만들 때까지 기다린다.
        if (
            repo_type == REPO_TYPE_INTEGRATION
            and latest
            and latest.get("type") == "branch"
            and update_mode == UPDATE_MODE_RELEASE
        ):
            _LOGGER.debug(
                "No release/tag for %s@%s — auto-switching update_mode to commit",
                component_id, branch,
            )
            update_mode = UPDATE_MODE_COMMIT
            self._switch_to_commit_mode(component_id, branch)

        # 최신 버전이 요구하는 HA보다 설치된 HA가 낮으면 업데이트를 띄우지 않는다(설치도 services가 거부).
        # 막힘은 기다리는 업데이트가 있거나 아직 설치하지 않은 경우만이다(최신이 이미 설치돼 있으면 막을 것이 없다).
        # 비활성 브랜치는 업데이트를 띄우지 않으므로 hacs.json을 읽지 않는다.
        min_ha_version = await self._fetch_min_ha_version(repo, entry_key, latest) if active else None
        ha_blocked = not is_ha_compatible(min_ha_version) and (has_update or not is_installed)
        if ha_blocked:
            has_update = False

        return {
            "entry_key": entry_key,
            "repo": repo,
            "name": item.get("name", repo),
            "component_id": component_id,
            "branch": branch,
            "active": active,
            "repo_type": repo_type,
            "update_mode": update_mode,
            "latest": latest,
            "installed_version": installed_version,
            "installed_commit_sha": installed_commit_sha,
            "is_installed": is_installed,
            "version_source": version_source,
            # 비활성 브랜치도 has_update는 계산 — 패널에서 표시 여부는 active로 판단
            "has_update": has_update if active else False,
            "has_icon": has_icon_cache[component_id],
            "min_ha_version": min_ha_version,
            "ha_blocked": ha_blocked,
        }

    async def _fetch_min_ha_version(
        self, repo: str, entry_key: str, latest: dict | None
    ) -> str | None:
        """latest가 가리키는 ref의 hacs.json 최소 HA 버전. 같은 저장소·ref는 다시 읽지 않습니다.

        읽지 못하면(일시 오류) 막지 않도록 None을 돌려주고 캐시하지 않아 다음 갱신에서 다시 읽습니다.
        """
        ref = min_ha_ref(latest)
        if ref is None:
            return None
        cached = self._min_ha_cache.get(entry_key)
        if cached is not None and cached[:2] == (repo, ref):
            return cached[2]
        try:
            raw = await self.github.get_min_ha_version(repo, ref)
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            _LOGGER.debug("%s@%s: hacs.json 최소 HA 버전 조회 실패 — 이번에는 막지 않음: %s", repo, ref, err)
            return None
        value = parse_min_version(raw)
        self._min_ha_cache[entry_key] = (repo, ref, value)
        return value

    async def _check_has_icon(self, component_id: str, repo_type: str) -> bool:
        """통합구성요소의 brand/icon.png 존재 여부.

        프론트엔드 카드(plugin)에는 해당 개념이 없으므로 디스크 조회를 생략한다.
        """
        if repo_type == REPO_TYPE_PLUGIN or not is_valid_component_id(component_id):
            return False
        icon_path = self.hass.config.path(
            "custom_components", component_id, "brand", "icon.png"
        )
        return await self.hass.async_add_executor_job(os.path.isfile, icon_path)

    async def _fetch_latest(
        self,
        repo: str,
        component_id: str,
        branch: str,
        update_mode: str,
        entry_key: str,
    ) -> dict | None:
        """latest 정보를 조회합니다. 일시적 실패 시 이전 폴링 값을 유지합니다."""
        try:
            latest = await self._lookup_latest(repo, component_id, branch, update_mode)
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            _LOGGER.warning("Failed to fetch version info for %s@%s: %s", repo, branch, err)
            latest = (self.data or {}).get(entry_key, {}).get("latest")

        # resolve_branch_latest/resolve_latest가 예외 없이 None을 반환한
        # 경우(예: GitHub 서버 일시 장애 503, "Unicorn!" 페이지 등)도
        # 예외 경로와 동일하게 취급한다. 그렇지 않으면 latest=None으로
        # 그대로 진행되어 이번 폴링에서만 "정보 없음"이 되고, 자칫
        # has_update가 잘못된 값(False)으로 계산될 위험이 있다.
        # 이전 폴링에서 얻은 값을 그대로 유지해 일시적 장애가 상태를
        # 잘못 덮어쓰지 않도록 한다.
        if latest is None:
            latest = (self.data or {}).get(entry_key, {}).get("latest")
            if latest is not None:
                _LOGGER.debug(
                    "%s@%s: latest 조회 실패(일시적) — 이전 값 유지: %s",
                    component_id, branch,
                    latest.get("commit_sha", latest.get("version")),
                )
        return latest

    async def _lookup_latest(
        self, repo: str, component_id: str, branch: str, update_mode: str
    ) -> dict | None:
        """update_mode에 따라 GitHub에서 latest를 조회합니다 (실패 시 예외 전파).

        - update_mode=release: release → tag → branch 순 (기존 동작)
        - update_mode=commit: branch HEAD만 조회

        commit 모드는 릴리즈를 아예 조회하지 않으므로, "이 저장소에
        릴리즈/태그가 있는지"는 패널 UI가 모드 전환 버튼을 보여줄지
        판단하는 데 별도로 필요하다. 릴리즈 유무는 한 번 확인되면
        사실상 바뀌지 않는 정보이므로(릴리즈가 생겼다가 전부
        사라지는 경우는 드묾) store에 캐시해두고, 캐시가 없을 때만
        (False일 때만) 가볍게 재확인한다 — 매 폴링 API 호출을 피한다.
        """
        if update_mode == UPDATE_MODE_COMMIT:
            latest = await self.github.resolve_branch_latest(repo, component_id, branch)
            if latest is not None:
                cached_has_release = self.store.get_branch(component_id, branch).get(
                    "has_release_or_tag", False
                )
                if not cached_has_release:
                    try:
                        cached_has_release = await self.github.has_any_release_or_tag(repo)
                    except Exception as err:
                        _LOGGER.debug("has_any_release_or_tag failed for %s: %s", repo, err)
                        cached_has_release = False
                    if cached_has_release:
                        await self.store.async_set_branch(
                            component_id, branch, {"has_release_or_tag": True}
                        )
                latest["has_release_or_tag"] = cached_has_release
            return latest

        latest = await self.github.resolve_latest(repo, component_id, branch)
        # release 모드에서 release/tag 타입이 나왔다면 릴리즈가
        # 있다는 게 이미 증명된 것이므로 캐시를 채워둔다
        # (나중에 commit 모드로 전환해도 재확인이 필요 없도록).
        if latest is not None and latest.get("type") in ("release", "tag"):
            await self.store.async_set_branch(
                component_id, branch, {"has_release_or_tag": True}
            )
        return latest

    async def _confirm_installed_state(
        self,
        repo: str,
        component_id: str,
        branch: str,
        repo_type: str,
        is_installed: bool,
        latest: dict | None,
        installed_version: str | None,
        installed_commit_sha: str | None,
    ) -> tuple[str | None, str | None, bool]:
        """설치된 SHA/버전을 확정하고 has_update를 계산합니다.

        반환: (installed_version, installed_commit_sha, has_update)

        verify_installed_sha는 custom_components/{component_id}/ 트리를
        전제로 하므로 통합구성요소(integration) 전용이다. 프론트엔드
        카드(plugin)는 애초에 커밋 추적을 쓰지 않으므로(latest.type이
        branch가 될 일이 없도록 release 모드로 강제됨) 검증을 건너뛴다.
        """
        is_branch_latest = bool(
            latest and latest.get("type") == "branch" and latest.get("commit_sha")
        )

        # 브랜치(커밋 추적) 타입이고 설치는 됐는데 installed_commit_sha가
        # store에 없는 경우: "현재 remote SHA = 설치된 SHA"로 추측해서
        # 덮어써버리면 실제 변경 사항을 영원히 놓치게 된다(과거 버그).
        #
        # 대신 파일 내용을 직접 비교해 검증을 시도한다(verify_installed_sha).
        # 로컬 파일과 원격 HEAD의 모든 blob SHA가 일치하면 — 즉 설치된
        # 파일이 정말로 HEAD와 동일하면 — 그때만 SHA를 안전하게 확정한다.
        # 검증에 실패하거나 다르면 "알 수 없음" 상태를 유지하고
        # has_update=True로 표시해 사용자가 재설치하도록 유도한다.
        sha_unknown_but_installed = bool(
            repo_type == REPO_TYPE_INTEGRATION
            and is_installed
            and installed_version
            and not installed_commit_sha
            and is_branch_latest
        )
        if sha_unknown_but_installed:
            confirmed = await self._confirm_head_sha(
                repo, component_id, branch, latest, installed_version, "verify_installed_sha"
            )
            if confirmed:
                installed_commit_sha, installed_version = confirmed
                sha_unknown_but_installed = False

        has_update = self._compute_has_update(latest, installed_version, installed_commit_sha)
        if sha_unknown_but_installed:
            has_update = True
            _LOGGER.debug(
                "%s@%s: installed_commit_sha unknown and could not be verified — "
                "flagging has_update so a reinstall can record the correct SHA",
                component_id, branch,
            )

        # 방법 A: SHA가 있는데 has_update=True로 나온 경우에도 verify 재시도.
        # HACS 등 외부 도구가 Private HACS store를 우회해 파일을 직접
        # 교체했을 수 있다 — store에 기록된 installed_commit_sha는 이전
        # 버전 그대로지만, 실제 디스크 파일은 이미 최신 HEAD와 동일할 수 있다.
        # 검증이 성공하면 store를 최신 SHA로 갱신하고 has_update를 False로
        # 전환한다. 검증 실패 시에는 has_update=True를 유지한다.
        if (
            repo_type == REPO_TYPE_INTEGRATION
            and has_update
            and not sha_unknown_but_installed
            and installed_commit_sha          # 기존 SHA가 있고
            and is_branch_latest
            and latest["commit_sha"] != installed_commit_sha
        ):
            confirmed = await self._confirm_head_sha(
                repo, component_id, branch, latest, installed_version,
                "verify_installed_sha (external-update check)",
            )
            if confirmed:
                installed_commit_sha, installed_version = confirmed
                has_update = False

        return installed_version, installed_commit_sha, has_update

    async def _confirm_head_sha(
        self,
        repo: str,
        component_id: str,
        branch: str,
        latest: dict,
        installed_version: str | None,
        reason: str,
    ) -> tuple[str, str | None] | None:
        """설치 파일이 원격 HEAD와 일치하는지 검증하고, 일치하면 store에 확정합니다.

        일치하면 (HEAD sha, 버전)을 반환한다. 버전은 원격 manifest 버전이 있으면 그
        값이고(SHA뿐 아니라 버전도 갱신해야 패널/알림에 이전 값이 남지 않는다),
        없으면 기존 installed_version이다. 불일치하거나 검증이 실패(예외 포함)하면
        store를 건드리지 않고 None을 반환한다.
        """
        head_sha = latest["commit_sha"]
        try:
            verified = await self.github.verify_installed_sha(
                self.hass, repo, component_id, head_sha
            )
        except Exception as err:
            _LOGGER.debug("%s failed for %s@%s: %s", reason, component_id, branch, err)
            return None
        if not verified:
            return None

        update_data: dict = {"installed_commit_sha": head_sha}
        new_manifest_version = latest.get("remote_manifest_version")
        if new_manifest_version:
            installed_version = new_manifest_version
            update_data["installed_version"] = installed_version
        await self.store.async_set_branch(component_id, branch, update_data)
        _LOGGER.debug(
            "Verified installed files match %s@%s HEAD (%s) — confirmed SHA %s (version: %s)",
            component_id, branch, reason, head_sha[:7], installed_version,
        )
        return head_sha, installed_version

    def _switch_to_commit_mode(self, component_id: str, branch: str) -> None:
        """릴리즈/태그가 없는 저장소를 commit 모드로 영구 전환합니다.

        repos 리스트와 config entry 모두 갱신한다 (재시작 후에도 유지).
        """
        for r in self.repos:
            if r["component_id"] == component_id and r.get("branch", "main") == branch:
                r["update_mode"] = UPDATE_MODE_COMMIT
                break
        entries = self.hass.config_entries.async_entries(DOMAIN)
        if entries:
            entry = entries[0]
            updated_repos = [
                {**r, "update_mode": UPDATE_MODE_COMMIT}
                if r["component_id"] == component_id and r.get("branch", "main") == branch
                else r
                for r in entry.data.get(CONF_REPOS, [])
            ]
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_REPOS: updated_repos}
            )

    # ------------------------------------------------------------------
    # Update detection
    # ------------------------------------------------------------------

    def _compute_has_update(
        self,
        latest: dict | None,
        installed_version: str | None,
        installed_commit_sha: str | None,
    ) -> bool:
        if not installed_version or latest is None:
            return False

        latest_type = latest.get("type")

        if latest_type in ("release", "tag"):
            return _strip_v(str(installed_version)) != _strip_v(str(latest.get("version", "")))

        if latest_type == "branch":
            # 커밋 추적 브랜치: SHA가 1순위 판단 기준.
            # 두 SHA 모두 있으면 그것만으로 판단을 끝낸다 — manifest 버전
            # 문자열이 무엇이든 SHA 비교가 우선한다.
            remote_commit_sha = latest.get("commit_sha")
            if remote_commit_sha and installed_commit_sha:
                return remote_commit_sha != installed_commit_sha

            # SHA로 판단할 수 없는 경우(설치 SHA를 모름)에만
            # manifest.json 버전 문자열을 보조 수단으로 사용
            remote_manifest_version = latest.get("remote_manifest_version")
            if remote_manifest_version:
                return remote_manifest_version != installed_version

        return False

    # ------------------------------------------------------------------
    # Installed version resolution (store → manifest on disk)
    # ------------------------------------------------------------------

    async def _resolve_installed_version(
        self,
        component_id: str,
        branch: str,
        active: bool = True,
        repo_type: str = REPO_TYPE_INTEGRATION,
    ) -> tuple[str | None, str]:
        stored = self.store.installed_version(component_id, branch)
        if stored:
            return stored, "store"

        # 비활성 브랜치는 manifest.json 자동 감지 차단
        # 디스크의 파일이 다른 브랜치 것일 수 있으므로 store 기록만 신뢰
        if not active:
            return None, "none"

        # custom_components/{component_id}/는 브랜치와 관계없이 하나다. 디스크
        # 파일이 이 브랜치 것인지 알 수 없으면 자동 감지하지 않는다.
        if not self._can_detect_from_disk(component_id, branch):
            return None, "none"

        # 프론트엔드 카드(plugin)는 manifest.json이 없다 — 설치 시 store에
        # 직접 기록한 릴리즈 태그만 신뢰한다(디스크 자동 감지 대상 아님).
        if repo_type == REPO_TYPE_PLUGIN:
            return None, "none"

        manifest_version = await self.hass.async_add_executor_job(
            self._read_manifest_version_sync, component_id
        )
        if manifest_version:
            return manifest_version, "manifest"

        return None, "none"

    def _can_detect_from_disk(self, component_id: str, branch: str) -> bool:
        """디스크의 manifest 버전을 이 브랜치의 설치 버전으로 볼 수 있는지.

        다음이면 디스크 파일이 이 브랜치 것인지 알 수 없어 감지하지 않는다.
        - 같은 component_id로 브랜치가 여럿 등록됨
        - 이 브랜치에 감지 금지 표시가 있음 (다른 브랜치를 설치했거나 추적 브랜치를 바꿈)
        - 다른 브랜치(등록 해제한 브랜치 포함)에 Private HACS 설치 기록이나 감지 금지
          표시가 남아 있음 (그 브랜치 파일이 디스크에 있을 수 있음)
        브랜치가 하나뿐이고 Private HACS 설치 기록이 없을 때(HACS 등 다른 도구로 설치한
        파일)만 감지한다. 설치 파일을 지우면(uninstall) 기록도 함께 지워진다.
        """
        if sum(1 for r in self.repos if r.get("component_id") == component_id) > 1:
            return False
        for other, record in self.store.get_component(component_id).items():
            if other == branch:
                if record.get(SKIP_MANIFEST_DETECT):
                    return False
            elif record.get("installed_version") or SKIP_MANIFEST_DETECT in record:
                return False
        return True

    def _read_manifest_version_sync(self, component_id: str) -> str | None:
        try:
            path = os.path.join(
                component_path(self.hass, "custom_components", component_id),
                "manifest.json",
            )
        except ValueError as err:
            _LOGGER.warning("manifest.json을 읽지 않습니다: %s", err)
            return None
        if not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            version = data.get("version")
            return str(version) if version else None
        except Exception as err:
            _LOGGER.debug("Could not read manifest.json for %s: %s", component_id, err)
            return None

    async def _check_installed(
        self, component_id: str, repo_type: str = REPO_TYPE_INTEGRATION
    ) -> bool:
        try:
            if repo_type == REPO_TYPE_PLUGIN:
                path = component_path(self.hass, "www", "community", component_id)
            else:
                path = component_path(self.hass, "custom_components", component_id)
        except ValueError as err:
            _LOGGER.warning("설치 여부를 확인하지 않습니다: %s", err)
            return False
        return await self.hass.async_add_executor_job(os.path.isdir, path)
