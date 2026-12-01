"""Пустая капча Ozon: отличаем 403-заглушку от отрисованного пазла."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.flows.ozon import _challenge_blank, _challenge_ip  # noqa: E402


class FakePage:
    def __init__(self, state: dict, ip: str = "") -> None:
        self.state = state
        self.ip = ip

    async def evaluate(self, script: str):
        if "captcha-ip" in script:
            return self.ip
        return self.state


def test_blank_challenge() -> None:
    page = FakePage({"slider": True, "text": 0, "image": 0, "puzzle": 0}, ip="178.176.82.204")
    assert asyncio.run(_challenge_blank(page)) is True
    assert asyncio.run(_challenge_ip(page)) == "178.176.82.204"


def test_rendered_challenge() -> None:
    page = FakePage({"slider": True, "text": 48, "image": 320, "puzzle": 80})
    assert asyncio.run(_challenge_blank(page)) is False


def test_blank_challenge_with_hint_text() -> None:
    """Подсказка видна, но картинки не загрузились — это всё ещё блок по IP."""
    page = FakePage({"slider": True, "text": 48, "image": 0, "puzzle": 0})
    assert asyncio.run(_challenge_blank(page)) is True


def test_js_challenge_is_not_blank() -> None:
    """Antibot Challenge Page (proof-of-work) не имеет #captcha-container."""
    page = FakePage({"slider": False, "text": 0, "image": 0, "puzzle": 0})
    assert asyncio.run(_challenge_blank(page)) is False
