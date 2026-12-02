"""Прогрев профилей: открыть Ozon, полистать и закрыть в несколько потоков.

Нужен после генератора профилей: пустая папка Chrome не содержит куков, и
первый заход в Ozon выглядит как «совсем новый» браузер. Прогрев даёт профилю
историю и куки, чтобы следующие прогоны были менее подозрительными.

В режиме AdsPower куки и история живут в профиле AdsPower, поэтому «новый
профиль» — это не пустая папка, а профиль без отметки о прогреве. История
хранится в ``warmup.json``: когда профиль грели в последний раз и сколько раз.
Повторно прогревать раньше ``general.warmup_repeat_days`` дней не нужно.

Не пересекается с очередью: запускается только когда Supervisor в idle и
пропускает профили, занятые прогоном или ручным режимом.
"""

from __future__ import annotations

import asyncio
import json
import random
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..browser import win_window
from ..browser.fp_report import log_fingerprint
from ..browser.profiles import Profile, ProfileStore
from ..browser.providers import BrowserProvider, build_provider
from ..browser.proxies import Proxy, ProxyAssignments, ProxyPool
from ..browser.session import BrowserSession
from ..core.config import AppSettings, app_data_dir
from ..core.events import EventBus
from ..integrations.ltespace import rotate_for_proxy, timezone_for_proxy
from ..flows.base import ScenarioError
from ..flows.ozon import BASE, _dismiss_overlays, _wait_challenge
from .. import human

WARM_QUERIES = (
    "наушники беспроводные",
    "лампа настольная",
    "чехол для телефона",
    "кроссовки мужские",
    "крем для лица",
    "мышь беспроводная",
    "термокружка",
    "рюкзак городской",
    "кофе в зернах",
    "настольные игры",
    "футболка оверсайз",
    "умная колонка",
)

STATE_VERSION = 1
_HISTORY_LOCK = threading.Lock()


def history_path() -> Path:
    return app_data_dir() / "warmup.json"


def _load_history() -> dict[str, Any]:
    path = history_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STATE_VERSION, "profiles": {}}


def _save_history(data: dict[str, Any]) -> None:
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def history_entry(profile_id: str) -> dict[str, Any] | None:
    entry = _load_history()["profiles"].get(profile_id)
    return entry if isinstance(entry, dict) else None


