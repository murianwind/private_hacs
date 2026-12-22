"""표시 이름 Private Marketplace (사용자 결정 Q20) — Given/When/Then(BDD)

화면에 보이는 이름만 Private Marketplace로 바꾸고, 도메인(private_hacs)과 저장소 이름은
그대로 둔다. 도메인을 바꾸면 기존 설정·엔티티·서비스가 모두 끊기기 때문이다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.private_hacs.const import DOMAIN, PANEL_TITLE

ROOT = Path(__file__).parent.parent
PKG = ROOT / "custom_components" / "private_hacs"
NAME = "Private Marketplace"


def test_given_metadata__when_read__then_display_name_changed_domain_kept():
    """
    Given: manifest.json, hacs.json
    When:  이름과 도메인을 본다
    Then:  이름은 Private Marketplace, 도메인은 private_hacs 그대로
    """
    manifest = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert manifest["name"] == NAME and hacs["name"] == NAME
    assert manifest["domain"] == DOMAIN == "private_hacs"


def test_given_panel__when_read__then_sidebar_and_page_titles_use_new_name():
    """
    Given: 사이드바 패널 제목과 panel.html
    When:  제목을 본다
    Then:  사이드바·브라우저 탭·화면 제목이 Private Marketplace다
    """
    html = (PKG / "frontend" / "panel.html").read_text(encoding="utf-8")
    assert PANEL_TITLE == NAME
    assert f"<title>{NAME}</title>" in html
    assert f"<h1>{NAME}</h1>" in html


def test_given_user_facing_texts__when_scanned__then_old_name_not_shown():
    """
    Given: 사용자에게 보이는 문구 (설정 화면 번역, 서비스 설명, 알림·오류, 기기 이름, 패널 안내)
    When:  예전 이름 'Private HACS'를 찾는다
    Then:  화면에 보이는 곳에는 남아 있지 않다 (로그·주석은 대상 아님)
    """
    for name in ("strings.json", "translations/ko.json", "services.yaml"):
        assert "Private HACS" not in (PKG / name).read_text(encoding="utf-8"), name

    for name in ("__init__.py", "config_flow.py", "services.py", "update.py"):
        src = (PKG / name).read_text(encoding="utf-8")
        shown = re.findall(r'(?:title|name|HomeAssistantError\()\s*=?\s*f?"([^"]*Private HACS[^"]*)"', src)
        notification = re.findall(r'"([^"]*Private HACS[^"]*설정에서 제거[^"]*)"', src)
        assert shown == [] and notification == [], (name, shown, notification)

    html = (PKG / "frontend" / "panel.html").read_text(encoding="utf-8")
    assert "브랜치를 Private HACS에서 제거" not in html
