"""Память действий профиля: какие товары он уже лайкнул и добавил в корзину.

Ozon хранит избранное и корзину на аккаунте (или cookie-сессии). Если один и
тот же профиль повторно заходит на тот же SKU, кнопки уже активны, и слепой
клик по «сердечку» снимает лайк. Проверка DOM — основной способ, но она
зависит от вёрстки; эта память страхует от повторного переключения и
избавляет от лишних действий при target_runs > 1.

Файл: ``%APPDATA%/pf-automation/profile_actions.json``.

    {
      "version": 1,
      "profiles": {
        "profile-01": {
          "5188918259": {
            "like": "2026-11-29 21:19:28",
            "cart": "2026-11-29 21:11:35"
          }
        }
      }
    }
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import app_data_dir

STATE_VERSION = 1
KEEP_DAYS = 60
_LOCK = threading.Lock()


def actions_path() -> Path:
    return app_data_dir() / "profile_actions.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(actions_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STATE_VERSION, "profiles": {}}


def _save(data: dict[str, Any]) -> None:
    path = actions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _recent(value: Any, days: int = KEEP_DAYS) -> bool:
    if not value:
        return False
    try:
        when = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return datetime.now() - when < timedelta(days=days)


def already(profile_id: str, sku: str, action: str) -> bool:
    entry = _load()["profiles"].get(profile_id, {}).get(str(sku))
    if not isinstance(entry, dict):
        return False
    return _recent(entry.get(action))


def remember(profile_id: str, sku: str, action: str) -> None:
    with _LOCK:
        data = _load()
        profiles = data.setdefault("profiles", {})
        items = profiles.get(profile_id)
        items = items if isinstance(items, dict) else {}
        entry = items.get(str(sku))
        entry = entry if isinstance(entry, dict) else {}
        entry[action] = _stamp()
        items[str(sku)] = entry
        profiles[profile_id] = items
        data["version"] = STATE_VERSION
        _save(data)


def forget(profile_id: str) -> bool:
    with _LOCK:
        data = _load()
        if profile_id not in data["profiles"]:
            return False
        data["profiles"].pop(profile_id, None)
        _save(data)
        return True


def prune(days: int = KEEP_DAYS) -> int:
    """Удаляет записи старше ``days``; возвращает число вычищенных SKU."""
    removed = 0
    with _LOCK:
        data = _load()
        profiles: dict[str, Any] = data.get("profiles") or {}
        for profile_id in list(profiles):
            items = profiles.get(profile_id)
            if not isinstance(items, dict):
                profiles.pop(profile_id, None)
                continue
            for sku in list(items):
                entry = items.get(sku)
                if not isinstance(entry, dict) or not any(
                    _recent(value, days) for value in entry.values()
                ):
                    items.pop(sku, None)
                    removed += 1
            if not items:
                profiles.pop(profile_id, None)
        _save(data)
    return removed


def summary() -> dict[str, Any]:
    data = _load()
    items = [
        {"profile": key, "skus": len(value)}
        for key, value in sorted(data["profiles"].items())
        if isinstance(value, dict)
    ]
    return {"profiles": len(items), "items": items}
