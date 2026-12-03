"""REST: состояние браузерного слоя и проверочный запуск (M2)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..browser import fingerprints
from ..browser.profiles import ProfileStore
from ..browser.providers import ProviderError, build_provider, check_chromium
from ..browser.proxies import ProxyPool, parse_proxy
from ..core import profile_actions, sku_usage
from ..core.config import load_settings
from ..flows.check import run_check

router = APIRouter(prefix="/api/browser", tags=["browser"])


class CheckRequest(BaseModel):
    url: str | None = None


class GenerateProfiles(BaseModel):
    count: int = Field(default=10, ge=1, le=500)


class ProxyLine(BaseModel):
    line: str = Field(min_length=3, max_length=500)


class PruneRequest(BaseModel):
    include_errors: bool = False


CAMOUFOX_INSTALL: dict[str, object] = {"running": False, "error": None, "step": None}


def _proxy_path(settings) -> Path | None:
    raw = (settings.general.proxies_file or "").strip()
    return Path(raw) if raw else None


def _proxy_rows(settings, statuses: dict[str, str]) -> dict:
    path = _proxy_path(settings)
    items: list[dict] = []
    if path is not None and path.is_file():
        for index, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines()):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            proxy = parse_proxy(text)
            items.append(
                {
                    "index": index,
                    "server": proxy.server if proxy else text[:120],
                    "masked": proxy.masked() if proxy else text[:120],
                    "valid": proxy is not None,
                    "status": statuses.get(proxy.raw) if proxy else "invalid",
                }
            )
    return {
        "file": str(path) if path else "",
        "items": items,
        "total": len(items),
        "invalid": sum(1 for item in items if not item["valid"]),
    }


@router.get("/camoufox")
async def camoufox_status() -> dict:
    """Установлен ли Camoufox и идёт ли установка."""
    installed = importlib.util.find_spec("camoufox") is not None
    return {**CAMOUFOX_INSTALL, "installed": installed}


async def _camoufox_install() -> None:
    CAMOUFOX_INSTALL.update({"running": True, "error": None, "step": "pip install"})
    try:
        for args, step in (
            (["-m", "pip", "install", "camoufox[geoip]"], "pip install"),
            (["-m", "camoufox", "fetch"], "загрузка движка"),
        ):
            CAMOUFOX_INSTALL["step"] = step
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            output, _ = await proc.communicate()
            if proc.returncode != 0:
                text = (output or b"").decode("utf-8", errors="ignore")[-800:]
                raise RuntimeError(text or f"код {proc.returncode}")
        CAMOUFOX_INSTALL["step"] = "готово"
    except Exception as exc:  # noqa: BLE001
        CAMOUFOX_INSTALL["error"] = f"{type(exc).__name__}: {exc}"[:600]
    finally:
        CAMOUFOX_INSTALL["running"] = False


@router.post("/camoufox/install")
async def camoufox_install(request: Request) -> dict:
    if CAMOUFOX_INSTALL.get("running"):
        return {"ok": False, "error": "Установка уже идёт"}
    if importlib.util.find_spec("camoufox") is not None:
        return {"ok": True, "installed": True}
    CAMOUFOX_INSTALL.update({"running": True, "error": None, "step": "запуск"})
    asyncio.create_task(_camoufox_install(), name="camoufox-install")
    await request.app.state.bus.log(None, "Camoufox: начата установка (pip + fetch)")
    return {"ok": True}


@router.get("/profiles")
async def profiles(request: Request) -> dict:
    """Профили: счётчики и число прогонов на каждом профиле."""
    settings = load_settings()
    store = ProfileStore(settings)
    state = store.state()
    runs = await request.app.state.db.profile_runs_summary()
    items = [
        {
            "name": profile.label,
            "new": profile.is_new,
            "runs": max(
                runs.get(profile.id, 0),
                len(sku_usage.profile_history(profile.id)),
            ),
        }
        for profile in store.list("active")
    ]
    state["items"] = items
    return state


@router.get("/profiles/{name}/runs")
async def profile_runs(name: str, request: Request) -> dict:
    """История прогонов профиля: какие задания и чем закончились."""
    rows = await request.app.state.db.profile_runs(name)
    if not rows:
        # Старые прогоны сохранились только как отметки SKU.
        rows = [
            {
                "id": 0,
                "result": "ok",
                "position": None,
                "cart_added": 0,
                "liked": 0,
                "started_at": item.get("at"),
                "finished_at": None,
                "error_msg": None,
                "sku": item.get("sku"),
                "query": None,
                "marketplace": "ozon",
            }
            for item in sku_usage.profile_history(name)
        ]
    return {"items": rows}


@router.post("/profiles/generate")
async def generate_profiles(payload: GenerateProfiles, request: Request) -> dict:
    """Создаёт пустые профили в папке «Активные» и выдаёт им отпечатки."""
    settings = load_settings()
    store = ProfileStore(settings)
    try:
        created = store.create_many(payload.count)
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    for profile in created:
        # Новая папка с тем же именем = новый профиль: старые отметки
        # и отпечаток от предыдущего профиля невалидны.
        profile_actions.forget(profile.id)
        fingerprints.forget(profile.id)
    await request.app.state.bus.log(
        None,
        f"Создано профилей: {len(created)} ({created[0].label} … {created[-1].label})",
        "success",
    )
    return {
        "ok": True,
        "created": len(created),
        "names": [profile.label for profile in created],
        "profiles": store.state(),
    }


@router.delete("/profiles/{name}")
async def delete_profile(name: str, request: Request) -> dict:
    """Удаляет профиль из «Активных» вместе с папкой и куки."""
    settings = load_settings()
    store = ProfileStore(settings)
    target = next((item for item in store.list("active") if item.id == name), None)
    if target is None:
        return {"ok": False, "error": "Профиль не найден в «Активных»"}
    sup = request.app.state.sup
    if sup.state != "idle":
        return {"ok": False, "error": "Сначала остановите прогон"}
    if str(target.folder) in sup.busy_profile_paths():
        return {"ok": False, "error": "Профиль занят потоком"}
    if str(target.folder) in request.app.state.manual.busy_paths():
        return {"ok": False, "error": "Профиль открыт в ручном запуске — закройте его"}
    try:
        removed = store.delete_active(name)
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Не удалось удалить папку профиля: {exc}"}
    if removed is None:
        return {"ok": False, "error": "Профиль не найден"}
    fingerprints.forget(name)
    profile_actions.forget(name)
    sku_usage.forget_profile(name)
    await request.app.state.bus.log(
        None, f"Профиль {name} удалён вместе с папкой и куки", "warn"
    )
    await request.app.state.bus.publish("profiles_changed", {"action": "delete", "name": name})
    return {"ok": True, "profiles": store.state()}


@router.get("/proxies")
async def proxies_list(request: Request) -> dict:
    settings = load_settings()
    return _proxy_rows(settings, request.app.state.proxy_check.results_by_raw())


@router.post("/proxies")
async def proxy_add(payload: ProxyLine, request: Request) -> dict:
    line = payload.line.strip()
    if "\n" in line or "\r" in line:
        return {"ok": False, "error": "Одна строка = один прокси"}
    if parse_proxy(line) is None:
        return {"ok": False, "error": "Не удалось разобрать прокси: нужен host:port или схема://user:pass@host:port"}
    settings = load_settings()
    path = _proxy_path(settings)
    if path is None:
        return {"ok": False, "error": "Сначала укажите файл прокси в настройках"}
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines() if path.exists() else []
    if any(existing.strip() == line for existing in lines):
        return {"ok": False, "error": "Такой прокси уже есть в списке"}
    lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    await request.app.state.bus.log(None, f"Добавлен прокси: {parse_proxy(line).masked()}")
    return {
        "ok": True,
        "line": line,
        **_proxy_rows(settings, request.app.state.proxy_check.results_by_raw()),
    }


@router.delete("/proxies/{index}")
async def proxy_delete(index: int, request: Request) -> dict:
    settings = load_settings()
    path = _proxy_path(settings)
    if path is None or not path.is_file():
        return {"ok": False, "error": "Файл прокси не найден"}
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if index < 0 or index >= len(lines):
        return {"ok": False, "error": "Строка не найдена — обновите список"}
    removed = lines.pop(index)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proxy = parse_proxy(removed)
    await request.app.state.bus.log(
        None, f"Удалён прокси: {proxy.masked() if proxy else removed[:80]}", "warn"
    )
    return {
        "ok": True,
        "removed": removed.strip(),
        **_proxy_rows(settings, request.app.state.proxy_check.results_by_raw()),
    }


@router.get("/proxies/check")
async def proxy_check_status(request: Request) -> dict:
    return request.app.state.proxy_check.status()


@router.post("/proxies/check/start")
async def proxy_check_start(request: Request) -> dict:
    supervisor = request.app.state.sup
    if supervisor.state != "idle":
        return {"ok": False, "error": "Сначала остановите прогон: проверка прокси идёт отдельно"}
    return await request.app.state.proxy_check.start(load_settings())


@router.post("/proxies/check/stop")
async def proxy_check_stop(request: Request) -> dict:
    return await request.app.state.proxy_check.stop()


@router.post("/proxies/prune")
async def proxy_prune(request: Request, payload: PruneRequest | None = None) -> dict:
    return await request.app.state.proxy_check.prune_blocked(
        include_errors=bool(payload and payload.include_errors)
    )


@router.get("/status")
async def status() -> dict:
    settings = load_settings()
    chromium = await check_chromium()
    store = ProfileStore(settings)
    pool = ProxyPool(settings.general.proxies_file or None)
    return {
        "provider": settings.browser.provider,
        "headless": settings.browser.headless,
        "enabled": settings.browser.enabled,
        "check_url": settings.browser.check_url,
        "chromium": chromium,
        "profiles": store.state(),
        "proxies": pool.state(),
    }


@router.post("/check")
async def check(request: Request, payload: CheckRequest | None = None) -> dict:
    settings = load_settings()
    url = (payload.url if payload else None) or settings.browser.check_url
    store = ProfileStore(settings)
    active = store.list("active")
    if not active:
        active = store.create_many(1)
    profile = active[0]
    provider = build_provider(settings.browser)
    session = None
    try:
        session = await provider.open(profile, None)
        result = await run_check(session, url, request.app.state.bus, 0, settings)
        return {
            "ok": True,
            "title": result.get("title"),
            "http": result.get("status"),
            "url": result.get("url"),
            **session.info(),
        }
    except ProviderError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}
    finally:
        if session is not None:
            await provider.close(session)
