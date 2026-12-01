"""Camoufox: стабильный отпечаток на профиль, прокси и закрытие."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser.profiles import Profile  # noqa: E402
from app.browser.providers import CamoufoxProvider  # noqa: E402
from app.browser.proxies import parse_proxy  # noqa: E402
from app.core.config import BrowserSettings  # noqa: E402


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[object] = []

    async def new_page(self):
        page = SimpleNamespace(url="about:blank")
        self.pages.append(page)
        return page

    async def close(self) -> None:
        return None


class FakeHandle:
    last: "FakeHandle | None" = None

    def __init__(self, **options) -> None:
        self.options = options
        self.closed = False
        self.context = FakeContext()
        FakeHandle.last = self

    async def __aenter__(self):
        return self.context

    async def __aexit__(self, *args) -> None:
        self.closed = True


def _install_fake(monkeypatch) -> dict:
    calls = {"generated": 0}

    def generate_fingerprint(**kwargs):
        calls["generated"] += 1
        calls["kwargs"] = kwargs
        return {"ua": "test", "screen": {"width": 1920}}

    async_api = types.ModuleType("camoufox.async_api")
    async_api.AsyncCamoufox = FakeHandle
    fingerprints = types.ModuleType("camoufox.fingerprints")
    fingerprints.generate_fingerprint = generate_fingerprint
    monkeypatch.setitem(sys.modules, "camoufox.async_api", async_api)
    monkeypatch.setitem(sys.modules, "camoufox.fingerprints", fingerprints)
    return calls


def test_open_persists_fingerprint(tmp_path: Path, monkeypatch) -> None:
    calls = _install_fake(monkeypatch)
    settings = BrowserSettings()
    settings.headless = False
    settings.locale = "ru-RU"
    provider = CamoufoxProvider(settings)
    profile = Profile(folder=tmp_path / "profile-01", kind="active", id="profile-01")
    proxy = parse_proxy("http://user:pass@1.2.3.4:8080")
    assert proxy is not None

    session = asyncio.run(provider.open(profile, proxy))
    options = FakeHandle.last.options
    assert options["headless"] is False
    assert options["os"] == "windows"
    assert options["humanize"] is True
    assert options["persistent_context"] is True
    assert options["user_data_dir"] == str(profile.folder / "camoufox")
    assert options["proxy"] == {
        "server": proxy.server,
        "username": "user",
        "password": "pass",
    }
    assert options["geoip"] is True
    assert options["locale"] == "ru-RU"
    assert options["fingerprint"] == {"ua": "test", "screen": {"width": 1920}}
    assert session.kind == "camoufox"
    assert session.page is not None
    assert calls["generated"] == 1

    saved = profile.folder / "camoufox" / "fingerprint.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["ua"] == "test"

    asyncio.run(provider.close(session))
    assert FakeHandle.last.closed is True

    # Повторный запуск не генерирует новый отпечаток.
    session2 = asyncio.run(provider.open(profile, None))
    assert calls["generated"] == 1
    assert FakeHandle.last.options["geoip"] is False
    assert FakeHandle.last.options["proxy"] is None
    asyncio.run(provider.close(session2))
