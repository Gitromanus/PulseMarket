"""Учёт профилей, отработавших SKU.

Успешный прогон закрепляет профиль за SKU: для этого товара он больше не
берётся, но остаётся доступным для других SKU. Файл:
``%APPDATA%/pf-automation/sku_usage.json``.

    {
      "version": 1,
      "skus": {
        "5188918259": {
          "profile-01": {"at": "2026-11-30 00:12:00", "run_id": 123}
        }
      }
    }
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import app_data_dir

STATE_VERSION = 1
_LOCK = threading.Lock()


def usage_path() -> Path:
    return app_data_dir() / "sku_usage.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(usage_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("skus"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STATE_VERSION, "skus": {}}


def _save(data: dict[str, Any]) -> None:
    path = usage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def used(sku: str) -> set[str]:
    if not sku:
        return set()
    profiles = _load()["skus"].get(sku)
    if not isinstance(profiles, dict):
        return set()
    return {name for name in profiles if isinstance(name, str)}


def mark(profile_id: str, sku: str, run_id: int | None = None) -> None:
    if not profile_id or not sku:
        return
    with _LOCK:
        data = _load()
        skus: dict[str, Any] = data.setdefault("skus", {})
        profiles = skus.get(sku)
        profiles = profiles if isinstance(profiles, dict) else {}
        profiles[profile_id] = {
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "run_id": run_id,
        }
        skus[sku] = profiles
        data["version"] = STATE_VERSION
        _save(data)


def forget_profile(profile_id: str) -> int:
    """Убирает профиль из всех SKU (например, при удалении профиля)."""
    removed = 0
    with _LOCK:
        data = _load()
        for sku, profiles in list((data.get("skus") or {}).items()):
            if not isinstance(profiles, dict):
                continue
            if profile_id in profiles:
                profiles.pop(profile_id, None)
                removed += 1
            if not profiles:
                data["skus"].pop(sku, None)
        if removed:
            _save(data)
    return removed


def reset_sku(sku: str) -> int:
    """Сбрасывает отметки всех профилей по SKU (при «начать заново»)."""
    if not sku:
        return 0
    with _LOCK:
        data = _load()
        profiles = data.get("skus", {}).pop(sku, None)
        if profiles is None:
            return 0
        _save(data)
        return len(profiles) if isinstance(profiles, dict) else 0


def summary() -> dict[str, list[str]]:
    data = _load()
    return {
        sku: sorted(profiles)
        for sku, profiles in data.get("skus", {}).items()
        if isinstance(profiles, dict) and profiles
    }


def profile_history(profile_id: str) -> list[dict[str, Any]]:
    """История профиля по старым отметкам SKU (до появления runs.profile_name)."""
    data = _load()
    result: list[dict[str, Any]] = []
    for sku, profiles in (data.get("skus") or {}).items():
        entry = profiles.get(profile_id) if isinstance(profiles, dict) else None
        if not isinstance(entry, dict):
            continue
        result.append({"sku": sku, "at": entry.get("at")})
    return sorted(result, key=lambda item: str(item.get("at") or ""), reverse=True)
