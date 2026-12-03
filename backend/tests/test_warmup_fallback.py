"""Прогрев: заблокированный прокси заменяется другим из пула."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser.profiles import Profile  # noqa: E402
from app.core import warmup  # noqa: E402
from app.core.config import AppSettings  # noqa: E402
from app.core.events import EventBus  # noqa: E402
from app.flows.base import ScenarioError  # noqa: E402

RAW1 = "http://1.1.1.1:1111"
RAW2 = "http://2.2.2.2:2222"


class FakeProvider:
    def __init__(self) -> None:
        self.opened: list[str | None] = []
        self.closed = 0

    async def open(self, profile, proxy, timezone=None):
        self.opened.append(proxy.raw if proxy is not None else None)
        return SimpleNamespace(
            external_id=f"saved-{len(self.opened)}",
            kind="shardx",
        )

    async def close(self, session) -> None:
        self.closed += 1


def test_blocked_proxy_falls_back(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    proxy_file = tmp_path / "proxies.txt"
    proxy_file.write_text(f"{RAW1}\n{RAW2}\n", encoding="utf-8")

    settings = AppSettings()
    settings.general.proxies_file = str(proxy_file)
    settings.general.proxy_max_threads = 1
    settings.browser.provider = "shardx"

    profile = Profile(folder=tmp_path / "p1", kind="active", id="profile-01")
    profile.folder.mkdir()

    provider = FakeProvider()
    monkeypatch.setattr(warmup, "build_provider", lambda browser: provider)
    monkeypatch.setattr(warmup, "timezone_for_proxy", lambda proxy: None)
    monkeypatch.setattr(
        warmup,
        "rotate_for_proxy",
        lambda settings, proxy: {"ok": False, "mode": "timer", "error": "timer"},
    )

    calls: list[str] = []

    async def fake_browse(self, session, settings):
        calls.append(1)
        if len(calls) == 1:
            raise ScenarioError("ozon_blocked", "пустая капча")

    monkeypatch.setattr(warmup.WarmupManager, "_browse", fake_browse)

    manager = warmup.WarmupManager(EventBus())
    asyncio.run(manager._run(settings, [profile]))

    status = manager.status()
    # Прокси не закреплён за профилем: первый заход берёт любой из пула,
    # а после блока прогрев переключается на второй (другой) адрес.
    assert len(provider.opened) == 2
    assert set(provider.opened) == {RAW1, RAW2}
    assert provider.opened[0] != provider.opened[1]
    assert provider.closed == 2
    assert status["done"] == 1
    assert status["failed"] == 0
