"""Constants for Private HACS."""

DOMAIN = "private_hacs"

# Storage
STORAGE_KEY = f"{DOMAIN}.repositories"
STORAGE_VERSION = 1

# Config entry keys
CONF_GITHUB_TOKEN = "github_token"
CONF_REPOS = "repositories"
# 옵션 폼의 "토큰 삭제" 선택지 (토큰 칸이 빈칸이면 기존 토큰을 유지하므로 따로 둔다)
CONF_REMOVE_TOKEN = "remove_token"

# Per-repo keys
CONF_REPO = "repo"               # "owner/repo-name"
CONF_NAME = "name"               # Friendly name
CONF_COMPONENT_ID = "component_id"   # snake_case domain
CONF_BRANCH = "branch"           # default branch override (optional)
CONF_REPO_TYPE = "repo_type"     # "integration" (기본값) 또는 "plugin"

# 저장소 유형
# - integration: custom_components/{component_id}/ 를 그대로 설치하는
#   기존 방식의 Home Assistant 파이썬 통합구성요소.
# - plugin: Lovelace 프론트엔드 카드. 소스 브랜치에는 빌드물이 없고
#   GitHub Release 자산(assets)의 .js 파일만 설치 가능하므로 커밋 추적을
#   지원하지 않는다 (release 모드 전용).
REPO_TYPE_INTEGRATION = "integration"
REPO_TYPE_PLUGIN = "plugin"
REPO_TYPES = [REPO_TYPE_INTEGRATION, REPO_TYPE_PLUGIN]

# 프론트엔드 카드(plugin)는 config/www/community/{component_id}/ 에 설치된다.
# HA가 config/www/ 를 자동으로 /local/ 에 매핑하므로 별도 static path 등록이
# 필요 없다 (github.py의 download_and_install_plugin/uninstall_plugin 참고).

# GitHub API
GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_RELEASE_LATEST = "https://api.github.com/repos/{}/releases/latest"
GITHUB_API_RELEASES = "https://api.github.com/repos/{}/releases"
GITHUB_API_TAGS = "https://api.github.com/repos/{}/tags"
GITHUB_API_REPO = "https://api.github.com/repos/{}"
GITHUB_ARCHIVE_ZIP = "https://api.github.com/repos/{}/zipball/{}"

# Install state values
INSTALL_STATE_NOT_INSTALLED = "not_installed"
INSTALL_STATE_INSTALLED = "installed"
INSTALL_STATE_PENDING_RESTART = "pending_restart"

# Polling
DEFAULT_SCAN_INTERVAL_HOURS = 6

# Panel
PANEL_URL = "private-hacs"
PANEL_TITLE = "Private HACS"
PANEL_ICON = "mdi:shield-lock"
