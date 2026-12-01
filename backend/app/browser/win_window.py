"""Показ/скрытие окна браузера на Windows.

Playwright не умеет встраивать Chromium в Electron, поэтому «Показать браузер»
работает через Win32: находим HWND верхнего окна процесса и переключаем видимость.
"""

from __future__ import annotations

import sys

IS_WINDOWS = sys.platform == "win32"

BROWSER_CLASSES = {
    "Chrome_WidgetWin_0",
    "Chrome_WidgetWin_1",
    "SunBrowser",
    "SunBrowser_WidgetWin_1",
    # Camoufox — патченный Firefox, его главное окно рисует этот класс.
    "MozillaWindowClass",
}

if IS_WINDOWS:
    import win32con
    import win32gui
    import win32process


def _enum_windows() -> list[tuple[int, int, str]]:
    if not IS_WINDOWS:
        return []
    found: list[tuple[int, int, str]] = []

    def callback(hwnd: int, _: object) -> bool:
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            found.append((hwnd, pid, win32gui.GetClassName(hwnd)))
        except Exception:  # noqa: BLE001 — окно могло закрыться
            pass
        return True

    win32gui.EnumWindows(callback, None)
    return found


def find_pids_by_debug_port(port: int) -> list[int]:
    """Процессы, слушающие отладочный порт браузера.

    Нужно для CDP-провайдеров (AdsPower/ShardBrowser): окно принадлежит
    внешнему процессу, а не нашему backend, поэтому PID иначе не найти.
    """
    if not IS_WINDOWS or not port:
        return []
    try:
        import psutil
    except ImportError:
        return []
    pids: set[int] = set()
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != psutil.CONN_LISTEN or not conn.pid:
                continue
            if conn.laddr and conn.laddr.port == port:
                pids.add(int(conn.pid))
    except (psutil.Error, OSError):
        pass
    if not pids:
        # Fallback: у некоторых сборок порт в net_connections недоступен без
        # прав, зато он виден в командной строке процесса.
        marker = f"--remote-debugging-port={port}"
        try:
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    name = (proc.info.get("name") or "").lower()
                    if "chrom" not in name and "sunbrowser" not in name:
                        continue
                    cmdline = " ".join(proc.info.get("cmdline") or [])
                    if marker in cmdline:
                        pids.add(int(proc.info["pid"]))
                except (psutil.Error, OSError, TypeError, ValueError):
                    continue
        except psutil.Error:
            pass
    # Окно может принадлежать не процессу с отладочным портом, а его
    # родителю/дочернему процессу (обёртка антидетекта). Добавляем родню,
    # но фильтр по классу окна ниже оставит только браузерные окна.
    family = set(pids)
    for pid in list(pids):
        try:
            proc = psutil.Process(pid)
            family.add(proc.ppid())
            family.update(child.pid for child in proc.children(recursive=True))
        except (psutil.Error, OSError):
            continue
    family.discard(0)
    family.discard(None)
    return sorted(int(pid) for pid in family)


def find_pids_by_marker(marker: str) -> list[int]:
    """Процессы браузера, в командной строке которых есть путь профиля.

    Нужно для Camoufox: у него нет CDP-эндпоинта, но Firefox запускается
    с `-profile <папка>`, по этому пути и находим его окно.
    """
    if not IS_WINDOWS or not marker:
        return []
    try:
        import psutil
    except ImportError:
        return []
    needle = marker.replace("\\", "/").lower()
    pids: set[int] = set()
    try:
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if not any(
                    token in name
                    for token in ("firefox", "camoufox", "chrom", "sunbrowser", "msedge")
                ):
                    continue
                cmdline = " ".join(proc.info.get("cmdline") or [])
                if needle in cmdline.replace("\\", "/").lower():
                    pids.add(int(proc.info["pid"]))
            except (psutil.Error, OSError, TypeError, ValueError):
                continue
    except psutil.Error:
        pass
    family = set(pids)
    for pid in list(pids):
        try:
            proc = psutil.Process(pid)
            family.add(proc.ppid())
            family.update(child.pid for child in proc.children(recursive=True))
        except (psutil.Error, OSError):
            continue
    family.discard(0)
    family.discard(None)
    return sorted(int(pid) for pid in family)


def find_browser_hwnd(pid: int) -> int | None:
    """Самое крупное окно браузера указанного процесса (скрытые тоже видны энумератору)."""
    if not IS_WINDOWS:
        return None
    best: tuple[int, int, int] | None = None  # (visible, area, hwnd)
    for hwnd, win_pid, cls in _enum_windows():
        if win_pid != pid or cls not in BROWSER_CLASSES:
            continue
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            visible = 1 if win32gui.IsWindowVisible(hwnd) else 0
        except Exception:  # noqa: BLE001
            continue
        area = max(0, right - left) * max(0, bottom - top)
        if area <= 0:
            continue
        candidate = (visible, area, hwnd)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    return best[2] if best else None


def is_visible(hwnd: int | None) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(win32gui.IsWindowVisible(hwnd))
    except Exception:  # noqa: BLE001
        return False


def is_window(hwnd: int | None) -> bool:
    """Окно ещё существует (в отличие от is_visible, скрытое тоже считается)."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(win32gui.IsWindow(hwnd))
    except Exception:  # noqa: BLE001
        return False


def set_visible(hwnd: int | None, visible: bool) -> bool:
    """Возвращает фактическое состояние после переключения."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        win32gui.ShowWindow(
            hwnd, win32con.SW_RESTORE if visible else win32con.SW_HIDE
        )
        if visible:
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001 — фокус мог перехватить другой процесс
                pass
        return is_visible(hwnd)
    except Exception:  # noqa: BLE001
        return False
