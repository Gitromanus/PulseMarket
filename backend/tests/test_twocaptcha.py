"""2Captcha: нормализация координат и опрос DragAndDropTask без сети."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.integrations.twocaptcha import (  # noqa: E402
    TwoCaptchaClient,
    TwoCaptchaError,
    normalize_coordinate,
)


def test_normalize_coordinate_allows_null() -> None:
    assert normalize_coordinate(None) is None
    assert normalize_coordinate({"x": 120, "y": 340}) == {"x": 120.0, "y": 340.0}
    assert normalize_coordinate({"x": "12.5", "y": 7}) == {"x": 12.5, "y": 7.0}


def test_normalize_coordinate_bad_payload() -> None:
    assert normalize_coordinate({"x": "nope", "y": 1}) is None
    assert normalize_coordinate("120,340") is None


def test_solve_drag_drop_polls_until_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TwoCaptchaClient("key", poll_interval=5, solve_timeout=30)
    calls: list[str] = []

    def fake_call(path: str, payload: dict) -> dict:
        calls.append(path)
        if path == "/createTask":
            return {"errorId": 0, "taskId": 42}
        if len(calls) == 2:
            return {"errorId": 0, "status": "processing"}
        return {
            "errorId": 0,
            "status": "ready",
            "solution": {"coordinates": [{"x": 221, "y": 205}]},
        }

    monkeypatch.setattr(client, "_call", fake_call)
    monkeypatch.setattr("app.integrations.twocaptcha.time.sleep", lambda _s: None)

    result = client.solve_drag_drop("bg", ["piece"])
    assert result == [{"x": 221.0, "y": 205.0}]
    assert calls == ["/createTask", "/getTaskResult", "/getTaskResult"]


def test_solve_drag_drop_requires_task_id(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TwoCaptchaClient("key")
    monkeypatch.setattr(client, "_call", lambda path, payload: {"errorId": 0})
    with pytest.raises(TwoCaptchaError):
        client.solve_drag_drop("bg", ["piece"])


def test_two_captcha_uses_http_proxy_only() -> None:
    from app.browser.proxies import parse_proxy

    http_proxy = parse_proxy("http://user:pass@1.2.3.4:8080")
    socks_proxy = parse_proxy("socks5://user:pass@1.2.3.4:1080")
    assert http_proxy is not None and socks_proxy is not None
    assert TwoCaptchaClient("key", proxy=http_proxy)._proxy_usable()
    assert not TwoCaptchaClient("key", proxy=socks_proxy)._proxy_usable()
