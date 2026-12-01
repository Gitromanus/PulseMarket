"""Память действий профиля: лайк/корзина по SKU не повторяются."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import profile_actions  # noqa: E402


def test_remember_and_check(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    assert profile_actions.already("profile-01", "5188918259", "like") is False

    profile_actions.remember("profile-01", "5188918259", "like")
    assert profile_actions.already("profile-01", "5188918259", "like") is True
    # Другой SKU, другое действие, другой профиль — независимы.
    assert profile_actions.already("profile-01", "5188918259", "cart") is False
    assert profile_actions.already("profile-01", "111", "like") is False
    assert profile_actions.already("profile-02", "5188918259", "like") is False

    assert profile_actions.forget("profile-01") is True
    assert profile_actions.already("profile-01", "5188918259", "like") is False
    assert profile_actions.forget("profile-01") is False


def test_prune_old_entries(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    data = profile_actions._load()
    data["profiles"] = {
        "profile-01": {
            "old": {"like": "2020-01-01 00:00:00"},
            "fresh": {"like": "2999-01-01 00:00:00"},
        }
    }
    profile_actions._save(data)

    assert profile_actions.prune(days=60) == 1
    assert profile_actions.already("profile-01", "old", "like") is False
    assert profile_actions.already("profile-01", "fresh", "like") is True