def mark_warmed(profile_id: str, ok: bool, error: str | None = None) -> None:
    """Отмечает попытку прогрева: дату успеха и текст последней ошибки."""
    with _HISTORY_LOCK:
        data = _load_history()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        entry = profiles.get(profile_id)
        entry = entry if isinstance(entry, dict) else {}
        entry["runs"] = int(entry.get("runs") or 0) + 1
        entry["last_attempt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        entry.setdefault("warmed_at", None)
        if ok:
            entry["warmed_at"] = entry["last_attempt"]
            entry["last_error"] = None
        elif error:
            entry["last_error"] = error[:300]
        profiles[profile_id] = entry
        data["version"] = STATE_VERSION
        _save_history(data)


def forget(profile_id: str) -> bool:
    with _HISTORY_LOCK:
        data = _load_history()
        if profile_id not in data["profiles"]:
            return False
        data["profiles"].pop(profile_id, None)
        _save_history(data)
        return True


def summary() -> dict[str, Any]:
    data = _load_history()
    items = [
        {"profile": key, **value}
        for key, value in sorted(data["profiles"].items())
        if isinstance(value, dict)
    ]
    return {"profiles": len(items), "items": items}


def _engine_label(session: BrowserSession) -> str:
    return {
        "adspower": "AdsPower",
        "shardx": "ShardBrowser",
        "camoufox": "Camoufox",
    }.get(getattr(session, "kind", ""), "движок")


class WarmupManager:
    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._state = self._idle_state()

    @staticmethod
    def _idle_state() -> dict[str, Any]:
        return {
            "running": False,
            "total": 0,
            "done": 0,
            "failed": 0,
            "current": None,
            "error": None,
            "started_at": None,
            "finished_at": None,
        }

    def status(self) -> dict[str, Any]:
        return dict(self._state)

    def _candidates(
        self, settings: AppSettings, busy_paths: set[str], force: bool = False
    ) -> list[Profile]:
        store = ProfileStore(settings)
        busy = {path.lower() for path in busy_paths}
        repeat_days = max(0, int(settings.general.warmup_repeat_days))
        now = datetime.now()
        result: list[Profile] = []
        for profile in store.list("active"):
            if str(profile.folder).lower() in busy:
                continue
            if not force:
                entry = history_entry(profile.id) or {}
                warmed_at = entry.get("warmed_at")
                if warmed_at:
                    try:
                        when = datetime.strptime(str(warmed_at), "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        when = None
                    if when is not None and (now - when).days < repeat_days:
                        continue
            result.append(profile)
        return result

    async def start(
        self,
        settings: AppSettings,
        count: int,
        busy_paths: set[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        if self._state["running"]:
            return {"ok": False, "error": "Прогрев уже идёт"}
        candidates = self._candidates(settings, busy_paths or set(), force)
        if not candidates:
            return {
                "ok": False,
                "error": "Нет профилей для прогрева: все прогреты недавно "
                f"(порог {settings.general.warmup_repeat_days} дн.)",
            }
        chosen = candidates[:count]
        self._stop.clear()
        self._state = {
            "running": True,
            "total": len(chosen),
            "done": 0,
            "failed": 0,
            "current": None,
            "error": None,
            "started_at": datetime.now().strftime("%H:%M:%S"),
            "finished_at": None,
        }
        self._task = asyncio.create_task(self._run(settings, chosen), name="warmup")
        mode = {
            "adspower": "AdsPower",
            "shardx": "ShardBrowser",
            "camoufox": "Camoufox",
        }.get(settings.browser.provider, "штатный браузер")
        await self.bus.log(
            None,
            f"Прогрев профилей ({mode}): {len(chosen)} шт. "
            f"({chosen[0].label} … {chosen[-1].label}), потоков {max(1, int(settings.general.threads))}",
        )
        return {
            "ok": True,
            "total": len(chosen),
            "names": [profile.label for profile in chosen],
            "status": self.status(),
        }

    async def stop(self) -> dict[str, Any]:
        if not self._state["running"]:
            return {"ok": False, "error": "Прогрев не запущен"}
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        return {"ok": True, "status": self.status()}

    async def _run(self, settings: AppSettings, profiles: list[Profile]) -> None:
        provider: BrowserProvider | None = None
        pool = ProxyPool(settings.general.proxies_file or None)
        pool.max_per_proxy = max(1, int(settings.general.proxy_max_threads))
        assignments = ProxyAssignments()
        blocked_raws: set[str] = set()
        max_attempts = max(2, pool.size + 1)
        active: set[str] = set()

        def publish_current() -> None:
            self._state["current"] = ", ".join(sorted(active)) or None

        try:
            provider = build_provider(settings.browser)
            threads = max(1, int(settings.general.threads))
            capacity = pool.size * pool.max_per_proxy if pool.size else threads
            concurrency = max(1, min(threads, capacity, len(profiles)))
            if concurrency < threads:
                await self.bus.log(
                    None,
                    f"Прогрев: потоков {concurrency} вместо {threads} — "
                    "прокси/профилей меньше, лишние слоты не занимаем",
                    "warn",
                )
            await self.bus.log(
                None,
                f"Прогрев: {len(profiles)} профилей в {concurrency} поток(а)",
            )
            semaphore = asyncio.Semaphore(concurrency)
            interval = max(0, int(settings.general.thread_start_interval_sec))
            tasks: list[asyncio.Task] = []

            async def worker(index: int, profile: Profile) -> None:
                async with semaphore:
                    if self._stop.is_set():
                        return
                    active.add(profile.label)
                    publish_current()
                    try:
                        ok, detail = await self._warm_one(
                            profile,
                            settings,
                            provider,
                            pool,
                            assignments,
                            blocked_raws,
                            max_attempts,
                        )
                        if ok:
                            self._state["done"] += 1
                            await self.bus.log(
                                None,
                                f"Прогрев {index}/{len(profiles)}: "
                                f"{profile.label}{detail} — готов",
                                "success",
                            )
                        else:
                            self._state["failed"] += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self._state["failed"] += 1
                        message = f"{type(exc).__name__}: {exc}"[:300]
                        await asyncio.to_thread(
                            mark_warmed, profile.id, False, message
                        )
                        await self.bus.log(
                            None,
                            f"Прогрев {profile.label}: {message}"[:400],
                            "error",
                        )
                    finally:
                        active.discard(profile.label)
                        publish_current()

            for index, profile in enumerate(profiles, 1):
                if self._stop.is_set():
                    break
                tasks.append(asyncio.create_task(worker(index, profile)))
                if index < len(profiles) and interval:
                    await asyncio.sleep(interval)
            if tasks:
                await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._state["error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            self._state["running"] = False
            self._state["current"] = None
            self._state["finished_at"] = datetime.now().strftime("%H:%M:%S")
            self._task = None
            await self.bus.log(
                None,
                f"Прогрев завершён: готово {self._state['done']}, "
                f"ошибок {self._state['failed']}",
                "success" if not self._state["failed"] else "warn",
            )

    async def _warm_one(
        self,
        profile: Profile,
        settings: AppSettings,
        provider: BrowserProvider,
        pool: ProxyPool,
        assignments: ProxyAssignments,
        blocked_raws: set[str],
        max_attempts: int,
    ) -> tuple[bool, str]:
        """Один профиль: прокси → браузер → прогулка по Ozon → закрытие."""
        proxy: Proxy | None = None
        session: BrowserSession | None = None
        assigned = None
        detail = ""
        try:
            if pool.size:
                assigned = assignments.proxy_for(profile.id, pool)
                desired = assigned.raw if assigned is not None else None
                if desired in blocked_raws:
                    desired = None
                proxy = pool.acquire(desired)
                if proxy is None or proxy.raw in blocked_raws:
                    if proxy is not None:
                        pool.release(proxy)
                    proxy = None
                    for candidate in pool.items:
                        if candidate.raw in blocked_raws:
                            continue
                        acquired = pool.acquire(candidate.raw)
                        if acquired is not None:
                            proxy = acquired
                            break
                if proxy is None:
                    await self.bus.log(
                        None,
                        f"Прогрев {profile.label}: нет чистых прокси "
                        "(все оставшиеся заблокированы Ozon)",
                        "warn",
                    )
                    return False, ""
            if assigned is not None and proxy is not None and proxy.raw != assigned.raw:
                # Закреплённый адрес заблокирован — запоминаем рабочий.
                assignments.set(profile.id, proxy.raw)

            attempt = 0
            while True:
                attempt += 1
                session = await provider.open(
                    profile, proxy, timezone=timezone_for_proxy(proxy)
                )
                await log_fingerprint(self.bus, session)
                if session.external_id:
                    engine = _engine_label(session)
                    await self.bus.log(
                        None,
                        f"Прогрев {profile.label}: {engine} {session.external_id}",
                    )
                try:
                    await self._browse(session, settings)
                    break
                except ScenarioError as exc:
                    if exc.code != "ozon_blocked":
                        raise
                    if attempt > max_attempts or proxy is None:
                        raise
                    # 1) Ручная ротация того же прокси (приватный тариф).
                    is_ltespace = "ltespace.net" in (proxy.server or "")
                    if (
                        is_ltespace
                        and settings.ltespace.enabled
                        and settings.ltespace.rotate_on_block
                    ):
                        await self.bus.log(
                            None,
                            f"Прогрев {profile.label}: {exc} — меняю IP",
                            "warn",
                        )
                        await self._close_quiet(provider, session)
                        session = None
                        try:
                            rotation = await asyncio.to_thread(
                                rotate_for_proxy, settings, proxy
                            )
                        except Exception as rot_exc:  # noqa: BLE001
                            rotation = {
                                "ok": False,
                                "error": f"{type(rot_exc).__name__}: {rot_exc}",
                            }
                        if rotation.get("ok"):
                            if rotation.get("new_ip"):
                                await self.bus.log(
                                    None,
                                    f"Новый IP: {rotation['new_ip']}",
                                )
                            await asyncio.sleep(3)
                            continue
                        await self.bus.log(
                            None,
                            f"Прогрев {profile.label}: "
                            f"{rotation.get('error') or 'IP не сменился'}",
                            "warn",
                        )
                    # 2) Другой прокси из пула.
                    blocked_raws.add(proxy.raw)
                    blocked_label = proxy.masked()
                    await self._close_quiet(provider, session)
                    session = None
                    pool.release(proxy)
                    proxy = None
                    for candidate in pool.items:
                        if candidate.raw in blocked_raws:
                            continue
                        acquired = pool.acquire(candidate.raw)
                        if acquired is None:
                            continue
                        proxy = acquired
                        assignments.set(profile.id, proxy.raw)
                        await self.bus.log(
                            None,
                            f"Прогрев {profile.label}: прокси {blocked_label} "
                            f"заблокирован Ozon — беру {proxy.masked()}",
                            "warn",
                        )
                        break
                    if proxy is None:
                        await self.bus.log(
                            None,
                            f"Прогрев {profile.label}: все прокси пула "
                            "заблокированы Ozon — добавьте чистый адрес",
                            "error",
                        )
                        raise
                    continue

            if session.external_id:
                detail = f" ({_engine_label(session)} {session.external_id})"
            await asyncio.to_thread(mark_warmed, profile.id, True)
            return True, detail
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"[:300]
            await asyncio.to_thread(mark_warmed, profile.id, False, message)
            await self.bus.log(
                None, f"Прогрев {profile.label}: {message}"[:400], "error"
            )
            return False, ""
        finally:
            if session is not None:
                await self._close_quiet(provider, session)
            if proxy is not None:
                pool.release(proxy)

    @staticmethod
    async def _close_quiet(
        provider: BrowserProvider, session: BrowserSession
    ) -> None:
        try:
            await provider.close(session)
        except Exception:  # noqa: BLE001
            pass

    async def _browse(self, session: BrowserSession, settings: AppSettings) -> None:
        page = session.page
        if session.hwnd and not settings.browser.headless and not settings.browser.show_on_start:
            # Греем пакетно — окна не должны перекрывать работу оператору.
            win_window.set_visible(session.hwnd, False)
            session.visible = False

        await self._open(session, f"{BASE}/")
        await human.pause(0.4, 0.9)
        await self._scroll(page, random.randint(4, 8))
        await human.jitter(page)
        await human.read(page, 3.0, 6.0)

        # 1–2 поисковых сценария с заходом в карточку: это ближе к живому
        # пользователю, чем один поиск, и оставляет больше cookie-истории.
        for query in random.sample(WARM_QUERIES, random.randint(1, 2)):
            await self._open(
                session, f"{BASE}/search/?text={quote(query)}&from_global=true"
            )
            await self._scroll(page, random.randint(3, 6))
            await human.jitter(page)
            await self._open_card(session)
            await human.read(page, 2.0, 4.0)
            await human.wheel(page, -random.randint(200, 500))
            await asyncio.sleep(random.uniform(2.0, 5.0))

    async def _open(self, session: BrowserSession, url: str) -> None:
        page = session.page
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if await self._blocked(page):
            raise RuntimeError("Ozon блокирует IP: страница «Похоже, нет соединения»")
        await _wait_challenge(page, "прогрев", self.bus, None, session=session)
        await _dismiss_overlays(page)
        await asyncio.sleep(random.uniform(2.0, 4.0))

    async def _open_card(self, session: BrowserSession) -> None:
        """Открывает одну карточку из выдачи; ошибки не валят прогрев."""
        page = session.page
        try:
            links = page.locator('a[href*="/product/"]')
            count = await links.count()
            if count == 0:
                return
            link = links.nth(random.randrange(min(count, 12)))
            if not await link.is_visible():
                return
            await human.click(page, link, timeout=15000)
            await asyncio.sleep(random.uniform(2.0, 4.0))
            await _dismiss_overlays(page)
            await self._scroll(page, random.randint(2, 4))
            await human.read(page, 1.5, 3.0)
            await page.go_back(wait_until="domcontentloaded", timeout=60000)
            await _dismiss_overlays(page)
        except Exception:  # noqa: BLE001 — карточка не обязательна
            return

    @staticmethod
    async def _blocked(page: Any) -> bool:
        """Страница-заглушка Ozon «Похоже, нет соединения» = блок по IP."""
        try:
            body = (await page.inner_text("body"))[:1500].lower()
        except Exception:  # noqa: BLE001
            return False
        return (
            "нет соединения" in body
            or "доступ ограничен" in body
            or "обратиться в поддержку" in body
        )

    @staticmethod
    async def _scroll(page: Any, steps: int) -> None:
        for _ in range(steps):
            await human.wheel(page, random.randint(350, 900))
            await asyncio.sleep(random.uniform(0.8, 1.6))
