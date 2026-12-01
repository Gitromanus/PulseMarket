"""Аудит профилей через Fingerprint Pro (fingerprint.com).

Fingerprint — детектор, а не генератор отпечатков: он не подменяет canvas/WebGL,
а наоборот, пытается склеить браузер в один `visitorId`. Поэтому сервис полезен
как внешняя независимая проверка нашей маскировки:

  * у каждого профиля должен быть свой `visitorId`; совпадение двух профилей =
    они связаны в глазах антифрода;
  * повторная проверка того же профиля должна давать тот же `visitorId`, иначе
    шум/подмена нестабильны и профиль «мерцает»;
  * `confidence.score` ниже ~0.9 — отпечаток слабый или противоречивый;
  * `incognito` / `HeadlessChrome` — профиль выглядит как свежий эфемерный
    браузер, а не как живой пользователь.

Агент скачивается бэкендом с `https://fpjscdn.net/v3/<public-key>` и отдаётся
профилю локально (`GET /fp-audit/agent.js`): часть мобильных прокси блокирует
CDN, хотя `api.fpjs.io` через них доступен. Поэтому запрос к API идёт из
браузера профиля через прокси и видит тот же IP, что и Ozon.
Страница отдаётся локальным бэкендом: `GET /fp-audit`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import AppSettings, app_data_dir
from ..core.events import EventBus
from ..integrations.ltespace import timezone_for_proxy
from . import win_window
from .profiles import Profile, ProfileStore
from .providers import BrowserProvider, build_provider
from .proxies import Proxy, ProxyAssignments, ProxyPool
from .session import BrowserSession

STORE_VERSION = 1
_LOCK = threading.Lock()

# Сколько секунд ждём ответ агента (запрос к api.fpjs.io через прокси).
AGENT_TIMEOUT_SEC = 45

# Агент скачивается один раз этим процессом и отдаётся профилю локально:
# мобильные/резидентные прокси часто блокируют fpjscdn.net (проверено:
# api.fpjs.io через прокси отвечает, а CDN висит до таймаута).
AGENT_CDN = "https://fpjscdn.net/v3/{key}"
AGENT_CACHE_TTL_SEC = 7 * 24 * 3600
AGENT_CACHE_VERSION = 2  # меняйте, если понадобится перекачать бандлы

_PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>PulseMarket · Fingerprint audit</title>
<style>
  body { font: 14px system-ui, sans-serif; background: #111; color: #ddd; margin: 24px; }
  pre { white-space: pre-wrap; word-break: break-all; }
  .muted { color: #888; }
</style>
</head>
<body>
<div class="muted">Проверка отпечатка через Fingerprint Pro…</div>
<pre id="out"></pre>
<script>
  const key = __FP_KEY__;
  const out = document.getElementById('out');
  const stage = [];
  let finished = false;
  const finish = (value) => {
    if (finished) return;
    finished = true;
    out.textContent = JSON.stringify(value);
  };

  const timer = setTimeout(() => {
    stage.push('timeout');
    finish({ ok: false, stage, error: 'timeout' });
  }, __FP_TIMEOUT_MS__);

  const webgl = () => {
    try {
      const canvas = document.createElement('canvas');
      const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
      if (!gl) return null;
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      if (!ext) return gl.getParameter(gl.RENDERER) || null;
      return gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) || null;
    } catch (e) {
      return null;
    }
  };

  const probe = () => ({
    ua: navigator.userAgent,
    languages: navigator.languages,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    screen: `${screen.width}x${screen.height}@${window.devicePixelRatio}`,
    viewport: `${window.innerWidth}x${window.innerHeight}`,
    cores: navigator.hardwareConcurrency,
    memory: navigator.deviceMemory || null,
    webgl: webgl(),
  });

  window.addEventListener('error', (event) => {
    stage.push('onerror');
    finish({ ok: false, stage, error: 'onerror: ' + event.message });
  });
  window.addEventListener('unhandledrejection', (event) => {
    stage.push('rejection');
    finish({ ok: false, stage, error: 'rejection: ' + String(event.reason) });
  });

  stage.push('start');
  const loadAgent = () =>
    import('/fp-audit/agent.js').catch(() => {
      stage.push('local-agent-unavailable');
      // Запасной путь: CDN. На мобильных прокси он обычно и висит, поэтому
      // бэкенд старается отдать локальную копию заранее.
      return import('https://fpjscdn.net/v3/' + encodeURIComponent(key));
    });

  loadAgent()
    .then((module) => { stage.push('agent-script'); return module.load(); })
    .then((agent) => { stage.push('agent'); return agent.get({ extendedResult: true }); })
    .then((result) => {
      stage.push('done');
      clearTimeout(timer);
      finish({ ok: true, stage, result, probe: probe() });
    })
    .catch((error) => {
      stage.push('catch');
      clearTimeout(timer);
      finish({ ok: false, stage, error: String((error && error.stack) || error) });
    });
</script>
</body>
</html>
"""


