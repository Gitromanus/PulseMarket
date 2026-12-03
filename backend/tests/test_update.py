"""Версии и проверка обновлений."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.version import version_key  # noqa: E402


def test_beta_versions_compare_numerically() -> None:
    assert version_key("0.1.0-beta.2") > version_key("0.1.0-beta.1")
    assert version_key("0.1.0") > version_key("0.1.0-beta.9")
    assert version_key("0.2.0-beta.1") > version_key("0.1.9")


def test_version_with_v_prefix() -> None:
    assert version_key("v1.2.3") == version_key("1.2.3")
