"""Прогрев профилей: история в warmup.json и выбор кандидатов.

Запуск:

    cd backend
    python -m pytest tests/test_warmup.py -q
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import warmup  # noqa: E402
from app.core.config import AppSettings  # noqa: E402
from app.core.events import EventBus  # noqa: E402


def _settings(tmp_path: Path, repeat_days: int = 7) -> AppSettings:
    active = tmp_path / "active"
    active.mkdir(parents=True, exist_ok=True)
    for name in ("profile-01", "profile-02", "profile-03"):
        (active / name).mkdir()
    settings = AppSettings()
    settings.general.dir_active = str(active)
    settings.general.warmup_repeat_days = repeat_days
    return settings


def _write_warmed(profile_id: str, days_ago: int) -> None:
    warmup.mark_warmed(profile_id, True)
    data = warmup._load_history()
    when = datetime.now() - timedelta(days=days_ago)
    data["profiles"][profile_id]["warmed_at"] = when.strftime("%Y-%m-%d %H:%M:%S")
    warmup._save_history(data)


def test_history_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    assert warmup.history_entry("profile-01") is None

    warmup.mark_warmed("profile-01", False, "timeout")
    entry = warmup.history_entry("profile-01")
    assert entry is not None
    assert entry["runs"] == 1
    assert entry["warmed_at"] is None
    assert entry["last_error"] == "timeout"

    warmup.mark_warmed("profile-01", True)
    entry = warmup.history_entry("profile-01")
    assert entry["warmed_at"]
    assert entry["last_error"] is None
    assert entry["runs"] == 2

    assert warmup.summary()["profiles"] == 1
    assert warmup.forget("profile-01") is True
    assert warmup.history_entry("profile-01") is None
    assert warmup.forget("profile-01") is False


def test_candidates_skip_recently_warmed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    settings = _settings(tmp_path, repeat_days=7)
    _write_warmed("profile-01", days_ago=1)
    _write_warmed("profile-02", days_ago=30)

    manager = warmup.WarmupManager(EventBus())
    names = [profile.id for profile in manager._candidates(settings, set())]
    assert names == ["profile-02", "profile-03"]

    forced = manager._candidates(settings, set(), force=True)
    assert [profile.id for profile in forced] == ["profile-01", "profile-02", "profile-03"]


def test_repeat_zero_warms_every_time(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    settings = _settings(tmp_path, repeat_days=0)
    warmup.mark_warmed("profile-01", True)

    manager = warmup.WarmupManager(EventBus())
    names = [profile.id for profile in manager._candidates(settings, set())]
    assert "profile-01" in names


def test_busy_profiles_are_skipped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    settings = _settings(tmp_path)
    busy = {str(tmp_path / "active" / "profile-02").lower()}

    manager = warmup.WarmupManager(EventBus())
    names = [profile.id for profile in manager._candidates(settings, busy)]
    assert names == ["profile-01", "profile-03"]


def _run_with_peak(
    tmp_path: Path, monkeypatch, threads: int, proxies: int, per_proxy: int
) -> int:
    settings = _settings(tmp_path)
    settings.general.threads = threads
    settings.general.proxy_max_threads = per_proxy
    settings.general.thread_start_interval_sec = 0
    if proxies:
        path = tmp_path / "proxies.txt"
        path.write_text(
            "\n".join(f"http://10.0.0.{i + 1}:800{i}" for i in range(proxies)),
            encoding="utf-8",
        )
        settings.general.proxies_file = str(path)
    else:
        settings.general.proxies_file = ""

    active = 0
    peak = 0

    async def fake_warm(self, *args, **kwargs):  # noqa: ANN001
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return True, ""

    monkeypatch.setattr(warmup, "build_provider", lambda _settings: object())
    monkeypatch.setattr(warmup.WarmupManager, "_warm_one", fake_warm)

    manager = warmup.WarmupManager(EventBus())
    manager._state.update({"running": True, "total": 3, "done": 0, "failed": 0})
    profiles = manager._candidates(settings, set())[:3]
    asyncio.run(manager._run(settings, profiles))
    return peak


def test_warmup_runs_in_configured_threads(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    assert _run_with_peak(tmp_path, monkeypatch, threads=3, proxies=0, per_proxy=1) == 3


def test_warmup_capped_by_proxy_capacity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    # 2 прокси × 1 поток = 2, хотя в настройках потоков 3.
    assert _run_with_peak(tmp_path, monkeypatch, threads=3, proxies=2, per_proxy=1) == 2