def page_html(api_key: str) -> str:
    """Локальная страница аудита с ключом и защитой от зависания."""
    key = (api_key or "").strip()
    return (
        _PAGE.replace("__FP_KEY__", json.dumps(key))
        .replace("__FP_TIMEOUT_MS__", str((AGENT_TIMEOUT_SEC - 8) * 1000))
    )


def _store_path() -> Path:
    return app_data_dir() / "fp_audit.json"


def _agent_path(api_key: str) -> Path:
    digest = hashlib.sha1(
        f"{AGENT_CACHE_VERSION}:{api_key}".encode("utf-8")
    ).hexdigest()[:12]
    return app_data_dir() / f"fp_agent_{digest}.js"


def agent_bundle(api_key: str, force: bool = False) -> str | None:
    """Локальная копия JS-агента Fingerprint для профиля.

    Профиль не должен ходить на fpjscdn.net: часть прокси блокирует этот хост
    (при этом api.fpjs.io доступен). Скачиваем бандл напрямую с машины
    оператора и кэшируем; при неудаче отдаём старую копию, если она есть.
    """
    key = (api_key or "").strip()
    if not key:
        return None
    path = _agent_path(key)
    cached = path.exists()
    if cached and not force:
        try:
            age = time.time() - path.stat().st_mtime
            if age < AGENT_CACHE_TTL_SEC:
                return path.read_text(encoding="utf-8")
        except OSError:
            cached = False

    url = AGENT_CDN.format(key=urllib.parse.quote(key))
    try:
        request = urllib.request.Request(
            url,
            headers={
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/158",
                "accept": "text/javascript,*/*",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            body = response.read().decode("utf-8", "replace")
        if len(body) < 20_000:
            raise RuntimeError(f"подозрительно короткий бандл: {len(body)} байт")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)
        return body
    except (urllib.error.URLError, OSError, RuntimeError, ValueError):
        if cached:
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                return None
        return None


def _load() -> dict[str, Any]:
    path = _store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STORE_VERSION, "profiles": {}}


