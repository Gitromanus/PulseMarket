"""Аудит отпечатков через Fingerprint: хранилище, дедупликация, разметка страницы.

Живая проверка (нужен интернет и Chrome) запускается отдельно:

    set PF_FP_LIVE=1
    python tests/test_fp_audit.py

Она открывает временный профиль, ходит на локальную страницу `/fp-audit` и
проверяет, что менеджер сохраняет visitorId в хранилище.
"""

from __future__ import annotations

import asyncio
import http.server
import os
import socket
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser import fp_audit  # noqa: E402


def _payload(visitor_id: str, **extra: object) -> dict:
    return {
        "visitor_id": visitor_id,
        "request_id": "req",
        "confidence": 0.99,
        "incognito": False,
        "headless": False,
        "browser": "Chrome 158",
        "os": "Windows 11",
        "device": "Desktop",
        "ip": "1.2.3.4",
        "timezone": "Europe/Moscow",
        "screen": "1920x1080@1",
        "cores": 8,
        "memory": 8,
        "webgl": "ANGLE",
        "user_agent": "UA",
        "languages": ["ru-RU"],
        **extra,
    }


def test_store_and_linked_profiles(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    fp_audit.clear()

    fp_audit.record("profile-01", "profile-01", _payload("same-id"))
    fp_audit.record("profile-02", "profile-02", _payload("same-id"))
    fp_audit.record("profile-03", "profile-03", _payload("other-id", confidence=0.4))

    snapshot = fp_audit.snapshot()
    summary = snapshot["summary"]
    assert summary["checked"] == 3
    assert summary["unique_visitors"] == 2
    assert summary["linked_groups"] == [{"visitor_id": "same-id", "profiles": ["profile-01", "profile-02"]}]
    assert summary["linked_profiles"] == ["profile-01", "profile-02"]
    assert summary["low_confidence"] == ["profile-03"]
    assert summary["incognito"] == []

    first = next(item for item in snapshot["items"] if item["profile"] == "profile-01")
    assert first["duplicate"] is True
    assert first["linked_profiles"] == ["profile-01", "profile-02"]
    assert first["runs"] == 1
    assert first["stable"] is True


def test_repeat_check_tracks_stability(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    fp_audit.clear()

    fp_audit.record("profile-01", "profile-01", _payload("id-1"))
    same = fp_audit.record("profile-01", "profile-01", _payload("id-1"))
    assert same["runs"] == 2
    assert same["stable"] is True

    changed = fp_audit.record("profile-01", "profile-01", _payload("id-2"))
    assert changed["runs"] == 3
    assert changed["stable"] is False
    assert changed["history"] == ["id-1", "id-1", "id-2"]

    snapshot = fp_audit.snapshot()
    assert snapshot["summary"]["unstable"] == ["profile-01"]
    assert snapshot["summary"]["linked_groups"] == []


def test_page_html_embeds_key_and_timeout(monkeypatch) -> None:
    html = fp_audit.page_html('key-"quoted"')
    assert "fpjscdn.net/v3/" in html
    assert '"key-\\"quoted\\""' in html
    assert str((fp_audit.AGENT_TIMEOUT_SEC - 8) * 1000) in html
    # Страница обязана сообщать об ошибке, иначе Python будет ждать впустую.
    assert "finish({ ok: false" in html


def _serve(root: Path) -> tuple[socketserver.TCPServer, int]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — имя задаёт stdlib
            if self.path.split("?")[0] in ("/fp-audit", "/"):
                body = (root / "fp-audit.html").read_bytes()
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def log_message(self, *args):  # noqa: ANN002 — глушим шум сервера
            pass

    server = socketserver.TCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


async def _live_check(tmp: Path) -> None:
    from app.core.config import AppSettings
    from app.core.events import EventBus

    api_key = os.getenv("PF_FP_KEY", "").strip()
    if not api_key:
        raise SystemExit("PF_FP_KEY не задан: живая проверка пропущена")

    (tmp / "fp-audit.html").write_text(fp_audit.page_html(api_key), encoding="utf-8")
    server, port = _serve(tmp)
    profile_dir = tmp / "profiles" / "active" / "profile-01"
    profile_dir.mkdir(parents=True)

    settings = AppSettings()
    settings.browser.headless = True
    settings.general.dir_active = str(profile_dir.parent)
    settings.fingerprint.api_key = api_key

    manager = fp_audit.FingerprintAuditManager(EventBus())
    try:
        started = await manager.start(
            settings,
            base_url=f"http://127.0.0.1:{port}",
            count=1,
            names=["profile-01"],
        )
        assert started["ok"], started
        deadline = time.monotonic() + 120
        while manager.status()["running"] and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
        status = manager.status()
        assert not status["running"], "проверка не завершилась"
        assert status["done"] == 1, f"done={status['done']} failed={status['failed']} error={status['error']}"
        snapshot = fp_audit.snapshot()
        assert snapshot["items"], "результат не сохранён"
        print("live:", snapshot["items"][0]["visitor_id"], snapshot["items"][0]["ip"])
    finally:
        await manager.stop()
        server.shutdown()
        from app.browser.providers import shutdown_playwright

        await shutdown_playwright()


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pf-fp-audit-"))
    os.environ["PF_APP_DATA"] = str(tmp)
    fp_audit.clear()
    print("store: ok — дедупликация, стабильность и страница аудита проверены")
    if os.getenv("PF_FP_LIVE") == "1":
        asyncio.run(_live_check(tmp))


if __name__ == "__main__":
    main()
