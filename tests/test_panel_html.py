"""panel.html 정적 검증 (표시 스타일 회귀 방지)."""
import re
from pathlib import Path

PANEL = (
    Path(__file__).parent.parent
    / "custom_components" / "private_hacs" / "frontend" / "panel.html"
)


class TestTypeLabelFont:
    """저장소 유형 라벨(통합구성요소/대시보드)은 본문 글꼴로 표시되어야 한다."""

    def setup_method(self):
        self.html = PANEL.read_text(encoding="utf-8")

    def test_given_panel__when_render_component_line__then_type_label_in_own_span(self):
        """
        Given: panel.html
        When:  컴포넌트 ID 줄(group-component-id)의 마크업을 본다
        Then:  유형 라벨은 monospace인 ID와 분리된 group-type-label span에 들어 있다
               (같은 monospace 영역 안에 두면 한글이 대체 글꼴로 보여 어색하다)
        """
        assert "'<span class=\"group-type-label\">' + repoTypeLabel + '</span" in self.html

    def test_given_panel__when_read_css__then_type_label_uses_body_font(self):
        """
        Given: panel.html
        When:  .group-type-label 스타일을 본다
        Then:  font-family가 inherit(본문 글꼴)이다
        """
        m = re.search(r"\.group-type-label\s*\{([^}]*)\}", self.html)
        assert m, ".group-type-label 스타일이 없다"
        assert "font-family: inherit" in m.group(1)
