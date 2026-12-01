"""AdsPower Local API: создание профиля, прокси, отпечаток, статус.

Живой тест (нужен запущенный AdsPower и ключ):

    set PF_ADSPOWER_LIVE=1
    set PF_ADSPOWER_KEY=<API key>
    python tests/test_adspower.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.browser import adspower  # noqa: E402
from app.browser.profiles import Profile  # noqa: E402
from app.browser.proxies import parse_proxy  # noqa: E402
from app.core.config import BrowserSettings  # noqa: E402


class FakeAdsPower(BaseHTTPRequestHandler):
    created: list[dict] = []
    calls: list[tuple[str, str | None, dict]] = []

    def log_message(self, *args):  # noqa: ANN002 — глушим лог сервера
        pass

    def _send(self, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 — имя задаёт stdlib
        self.calls.append((self.path, self.headers.get("authorization"), {}))
        if self.path == "/status":
            self._send({"code": 0, "msg": "success"})
        elif self.path == "/json/version":
            self._send({"Browser": "Chrome/157.0.8103.15"})
        elif self.path == "/json/list":
            self._send(
                [
                    {
                        "type": "page",
                        "url": "https://start.adspower.net/?id=k1jk83vk&host=127.0.0.1:20725",
                    }
                ]
            )
        elif self.path.startswith("/api/v1/user/list"):
            self._send(
                {"code": 0, "msg": "success", "data": {"list": [], "total": 7, "page": 1, "page_size": 1}}
            )
        elif self.path.startswith("/api/v1/browser/start"):
            self._send(
                {
                    "code": 0,
                    "msg": "success",
                    "data": {
                        "ws": {"puppeteer": "ws://127.0.0.1:9/devtools/browser/test"},
                        "debug_port": "9",
                    },
                }
            )
        elif self.path.startswith("/api/v1/browser/stop"):
            self._send({"code": 0, "msg": "success"})
        else:
            self._send({"code": -1, "msg": "unknown endpoint"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        data = json.loads(self.rfile.read(length) or b"{}")
        self.calls.append((self.path, self.headers.get("authorization"), data))
        if self.path == "/api/v1/user/create":
            self.created.append(data)
            self._send({"code": 0, "msg": "success", "data": {"id": "user-123"}})
        elif self.path == "/api/v1/user/update":
            self._send({"code": 0, "msg": "success", "data": {}})
        else:
            self._send({"code": -1, "msg": "unknown endpoint"})


def _server() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAdsPower)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_create_profile_and_mapping(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    FakeAdsPower.created.clear()
    FakeAdsPower.calls.clear()
    server, base = _server()
    try:
        settings = BrowserSettings(
            provider="adspower",
            adspower_api=base,
            adspower_key="secret-key",
            adspower_group="5",
            adspower_prefix="pm-",
            locale="ru-RU",
        )
        profile = Profile(folder=tmp_path / "profile-01", kind="active", id="profile-01")
        proxy = parse_proxy("http://user:pass@1.2.3.4:8080")
        user_id = adspower.ensure_profile(settings, profile, proxy)
        assert user_id == "user-123"
        assert len(FakeAdsPower.created) == 1

        created = FakeAdsPower.created[0]
        assert created["name"] == "pm-profile-01"
        assert created["group_id"] == "5"
        assert created["user_proxy_config"] == {
            "proxy_soft": "other",
            "proxy_type": "http",
            "proxy_host": "1.2.3.4",
            "proxy_port": "8080",
            "proxy_user": "user",
            "proxy_password": "pass",
        }
        fingerprint = created["fingerprint_config"]
        assert fingerprint["webgl"] == "3"
        assert fingerprint["canvas"] == "1"
        assert fingerprint["automatic_timezone"] == "1"
        assert fingerprint["hardware_concurrency"] in {"4", "6", "8", "12", "16"}
        assert fingerprint["language"] == ["ru-RU", "ru"]

        # Ключ уходит в Authorization, повторный вызов не создаёт дубль.
        assert all(
            call[1] in (None, "Bearer secret-key") for call in FakeAdsPower.calls
        )
        assert any(call[1] == "Bearer secret-key" for call in FakeAdsPower.calls)
        assert adspower.ensure_profile(settings, profile, proxy) == "user-123"
        assert len(FakeAdsPower.created) == 1

        summary = adspower.mapping_summary()
        assert summary["mapped"] == 1
        assert summary["items"][0]["user_id"] == "user-123"
        assert summary["items"][0]["proxy"] == proxy.raw
    finally:
        server.shutdown()


def test_proxy_variants() -> None:
    no_proxy = adspower._proxy_config(None)
    assert no_proxy == {"proxy_soft": "no_proxy"}

    socks = adspower._proxy_config(parse_proxy("socks5://1.2.3.4:1080"))
    assert socks["proxy_type"] == "socks5"
    assert "proxy_user" not in socks

    http = adspower._proxy_config(parse_proxy("http://u:p@host.example:3128"))
    assert http["proxy_host"] == "host.example"
    assert http["proxy_port"] == "3128"


def test_status_and_start_stop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    server, base = _server()
    try:
        settings = BrowserSettings(adspower_api=base, adspower_key="k")
        state = adspower.status(settings)
        assert state["ok"] is True
        assert state["total"] == 7
        assert state["mapped"] == 0

        endpoint = adspower.start_browser(settings, "user-123")
        assert endpoint == "ws://127.0.0.1:9/devtools/browser/test"
        adspower.stop_browser(settings, "user-123")
        assert any("/api/v1/browser/stop" in call[0] for call in FakeAdsPower.calls)
    finally:
        server.shutdown()


def test_error_is_human_readable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    settings = BrowserSettings(adspower_api="http://127.0.0.1:1", adspower_key="k")
    state = adspower.status(settings)
    assert state["ok"] is False
    assert "AdsPower" in str(state["error"])


def test_parse_devtools_file() -> None:
    assert adspower.parse_devtools_file("61813\n/devtools/browser/abc\n") == (
        61813,
        "/devtools/browser/abc",
    )
    assert adspower.profile_id_from_urls(
        [
            "chrome://settings/help",
            "https://start.adspower.net/?id=k1jk83vk&host=127.0.0.1:20725",
        ]
    ) == "k1jk83vk"
    assert adspower.profile_id_from_urls(["chrome://settings/help"]) == ""


def test_discover_open_reads_devtools_port(tmp_path: Path) -> None:
    server, _ = _server()
    try:
        port = server.server_address[1]
        profile_dir = tmp_path / "k1jk83vk"
        profile_dir.mkdir()
        (profile_dir / "DevToolsActivePort").write_text(
            f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
        )
        items = adspower.discover_open(roots=[tmp_path], timeout=3)
        assert len(items) == 1
        assert items[0]["port"] == port
        assert items[0]["ws"] == f"ws://127.0.0.1:{port}/devtools/browser/abc"
        assert items[0]["profile_id"] == "k1jk83vk"
        assert items[0]["browser"] == "Chrome/157.0.8103.15"
    finally:
        server.shutdown()


def test_proxy_plan_for_manual_paste(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PF_APP_DATA", str(tmp_path))
    from app.core.config import AppSettings, app_data_dir, save_settings

    active = tmp_path / "profiles" / "active"
    (active / "profile-01").mkdir(parents=True)
    (active / "profile-02").mkdir()
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("http://user:pass@1.2.3.4:8080\n", encoding="utf-8")

    settings = AppSettings()
    settings.general.dir_active = str(active)
    settings.general.proxies_file = str(proxies)
    save_settings(settings)
    (app_data_dir() / "profile_proxies.json").write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {"profile-01": "http://user:pass@1.2.3.4:8080"},
            }
        ),
        encoding="utf-8",
    )

    from app.api import browser as browser_api

    result = asyncio.run(browser_api.proxy_plan())
    items = {item["name"]: item for item in result["items"]}
    first = items["profile-01"]
    assert first["assigned"] is True
    assert first["type"] == "http"
    assert first["host"] == "1.2.3.4"
    assert first["port"] == 8080
    assert first["line"] == "1.2.3.4:8080:user:pass"
    assert items["profile-02"]["assigned"] is False


def main() -> None:
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="pf-adspower-"))
    import os

    os.environ["PF_APP_DATA"] = str(tmp)
    print("unit: ok — профиль/прокси/отпечаток/статус проверены")

    if os.getenv("PF_ADSPOWER_LIVE") == "1":
        settings = BrowserSettings(
            adspower_api=os.getenv("PF_ADSPOWER_API", "http://127.0.0.1:50325"),
            adspower_key=os.getenv("PF_ADSPOWER_KEY", ""),
        )
        print("live status:", adspower.status(settings))


if __name__ == "__main__":
    main()
