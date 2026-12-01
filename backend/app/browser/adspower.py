"""AdsPower Local API: профиль AdsPower на каждый профиль приложения.

Зачем отдельный провайдер, а не `cdp`: `cdp_endpoint` — один адрес на всех,
значит все потоки сидели бы в одном браузере AdsPower и делили куки и
отпечаток. Здесь у каждого нашего профиля свой AdsPower-профиль:

  * создаётся автоматически при первом запуске (прокси из пула, отпечаток
    генерирует AdsPower: canvas/audio/webgl с шумом, random webgl matching,
    random screen, разные ядра/память);
  * соответствие «наш профиль → user_id AdsPower» хранится в
    ``adspower.json`` и переживает перезапуски;
  * ``browser/start`` отдаёт ``ws.puppeteer``, к нему подключаемся
    ``connect_over_cdp``; при закрытии вызываем ``browser/stop``.

Документация: https://localapi-doc-en.adspower.com/
Ключ: AdsPower → Настройки → API (Local API) → API Key.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import BrowserSettings, app_data_dir
from .profiles import Profile
from .proxies import Proxy

DEFAULT_API = "http://127.0.0.1:50325"
STORE_VERSION = 1
_LOCK = threading.Lock()


class AdsPowerError(RuntimeError):
    """Ошибка AdsPower: текст пригоден для показа оператору."""


def _map_path() -> Path:
    return app_data_dir() / "adspower.json"


def _load_map() -> dict[str, Any]:
    path = _map_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STORE_VERSION, "profiles": {}}


def _save_map(data: dict[str, Any]) -> None:
    path = _map_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def mapped(profile_id: str) -> dict[str, Any] | None:
    entry = _load_map()["profiles"].get(profile_id)
    return entry if isinstance(entry, dict) and entry.get("user_id") else None


def mapping_summary() -> dict[str, Any]:
    profiles = _load_map()["profiles"]
    return {
        "mapped": sum(1 for item in profiles.values() if isinstance(item, dict)),
        "items": [
            {
                "profile": key,
                "user_id": value.get("user_id"),
                "proxy": value.get("proxy"),
                "created_at": value.get("created_at"),
            }
            for key, value in sorted(profiles.items())
            if isinstance(value, dict)
        ],
    }


# ---------- HTTP ----------


def _request(
    settings: BrowserSettings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    base = (settings.adspower_api or DEFAULT_API).rstrip("/")
    url = f"{base}{path}"
    headers = {"accept": "application/json"}
    key = (settings.adspower_key or "").strip()
    if key:
        headers["authorization"] = f"Bearer {key}"
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    if body is not None:
        headers["content-type"] = "application/json"
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except OSError:
            pass
        raise AdsPowerError(
            f"AdsPower ответил HTTP {exc.code} на {path.split('?')[0]} {detail}".strip()
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AdsPowerError(
            f"AdsPower недоступен по {base}: запустите приложение AdsPower "
            f"({type(exc).__name__}: {exc})"
        ) from exc
    try:
        answer = json.loads(raw or "{}")
    except ValueError as exc:
        raise AdsPowerError("AdsPower вернул некорректный JSON") from exc
    if not isinstance(answer, dict):
        raise AdsPowerError("AdsPower вернул некорректный ответ")
    if answer.get("code") not in (0, None):
        message = str(answer.get("msg") or "AdsPower отклонил запрос")
        if "api-key" in message.lower():
            message = (
                "AdsPower требует API-ключ: Настройки → API (Local API) → "
                "включите и скопируйте ключ в настройки приложения"
            )
        raise AdsPowerError(message)
    return answer


def status(settings: BrowserSettings) -> dict[str, Any]:
    """Проверка без побочных эффектов: жив ли AdsPower и принят ли ключ."""
    try:
        probes = _request(settings, "GET", "/status", timeout=5)
        page = _request(
            settings, "GET", "/api/v1/user/list?page=1&page_size=100", timeout=15
        )
        payload = page.get("data") or {}
        rows = payload.get("list") if isinstance(payload, dict) else None
        total = payload.get("total") if isinstance(payload, dict) else None
        if total is None and isinstance(rows, list):
            total = len(rows)
        return {
            "ok": True,
            "reachable": True,
            "key_ok": True,
            "total": total,
            "probe": probes.get("msg"),
            **mapping_summary(),
        }
    except AdsPowerError as exc:
        return {"ok": False, "reachable": False, "key_ok": False, "error": str(exc)}


# ---------- профили ----------


def _proxy_config(proxy: Proxy | None) -> dict[str, str]:
    if proxy is None:
        return {"proxy_soft": "no_proxy"}
    parsed = urllib.parse.urlparse(proxy.server)
    scheme = parsed.scheme.lower()
    proxy_type = "socks5" if scheme.startswith("socks") else "http"
    data = {
        "proxy_soft": "other",
        "proxy_type": proxy_type,
        "proxy_host": parsed.hostname or "",
        "proxy_port": str(parsed.port or ""),
    }
    if proxy.username:
        data["proxy_user"] = proxy.username
    if proxy.password:
        data["proxy_password"] = proxy.password
    return data


def _fingerprint_config(settings: BrowserSettings, profile: Profile) -> dict[str, Any]:
    # Ядра/память берём из нашего пресета профиля, чтобы они не повторялись;
    # остальное (screen, webgl, canvas, audio, шрифты) AdsPower разводит сам.
    from .fingerprints import device_for

    device = device_for(profile.id)
    # AdsPower принимает только 2/4/6/8/16; 12 из наших пресетов приводим к 8.
    hardware = str(device.hardware)
    if hardware not in {"2", "4", "6", "8", "16"}:
        hardware = "8"
    data: dict[str, Any] = {
        "automatic_timezone": "1",
        "language_switch": "1",
        "webrtc": "disabled",
        "screen_resolution": "random",
        "canvas": "1",
        "webgl_image": "1",
        "webgl": "3",
        "audio": "1",
        "fonts": ["all"],
        "media_devices": "1",
        "client_rects": "1",
        "device_name_switch": "1",
        "speech_switch": "1",
        "scan_port_type": "1",
        "flash": "block",
        "hardware_concurrency": hardware,
        "device_memory": str(device.memory),
    }
    locale = (settings.locale or "").strip()
    if locale:
        data["language"] = [locale, locale.split("-")[0]]
    return data


def _name(settings: BrowserSettings, profile: Profile) -> str:
    prefix = (settings.adspower_prefix or "").strip()
    return f"{prefix}{profile.label}"[:100]


def create_profile(
    settings: BrowserSettings, profile: Profile, proxy: Proxy | None
) -> str:
    payload = {
        "name": _name(settings, profile),
        "group_id": str(settings.adspower_group or "0"),
        "remark": f"PulseMarket · {profile.id}",
        "user_proxy_config": _proxy_config(proxy),
        "fingerprint_config": _fingerprint_config(settings, profile),
    }
    answer = _request(settings, "POST", "/api/v1/user/create", payload, timeout=60)
    user_id = str((answer.get("data") or {}).get("id") or "").strip()
    if not user_id:
        raise AdsPowerError("AdsPower создал профиль, но не вернул его id")
    return user_id


def update_proxy(settings: BrowserSettings, user_id: str, proxy: Proxy | None) -> None:
    _request(
        settings,
        "POST",
        "/api/v1/user/update",
        {"user_id": user_id, "user_proxy_config": _proxy_config(proxy)},
        timeout=30,
    )


def ensure_profile(
    settings: BrowserSettings, profile: Profile, proxy: Proxy | None
) -> str:
    """Возвращает user_id AdsPower, создавая профиль при первом обращении."""
    with _LOCK:
        data = _load_map()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        entry = profiles.get(profile.id)
        if isinstance(entry, dict) and entry.get("user_id"):
            user_id = str(entry["user_id"])
            # Прокси в пуле мог смениться (перераспределение) — синхронизируем.
            current = entry.get("proxy")
            wanted = proxy.raw if proxy else ""
            if current != wanted:
                try:
                    update_proxy(settings, user_id, proxy)
                    entry["proxy"] = wanted
                    _save_map(data)
                except AdsPowerError:
                    pass  # не блокируем запуск: отпечаток важнее конфига прокси
            return user_id

        user_id = create_profile(settings, profile, proxy)
        profiles[profile.id] = {
            "user_id": user_id,
            "label": profile.label,
            "proxy": proxy.raw if proxy else "",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _save_map(data)
        return user_id


def start_browser(settings: BrowserSettings, user_id: str, headless: bool = False) -> str:
    """Запускает профиль и возвращает CDP-адрес (ws://)."""
    query = urllib.parse.urlencode(
        {
            "user_id": user_id,
            "ip_tab": "0",
            "cdp_mask": "1",
            "headless": "1" if headless else "0",
        }
    )
    answer = _request(settings, "GET", f"/api/v1/browser/start?{query}", timeout=120)
    payload = answer.get("data") or {}
    ws = payload.get("ws") or {}
    endpoint = str(ws.get("puppeteer") or "").strip()
    if not endpoint:
        port = payload.get("debug_port")
        endpoint = f"http://127.0.0.1:{port}" if port else ""
    if not endpoint:
        raise AdsPowerError("AdsPower запустил профиль, но не вернул CDP-адрес")
    return endpoint


def stop_browser(settings: BrowserSettings, user_id: str) -> None:
    _request(
        settings,
        "GET",
        f"/api/v1/browser/stop?{urllib.parse.urlencode({'user_id': user_id})}",
        timeout=60,
    )


def forget(profile_id: str) -> bool:
    """Забывает соответствие (профиль AdsPower остаётся в аккаунте)."""
    with _LOCK:
        data = _load_map()
        if profile_id not in data["profiles"]:
            return False
        data["profiles"].pop(profile_id, None)
        _save_map(data)
        return True


# ---------- уже открытые профили (работает и на Free-тарифе) ----------
#
# Без Local API нельзя запустить профиль программно, но AdsPower всё равно
# поднимает SunBrowser с отладочным портом и пишет его в DevToolsActivePort
# рядом с кэшем профиля. Этого достаточно, чтобы подключиться по CDP к
# профилю, открытому вручную.

_PROFILE_URL = re.compile(r"start\.adspower\.net/\?id=([A-Za-z0-9_-]+)")


def devtools_roots() -> list[Path]:
    roots = [
        Path("C:/.ADSPOWER_GLOBAL/cache"),
        Path(os.getenv("LOCALAPPDATA") or "") / "adspower_global" / "cwd_global",
        Path(os.getenv("APPDATA") or "") / "adspower_global",
    ]
    seen: list[Path] = []
    for root in roots:
        if str(root) and root not in seen:
            seen.append(root)
    return seen


def parse_devtools_file(text: str) -> tuple[int, str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValueError("DevToolsActivePort: ожидались две строки")
    return int(lines[0]), lines[1]


def profile_id_from_urls(urls: list[str]) -> str:
    for url in urls:
        match = _PROFILE_URL.search(url)
        if match:
            return match.group(1)
    return ""


def _devtools_files(root: Path) -> list[Path]:
    try:
        files = list(root.glob("*/DevToolsActivePort"))
        if files:
            return files
        return list(root.rglob("DevToolsActivePort"))[:20]
    except OSError:
        return []


def discover_open(
    roots: list[Path] | None = None, timeout: float = 2.0
) -> list[dict[str, Any]]:
    """Список открытых браузеров AdsPower: порт, ws-адрес, id профиля."""
    found: dict[str, dict[str, Any]] = {}
    for root in roots if roots is not None else devtools_roots():
        if not str(root).strip() or not root.exists():
            continue
        for path in _devtools_files(root):
            try:
                port, ws_path = parse_devtools_file(path.read_text(encoding="utf-8"))
                mtime = path.stat().st_mtime
            except (OSError, ValueError):
                continue
            ws = f"ws://127.0.0.1:{port}{ws_path}"
            found[ws] = {
                "port": port,
                "ws": ws,
                "dir": str(path.parent),
                "profile_id": path.parent.name,
                "updated_at": mtime,
            }

    items: list[dict[str, Any]] = []
    for entry in found.values():
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{entry['port']}/json/version", timeout=timeout
            ) as response:
                info = json.loads(response.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 — порт мог закрыться
            continue
        entry["browser"] = info.get("Browser") if isinstance(info, dict) else None
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{entry['port']}/json/list", timeout=timeout
            ) as response:
                pages = json.loads(response.read().decode("utf-8", errors="replace"))
            urls = [str(page.get("url") or "") for page in pages if isinstance(page, dict)]
            profile_id = profile_id_from_urls(urls)
            if profile_id:
                entry["profile_id"] = profile_id
        except Exception:  # noqa: BLE001
            pass
        entry["updated_at"] = datetime.fromtimestamp(entry["updated_at"]).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        items.append(entry)
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return items


def find_open(profile_id: str | None = None) -> dict[str, Any] | None:
    items = discover_open()
    if profile_id:
        for item in items:
            if item.get("profile_id") == profile_id:
                return item
        return None
    return items[0] if items else None