def _save(data: dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def record(profile_id: str, label: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Сохраняет последнюю проверку профиля и историю его visitorId."""
    with _LOCK:
        data = _load()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        previous = profiles.get(profile_id)
        previous = previous if isinstance(previous, dict) else {}
        history = [str(item) for item in previous.get("history") or []]
        visitor_id = str(payload.get("visitor_id") or "")
        if visitor_id:
            history.append(visitor_id)
        history = history[-10:]
        entry = {
            **payload,
            "label": label,
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "runs": int(previous.get("runs") or 0) + 1,
            "first_checked_at": previous.get("first_checked_at") or None,
            "history": history,
            # Один и тот же профиль обязан давать один visitorId.
            "stable": len(set(history)) <= 1,
        }
        entry["first_checked_at"] = entry["first_checked_at"] or entry["checked_at"]
        profiles[profile_id] = entry
        data["version"] = STORE_VERSION
        data["updated_at"] = entry["checked_at"]
        _save(data)
        return entry


def clear() -> None:
    with _LOCK:
        _save({"version": STORE_VERSION, "profiles": {}, "updated_at": None})


def snapshot() -> dict[str, Any]:
    """Сводка: связанные профили, низкая уверенность, нестабильные отпечатки."""
    with _LOCK:
        data = _load()
    profiles: dict[str, Any] = data.get("profiles") or {}

    by_visitor: dict[str, list[str]] = defaultdict(list)
    for profile_id, entry in profiles.items():
        if isinstance(entry, dict) and entry.get("visitor_id"):
            by_visitor[str(entry["visitor_id"])].append(profile_id)

    items: list[dict[str, Any]] = []
    for profile_id, entry in profiles.items():
        if not isinstance(entry, dict):
            continue
        visitor_id = str(entry.get("visitor_id") or "")
        linked = sorted(by_visitor.get(visitor_id, [])) if visitor_id else []
        items.append(
            {
                "profile": profile_id,
                "label": entry.get("label") or profile_id,
                "visitor_id": visitor_id,
                "request_id": entry.get("request_id"),
                "confidence": entry.get("confidence"),
                "incognito": bool(entry.get("incognito")),
                "headless": bool(entry.get("headless")),
                "browser": entry.get("browser"),
                "os": entry.get("os"),
                "device": entry.get("device"),
                "ip": entry.get("ip"),
                "timezone": entry.get("timezone"),
                "screen": entry.get("screen"),
                "cores": entry.get("cores"),
                "memory": entry.get("memory"),
                "webgl": entry.get("webgl"),
                "stable": bool(entry.get("stable", True)),
                "runs": int(entry.get("runs") or 1),
                "checked_at": entry.get("checked_at"),
                "duplicate": len(linked) > 1,
                "linked_profiles": linked if len(linked) > 1 else [],
                "attach": bool(entry.get("attach")),
                "ads_profile": entry.get("ads_profile"),
            }
        )
    items.sort(key=lambda item: str(item.get("checked_at") or ""), reverse=True)

    linked_groups = [
        {"visitor_id": visitor_id, "profiles": sorted(ids)}
        for visitor_id, ids in by_visitor.items()
        if len(ids) > 1
    ]
    low = [
        item["profile"]
        for item in items
        if isinstance(item.get("confidence"), (int, float)) and item["confidence"] < 0.9
    ]
    summary = {
        "checked": len(items),
        "unique_visitors": len(by_visitor),
        "linked_groups": linked_groups,
        "linked_profiles": sorted({name for group in linked_groups for name in group["profiles"]}),
        "low_confidence": low,
        "incognito": [item["profile"] for item in items if item["incognito"]],
        "headless": [item["profile"] for item in items if item["headless"]],
        "unstable": [item["profile"] for item in items if not item["stable"]],
        "updated_at": data.get("updated_at"),
    }
    return {"items": items, "summary": summary}


def proxy_probe(
    proxy: Proxy | None, host: str = "api.fpjs.io", timeout: float = 10.0
) -> tuple[bool, str]:
    """Проверяет, что прокси пропускает HTTPS до api.fpjs.io.

    Chromium сначала идёт на прокси без авторизации и ждёт 407; если прокси
    (или истёкший канал LTESpace) просто висит, браузер молча упирается в
    собственный таймаут. Предполётная проверка с preemptive Basic auth
    экономит 45 секунд на профиль и показывает причину.
    """
    if proxy is None:
        return True, "без прокси"
    parsed = urllib.parse.urlparse(proxy.server)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or not parsed.port:
        return True, "проверка пропущена (не HTTP-прокси)"
    headers = {"Host": host, "User-Agent": "PulseMarket/1.0"}
    tunnel_headers: dict[str, str] = {}
    if proxy.username:
        token = base64.b64encode(
            f"{proxy.username}:{proxy.password or ''}".encode("utf-8")
        ).decode("ascii")
        tunnel_headers["Proxy-Authorization"] = f"Basic {token}"
    conn = http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=timeout)
    try:
        conn.set_tunnel(host, 443, headers=tunnel_headers)
        conn.request("GET", "/", headers=headers)
        response = conn.getresponse()
        response.read(64)
        return True, f"HTTP {response.status}"
    except (OSError, http.client.HTTPException) as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:120]}"
    finally:
        conn.close()


def _explain(error: str) -> str:
    low = error.lower()
    if "client timeout" in low:
        return (
            "Прокси не пропускает запрос к api.fpjs.io — соединение висит. "
            "Проверьте канал: возможно, истёк срок действия или сменился IP"
        )
    if "403" in low or "origin" in low or "forbidden" in low:
        return (
            "Fingerprint отклонил ключ (403/origin): проверьте, что ключ типа Public "
            "и что origin http://127.0.0.1 разрешён в настройках ключа"
        )
    if "timeout" in low:
        return (
            "Агент Fingerprint не ответил за отведённое время: "
            "проверьте, что api.fpjs.io открывается через прокси профиля"
        )
    if "failed to fetch" in low or "network" in low or "err_" in low:
        return "Нет связи с api.fpjs.io через прокси профиля"
    if "invalid" in low and "key" in low:
        return "Fingerprint считает ключ неверным: скопируйте Public API key из dashboard"
    return error[:300]


def _payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Приводит ответ агента к плоской записи хранилища."""
    result = raw.get("result") or {}
    probe = raw.get("probe") or {}
    confidence = result.get("confidence") or {}
    score = confidence.get("score")
    browser = " ".join(
        part
        for part in (
            str(result.get("browserName") or "").strip(),
            str(result.get("browserVersion") or "").strip(),
        )
        if part
    )
    os_name = " ".join(
        part
        for part in (
            str(result.get("os") or "").strip(),
            str(result.get("osVersion") or "").strip(),
        )
        if part
    )
    screen = probe.get("screen")
    webgl = probe.get("webgl")
    return {
        "visitor_id": str(result.get("visitorId") or ""),
        "request_id": result.get("requestId"),
        "confidence": float(score) if isinstance(score, (int, float)) else None,
        "confidence_comment": confidence.get("comment"),
        "incognito": bool(result.get("incognito")),
        "headless": "headless" in browser.lower(),
        "visitor_found": bool(result.get("visitorFound")),
        "browser": browser or None,
        "os": os_name or None,
        "device": result.get("device"),
        "ip": result.get("ip"),
        "timezone": probe.get("timezone"),
        "screen": screen,
        "viewport": probe.get("viewport"),
        "cores": probe.get("cores"),
        "memory": probe.get("memory"),
        "webgl": (str(webgl)[:200] if webgl else None),
        "user_agent": probe.get("ua"),
        "languages": probe.get("languages"),
    }


async def read_agent_page(
    page: Any,
    url: str,
    stop: asyncio.Event | None = None,
    fallback_html: str | None = None,
) -> dict[str, Any]:
    """Открывает страницу аудита в готовой вкладке и читает результат из DOM."""
    events: list[str] = []

    def note(text: str) -> None:
        if len(events) < 6 and text not in events:
            events.append(text[:180])

    def on_failed(request: Any) -> None:
        failure = getattr(request, "failure", None)
        note(f"requestfailed {str(request.url)[:80]} · {failure}")

    def on_console(message: Any) -> None:
        if getattr(message, "type", "") == "error":
            note(f"console: {str(message.text)[:120]}")

    page.on("requestfailed", on_failed)
    page.on("console", on_console)
    try:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:  # noqa: BLE001
            if not fallback_html:
                raise RuntimeError(
                    "страница аудита не открылась: "
                    + str(exc).splitlines()[0][:240]
                    + (f" · {'; '.join(events)}" if events else "")
                ) from exc
            # Профиль AdsPower мог отправить localhost через свой прокси:
            # тогда страницу подкладываем прямо в вкладку (origin null).
            note("goto failed, fallback set_content")
            await page.set_content(fallback_html)

        try:
            await page.locator("#out").wait_for(state="attached", timeout=8000)
        except Exception as exc:  # noqa: BLE001 — не наша страница
            title = ""
            snippet = ""
            try:
                title = await page.title()
            except Exception:  # noqa: BLE001
                pass
            try:
                snippet = (await page.inner_text("body"))[:200]
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                "страница аудита не загрузилась "
                f"(URL {str(page.url)[:80]}, «{title[:60]}»): {snippet!r}"
                + (f" · {'; '.join(events)}" if events else "")
            ) from exc

        deadline = time.monotonic() + AGENT_TIMEOUT_SEC
        text = ""
        while time.monotonic() < deadline:
            try:
                text = (await page.inner_text("#out")).strip()
            except Exception:  # noqa: BLE001 — навигация/закрытие страницы
                text = ""
            if text:
                break
            if stop is not None and stop.is_set():
                break
            await asyncio.sleep(0.4)
        if not text:
            raise RuntimeError(
                "агент не ответил за "
                f"{AGENT_TIMEOUT_SEC} с (CDN или api.fpjs.io недоступны через прокси)"
                + (f" · {'; '.join(events)}" if events else "")
            )
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"некорректный ответ страницы аудита: {text[:200]}") from exc
        return raw if isinstance(raw, dict) else {"ok": False, "error": "пустой ответ"}
    finally:
        try:
            page.remove_listener("requestfailed", on_failed)
            page.remove_listener("console", on_console)
        except Exception:  # noqa: BLE001
            pass


