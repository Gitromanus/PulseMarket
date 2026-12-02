"""Обёртка над запущенной сессией браузера."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import win_window
from .profiles import Profile
from .proxies import Proxy


@dataclass
class BrowserSession:
    kind: str
    context: Any
    page: Any
    profile: Profile
    proxy: Proxy | None = None
    pid: int | None = None
    hwnd: int | None = None
    external: bool = False
    visible: bool = True
    closing: bool = False
    fingerprint: str = ""
    # Структурированные поля отпечатка от провайдера (экран/ядра/GPU): для
    # vanilla и Camoufox известны из настроек, для внешних движков — из пробы.
    fingerprint_data: dict[str, Any] = field(default_factory=dict)
    # id профиля во внешнем движке (AdsPower user_id) — нужен для остановки.
    external_id: str = ""
    # CDP-адрес внешнего браузера: по порту находим его процесс и окно.
    cdp_endpoint: str = ""
    _pids: list[int] = field(default_factory=list)

    def refresh_window(self) -> int | None:
        """HWND ищем один раз: после SW_HIDE окно существует, но уже не видимо.

        Если переискать «по видимости», можно подхватить служебное окно и
        показывать его вместо браузера.
        """
        if self.hwnd and win_window.is_window(self.hwnd):
            return self.hwnd
        self.hwnd = None
        pids = [self.pid, *self._pids]
        if self.cdp_endpoint:
            # Внешний антидетект-браузер живёт своим процессом: PID берём по
            # порту CDP, иначе окно невозможно показать по клику.
            try:
                from urllib.parse import urlsplit

                port = urlsplit(self.cdp_endpoint).port
            except ValueError:
                port = None
            if port:
                pids.extend(win_window.find_pids_by_debug_port(port))
        def find(candidates: list[int]) -> int | None:
            for pid in dict.fromkeys(candidates):
                if not pid:
                    continue
                candidate = win_window.find_browser_hwnd(pid)
                if candidate:
                    self.hwnd = candidate
                    if self.pid is None:
                        self.pid = pid
                    if pid not in self._pids:
                        self._pids.append(pid)
                    return candidate
            return None

        if find(pids):
            return self.hwnd
        # Camoufox запускается без CDP-порта, но с путём профиля в командной
        # строке — по нему находим процесс Firefox и его окно.
        if find(win_window.find_pids_by_marker(str(self.profile.folder))):
            return self.hwnd
        return self.hwnd

    def set_visible(self, visible: bool) -> bool:
        self.refresh_window()
        if not self.hwnd:
            return False
        actual = win_window.set_visible(self.hwnd, visible)
        self.visible = actual
        return actual == visible

    @property
    def has_window(self) -> bool:
        return bool(self.hwnd or self.refresh_window())

    def info(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "profile": self.profile.label,
            "profile_kind": self.profile.kind,
            "proxy": self.proxy.masked() if self.proxy else "direct",
            "pid": self.pid,
            "hwnd": self.hwnd,
            "visible": self.visible,
            "url": getattr(self.page, "url", ""),
        }
