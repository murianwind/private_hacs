"""Custom panel registration for Private HACS."""
from __future__ import annotations

import logging
import os
import time

from aiohttp import web
from homeassistant.components.frontend import async_remove_panel as frontend_remove_panel
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.core import HomeAssistant

from .const import PANEL_ICON, PANEL_TITLE, PANEL_URL
from .helpers import is_valid_component_id

_LOGGER = logging.getLogger(__name__)

_REGISTERED_HASS_IDS: set[int] = set()
# HA 라우터에서는 뷰를 제거할 수 없고 같은 경로를 두 번 등록하면 RuntimeError가 나므로,
# 패널을 제거했다가 다시 설정해도 아이콘 뷰는 hass당 한 번만 등록한다.
_ICON_VIEW_HASS_IDS: set[int] = set()

_PANEL_JS = r"""
if (!customElements.get('private-hacs-panel')) {
  customElements.define('private-hacs-panel', class extends HTMLElement {
    connectedCallback() {
      if (this._initialized) return;
      this._initialized = true;
      this.style.cssText = 'display:block;width:100%;height:100%;overflow:auto;';
      this._loadHTML();
    }
    set hass(hass) {
      this._hass = hass;
      if (!this._tokenSent && hass && hass.auth && hass.auth.data && hass.auth.data.access_token) {
        this._tokenSent = true;
        if (this._resolveToken) this._resolveToken(hass.auth.data.access_token);
      }
    }
    async _loadHTML() {
      try {
        const resp = await fetch('/private_hacs_panel/panel.html?t=' + Date.now());
        if (!resp.ok) throw new Error('panel.html fetch failed');
        const html = await resp.text();
        const self = this;
        window.__privateHacsGetToken = function() {
          return new Promise(function(resolve, reject) {
            if (self._hass && self._hass.auth && self._hass.auth.data && self._hass.auth.data.access_token) {
              resolve(self._hass.auth.data.access_token);
            } else {
              self._resolveToken = resolve;
              setTimeout(() => reject(new Error('timeout')), 5000);
            }
          });
        };
        const styleMatch = html.match(/<style>([\s\S]*?)<\/style>/);
        if (styleMatch) {
          const style = document.createElement('style');
          style.textContent = styleMatch[1];
          this.appendChild(style);
        }
        const bodyMatch = html.match(/<body[^>]*>([\s\S]*?)<\/body>/);
        if (bodyMatch) {
          const div = document.createElement('div');
          div.innerHTML = bodyMatch[1].replace(/<script[\s\S]*?<\/script>/gi, '');
          this.appendChild(div);
        }
        window.__privateHacsPanel = this;
        if (!window.__privateHacsScriptLoaded) {
          window.__privateHacsScriptLoaded = true;
          const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
          let m;
          while ((m = scriptRe.exec(html)) !== null) {
            const attrs = m[1];
            const content = m[2];
            const script = document.createElement('script');
            const srcMatch = attrs.match(/src=["']([^"']+)["']/);
            if (srcMatch) {
              script.src = srcMatch[1];
            } else {
              script.textContent = content;
            }
            document.head.appendChild(script);
          }
        } else {
          setTimeout(() => {
            if (typeof connectWS === 'function' && typeof loadData === 'function') {
              connectWS().then(() => loadData());
            }
          }, 150);
        }
      } catch(err) {
        const p = document.createElement('p');
        p.style.cssText = 'color:red;padding:24px';
        p.textContent = '로드 실패: ' + err.message;
        this.replaceChildren(p);
      }
    }
  });
}
"""

def _remove_legacy_marked_sync(js_dir: str) -> None:
    """이전 버전이 CDN에서 받아 둔(버전·무결성 미검증) marked.min.js를 지웁니다.

    marked는 이제 저장소에 포함된 고정 버전(marked.umd.js)만 사용합니다.
    """
    try:
        os.remove(os.path.join(js_dir, "marked.min.js"))
    except FileNotFoundError:
        pass
    except OSError as err:
        _LOGGER.warning("Private HACS: 이전 marked.min.js 삭제 실패: %s", err)


def _write_panel_js_sync(path: str) -> None:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            if f.read() == _PANEL_JS:
                return
    with open(path, "w", encoding="utf-8") as f:
        f.write(_PANEL_JS)