async def check_open_profile(
    api_key: str, base_url: str, profile_id: str | None = None
) -> dict[str, Any]:
    """Проверяет уже открытый профиль AdsPower по CDP (работает и на Free).

    Local API на Free закрыт, но браузер профиля всё равно поднимает
    отладочный порт. Подключаемся к нему, открываем страницу аудита в
    отдельной вкладке и сохраняем результат как `ads:<id профиля>`.
    """
    from . import adspower
    from .providers import get_playwright

    target = await asyncio.to_thread(adspower.find_open, profile_id)
    if target is None:
        raise RuntimeError(
            "Открытых профилей AdsPower не найдено: откройте профиль в AdsPower "
            "(кнопка «Открыть») и оставьте окно открытым"
        )

    pw = await get_playwright()
    try:
        browser = await pw.chromium.connect_over_cdp(target["ws"])
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"Не удалось подключиться к AdsPower ({target['ws']}): "
            f"{str(exc).splitlines()[0][:180]}"
        ) from exc

    context = browser.contexts[0] if browser.contexts else await browser.new_context()
    page = await context.new_page()
    try:
        raw = await read_agent_page(
            page,
            base_url.rstrip("/") + "/fp-audit",
            fallback_html=page_html(api_key),
        )
        if not raw.get("ok"):
            detail = str(raw.get("error") or "агент не ответил")
            raise RuntimeError(f"{_explain(detail)} · {detail[:140]}")
        entry = _payload(raw)
        if not entry["visitor_id"]:
            raise RuntimeError("Fingerprint не вернул visitorId")
        entry["attach"] = True
        entry["ads_profile"] = str(target.get("profile_id") or "")
        entry["ads_port"] = target.get("port")
        label = str(entry["ads_profile"] or target.get("port"))
        return record(f"ads:{label}", f"AdsPower {label}", entry)
    finally:
        try:
            await page.close()
        except Exception:  # noqa: BLE001
            pass
        # Не закрываем браузер AdsPower: он чужой. Отцепляем только
        # транспорт, чтобы не копить websocket-соединения.
        connection = getattr(browser, "_connection", None)
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass


