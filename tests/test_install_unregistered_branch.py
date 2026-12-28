"""설치 때 등록 해제한 브랜치의 설치 기록 초기화 (점검 이슈 #103) — Given/When/Then(BDD)

custom_components/{component_id}/ 는 하나뿐이므로, 한 브랜치를 설치하면 store에 남아 있는
다른 브랜치의 설치 기록(등록 해제한 브랜치 포함)은 더 이상 디스크와 맞지 않는다.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from conftest import make_hass_for_services, make_repo_item, make_store
from custom_components.private_hacs import services
from custom_components.private_hacs.coordinator import SKIP_MANIFEST_DETECT, make_entry_key
from test_coordinator import _release_latest

_CID = "my_comp"


async def test_given_unregistered_branch_record__when_other_branch_installed__then_record_reset():
    """
    Given: main을 설치한 뒤 등록 해제했고(기록은 store에 남음), dev만 등록돼 있음
    When:  dev를 설치한다
    Then:  main의 설치 기록이 비워지고 디스크 감지 금지 표시가 남는다
           (main을 다시 등록해도 '설치됨'으로 보이지 않는다)
    """
    repos = [make_repo_item(repo="owner/my_comp", component_id=_CID, branch="dev")]
    store = make_store({(_CID, "main"): {"installed_version": "v2.0.0"}})
    coord = MagicMock()
    data = {make_entry_key(_CID, "dev"): {"repo": "owner/my_comp", "component_id": _CID,
                                          "active": True, "repo_type": "integration",
                                          "latest": _release_latest("v1.0.0")}}
    hass, _, _, _ = make_hass_for_services(repos, store, AsyncMock(), coord, data)

    await services._do_install(hass, _CID, "dev")

    main_writes = [c.args[2] for c in store.async_set_branch.await_args_list if c.args[1] == "main"]
    assert main_writes == [{"installed_version": None, "installed_commit_sha": None,
                            SKIP_MANIFEST_DETECT: True}]
