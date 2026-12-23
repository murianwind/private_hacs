"""설치된 Home Assistant가 저장소의 최소 HA 버전(hacs.json homeassistant)을 만족하는지 판단합니다."""
from __future__ import annotations

import logging

from awesomeversion import AwesomeVersion, AwesomeVersionException, AwesomeVersionStrategy
from homeassistant.const import __version__ as HA_VERSION

_LOGGER = logging.getLogger(__name__)


def current_ha_version() -> str:
    """지금 실행 중인 Home Assistant 버전."""
    return HA_VERSION


def parse_min_version(raw: object) -> str | None:
    """hacs.json에서 읽은 값을 최소 버전으로 씁니다.

    HA 버전 형식(연.월[.패치], CalVer)이 아니면 None(제한 없음)입니다. "latest"·"dev" 같은 값도 받지 않습니다.
    """
    if raw is None:
        return None
    if isinstance(raw, str) and AwesomeVersion(raw).strategy == AwesomeVersionStrategy.CALVER:
        return raw
    _LOGGER.warning("hacs.json의 homeassistant 값이 버전 형식이 아니라 무시합니다: %r", raw)
    return None


def is_ha_compatible(min_version: str | None) -> bool:
    """설치된 HA가 min_version 이상이면 True. 값이 없거나 비교할 수 없으면 막지 않습니다(True)."""
    if min_version is None:
        return True
    try:
        return AwesomeVersion(HA_VERSION) >= AwesomeVersion(min_version)
    except AwesomeVersionException as err:
        _LOGGER.warning("HA 버전 %s와 최소 버전 %s를 비교하지 못해 막지 않습니다: %s", HA_VERSION, min_version, err)
        return True