class FingerprintAuditManager:
    """Последовательно проверяет профили: по одному браузеру, как прогрев."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._state = self._idle_state()

    @staticmethod
    def _idle_state() -> dict[str, Any]:
        return {
            "running": False,
            "total": 0,
            "done": 0,
            "failed": 0,
            "current": None,
            "error": None,
            "started_at": None,
            "finished_at": None,
        }

    def status(self) -> dict[str, Any]:
        return dict(self._state)

    def _candidates(
        self, settings: AppSettings, busy_paths: set[str], names: list[str] | None
    ) -> list[Profile]:
        busy = {path.lower() for path in busy_paths}
        active = [
            profile
            for profile in ProfileStore(settings).list("active")
            if str(profile.folder).lower() not in busy
        ]
        if names:
            wanted = {name.strip().lower() for name in names if name.strip()}
            # Регистр/пробелы в имени профиля не должны ломать запуск.
            active = [
                profile
                for profile in active
                if profile.id.lower() in wanted or profile.label.lower() in wanted
            ]
        return active

    async def start(
        self,
        settings: AppSettings,
        base_url: str,
        count: int,
        names: list[str] | None = None,
        busy_paths: set[str] | None = None,
    ) -> dict[str, Any]:
        if self._state["running"]:
            return {"ok": False, "error": "Проверка отпечатков уже идёт"}
        if not (settings.fingerprint.api_key or "").strip():
            return {"ok": False, "error": "Не задан Public API key Fingerprint"}
        candidates = self._candidates(settings, busy_paths or set(), names)
        if not candidates:
            return {
                "ok": False,
                "error": "Нет свободных профилей в «Активных» (занятые прогоном пропускаются)",
            }
        chosen = candidates[: max(1, count)]
        self._stop.clear()
        self._state = {
            "running": True,
            "total": len(chosen),
            "done": 0,
            "failed": 0,
            "current": None,
            "error": None,
            "started_at": datetime.now().strftime("%H:%M:%S"),
            "finished_at": None,
        }
        self._task = asyncio.create_task(
            self._run(settings, base_url, chosen), name="fp-audit"
        )
        await self.bus.log(
            None,
            f"Проверка отпечатков через Fingerprint: {len(chosen)} профилей "
            f"({chosen[0].label} … {chosen[-1].label})",
        )
        return {"ok": True, "total": len(chosen), "status": self.status()}

    async def stop(self) -> dict[str, Any]:
        if not self._state["running"]:
            return {"ok": False, "error": "Проверка отпечатков не запущена"}
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        return {"ok": True, "status": self.status()}

    async def _run(
        self, settings: AppSettings, base_url: str, profiles: list[Profile]
    ) -> None:
        provider: BrowserProvider | None = None
        pool = ProxyPool(settings.general.proxies_file or None)
        pool.max_per_proxy = max(1, int(settings.general.proxy_max_threads))
        assignments = ProxyAssignments()
        url = base_url.rstrip("/") + "/fp-audit"
        try:
            # Агент отдаётся локально: прокси часто блокируют fpjscdn.net, а
            # api.fpjs.io при этом доступен (проверено на мобильном прокси).
            bundle = await asyncio.to_thread(
                agent_bundle, settings.fingerprint.api_key
            )
            await self.bus.log(
                None,
                "Fingerprint: агент загружен локально (CDN профилю не нужен)"
                if bundle
                else "Fingerprint: локальная копия агента недоступна — страница "
                "попробует CDN, который может быть заблокирован прокси",
                "info" if bundle else "warn",
            )
            provider = build_provider(settings.browser)
            if pool.size == 0:
                await self.bus.log(
                    None,
                    "Fingerprint: пул прокси пуст — проверка пойдёт с прямого IP "
                    "(в фингерпринте будет ваш адрес)",
                    "warn",
                )
            probe_cache: dict[str, tuple[bool, str]] = {}
            for index, profile in enumerate(profiles, 1):
                if self._stop.is_set():
                    break
                self._state["current"] = profile.label
                proxy = None
                acquired = None
                if pool.size:
                    assigned = assignments.proxy_for(profile.id, pool)
                    acquired = pool.acquire(assigned.raw if assigned is not None else None)
                    if acquired is None:
                        self._state["failed"] += 1
                        self._state["current"] = None
                        await self.bus.log(
                            None,
                            f"Fingerprint {profile.label}: нет свободных прокси",
                            "warn",
                        )
                        continue
                    proxy = acquired
                session: BrowserSession | None = None
                try:
                    if proxy is not None:
                        known = probe_cache.get(proxy.raw)
                        if known is None:
                            known = await asyncio.to_thread(proxy_probe, proxy)
                            probe_cache[proxy.raw] = known
                            await self.bus.log(
                                None,
                                f"Fingerprint: прокси {proxy.masked()} — "
                                + (
                                    f"api.fpjs.io доступен ({known[1]})"
                                    if known[0]
                                    else f"api.fpjs.io недоступен ({known[1]})"
                                ),
                                "info" if known[0] else "warn",
                            )
                        if not known[0]:
                            raise RuntimeError(
                                f"прокси {proxy.masked()} не пропускает api.fpjs.io: {known[1]}"
                            )
                    session = await provider.open(
                        profile, proxy, timezone=timezone_for_proxy(proxy)
                    )
                    raw = await self._read_agent(session, url, settings)
                    if not raw.get("ok"):
                        detail = str(raw.get("error") or "агент не ответил")
                        raise RuntimeError(f"{_explain(detail)} · {detail[:140]}")
                    entry = _payload(raw)
                    if not entry["visitor_id"]:
                        raise RuntimeError("Fingerprint не вернул visitorId")
                    stored = record(profile.id, profile.label, entry)
                    self._state["done"] += 1
                    flags = []
                    if stored.get("incognito"):
                        flags.append("incognito")
                    if stored.get("headless"):
                        flags.append("headless")
                    if stored.get("stable") is False:
                        flags.append("ID менялся")
                    grade = (
                        f"{float(stored['confidence']):.2f}"
                        if isinstance(stored.get("confidence"), (int, float))
                        else "−"
                    )
                    await self.bus.log(
                        None,
                        f"Fingerprint {index}/{len(profiles)}: {profile.label} — "
                        f"ID {stored['visitor_id']}, уверенность {grade}, "
                        f"IP {stored.get('ip') or '—'}"
                        + (f" ({', '.join(flags)})" if flags else ""),
                        "success",
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._state["failed"] += 1
                    await self.bus.log(
                        None,
                        f"Fingerprint {profile.label}: {type(exc).__name__}: {exc}"[:400],
                        "error",
                    )
                finally:
                    if session is not None and provider is not None:
                        try:
                            await provider.close(session)
                        except Exception:  # noqa: BLE001
                            pass
                    if acquired is not None:
                        pool.release(acquired)
                    self._state["current"] = None
                if self._stop.is_set() or index >= len(profiles):
                    break
                await asyncio.sleep(2.0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._state["error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            self._state["running"] = False
            self._state["current"] = None
            self._state["finished_at"] = datetime.now().strftime("%H:%M:%S")
            self._task = None
            summary = snapshot()["summary"]
            await self.bus.log(
                None,
                "Fingerprint: проверено "
                f"{self._state['done']} из {self._state['total']}, "
                f"ошибок {self._state['failed']}, "
                f"связанных профилей {len(summary['linked_profiles'])}"
                + (" — профили склеены, смотрите настройки" if summary["linked_profiles"] else ""),
                "warn" if self._state["failed"] or summary["linked_profiles"] else "success",
            )

    async def _read_agent(
        self, session: BrowserSession, url: str, settings: AppSettings
    ) -> dict[str, Any]:
        page = session.page
        if (
            session.hwnd
            and not settings.browser.headless
            and not settings.browser.show_on_start
        ):
            # Не отвлекаем оператора окнами — как при прогреве.
            win_window.set_visible(session.hwnd, False)
            session.visible = False
        return await read_agent_page(page, url, self._stop)
