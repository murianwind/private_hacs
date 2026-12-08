"""panel.html 정적 검증 (표시 스타일 회귀 방지)."""
import re
from pathlib import Path

PANEL = (
    Path(__file__).parent.parent
    / "custom_components" / "private_hacs" / "frontend" / "panel.html"
)


def _rule(html: str, selector: str) -> str:
    """CSS 규칙 본문을 반환한다 (없으면 빈 문자열)."""
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", html)
    return m.group(1) if m else ""


class TestTypeLabelFont:
    """저장소 유형 라벨(통합구성요소/대시보드)은 monospace 영향을 받지 않아야 한다.

    monospace 글꼴에는 한글이 없어 대체 글꼴로 표시되므로, monospace는
    컴포넌트 ID만 감싸는 요소에 두고 라벨은 본문 글꼴을 쓴다.
    """

    def setup_method(self):
        self.html = PANEL.read_text(encoding="utf-8")

    def test_given_panel__when_read_component_line_css__then_container_has_no_monospace(self):
        """
        Given: panel.html
        When:  라벨을 포함하는 컨테이너(.group-component-id)의 스타일을 본다
        Then:  컨테이너에는 font-family가 지정되지 않는다 (라벨이 상속받지 않도록)
        """
        body = _rule(self.html, ".group-component-id")
        assert body, ".group-component-id 규칙이 없다"
        assert "font-family" not in body

    def test_given_panel__when_read_id_code_css__then_only_id_element_is_monospace(self):
        """
        Given: panel.html
        When:  컴포넌트 ID 요소(.group-component-code)의 스타일을 본다
        Then:  monospace는 이 요소에만 지정된다
        """
        assert "monospace" in _rule(self.html, ".group-component-code")

    def test_given_panel__when_render_component_line__then_label_is_outside_id_element(self):
        """
        Given: panel.html
        When:  컴포넌트 ID 줄의 마크업을 본다
        Then:  ID는 group-component-code 요소로 닫히고, 라벨은 그 바깥에 놓인다
        """
        assert re.search(
            r"group-component-code[^']*'\s*\+\s*esc\(componentId\)\s*\+\s*'</span>[^']*'\s*\+\s*repoTypeLabel",
            self.html,
        )
