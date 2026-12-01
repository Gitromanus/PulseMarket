"""ShardBrowser (shardx): отображение профилей, запуск и остановка.

Пакет ``shardx`` подменяется фейком, поэтому тест не качает движок.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser import shardbrowser  # noqa: E402
from app.browser.profiles import Profile  # noqa: E402
from app.browser.proxies import parse_proxy  # noqa: E402
from app.core.config import AppSettings  # noqa: E402


class FakeProfile:
    def __init__(self, profile_id: str) -> None:
        self.id = profile_id


class FakeSession:
    def __init__(self, profile: FakeProfile) -> None:
        self.cdp_url = f"ws://127.0.0.1:9000/devtools/browser/{profile.id}"
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeShardX:
    instances: list["FakeShardX"] = []

    def __init__(self, cache_dir=None, profiles_dir=None) -> None:
        self.cache_dir = cache_dir
        self.profiles_dir = profiles_dir
        self.created: list[tuple[FakeProfile, str | None]] = []
        self.opened: list[str] = []
        self.launched: list[dict] = []
        self.deleted: list[str] = []
        self.known: set[str] = set()
        FakeShardX.instances.append(self)

    def create_profile(self, template=None, *, platform=None, refresh_rate=None):
        profile = FakeProfile(f"shardx-{len(self.created) + 1}")
        self.created.append((profile, platform))
        self.known.add(profile.id)
        return profile

    def open_profile(self, profile_id: str) -> FakeProfile:
        if profile_id not in self.known:
            raise FileNotFoundError(profile_id)
        self.opened.append(profile_id)
        return FakeProfile(profile_id)

    def launch(self, profile, **kwargs):
        self.launched.append({"id": profile.id, **kwargs})
        return FakeSession(profile)

    def list_saved_profiles(self) -> list[str]:
        return sorted(self.known)

    def delete_profile(self, profile_id: str) -> None:
        self.deleted.append(profile_id)
        self.known.discard(profile_id)


def _install_fake(monkeypatch) -> None:
    module = types.ModuleType("shardx")
    module.ShardX = FakeShardX
    monkeypatch.setitem(sys.modules, "shardx", module)
    shardbrowser._SDK = None
    shardbrowser._ACTIVE.clear()
    FakeShardX.instances.clear()


def _settings(tmp_path: Path) -> AppSettings:
    settings = AppSettings()
    settings.browser.shardx_platform = "Windows"
    settings.browser.shardx_cache_dir = str(tmp_path / "engine")
    return settings


def _profile(tmp_path: Path) -> Profile:
    folder = tmp_path / "active" / "profile-01"
    folder.mkdir(parents=True)
    return Profile(folder=folder, kind="active", id="profile-01")


def test_launch_creates_and_reopens(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    _install_fake(monkeypatch)
    settings = _settings(tmp_path)
    profile = _profile(tmp_path)
    proxy = parse_proxy("http://user:pass@1.2.3.4:8080")
    assert proxy is not None

    saved_id, endpoint = shardbrowser.launch_profile(settings, profile, proxy, False)
    sdk = FakeShardX.instances[0]
    assert saved_id == "shardx-1"
    assert endpoint.endswith("shardx-1")
    assert [(item[0].id, item[1]) for item in sdk.created] == [("shardx-1", "Windows")]
    assert sdk.launched[0]["proxy"] == "http://user:pass@1.2.3.4:8080"
    assert sdk.launched[0]["cdp"] is True
    assert sdk.launched[0]["headless"] is False
    assert sdk.profiles_dir and "shardx-profiles" in sdk.profiles_dir
    assert shardbrowser.entry("profile-01")["id"] == "shardx-1"

    shardbrowser.stop_profile(saved_id)

    # Повторный запуск переоткрывает тот же профиль, а не создаёт новый.
    saved_id2, _ = shardbrowser.launch_profile(settings, profile, None, True)
    assert saved_id2 == saved_id
    assert len(sdk.created) == 1
    assert sdk.opened == ["shardx-1"]
    assert sdk.launched[-1]["proxy"] is None


def test_launch_accepts_browser_settings(tmp_path: Path, monkeypatch) -> None:
    """Провайдер получает BrowserSettings, а не AppSettings (регрессия)."""
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    _install_fake(monkeypatch)
    settings = _settings(tmp_path)

    saved_id, _ = shardbrowser.launch_profile(
        settings.browser, _profile(tmp_path), None, True
    )
    assert saved_id == "shardx-1"
    assert shardbrowser.status(settings.browser)["ok"] is True


def test_delete_saved_removes_mapping_and_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    _install_fake(monkeypatch)
    settings = _settings(tmp_path)
    profile = _profile(tmp_path)

    saved_id, _ = shardbrowser.launch_profile(settings, profile, None, False)
    sdk = FakeShardX.instances[0]
    shardbrowser.delete_saved(settings, "profile-01")

    assert shardbrowser.entry("profile-01") is None
    assert sdk.deleted == [saved_id]
    assert sdk.known == set()


def test_status_reports_saved_profiles(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    _install_fake(monkeypatch)
    settings = _settings(tmp_path)
    shardbrowser.launch_profile(settings, _profile(tmp_path), None, False)

    state = shardbrowser.status(settings)
    assert state["ok"] is True
    assert state["profiles"] == 1
    assert state["mapped"] == 1
    assert state["active"] == 1