async def async_ensure_frontend_assets(hass: HomeAssistant) -> None:
    """
    frontend/js/panel.js를 생성/복구하고, 예전 런타임 다운로드 marked.min.js를 정리합니다.

    Private HACS가 자기 자신(component_id == DOMAIN)을 재설치하면
    download_and_install이 custom_components/private_hacs/ 전체를
    git 저장소 내용으로 덮어씁니다. 런타임 생성 파일(panel.js)은 git
    저장소에 포함되어 있지 않으므로 그 과정에서 함께 삭제됩니다.

    async_setup_panel()의 정적 경로/사이드바 패널 등록은 hass당 1회만
    해야 하지만(_REGISTERED_HASS_IDS로 가드), 이 파일 생성 자체는
    몇 번이든 다시 호출해도 안전하므로 별도 함수로 분리했다.
    services.py의 _do_install이 self-install 직후 이 함수를 호출해,
    HA 재시작 없이도 패널이 즉시 복구되도록 한다.
    """
    panel_dir = os.path.join(os.path.dirname(__file__), "frontend")
    js_dir = os.path.join(panel_dir, "js")
    await hass.async_add_executor_job(os.makedirs, js_dir, 0o777, True)

    await hass.async_add_executor_job(_remove_legacy_marked_sync, js_dir)

    await hass.async_add_executor_job(
        _write_panel_js_sync, os.path.join(js_dir, "panel.js")
    )


class PrivateHacsIconView(HomeAssistantView):
    """custom_components/{component_id}/brand/icon.png 만 제공하는 뷰.

    <img>와 엔티티 사진은 인증 헤더를 보낼 수 없어 인증 없이 열어 두되,
    예전처럼 custom_components 전체를 정적 경로로 노출하지 않고 URL을
    brand/icon.png로 고정한다. component_id는 안전한 문자만 허용하며,
    심볼릭 링크 등으로 custom_components 밖을 가리키는 파일은 제공하지 않는다.
    (custom_components/{id}를 외부 경로로 링크한 컴포넌트의 아이콘도 제공하지 않는다.
    이전 정적 경로도 follow_symlinks=False라 같은 경우를 제공하지 않았다.)

    뷰는 HA 라우터에서 제거할 수 없으므로 패널을 제거한 뒤에도 남아 있지만, 노출 범위는
    위 아이콘 한 파일뿐이다.
    """

    url = "/private_hacs_icons/{component_id}/brand/icon.png"
    name = "private_hacs:icon"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    def _resolve_icon(self, component_id: str) -> str | None:
        """제공해도 안전한 아이콘 경로를 돌려주거나 None을 돌려준다 (블로킹 I/O)."""
        if not is_valid_component_id(component_id):
            return None
        base = os.path.realpath(self._hass.config.path("custom_components"))
        path = os.path.realpath(
            os.path.join(base, component_id, "brand", "icon.png")
        )
        if os.path.commonpath([base, path]) != base or not os.path.isfile(path):
            return None
        return path

    async def get(self, request: web.Request, component_id: str) -> web.StreamResponse:
        path = await self._hass.async_add_executor_job(
            self._resolve_icon, component_id
        )
        if path is None:
            return web.Response(status=404)
        return web.FileResponse(path)


async def async_setup_panel(hass: HomeAssistant) -> None:
    hass_id = id(hass)
    if hass_id in _REGISTERED_HASS_IDS:
        return

    panel_dir = os.path.join(os.path.dirname(__file__), "frontend")
    js_dir = os.path.join(panel_dir, "js")

    await async_ensure_frontend_assets(hass)

    await hass.http.async_register_static_paths(
        [
            StaticPathConfig("/private_hacs_panel", panel_dir, False),
            StaticPathConfig("/private_hacs_panel/js", js_dir, False),
        ]
    )
    if hass_id not in _ICON_VIEW_HASS_IDS:
        hass.http.register_view(PrivateHacsIconView(hass))
        _ICON_VIEW_HASS_IDS.add(hass_id)

    await async_register_panel(
        hass,
        webcomponent_name="private-hacs-panel",
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        frontend_url_path=PANEL_URL,
        js_url=f"/private_hacs_panel/js/panel.js?t={int(time.time())}",
        require_admin=True,
    )

    _REGISTERED_HASS_IDS.add(hass_id)


async def async_remove_panel(hass: HomeAssistant) -> None:
    hass_id = id(hass)
    if hass_id not in _REGISTERED_HASS_IDS:
        return
    frontend_remove_panel(hass, PANEL_URL)
    _REGISTERED_HASS_IDS.discard(hass_id)
