"""Сводка отпечатка для лога «Важные»."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser.fp_report import fingerprint_lines, format_fingerprint  # noqa: E402


def _session(page=None, fingerprint: str = ""):
    return SimpleNamespace(
        kind="camoufox",
        page=page,
        fingerprint=fingerprint,
        profile=SimpleNamespace(label="profile-01"),
    )


def test_format_fingerprint_details() -> None:
    session = _session()
    lines = format_fingerprint(
        session,
        {
            "screen": "1920x1080",
            "avail": "1920x1040",
            "viewport": "1912x975",
            "dpr": 1,
            "colorDepth": 24,
            "cores": 20,
            "memory": 8,
            "gpu": {
                "vendor": "Google Inc. (Intel)",
                "renderer": "ANGLE (Intel, Intel(R) UHD Graphics 630)",
            },
            "platform": "Win32",
            "language": "ru-RU",
            "timezone": "Europe/Moscow",
            "touch": 0,
            "ua": "Mozilla/5.0 Firefox/140.0",
        },
    )
    text = "\n".join(lines)
    assert "профиль-01" not in text  # метка профиля, а не подпись
    assert "profile-01 (camoufox)" in text
    assert "экран 1920x1080" in text
    assert "окно 1912x975 @1" in text
    assert "цвет 24 бит" in text
    assert "ядра 20" in text
    assert "память 8 ГБ" in text
    assert "Google Inc. (Intel)" in text
    assert "Intel(R) UHD Graphics 630" in text
    assert "язык ru-RU" in text
    assert "пояс Europe/Moscow" in text
    assert "UA Mozilla/5.0 Firefox/140.0" in text


def test_format_fingerprint_handles_missing_values() -> None:
    lines = format_fingerprint(_session(fingerprint="engine"), {})
    assert lines == ["Отпечаток profile-01 (camoufox): engine"]


class FakePage:
    def __init__(self, data=None, error: Exception | None = None) -> None:
        self.data = data
        self.error = error

    async def evaluate(self, _script: str):
        if self.error is not None:
            raise self.error
        return self.data


def test_fingerprint_lines_probes_page() -> None:
    session = _session(FakePage({"screen": "1366x768", "cores": 4}))
    lines = asyncio.run(fingerprint_lines(session))
    assert any("экран 1366x768" in line for line in lines)
    assert any("ядра 4" in line for line in lines)


def test_fingerprint_lines_falls_back_to_provider() -> None:
    session = _session(FakePage(error=RuntimeError("no page")), fingerprint="Camoufox")
    lines = asyncio.run(fingerprint_lines(session))
    assert lines == ["Отпечаток profile-01 (camoufox): Camoufox"]


def test_fingerprint_lines_prefers_provider_data() -> None:
    session = _session(
        FakePage(
            {
                "screen": "1366x768",
                "cores": 4,
                "timezone": "Europe/Moscow",
                "language": "ru-RU",
            }
        )
    )
    session.fingerprint_data = {
        "screen": "1920x1080",
        "cores": 20,
        "timezone": "America/Toronto",
        "language": "en-US",
    }
    lines = asyncio.run(fingerprint_lines(session))
    assert any("экран 1920x1080" in line for line in lines)
    assert any("ядра 20" in line for line in lines)
    assert not any("1366x768" in line for line in lines)
    # Гео/локаль могут быть переопределены geoip: показываем живые значения.
    assert any("пояс Europe/Moscow" in line for line in lines)
    assert any("язык ru-RU" in line for line in lines)


