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


def test_report_from_fingerprint() -> None:
    report = CamoufoxProvider._report(
        {
            "navigator": {
                "hardwareConcurrency": 12,
                "deviceMemory": "undefined",
                "language": "ru-RU",
                "platform": "Win32",
                "maxTouchPoints": 0,
                "userAgent": "Mozilla/5.0 Firefox/140.0",
            },
            "screen": {
                "width": 1920,
                "height": 1080,
                "availWidth": 1920,
                "availHeight": 1040,
                "colorDepth": 24,
            },
            "window": {
                "innerWidth": 1912,
                "innerHeight": 975,
                "devicePixelRatio": 1,
            },
            "intl": {"timeZone": "Europe/Moscow"},
            "gpu": {"vendor": "Google Inc. (Intel)", "renderer": "ANGLE (Intel)"},
        }
    )
    assert report["screen"] == "1920x1080"
    assert report["avail"] == "1920x1040"
    assert report["viewport"] == "1912x975"
    assert report["cores"] == 12
    assert "memory" not in report
    assert report["timezone"] == "Europe/Moscow"
    assert report["gpu"] == {
        "vendor": "Google Inc. (Intel)",
        "renderer": "ANGLE (Intel)",
    }


def test_custom_storage_dir(tmp_path: Path, monkeypatch) -> None:
    _install_fake(monkeypatch)
    settings = BrowserSettings()
    settings.headless = False
    settings.camoufox_dir = str(tmp_path / "camoufox-profiles")
    provider = CamoufoxProvider(settings)
    profile = Profile(
        folder=tmp_path / "app-data" / "profile-07",
        kind="active",
        id="profile-07",
    )

    session = asyncio.run(provider.open(profile, None))
    expected = tmp_path / "camoufox-profiles" / "profile-07"
    assert FakeHandle.last.options["user_data_dir"] == str(expected)
    assert (expected / "fingerprint.json").exists()
    # Папка приложения не должна использоваться как user-data-dir.
    assert not (profile.folder / "camoufox").exists()
    asyncio.run(provider.close(session))


def test_storage_dir_expands_env(tmp_path: Path, monkeypatch) -> None:
    _install_fake(monkeypatch)
    monkeypatch.setenv("PF_TEST_CF_DIR", str(tmp_path / "other-disk"))
    settings = BrowserSettings()
    settings.camoufox_dir = "%PF_TEST_CF_DIR%/cf"
    provider = CamoufoxProvider(settings)
    profile = Profile(folder=tmp_path / "profile-09", kind="active", id="profile-09")

    session = asyncio.run(provider.open(profile, None))
    assert FakeHandle.last.options["user_data_dir"] == str(
        tmp_path / "other-disk" / "cf" / "profile-09"
    )
    asyncio.run(provider.close(session))
