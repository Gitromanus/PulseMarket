"""Версия приложения и канал обновлений."""

from __future__ import annotations

import os
import re

APP_VERSION = "0.1.0-beta.1"
UPDATE_CHANNEL = "beta"
DEFAULT_UPDATE_URL = os.getenv(
    "PF_UPDATE_URL",
    "https://pulsemarket.app/updates/beta/latest.json",
)


def version_key(value: str) -> tuple:
    """Ключ сравнения semver, включая beta/rc-суффиксы."""
    text = (value or "").strip().lower().lstrip("v")
    main, _, prerelease = text.partition("-")
    numbers = [int(part) for part in re.findall(r"\d+", main)[:3]]
    while len(numbers) < 3:
        numbers.append(0)
    if not prerelease:
        # Финальный релиз новее любой его беты.
        return (tuple(numbers), 1, ())
    parts: list[tuple[int, object]] = []
    for token in prerelease.split("."):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token))
    return (tuple(numbers), 0, tuple(parts))
