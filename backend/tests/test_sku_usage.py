"""SKU-учёт профилей и исключение отработанных при выборе."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser.profiles import ProfileStore  # noqa: E402
from app.core import sku_usage  # noqa: E402
from app.core.config import AppSettings  # noqa: E402


def test_mark_reset_forget(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    assert sku_usage.used("5188918259") == set()

    sku_usage.mark("profile-01", "5188918259", run_id=7)
    sku_usage.mark("profile-02", "5188918259")
    sku_usage.mark("profile-01", "111", run_id=8)
    assert sku_usage.used("5188918259") == {"profile-01", "profile-02"}
    assert sku_usage.summary()["5188918259"] == ["profile-01", "profile-02"]

    assert sku_usage.forget_profile("profile-01") == 2
    assert sku_usage.used("5188918259") == {"profile-02"}
    assert sku_usage.used("111") == set()

    assert sku_usage.reset_sku("5188918259") == 1
    assert sku_usage.used("5188918259") == set()


def test_acquire_excludes_used_profiles(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    active = tmp_path / "active"
    (active / "profile-01").mkdir(parents=True)
    (active / "profile-02").mkdir()
    settings = AppSettings()
    settings.general.dir_active = str(active)
    store = ProfileStore(settings)

    first, used_active = store.acquire(100, allow_ephemeral=False)
    assert used_active is True
    assert first is not None
    store.release(first)

    second, _ = store.acquire(
        100, allow_ephemeral=False, exclude={first.id}
    )
    assert second is not None
    assert second.id != first.id
    store.release(second)

    none, _ = store.acquire(
        100,
        allow_ephemeral=False,
        exclude={"profile-01", "profile-02"},
    )
    assert none is None
