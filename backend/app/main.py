"""FastAPI-приложение: локальный API + WebSocket для Electron-UI."""

from __future__ import annotations

import asyncio
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .api import browser as browser_api
from .api import captcha as captcha_api
from .api import license as license_api
from .api import ltespace as ltespace_api
from .api import manual as manual_api
from .api import report as report_api
from .api import run as run_api
from .api import settings as settings_api
from .api import sheets as sheets_api
from .api import system as system_api
from .api import tasks as tasks_api
from .api import threads as threads_api
from .browser import fp_audit
from .browser.providers import shutdown_playwright
from .core.config import load_settings, write_runtime
from .core.events import EventBus
from .core.license import current_license
from .core.manual import ManualManager
from .core.proxy_check import ProxyCheckManager
from .core.scheduler import Scheduler
from .core.supervisor import Supervisor
from .core.warmup import WarmupManager
from .db.database import Database
from .sheets.sync import SyncEngine
from .ws import router as ws_router


def create_app(port: int | None = None) -> FastAPI:
    port = port or int(os.getenv("PF_PORT", "8765"))
    bus = EventBus()
    db = Database()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.connect()
        released = await db.reset_stale_claims()
        sync = SyncEngine(db, bus)
        supervisor = Supervisor(db, bus, sync)
        manual = ManualManager(bus)
        warmup = WarmupManager(bus)
        proxy_check = ProxyCheckManager(bus)
        fp_audit_manager = fp_audit.FingerprintAuditManager(bus)
        scheduler = Scheduler(supervisor, db, bus)
        app.state.db = db
        app.state.bus = bus
        app.state.sup = supervisor
        app.state.sync = sync
        app.state.manual = manual
        app.state.warmup = warmup
        app.state.proxy_check = proxy_check
        app.state.fp_audit = fp_audit_manager
        app.state.scheduler = scheduler
        app.state.port = port
        info = write_runtime(port)
        app.state.token = info["token"]
        await bus.log(None, "Ядро запущено, ожидаем команды")
        license_state = current_license()
        if license_state["enabled"]:
            if license_state["valid"]:
                expires = license_state.get("expires") or "бессрочно"
                await bus.log(
                    None,
                    f"Лицензия: {license_state.get('subject') or 'без имени'} · до {expires}"
                    f" · HWID {license_state['hwid']}",
                )
            else:
                await bus.log(
                    None,
                    f"Лицензия не активна: {license_state.get('error')} · HWID {license_state['hwid']}",
                    "error",
                )
        else:
            await bus.log(None, f"Лицензия: режим разработки (без ключа) · HWID {license_state['hwid']}")
        if released:
            await bus.log(None, f"Восстановлено после сбоя: заданий в очереди — {released}")
        sync.start_loop()
        scheduler.start_loop()
        try:
            yield
        finally:
            await scheduler.stop()
            await sync.stop()
            if supervisor.state == "running":
                await supervisor.stop()
            await warmup.stop()
            await proxy_check.stop()
            await fp_audit_manager.stop()
            await manual.close_all()
            await shutdown_playwright()
            await db.close()

    app = FastAPI(title="PulseMarket", version="0.1.0", lifespan=lifespan)
    app.state.token = secrets.token_urlsafe(24)

    @app.get("/fp-audit", response_class=HTMLResponse, include_in_schema=False)
    async def fp_audit_page() -> HTMLResponse:
        """Страница для профиля: грузит агент Fingerprint и кладёт результат в DOM.

        Без токена: страницу открывает браузер профиля, а не UI; наружу порт не
        публикуется (бэкенд слушает 127.0.0.1), ключ всё равно публичный.
        """
        return HTMLResponse(fp_audit.page_html(load_settings().fingerprint.api_key))

    @app.get("/fp-audit/agent.js", include_in_schema=False)
    async def fp_audit_agent() -> Response:
        """Локальная копия агента Fingerprint (прокси часто блокируют CDN)."""
        js = await asyncio.to_thread(
            fp_audit.agent_bundle, load_settings().fingerprint.api_key
        )
        if not js:
            return JSONResponse(
                {"error": "fingerprint agent unavailable"}, status_code=503
            )
        return Response(
            js,
            media_type="text/javascript",
            headers={"cache-control": "public, max-age=86400"},
        )

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        if request.url.path.startswith("/api"):
            token = request.headers.get("x-token") or request.query_params.get("token")
            if token != app.state.token:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)

    app.include_router(settings_api.router)
    app.include_router(run_api.router)
    app.include_router(threads_api.router)
    app.include_router(system_api.router)
    app.include_router(tasks_api.router)
    app.include_router(sheets_api.router)
    app.include_router(browser_api.router)
    app.include_router(manual_api.router)
    app.include_router(license_api.router)
    app.include_router(ltespace_api.router)
    app.include_router(captcha_api.router)
    app.include_router(report_api.router)
    app.include_router(ws_router)
    return app
