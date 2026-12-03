"""Проверка обновлений по JSON-манифесту на сайте/виртуальном хостинге."""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.request
from datetime import datetime

from fastapi import APIRouter

from ..core.version import APP_VERSION, DEFAULT_UPDATE_URL, UPDATE_CHANNEL, version_key

router = APIRouter(prefix="/api/update", tags=["update"])

CACHE_TTL_SEC = 15 * 60
_cache: dict[str, object] = {"at": 0.0, "payload": None}


def _manifest_url() -> str:
    return (os.getenv("PF_UPDATE_URL") or DEFAULT_UPDATE_URL).strip()


def _fetch_manifest(url: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "user-agent": f"PulseMarket/{APP_VERSION}",
            "cache-control": "no-cache",
        },
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        raw = response.read(256 * 1024)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("манифест обновления должен быть JSON-объектом")
    return data


def _payload(manifest: dict | None, error: str | None = None) -> dict:
    latest = str((manifest or {}).get("version") or "").strip()
    available = bool(latest) and version_key(latest) > version_key(APP_VERSION)
    return {
        "current": APP_VERSION,
        "channel": UPDATE_CHANNEL,
        "manifest_url": _manifest_url(),
        "latest": latest or None,
        "available": available,
        "download_url": (manifest or {}).get("download_url"),
        "notes": (manifest or {}).get("notes"),
        "published_at": (manifest or {}).get("published_at"),
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "error": error,
    }


@router.get("")
async def check_update(force: bool = False) -> dict:
    """Сравнивает текущую версию с latest.json на сайте обновлений."""
    now = time.time()
    cached = _cache.get("payload")
    if not force and isinstance(cached, dict) and now - float(_cache["at"] or 0) < CACHE_TTL_SEC:
        return cached

    try:
        manifest = await asyncio.to_thread(_fetch_manifest, _manifest_url())
        payload = _payload(manifest)
    except Exception as exc:  # noqa: BLE001 — недоступный сайт не должен мешать работе
        payload = _payload(None, f"{type(exc).__name__}: {exc}"[:300])
    _cache["at"] = now
    _cache["payload"] = payload
    return payload
