"""REST: состояние браузерного слоя и проверочный запуск (M2)."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..browser import adspower, fingerprints, fp_audit, shardbrowser
from ..browser.fingerprints import audit_store
from ..browser.profiles import ProfileStore
from ..browser.providers import ProviderError, build_provider, check_chromium
from ..browser.proxies import ProxyAssignments, ProxyPool, parse_proxy
from ..core import profile_actions, sku_usage, warmup
from ..core.config import load_settings, save_settings
from ..flows.check import run_check

router = APIRouter(prefix="/api/browser", tags=["browser"])


class CheckRequest(BaseModel):
    url: str | None = None


class GenerateProfiles(BaseModel):
    count: int = Field(default=10, ge=1, le=500)


class WarmupStart(BaseModel):
    count: int = Field(default=10, ge=1, le=500)
    # Греть даже те профили, что прогреты недавно.
    force: bool = False


class ProxyLine(BaseModel):
    line: str = Field(min_length=3, max_length=500)


class PruneRequest(BaseModel):
    include_errors: bool = False


class FingerprintAuditStart(BaseModel):
    count: int = Field(default=5, ge=1, le=50)
    profiles: list[str] | None = None
    # Ключ из формы: не требуем отдельного «Сохранить» перед проверкой.
    api_key: str | None = Field(default=None, max_length=200)


class FingerprintAttach(BaseModel):
    profile_id: str | None = Field(default=None, max_length=100)


def _proxy_path(settings) -> Path | None:
    raw = (settings.general.proxies_file or "").strip()
    return Path(raw) if raw else None


def _proxy_rows(settings, statuses: dict[str, str]) -> dict:
    path = _proxy_path(settings)
    pool = ProxyPool(str(path) if path else None)
    mapping = ProxyAssignments().all()
    active_names = {profile.id for profile in ProfileStore(settings).list("active")}
    counts = Counter(raw for name, raw in mapping.items() if name in active_names)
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
                    "profiles": counts.get(proxy.raw, 0) if proxy else 0,
                }
            )
    return {
        "file": str(path) if path else "",
        "items": items,
        "total": len(items),
        "invalid": sum(1 for item in items if not item["valid"]),
    }


@router.get("/fingerprints")
async def fingerprints() -> dict:
    """Аудит отпечатков: сколько профилей, уникальных seed и совпадений GPU/экранов."""
    return await asyncio.to_thread(audit_store)


@router.get("/adspower")
async def adspower_status() -> dict:
    """Состояние AdsPower Local API: доступность, ключ, количество профилей."""
    settings = load_settings()
    return await asyncio.to_thread(adspower.status, settings.browser)


@router.get("/adspower/open")
async def adspower_open() -> dict:
    """Открытые вручную профили AdsPower (CDP-порт есть и на Free-тарифе)."""
    return {"items": await asyncio.to_thread(adspower.discover_open)}


@router.get("/shardx")
async def shardx_status() -> dict:
    """Состояние ShardBrowser: сохранённые профили, отображение, активные."""
    settings = load_settings()
    return await asyncio.to_thread(shardbrowser.status, settings)


@router.get("/proxy-plan")
async def proxy_plan() -> dict:
    """Прокси, закреплённые за профилями: для ручного переноса в AdsPower.

    На Free-тарифе Local API закрыт, поэтому профиль в AdsPower нельзя создать
    с прокси программно. Здесь отдаём готовые поля, чтобы вставить их в
    карточку профиля один раз (адрес LTESpace при ротации IP не меняется).
    """
    settings = load_settings()
    pool = ProxyPool(settings.general.proxies_file or None)
    mapping = ProxyAssignments().all()
    items: list[dict] = []
    for profile in ProfileStore(settings).list("active"):
        proxy = pool.find(mapping.get(profile.id))
        if proxy is None:
            items.append({"name": profile.label, "assigned": False})
            continue
        parsed = urlparse(proxy.server)
        scheme = "socks5" if parsed.scheme.startswith("socks") else "http"
        host = parsed.hostname or ""
        port = parsed.port or 0
        user = proxy.username or ""
        password = proxy.password or ""
        items.append(
            {
                "name": profile.label,
                "assigned": True,
                "type": scheme,
                "host": host,
                "port": port,
                "user": user,
                "password": password,
                "line": f"{host}:{port}:{user}:{password}",
            }
        )
    return {"items": items}



@router.post("/fp-audit/attach")
async def fp_audit_attach(payload: FingerprintAttach, request: Request) -> dict:
    """Проверка уже открытого профиля AdsPower через CDP (без Local API)."""
    settings = load_settings()
    if not (settings.fingerprint.api_key or "").strip():
        return {"ok": False, "error": "Сначала задайте Public API key Fingerprint"}
    port = getattr(request.app.state, "port", 8765)
    try:
        stored = await fp_audit.check_open_profile(
            settings.fingerprint.api_key,
            f"http://127.0.0.1:{port}",
            payload.profile_id,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:400]}
    await request.app.state.bus.log(
        None,
        "Fingerprint (AdsPower, открытый профиль): "
        f"{stored['visitor_id']} · IP {stored.get('ip') or '—'}",
        "success",
    )
    return {
        "ok": True,
        "item": {
            "profile": stored.get("label"),
            "visitor_id": stored.get("visitor_id"),
            "ip": stored.get("ip"),
            "confidence": stored.get("confidence"),
        },
    }



@router.get("/fp-audit")
async def fp_audit_status(request: Request) -> dict:
    """Результаты внешней проверки через Fingerprint Pro + текущий прогресс."""
    manager = request.app.state.fp_audit
    return {"status": manager.status(), **fp_audit.snapshot()}


@router.post("/fp-audit/start")
async def fp_audit_start(payload: FingerprintAuditStart, request: Request) -> dict:
    """Проверяет профили на fingerprint.com: visitorId, confidence, IP."""
    supervisor = request.app.state.sup
    if supervisor.state != "idle":
        return {"ok": False, "error": "Сначала остановите прогон: проверка отпечатков отдельно"}
    if request.app.state.warmup.status().get("running"):
        return {"ok": False, "error": "Сначала дождитесь окончания прогрева профилей"}
    if request.app.state.proxy_check.status().get("running"):
        return {"ok": False, "error": "Сначала дождитесь окончания проверки прокси"}
    settings = load_settings()
    key = (payload.api_key or "").strip()
    if key and key != settings.fingerprint.api_key:
        # Страница аудита берёт ключ из настроек — сохраняем форму сразу.
        settings.fingerprint.api_key = key
        save_settings(settings)
    busy = supervisor.busy_profile_paths() | request.app.state.manual.busy_paths()
    count = payload.count or settings.fingerprint.audit_limit
    port = getattr(request.app.state, "port", 8765)
    return await request.app.state.fp_audit.start(
        settings,
        base_url=f"http://127.0.0.1:{port}",
        count=count,
        names=payload.profiles,
        busy_paths=busy,
    )


@router.post("/fp-audit/stop")
async def fp_audit_stop(request: Request) -> dict:
    return await request.app.state.fp_audit.stop()


@router.post("/fp-audit/clear")
async def fp_audit_clear() -> dict:
    """Чистит историю проверок (например, после смены ключа или профилей)."""
    await asyncio.to_thread(fp_audit.clear)
    return {"ok": True, **fp_audit.snapshot()}


@router.get("/profiles")
async def profiles(request: Request) -> dict:
    """Профили: счётчики, папки и закреплённый за каждым прокси."""
    settings = load_settings()
    store = ProfileStore(settings)
    state = store.state()
    pool = ProxyPool(settings.general.proxies_file or None)
    mapping = ProxyAssignments().all()
    statuses = request.app.state.proxy_check.results_by_raw()
    items = []
    for profile in store.list("active"):
        raw = mapping.get(profile.id)
        proxy = pool.find(raw)
        history = warmup.history_entry(profile.id) or {}
        items.append(
            {
                "name": profile.label,
                "new": profile.is_new,
                "proxy": proxy.masked() if proxy else None,
                "proxy_status": statuses.get(proxy.raw) if proxy else None,
                "proxy_missing": bool(raw and proxy is None),
                "warmed_at": history.get("warmed_at"),
                "warm_error": history.get("last_error"),
            }
        )
    state["items"] = items
    state["unwarmed"] = sum(1 for item in items if not item["warmed_at"])
    return state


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
        # Новая папка с тем же именем = новый профиль: старые отметки,
        # отпечаток и закрепление прокси от предыдущего профиля невалидны.
        warmup.forget(profile.id)
        profile_actions.forget(profile.id)
        fingerprints.forget(profile.id)
        ProxyAssignments().forget(profile.id)
        await asyncio.to_thread(shardbrowser.delete_saved, settings, profile.id)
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
    """Удаляет профиль из «Активных» вместе с папкой, куки и закреплением."""
    settings = load_settings()
    store = ProfileStore(settings)
    target = next((item for item in store.list("active") if item.id == name), None)
    if target is None:
        return {"ok": False, "error": "Профиль не найден в «Активных»"}
    sup = request.app.state.sup
    if sup.state != "idle":
        return {"ok": False, "error": "Сначала остановите прогон"}
    if request.app.state.warmup.status().get("running"):
        return {"ok": False, "error": "Идёт прогрев профилей — дождитесь завершения"}
    if str(target.folder) in sup.busy_profile_paths():
        return {"ok": False, "error": "Профиль занят потоком"}
    if str(target.folder) in request.app.state.manual.busy_paths():
        return {"ok": False, "error": "Профиль открыт в ручном режиме — закройте его"}
    try:
        removed = store.delete_active(name)
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Не удалось удалить папку профиля: {exc}"}
    if removed is None:
        return {"ok": False, "error": "Профиль не найден"}
    fingerprints.forget(name)
    warmup.forget(name)
    profile_actions.forget(name)
    sku_usage.forget_profile(name)
    ProxyAssignments().forget(name)
    await asyncio.to_thread(shardbrowser.delete_saved, settings, name)
    await request.app.state.bus.log(
        None, f"Профиль {name} удалён вместе с папкой и куки", "warn"
    )
    await request.app.state.bus.publish("profiles_changed", {"action": "delete", "name": name})
    return {"ok": True, "profiles": store.state()}


@router.get("/warmup")
async def warmup_status(request: Request) -> dict:
    return {**request.app.state.warmup.status(), "history": warmup.summary()}


@router.post("/warmup/start")
async def warmup_start(payload: WarmupStart, request: Request) -> dict:
    supervisor = request.app.state.sup
    if supervisor.state != "idle":
        return {
            "ok": False,
            "error": "Сначала остановите прогон: прогрев и очередь одновременно не запускаются",
        }
    busy = supervisor.busy_profile_paths() | request.app.state.manual.busy_paths()
    return await request.app.state.warmup.start(
        load_settings(),
        payload.count,
        busy_paths=busy,
        force=payload.force,
    )


@router.post("/warmup/stop")
async def warmup_stop(request: Request) -> dict:
    return await request.app.state.warmup.stop()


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


@router.post("/proxies/assign")
async def proxies_assign(request: Request) -> dict:
    """Дозакрепляет за профилями прокси, у которых закрепления ещё нет."""
    settings = load_settings()
    path = _proxy_path(settings)
    pool = ProxyPool(str(path) if path else None)
    if pool.size == 0:
        return {"ok": False, "error": "Нет прокси: добавьте адреса в список"}
    assignments = ProxyAssignments()
    active = ProfileStore(settings).list("active")
    assigned = 0
    for profile in active:
        if pool.find(assignments.get(profile.id)) is None:
            assignments.proxy_for(profile.id, pool)
            assigned += 1
    await request.app.state.bus.log(
        None, f"Закреплено прокси за профилями: {assigned} из {len(active)}", "success"
    )
    return {
        "ok": True,
        "assigned": assigned,
        "profiles": len(active),
        **_proxy_rows(settings, request.app.state.proxy_check.results_by_raw()),
    }


@router.post("/proxies/rebalance")
async def proxies_rebalance(request: Request) -> dict:
    """Заново раскладывает все активные профили по пулу (меняет им IP)."""
    settings = load_settings()
    path = _proxy_path(settings)
    pool = ProxyPool(str(path) if path else None)
    if pool.size == 0:
        return {"ok": False, "error": "Нет прокси: добавьте адреса в список"}
    active = ProfileStore(settings).list("active")
    if not active:
        return {"ok": False, "error": "Нет активных профилей"}
    assigned = ProxyAssignments().rebalance([profile.id for profile in active], pool)
    await request.app.state.bus.log(
        None,
        f"Перераспределено профилей по прокси: {assigned} на {pool.size} адресов",
        "warn",
    )
    return {
        "ok": True,
        "assigned": assigned,
        "profiles": len(active),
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
    if request.app.state.warmup.status().get("running"):
        return {"ok": False, "error": "Сначала дождитесь окончания прогрева профилей"}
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
    profile, _ = store.acquire(0)  # всегда безакк, чтобы не жечь аккаунт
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
