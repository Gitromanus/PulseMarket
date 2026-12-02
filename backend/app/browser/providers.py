"""Провайдеры браузера: vanilla Chromium, CDP к антидетекту, Camoufox (заглушка)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Protocol

import psutil

from ..core.config import BrowserSettings
from . import win_window
from .fingerprints import device_for, spoof_hardware_enabled
from .profiles import Profile
from .proxies import Proxy
from .session import BrowserSession


# Следы Playwright в window, которые ищут антиботы. Патчить navigator.webdriver
# вручную нельзя: defineProperty оставляет не-[native code] след.
STEALTH_INIT = r"""
try {
  delete window.playwright;
  delete window.playwright$;
} catch (e) {}
"""

def _device_options(profile: Profile) -> dict[str, Any]:
    """Экран, окно и DPR стабильны для профиля, но различаются между профилями."""
    return device_for(profile.id).playwright()


class ProviderError(RuntimeError):
    pass


class BrowserProvider(Protocol):
    kind: str

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession: ...

    async def close(self, session: BrowserSession) -> None: ...


# ---------- общий Playwright ----------

_playwright: Any = None
_pw_lock = asyncio.Lock()


async def get_playwright() -> Any:
    global _playwright
    if _playwright is None:
        async with _pw_lock:
            if _playwright is None:
                async_playwright = _engine_launcher()
                try:
                    _playwright = await async_playwright().start()
                except Exception as exc:  # noqa: BLE001
                    raise ProviderError(f"Браузерный движок не запустился: {exc}") from exc
    return _playwright


def _engine_launcher() -> Any:
    """patchright (по умолчанию, если установлен) убирает CDP-следы.

    `PF_ENGINE=playwright` принудительно возвращает обычный Playwright —
    аварийный вариант, если patchright не запускается.
    """
    preferred = os.getenv("PF_ENGINE", "auto").strip().lower()
    if preferred != "playwright":
        try:
            from patchright.async_api import async_playwright  # type: ignore[import-not-found]

            return async_playwright
        except ImportError:
            if preferred == "patchright":
                raise ProviderError(
                    "PF_ENGINE=patchright, но пакет не установлен: pip install patchright"
                ) from None
    from playwright.async_api import async_playwright

    return async_playwright


def engine_name() -> str:
    if os.getenv("PF_ENGINE", "auto").strip().lower() == "playwright":
        return "playwright"
    try:
        import patchright  # noqa: F401

        return "patchright"
    except ImportError:
        return "playwright"


def _chrome_installed() -> bool:
    for base in (os.getenv("PROGRAMFILES"), os.getenv("PROGRAMFILES(X86)"), os.getenv("LOCALAPPDATA")):
        if not base:
            continue
        if os.path.exists(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")):
            return True
    return False


def _edge_installed() -> bool:
    for base in (os.getenv("PROGRAMFILES(X86)"), os.getenv("PROGRAMFILES"), os.getenv("LOCALAPPDATA")):
        if not base:
            continue
        if os.path.exists(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")):
            return True
    return False


async def shutdown_playwright() -> None:
    global _playwright
    if _playwright is not None:
        try:
            await _playwright.stop()
        except Exception:  # noqa: BLE001
            pass
        _playwright = None


def _browser_pids(marker: str) -> list[int]:
    marker = marker.lower()
    pids: list[int] = []
    try:
        for child in psutil.Process().children(recursive=True):
            try:
                name = (child.name() or "").lower()
                if "chrom" not in name and "headless_shell" not in name:
                    continue
                cmdline = " ".join(child.cmdline()).lower()
                if marker in cmdline:
                    pids.append(child.pid)
            except (psutil.Error, OSError):
                continue
    except psutil.Error:
        pass
    return pids


def clear_stale_service_workers(folder: Any) -> None:
    """Убирает Service Worker из профиля перед запуском браузера.

    Старый SW (например, Ozon) перехватывает переходы и отдаёт закэшированный
    неуспешный ответ: страница падает с ERR_HTTP_RESPONSE_CODE_FAILURE / 407,
    хотя прокси рабочий. На чистом профиле та же ссылка открывается нормально.
    Кэш SW — не часть отпечатка, поэтому чистим его без потери личности.
    """
    target = Path(folder) / "Default" / "Service Worker"
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


class VanillaProvider:
    kind = "vanilla"

    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession:
        clear_stale_service_workers(profile.folder)
        pw = await get_playwright()
        device = device_for(profile.id)
        options: dict[str, Any] = {
            "headless": self.settings.headless,
            "locale": self.settings.locale,
            # WebRTC не должен ходить мимо прокси: иначе реальный IP утекает
            # через STUN даже при рабочем HTTP-прокси.
            "args": [
                "--test-type",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
            **device.playwright(),
        }
        if engine_name() == "playwright":
            # У patchright это уже сделано внутри; добавлять флаги ему нельзя —
            # Chrome показывает баннер «неподдерживаемый флаг» и это маркер.
            options["args"] = [
                "--test-type",
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                f"--lang={self.settings.locale}",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            ]
            options["ignore_default_args"] = [
                "--enable-automation",
                "--no-sandbox",
                "--disable-infobars",
                "--enable-features=CDPScreenshotNewSurface",
                "--hide-scrollbars",
                "--mute-audio",
                "--force-color-profile=srgb",
                "--disable-dev-shm-usage",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
            ]
            if os.getenv("PF_NO_SANDBOX") != "1":
                options["chromium_sandbox"] = True
        # Без песочницы Chrome показывает баннер про --no-sandbox. Patchright
        # добавляет этот флаг сам, поэтому включаем песочницу для обоих движков.
        if os.getenv("PF_NO_SANDBOX") != "1":
            options["chromium_sandbox"] = True
        # Таймзона: явная настройка важнее, иначе берём город прокси
        # (Казань → Europe/Moscow), и только потом системную.
        tz = self.settings.timezone or timezone
        if tz:
            options["timezone_id"] = tz
        if proxy is not None:
            options["proxy"] = proxy.playwright()

        channel = (os.getenv("PF_BROWSER_CHANNEL") or self.settings.channel).strip().lower()
        if channel == "edge":
            channel = "msedge"
        if channel == "auto":
            # Chrome, затем Edge (есть на любой Windows), в крайнем случае Chromium.
            if _chrome_installed():
                channel = "chrome"
            elif _edge_installed():
                channel = "msedge"
            else:
                channel = "chromium"
        if channel in ("chrome", "msedge"):
            options["channel"] = channel

        try:
            context = await pw.chromium.launch_persistent_context(str(profile.folder), **options)
        except Exception as exc:  # noqa: BLE001
            if "channel" in options:
                # Chrome мог обновиться/не открыть профиль — откатываемся на Chromium.
                print(f"[browser] Chrome не запустился, откат на Chromium: {exc}", file=sys.stderr)
                options.pop("channel", None)
                try:
                    context = await pw.chromium.launch_persistent_context(
                        str(profile.folder), **options
                    )
                except Exception as exc2:  # noqa: BLE001
                    raise ProviderError(
                        f"Браузер не запустился: {str(exc2).splitlines()[0][:300]}"
                    ) from exc2
            else:
                raise ProviderError(
                    f"Браузер не запустился: {str(exc).splitlines()[0][:300]}"
                ) from exc

        try:
            await context.add_init_script(STEALTH_INIT)
        except Exception:  # noqa: BLE001 — патч не должен мешать запуску
            pass

        page = context.pages[0] if context.pages else await context.new_page()

        # Отпечаток внедряем через init script контекста: patchright принимает
        # Page.addScriptToEvaluateOnNewDocument, но в main world его не отдаёт
        # (проверено на Chrome 158: маркер не появляется вовсе), а
        # add_init_script работает и переживает навигации.
        script = device.init_script()
        hardware_spoofed = False
        if spoof_hardware_enabled():
            try:
                await context.add_init_script(script)
                # Текущий документ (about:blank) патчим отдельно: init script
                # применяется только к следующей навигации.
                try:
                    await page.add_script_tag(content=script)
                except Exception:  # noqa: BLE001 — chrome:// и служебные страницы
                    pass
                hardware_spoofed = True
            except Exception:  # noqa: BLE001
                hardware_spoofed = False
            # CDP-эмуляция ядер/памяти — второй слой, если init script не
            # сработал. Команды есть не во всех сборках, ошибки не критичны.
            try:
                cdp = await context.new_cdp_session(page)
                for method, params in (
                    (
                        "Emulation.setHardwareConcurrencyOverride",
                        {"hardwareConcurrency": device.hardware},
                    ),
                    (
                        "Emulation.setDeviceMemoryOverride",
                        {"deviceMemory": device.memory},
                    ),
                ):
                    try:
                        await cdp.send(method, params)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                pass

        session = BrowserSession(
            kind=self.kind,
            context=context,
            page=page,
            profile=profile,
            proxy=proxy,
            fingerprint=device.describe(hardware_spoofed),
            fingerprint_data=device.report(hardware_spoofed),
        )

        if not self.settings.headless:
            # Окно появляется не мгновенно: до 3 секунд ищем процесс и HWND.
            for _ in range(15):
                pids = await asyncio.to_thread(_browser_pids, str(profile.folder))
                if pids:
                    session._pids = pids
                    session.pid = pids[-1]
                    if session.refresh_window():
                        break
                await asyncio.sleep(0.2)
            for _ in range(10):
                if win_window.is_visible(session.hwnd):
                    break
                await asyncio.sleep(0.2)
            session.visible = win_window.is_visible(session.hwnd)

        if os.getenv("PF_BROWSER_TRACE"):
            page.on(
                "crash",
                lambda *_: print(f"[browser] page crashed: {profile.label}", file=sys.stderr),
            )
            context.on(
                "close",
                lambda *_: print(
                    f"[browser] context closed: {profile.label} (ours={session.closing})",
                    file=sys.stderr,
                ),
            )

        return session

    async def close(self, session: BrowserSession) -> None:
        session.closing = True
        try:
            await session.context.close()
        except Exception:  # noqa: BLE001
            pass


class CdpProvider:
    """Подключение к уже запущенному антидетект-браузеру по CDP-эндпоинту."""

    kind = "cdp"

    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession:
        pw = await get_playwright()
        try:
            browser = await pw.chromium.connect_over_cdp(self.settings.cdp_endpoint)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"Нет CDP-подключения к {self.settings.cdp_endpoint}: "
                f"{str(exc).splitlines()[0][:200]}. Запустите антидетект-браузер "
                "(Dolphin{anty}/AdsPower/GoLogin/Octo) и укажите его CDP-адрес "
                "или переключите провайдер на «Playwright Chromium (отладка)»: "
                "подмена отпечатка работает в нём, CDP нужен только для внешнего движка"
            ) from exc

        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = context.pages[0] if context.pages else await context.new_page()
        return BrowserSession(
            kind=self.kind,
            context=context,
            page=page,
            profile=profile,
            proxy=proxy,
            external=True,
            visible=True,
            cdp_endpoint=self.settings.cdp_endpoint,
        )

    async def close(self, session: BrowserSession) -> None:
        # Не закрываем чужой браузер: только вкладку, и то без падения.
        try:
            await session.page.close()
        except Exception:  # noqa: BLE001
            pass


class AdsPowerProvider:
    """Каждый профиль приложения = отдельный профиль AdsPower (Local API)."""

    kind = "adspower"

    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession:
        from . import adspower

        pw = await get_playwright()
        try:
            user_id = await asyncio.to_thread(
                adspower.ensure_profile, self.settings, profile, proxy
            )
            endpoint = await asyncio.to_thread(
                adspower.start_browser, self.settings, user_id, self.settings.headless
            )
        except adspower.AdsPowerError as exc:
            raise ProviderError(str(exc)) from exc

        try:
            browser = await pw.chromium.connect_over_cdp(endpoint)
        except Exception as exc:  # noqa: BLE001
            try:
                await asyncio.to_thread(adspower.stop_browser, self.settings, user_id)
            except Exception:  # noqa: BLE001
                pass
            raise ProviderError(
                f"AdsPower запустил профиль {profile.label}, но CDP недоступен: "
                f"{str(exc).splitlines()[0][:200]}"
            ) from exc

        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = context.pages[0] if context.pages else await context.new_page()
        return BrowserSession(
            kind=self.kind,
            context=context,
            page=page,
            profile=profile,
            proxy=proxy,
            external=True,
            visible=True,
            fingerprint="AdsPower (движок антидетекта)",
            external_id=user_id,
            cdp_endpoint=endpoint,
        )

    async def close(self, session: BrowserSession) -> None:
        from . import adspower

        user_id = session.external_id
        if user_id:
            try:
                await asyncio.to_thread(
                    adspower.stop_browser, self.settings, user_id
                )
            except Exception:  # noqa: BLE001 — браузер мог закрыться сам
                pass
        try:
            browser = session.context.browser
            if browser is not None:
                await asyncio.wait_for(browser.close(), timeout=10)
        except Exception:  # noqa: BLE001
            pass


class ShardXProvider:
    """Каждый профиль приложения = сохранённый профиль ShardBrowser (SDK).

    В отличие от AdsPower здесь нет Local API, ключей и лимита профилей:
    SDK запускает локальный патченный Chromium и отдаёт CDP-эндпоинт.
    """

    kind = "shardx"

    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession:
        from . import shardbrowser

        pw = await get_playwright()
        try:
            saved_id, endpoint = await asyncio.to_thread(
                shardbrowser.launch_profile,
                self.settings,
                profile,
                proxy,
                self.settings.headless,
            )
        except shardbrowser.ShardXError as exc:
            raise ProviderError(str(exc)) from exc

        try:
            browser = await pw.chromium.connect_over_cdp(endpoint)
        except Exception as exc:  # noqa: BLE001
            await asyncio.to_thread(shardbrowser.stop_profile, saved_id)
            raise ProviderError(
                f"ShardBrowser запустил профиль {profile.label}, но CDP недоступен: "
                f"{str(exc).splitlines()[0][:200]}"
            ) from exc

        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = context.pages[0] if context.pages else await context.new_page()
        return BrowserSession(
            kind=self.kind,
            context=context,
            page=page,
            profile=profile,
            proxy=proxy,
            external=True,
            visible=True,
            fingerprint="ShardBrowser (движок антидетекта)",
            external_id=saved_id,
            cdp_endpoint=endpoint,
        )

    async def close(self, session: BrowserSession) -> None:
        from . import shardbrowser

        try:
            browser = session.context.browser
            if browser is not None:
                await asyncio.wait_for(browser.close(), timeout=10)
        except Exception:  # noqa: BLE001
            pass
        if session.external_id:
            await asyncio.to_thread(shardbrowser.stop_profile, session.external_id)


class CamoufoxProvider:
    """Camoufox: патченный Firefox с подменой отпечатка в C++.

    Профиль — папка приложения: в ней лежат Firefox user-data-dir и
    замороженный fingerprint.json. Отпечаток генерируется один раз, чтобы
    visitorId не менялся между запусками.
    """

    kind = "camoufox"

    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings

    @staticmethod
    def _proxy_dict(proxy: Proxy | None) -> dict[str, str] | None:
        if proxy is None:
            return None
        data = {"server": proxy.server}
        if proxy.username:
            data["username"] = proxy.username
        if proxy.password:
            data["password"] = proxy.password
        return data

    def _user_dir(self, profile: Profile) -> Path:
        """Папка user-data-dir профиля.

        По умолчанию лежит рядом с профилем приложения. Если в настройках задан
        `browser.camoufox_dir`, профили уводятся на этот диск/каталог: на каждый
        профиль создаётся подпапка с его именем. Переменные окружения
        (`%LOCALAPPDATA%`, `$HOME`) раскрываются, `~` тоже.
        """
        raw = os.path.expandvars(self.settings.camoufox_dir.strip())
        if not raw:
            return profile.folder / "camoufox"
        return Path(raw).expanduser() / profile.folder.name

    @staticmethod
    def _fingerprint(user_dir: Path) -> dict[str, Any]:
        path = user_dir / "fingerprint.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
        except Exception:  # noqa: BLE001 — битый/старый файл перегенерируем
            pass
        from camoufox.fingerprints import generate_fingerprint

        data = generate_fingerprint(os="windows")
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    @staticmethod
    def _report(fingerprint: dict[str, Any]) -> dict[str, Any]:
        """Поля из fingerprint.json для лога «Важные»."""
        nav = fingerprint.get("navigator") or {}
        screen = fingerprint.get("screen") or {}
        window = fingerprint.get("window") or {}
        intl = fingerprint.get("intl") or {}
        gpu = fingerprint.get("gpu") or {}
        data: dict[str, Any] = {}
        if screen.get("width") and screen.get("height"):
            data["screen"] = f"{screen['width']}x{screen['height']}"
        if screen.get("availWidth") and screen.get("availHeight"):
            data["avail"] = f"{screen['availWidth']}x{screen['availHeight']}"
        if window.get("innerWidth") and window.get("innerHeight"):
            data["viewport"] = f"{window['innerWidth']}x{window['innerHeight']}"
        if window.get("devicePixelRatio") is not None:
            data["dpr"] = window["devicePixelRatio"]
        if screen.get("colorDepth") is not None:
            data["colorDepth"] = screen["colorDepth"]
        if nav.get("hardwareConcurrency") is not None:
            data["cores"] = nav["hardwareConcurrency"]
        memory = nav.get("deviceMemory")
        if memory not in (None, "undefined"):
            data["memory"] = memory
        if gpu:
            data["gpu"] = gpu
        if nav.get("language"):
            data["language"] = nav["language"]
        if intl.get("timeZone"):
            data["timezone"] = intl["timeZone"]
        if nav.get("platform"):
            data["platform"] = nav["platform"]
        if nav.get("maxTouchPoints") is not None:
            data["touch"] = nav["maxTouchPoints"]
        if nav.get("userAgent"):
            data["ua"] = nav["userAgent"]
        return data

    async def open(
        self,
        profile: Profile,
        proxy: Proxy | None,
        timezone: str | None = None,
    ) -> BrowserSession:
        try:
            from camoufox.async_api import AsyncCamoufox
        except ImportError:
            raise ProviderError(
                'Camoufox не установлен: pip install "camoufox[geoip]" и '
                "python -m camoufox fetch"
            ) from None

        user_dir = self._user_dir(profile)
        user_dir.mkdir(parents=True, exist_ok=True)
        fingerprint = await asyncio.to_thread(self._fingerprint, user_dir)
        proxy_data = self._proxy_dict(proxy)

        options: dict[str, Any] = {
            # Camoufox ????????? ? ????? ???? ? ?????? ???? ?????: ???? ?????
            # ??????, ?? ??? ????? ???????? ?? ????? ? ??????.
            "headless": False,
            "os": "windows",
            "humanize": True,
            "persistent_context": True,
            "user_data_dir": str(user_dir),
            "fingerprint": fingerprint,
            "proxy": proxy_data,
            "geoip": bool(proxy_data),
        }
        if self.settings.locale:
            options["locale"] = self.settings.locale
        handle = AsyncCamoufox(**options)
        try:
            context = await handle.__aenter__()
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                f"Camoufox не запустился для {profile.label}: "
                f"{str(exc).splitlines()[0][:300]}"
            ) from exc

        try:
            page = context.pages[0] if context.pages else await context.new_page()
        except Exception as exc:  # noqa: BLE001
            try:
                await handle.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
            raise ProviderError(f"Camoufox: не удалось открыть вкладку: {exc}") from exc

        session = BrowserSession(
            kind=self.kind,
            context=context,
            page=page,
            profile=profile,
            proxy=proxy,
            visible=not self.settings.headless,
            fingerprint="Camoufox (движок антидетекта)",
            fingerprint_data=self._report(fingerprint),
        )
        session._camoufox = handle  # type: ignore[attr-defined]
        # Camoufox ?? ?????? PID/CDP: ???? ???? Firefox ?? ????? ???????,
        # ????? ?????? ???????? ???????? ????? ???????? ??? ?? ?????. ???? ?
        # ?????? ???? ????? ????????? headful ? ????? ?????? ????.
        for _ in range(25):
            if session.refresh_window():
                break
            await asyncio.sleep(0.2)
        if self.settings.headless:
            if session.hwnd:
                win_window.set_visible(session.hwnd, False)
            session.visible = False
        else:
            session.visible = win_window.is_visible(session.hwnd)
        return session

    async def close(self, session: BrowserSession) -> None:
        session.closing = True
        handle = getattr(session, "_camoufox", None)
        if handle is not None:
            try:
                await handle.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            await session.context.close()
        except Exception:  # noqa: BLE001
            pass


def build_provider(settings: BrowserSettings) -> BrowserProvider:
    if settings.provider == "adspower":
        return AdsPowerProvider(settings)
    if settings.provider == "shardx":
        return ShardXProvider(settings)
    if settings.provider == "cdp":
        return CdpProvider(settings)
    if settings.provider == "camoufox":
        return CamoufoxProvider(settings)
    return VanillaProvider(settings)


async def check_chromium() -> dict[str, Any]:
    """Проверка наличия браузера без его запуска."""
    try:
        pw = await get_playwright()
        path = pw.chromium.executable_path
        exists = bool(path) and os.path.exists(path)
        return {"ok": exists, "path": path}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}
