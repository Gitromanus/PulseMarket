"""ShardBrowser (SDK ``shardx``): локальный антидетект без лимита профилей.

ShardBrowser — патченный Chromium с подменой отпечатка в C++ (WebGL, WebGPU,
шрифты, Client Hints, TLS, WebRTC), бесплатный для мультиаккаунтинга. Python-
SDK ``shardx`` скачивает движок и библиотеку из 220 реальных устройств при
первом запуске, а дальше держит каждый профиль в отдельной папке: стабильный
отпечаток, куки и IndexedDB.

Здесь — тонкая обёртка под наш ``ProfileStore``: локальный профиль приложения
один раз превращается в сохранённый профиль ShardBrowser (id в ``shardx.json``)
и дальше переоткрывается по этому id. Никаких API-ключей и лимитов, в отличие
от AdsPower.
"""

from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import BrowserSettings, app_data_dir
from .profiles import Profile
from .proxies import Proxy

_MAPPING_LOCK = threading.Lock()
_ACTIVE: dict[str, Any] = {}
_SDK: Any = None


def _browser(settings: Any) -> BrowserSettings:
    """Провайдер получает BrowserSettings, API — AppSettings: принимаем оба."""
    inner = getattr(settings, "browser", None)
    return inner if isinstance(inner, BrowserSettings) else settings


class ShardXError(RuntimeError):
    pass


def mapping_path() -> Path:
    return app_data_dir() / "shardx.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(mapping_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": 1, "profiles": {}}


def _save(data: dict[str, Any]) -> None:
    path = mapping_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def entry(profile_id: str) -> dict[str, Any] | None:
    value = _load()["profiles"].get(profile_id)
    return value if isinstance(value, dict) else None


def save_entry(profile_id: str, saved_id: str, platform: str = "") -> None:
    with _MAPPING_LOCK:
        data = _load()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        existing = profiles.get(profile_id)
        existing = existing if isinstance(existing, dict) else {}
        profiles[profile_id] = {
            "id": saved_id,
            "platform": platform or existing.get("platform") or "",
            "created_at": existing.get("created_at")
            or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        data["version"] = 1
        _save(data)


def forget(profile_id: str) -> bool:
    with _MAPPING_LOCK:
        data = _load()
        if profile_id not in data["profiles"]:
            return False
        data["profiles"].pop(profile_id, None)
        _save(data)
        return True


def all_mapped() -> dict[str, Any]:
    return dict(_load()["profiles"])


def _ensure_utf8_stdout() -> None:
    """SDK печатает «profile … → path»; на Windows cp1251 это падает.

    Переводим стандартные потоки в UTF-8 с заменой символов: для логов и
    консоли это безопасно, а UnicodeEncodeError из недр SDK больше не валит
    запуск браузера.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — нет потока/старая версия Python
            pass


def _sdk(settings: Any) -> Any:
    global _SDK
    if _SDK is None:
        _ensure_utf8_stdout()
        try:
            from shardx import ShardX  # type: ignore[import-not-found]
        except ImportError:
            raise ShardXError(
                "Пакет shardx не установлен. Выполните: pip install shardx"
            ) from None
        browser = _browser(settings)
        cache_dir = (browser.shardx_cache_dir or "").strip() or None
        profiles_dir = app_data_dir() / "shardx-profiles"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        _SDK = ShardX(cache_dir=cache_dir, profiles_dir=str(profiles_dir))
    return _SDK


def _proxy_url(proxy: Proxy | None) -> str | None:
    if proxy is None:
        return None
    raw = proxy.raw.strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw


def launch_profile(
    settings: Any,
    profile: Profile,
    proxy: Proxy | None,
    headless: bool,
) -> tuple[str, str]:
    """Открывает сохранённый профиль ShardBrowser и возвращает (id, cdp_url).

    Блокирующий вызов (первый запуск качает движок ~200 МБ) — вызывать через
    ``asyncio.to_thread``. ``settings`` — ``AppSettings`` или ``BrowserSettings``.
    """
    sdk = _sdk(settings)
    browser = _browser(settings)
    saved = entry(profile.id)
    saved_profile = None
    if saved is not None:
        try:
            saved_profile = sdk.open_profile(str(saved["id"]))
        except FileNotFoundError:
            saved_profile = None
        except Exception:  # noqa: BLE001 — битый profile.json: создаём заново
            saved_profile = None

    if saved_profile is None:
        platform = (browser.shardx_platform or "").strip() or None
        try:
            saved_profile = sdk.create_profile(platform=platform)
        except Exception as exc:  # noqa: BLE001
            raise ShardXError(f"ShardBrowser: не удалось создать профиль: {exc}") from exc
        save_entry(profile.id, str(saved_profile.id), platform or "")

    try:
        session = sdk.launch(
            saved_profile,
            proxy=_proxy_url(proxy),
            cdp=True,
            headless=headless,
            hide_profile_name=True,
        )
    except Exception as exc:  # noqa: BLE001
        raise ShardXError(f"ShardBrowser: {str(exc).splitlines()[0][:300]}") from exc

    endpoint = str(getattr(session, "cdp_url", "") or "")
    if not endpoint:
        try:
            session.stop()
        except Exception:  # noqa: BLE001
            pass
        raise ShardXError(
            "ShardBrowser не отдал CDP-эндпоинт: профиль уже открыт в другом "
            "окне (закройте его) или движок не стартовал"
        )

    _ACTIVE[str(saved_profile.id)] = session
    return str(saved_profile.id), endpoint


def stop_profile(saved_id: str) -> None:
    session = _ACTIVE.pop(saved_id, None)
    if session is None:
        return
    try:
        session.stop()
    except Exception:  # noqa: BLE001 — процесс мог закрыться сам
        pass


def delete_saved(settings: Any, profile_id: str) -> None:
    """Удаляет профиль ShardBrowser вместе с куками и кэшем."""
    saved = entry(profile_id)
    forget(profile_id)
    if saved is None:
        return
    stop_profile(str(saved.get("id")))
    try:
        _sdk(settings).delete_profile(str(saved["id"]))
    except Exception:  # noqa: BLE001 — движок может быть не установлен
        pass


def status(settings: Any) -> dict[str, Any]:
    try:
        sdk = _sdk(settings)
        saved = sdk.list_saved_profiles()
        return {
            "ok": True,
            "profiles": len(saved),
            "mapped": len(all_mapped()),
            "active": len(_ACTIVE),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}
