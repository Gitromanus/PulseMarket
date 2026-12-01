"""Сценарий Ozon (M3): гео → поиск → позиция → карточка → действия.

Селекторы — в `selectors/ozon.json` (сняты с реальной выдачи), каждый шаг имеет
fallback. Необязательные действия деградируют с предупреждением, ключевые
(выдача, позиция, карточка) падают с кодом и артефактами.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from .. import human
from ..browser import win_window
from ..browser.session import BrowserSession
from ..core import profile_actions
from ..core.config import AppSettings, load_settings
from ..core.events import EventBus
from .base import ScenarioError, capture_failure, now_iso, read_for, sku_from_href
from .captcha_solver import solve_slider
from .selectors import SelectorNotFound, SelectorRegistry

BASE = "https://www.ozon.ru"
SEARCH_TIMEOUT = 30000
# Если позицию не удалось найти за это время, не держим поток: открываем
# карточку по прямой ссылке, а позицию вернём позже.
POSITION_BUDGET_SEC = 120.0
# После первых in-page запросов переходим на пачки через контекст браузера:
# так глубокие позиции (1000+) находятся за секунды, а не за минуты.
API_BATCH_SIZE = 8

COLLECT_JS = """
() => {
  const out = [];
  document.querySelectorAll('[data-widget="tileGridDesktop"] a[href*="/product/"]').forEach(a => {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\\/product\\/[^/]+-(\\d+)\\//);
    if (m) out.push({ sku: m[1], href });
  });
  return out;
}
"""

# Колёсико может уйти в боковую колонку фильтров и не прокрутить выдачу.
# Докручиваем последнюю карточку в центр: так виртуальный список Ozon
# гарантированно видит нижнюю границу и подгружает следующий батч.
SCROLL_LAST_CARD_JS = """
() => {
  const links = document.querySelectorAll('[data-widget="tileGridDesktop"] a[href*="/product/"]');
  if (links.length) {
    links[links.length - 1].scrollIntoView({ block: 'center' });
  } else {
    window.scrollBy(0, 800);
  }
}
"""


# Ozon рисует выдачу бесконечным скроллом, но каждая порция серверного
# рендера содержит ссылку на следующую в состоянии пагинатора. Без
# `paginator_token` и `search_page_state` из неё `&page=2` возвращает первую
# страницу. Навигация по `nextPage` тоже канонизируется на первую, поэтому
# URL берём отсюда, а саму порцию запрашиваем через API infinite scroll.
PAGINATOR_NEXT_JS = """
() => {
  const nodes = document.querySelectorAll('[id^="state-infiniteVirtualPaginator"]');
  for (const node of nodes) {
    const raw = node.getAttribute('data-state');
    if (!raw) continue;
    try {
      const state = JSON.parse(raw);
      if (state && typeof state.nextPage === 'string' && state.nextPage) {
        return state.nextPage;
      }
    } catch (e) {
      // Битый data-state одного пагинатора не должен скрывать остальные.
    }
  }
  return null;
}
"""


# Размер одной порции API (строка сетки) виден в состоянии tileGridDesktop.
# Нужен, чтобы сразу прыгнуть на первую незагруженную страницу и не тратить
# запрос на page=2, которая и так уже есть в DOM.
GRID_PAGE_SIZE_JS = """
() => {
  const nodes = document.querySelectorAll('[id^="state-tileGridDesktop"]');
  for (const node of nodes) {
    const raw = node.getAttribute('data-state');
    if (!raw) continue;
    try {
      const state = JSON.parse(raw);
      if (state && Array.isArray(state.items) && state.items.length) {
        return state.items.length;
      }
    } catch (e) {
      // Битое состояние одной сетки не должно ломать остальные.
    }
  }
  return null;
}
"""


def _absolute_url(url: str) -> str:
    """nextPage приходит относительным путём, иногда с экранированием."""
    value = (url or "").strip()
    value = value.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
    if value.startswith("//"):
        return f"https:{value}"
    if value.startswith("/"):
        return f"{BASE}{value}"
    return value


def _url_key(url: str) -> str:
    return (url or "").split("#", 1)[0]


def _page_number(url: str) -> int | None:
    match = re.search(r"[?&]page=(\d+)", url or "")
    return int(match.group(1)) if match else None


def _absorb(
    cards: dict[str, str], batch: dict[str, str], target_sku: str
) -> tuple[int, str] | None:
    """Добавляет карточки и возвращает позицию цели в накопленной выдаче."""
    for sku, href in batch.items():
        cards.setdefault(sku, href)
    if target_sku not in cards:
        return None
    return list(cards).index(target_sku) + 1, cards[target_sku]


async def _next_page_url(page: Any) -> str | None:
    try:
        raw = await page.evaluate(PAGINATOR_NEXT_JS)
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    url = _absolute_url(str(raw))
    return url if url.startswith("http") else None


async def _grid_page_size(page: Any) -> int | None:
    try:
        value = await page.evaluate(GRID_PAGE_SIZE_JS)
    except Exception:  # noqa: BLE001
        return None
    try:
        size = int(value)
    except (TypeError, ValueError):
        return None
    return size if 1 <= size <= 200 else None


# Догрузка следующей порции выдачи через тот же API, который использует
# бесконечный скролл Ozon. In-page fetch идёт с куками/отпечатком браузера,
# поэтому не ловит 403, как обычный HTTP-клиент.
LISTING_HEADERS_JS = """
() => {
  // Ozon кладёт в window.__NUXT__.state.o3Params заголовки, с которыми
  // SPA запрашивает следующие порции выдачи. Без них API отдаёт 403
  // incident, даже если запрос идёт из самого браузера.
  let state = window.__NUXT__ && window.__NUXT__.state;
  if (typeof state === 'string') {
    try {
      state = JSON.parse(state);
    } catch (e) {
      state = null;
    }
  }
  const params = (state && state.o3Params) || {};
  const headers = {
    'accept': 'application/json, text/plain, */*',
    'x-requested-with': 'XMLHttpRequest',
  };
  for (const [key, value] of Object.entries(params)) {
    if (typeof value === 'string' && value) headers[key] = value;
  }
  if (!headers['x-o3-app-name']) headers['x-o3-app-name'] = 'entrypoint-api';
  return headers;
}
"""

FETCH_JSON_JS = """
async ([url, headers, timeoutMs]) => {
  const controller = new AbortController();
  const limit = Number(timeoutMs) > 0 ? Number(timeoutMs) : 10000;
  const timer = setTimeout(() => controller.abort(), limit);
  try {
    const resp = await fetch(url, {
      credentials: 'include',
      headers,
      signal: controller.signal,
    });
    return {
      status: resp.status,
      text: await resp.text(),
      ctype: resp.headers.get('content-type') || '',
    };
  } catch (e) {
    return { status: 0, text: String(e), ctype: '' };
  } finally {
    clearTimeout(timer);
  }
}
"""


def _api_url(listing_url: str, endpoint: str = "entrypoint-api") -> str:
    parts = urlsplit(listing_url)
    path_query = parts.path or "/"
    if parts.query:
        path_query = f"{path_query}?{parts.query}"
    return f"{BASE}/api/{endpoint}.bx/page/json/v2?url={quote(path_query, safe='')}"


def _parse_widgets(payload: str) -> dict[str, Any]:
    """Разворачивает widgetStates: значения там лежат JSON-строками."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return {}
    states = data.get("widgetStates") if isinstance(data, dict) else None
    if not isinstance(states, dict):
        return {}
    parsed: dict[str, Any] = {}
    for key, value in states.items():
        try:
            parsed[key] = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            continue
    return parsed


def _item_link(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    action = item.get("action")
    if isinstance(action, dict):
        link = action.get("link")
        if isinstance(link, str) and "/product/" in link:
            return link.replace("\\/", "/")
    # Ссылка бывает спрятана в mainState/rightState/atom.
    stack: list[Any] = [item]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, str) and "/product/" in node:
            link = node.replace("\\/", "/")
            if re.search(r"/product/[^/]+-\d+/", link):
                return link
    return None


def _api_cards(widgets: dict[str, Any]) -> tuple[dict[str, str], str | None]:
    """SKU → ссылка в порядке выдачи и ссылка на следующую API-страницу."""
    cards: dict[str, str] = {}
    next_url: str | None = None
    for key, state in widgets.items():
        if not isinstance(state, dict):
            continue
        if "infiniteVirtualPaginator" in key:
            nxt = state.get("nextPage")
            if isinstance(nxt, str) and nxt:
                next_url = _absolute_url(nxt)
        if "tileGridDesktop" not in key and "searchResultsV2" not in key:
            continue
        items = state.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            sku = item.get("skuId") or item.get("sku")
            link = _item_link(item)
            if sku is None and link:
                match = re.search(r"/product/[^/]+-(\d+)/", link)
                sku = match.group(1) if match else None
            if sku is None or not link:
                continue
            cards.setdefault(str(sku), link)
    return cards, next_url


def _api_page(widgets: dict[str, Any]) -> int | None:
    """Номер страницы, которую реально вернул API (поле page в виджете)."""
    for key, state in widgets.items():
        if not isinstance(state, dict):
            continue
        if "tileGridDesktop" not in key and "searchResultsV2" not in key:
            continue
        value = state.get("page")
        if isinstance(value, int):
            return value
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return None


def _next_page_from_text(payload: str, listing_url: str) -> str | None:
    """Страховка, если nextPage пришёл не в отдельном widgetState."""
    text = payload.replace('\\"', '"').replace("\\u002F", "/").replace("\\/", "/")
    match = re.search(r'"nextPage":"([^"]+)"', text)
    if not match:
        return None
    url = _absolute_url(match.group(1).replace("\\u002F", "/").replace("\\/", "/"))
    if not url.startswith("http"):
        return None
    # Не берём nextPage карусели/рекомендаций с другим путём.
    if urlsplit(url).path != urlsplit(listing_url).path:
        return None
    return url


async def _fetch_api_cards_request(
    page: Any, listing_url: str, headers: dict[str, Any], timeout_ms: int = 20000
) -> tuple[dict[str, str], str | None, dict[str, Any] | None, int | None]:
    """Запрос через HTTP-контекст браузера (те же куки/прокси, другой коннект).

    In-page fetch иногда намертво зависает на уже умершем keep-alive
    соединении: страница жива, а очередной запрос не возвращается. В этом
    случае page.request поднимает новое соединение и обычно отвечает сразу.
    """
    last: dict[str, Any] | None = None
    for endpoint in ("entrypoint-api", "composer-api"):
        api = _api_url(listing_url, endpoint)
        try:
            response = await page.request.get(
                api, headers=headers, timeout=timeout_ms
            )
            text = await response.text()
            raw: dict[str, Any] = {
                "status": response.status,
                "text": text,
                "ctype": (response.headers or {}).get("content-type", ""),
            }
        except Exception as exc:  # noqa: BLE001
            raw = {
                "status": 0,
                "text": f"{type(exc).__name__}: {exc}",
                "ctype": "",
            }
        last = raw
        if raw.get("status") != 200:
            continue
        widgets = _parse_widgets(str(raw.get("text") or ""))
        if not widgets:
            continue
        cards, next_url = _api_cards(widgets)
        if not next_url:
            next_url = _next_page_from_text(str(raw.get("text") or ""), listing_url)
        if cards or next_url:
            raw["via_request"] = True
            return cards, next_url, raw, _api_page(widgets)
    return {}, None, last, None


async def _fill_request_batch(
    page: Any,
    listing_url: str,
    headers: dict[str, Any],
    start_page: int,
    cache: dict[int, tuple[dict[str, str], str | None, dict[str, Any] | None, int | None]],
) -> None:
    """Загружает несколько API-страниц параллельно в контексте браузера."""
    pages = list(range(start_page, start_page + API_BATCH_SIZE))

    async def one(number: int):  # noqa: ANN202
        url = _listing_page_url(page.url, listing_url, number)
        if not url:
            return number, None
        return number, await _fetch_api_cards_request(page, url, headers)

    results = await asyncio.gather(*(one(number) for number in pages), return_exceptions=True)
    for item in results:
        if isinstance(item, Exception):
            continue
        number, result = item
        if result and (result[0] or result[2]):
            cache[number] = result


async def _fetch_api_cards(
    page: Any,
    listing_url: str,
    prefer_request: bool = False,
    cache: dict[int, tuple[dict[str, str], str | None, dict[str, Any] | None, int | None]]
    | None = None,
) -> tuple[dict[str, str], str | None, dict[str, Any] | None, int | None]:
    last: dict[str, Any] | None = None
    page_no = _page_number(listing_url) or 1
    if prefer_request and cache is not None and page_no in cache:
        result = cache[page_no]
        raw = result[2]
        if isinstance(raw, dict):
            raw["_batch_cached"] = True
        return result

    try:
        headers = await page.evaluate(LISTING_HEADERS_JS)
    except Exception:  # noqa: BLE001
        headers = {}
    if not isinstance(headers, dict):
        headers = {}
    headers.setdefault("referer", str(getattr(page, "url", "") or BASE))
    headers.setdefault("origin", BASE)

    if prefer_request:
        if cache is not None:
            await _fill_request_batch(page, listing_url, headers, page_no, cache)
            result = cache.get(page_no)
            if result is not None:
                return result
        return await _fetch_api_cards_request(page, listing_url, headers)

    # Основной путь — fetch из самой страницы. Лимит короткий: если соединение
    # умерло, ждать 25–37 секунд бессмысленно, быстрее переключиться на
    # page.request и продолжить с того же места.
    for endpoint, timeout_ms in (
        ("entrypoint-api", 10000),
        ("composer-api", 8000),
    ):
        api = _api_url(listing_url, endpoint)
        try:
            raw = await page.evaluate(FETCH_JSON_JS, [api, headers, timeout_ms])
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(raw, dict):
            continue
        last = raw
        if raw.get("status") != 200:
            if raw.get("status") == 0:
                fallback = await _fetch_api_cards_request(
                    page, listing_url, headers
                )
                if fallback[0] or fallback[2]:
                    return fallback
                return {}, None, last, None
            continue
        widgets = _parse_widgets(str(raw.get("text") or ""))
        if not widgets:
            continue
        cards, next_url = _api_cards(widgets)
        if not next_url:
            next_url = _next_page_from_text(str(raw.get("text") or ""), listing_url)
        if cards or next_url:
            return cards, next_url, raw, _api_page(widgets)
    # In-page ответил 403/битым JSON: пробуем тот же URL через контекст
    # браузера, там соединение и TLS-сессия другие.
    fallback = await _fetch_api_cards_request(page, listing_url, headers)
    if fallback[0] or fallback[2]:
        return fallback
    return {}, None, last, None


def _listing_page_url(current: str, state_url: str, page_no: int) -> str | None:
    """Собирает URL страницы `page_no` с токенами пагинатора.

    `nextPage` из состояния Ozon иногда содержит номер текущей страницы
    (prevPage и nextPage могут указывать на один и тот же `page=2`), поэтому
    номер подставляем сами, а из состояния берём только токены.
    """
    try:
        parts = urlsplit(current)
        state = dict(parse_qsl(urlsplit(state_url).query))
    except ValueError:
        return None
    if not parts.scheme or not parts.netloc:
        return None
    drop = {
        "page",
        "layout_page_index",
        "paginator_token",
        "search_page_state",
        "start_page_id",
    }
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in drop
    ]
    for key in ("paginator_token", "search_page_state", "start_page_id"):
        if state.get(key):
            query.append((key, state[key]))
    query.append(("layout_page_index", str(page_no)))
    query.append(("page", str(page_no)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _chance(pct: int) -> bool:
    return random.randint(1, 100) <= max(0, min(100, pct))


async def _collect_cards(
    page: Any,
    session: BrowserSession | None = None,
    max_steps: int = 24,
    stable_limit: int = 6,
) -> dict[str, str]:
    """Собирает SKU → href в порядке отрисовки, накапливая батчи при скролле.

    Ozon виртуализирует сетку, поэтому нельзя полагаться на один снимок DOM.
    Через медленный прокси первые 8 карточек приходят сразу, а остальные —
    позже; ранний выход по «двум стабильным итерациям» терял страницу.
    При постраничном обходе `max_steps` ограничивает прокрутку одной страницей:
    иначе виртуальный список успевает уйти на десятки страниц вперёд и
    упирается в тот самый зависший спиннер.
    """
    cards: dict[str, str] = {}
    stable = 0
    last_height = 0
    # Дать сетке догрузить первый батч, а не снимать 8 скелетонов.
    await asyncio.sleep(random.uniform(1.5, 2.8))
    for _ in range(max_steps):
        challenge = await _find_challenge(page)
        if challenge:
            await _wait_challenge(page, "выдача", session=session)
        batch = await page.evaluate(COLLECT_JS)
        before = len(cards)
        for item in batch:
            cards.setdefault(item["sku"], item["href"])
        try:
            height = int(await page.evaluate("document.documentElement.scrollHeight"))
        except Exception:  # noqa: BLE001
            height = last_height
        if len(cards) == before and height <= last_height:
            stable += 1
        else:
            stable = 0
        last_height = max(last_height, height)
        if stable >= stable_limit:
            break
        await human.jitter(page)
        await page.mouse.wheel(0, random.randint(700, 1100))
        await asyncio.sleep(random.uniform(1.0, 1.6))
        # Даже если колесо попало в фильтр, JS-докрутка последней карточки
        # должна довести виртуальный список до границы подгрузки.
        try:
            await page.evaluate(SCROLL_LAST_CARD_JS)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(random.uniform(0.8, 1.4))
    return cards


CHALLENGE_MARKERS = (
    "fab_chlg",
    "abt-challenge",
    "variti",
    "antibot",
    "challenge",
    "captcha",
    "доступ ограничен",
    "подтвердите, что вы не робот",
    "проверка браузера",
    "слишком много запросов",
    "are you a robot",
)

OVERLAY_ACCEPT = ("Ок", "ОК", "Хорошо", "Принять все", "Принять", "Понятно", "Согласен", "OK")
OVERLAY_SKIP = ("Не сейчас", "Позже")

COOKIE_MARKERS = (
    "используем куки",
    "файлов куки",
    "рекомендательные технологии",
    "cookie-файл",
)


async def _accept_cookie_banner(
    page: Any, bus: EventBus | None = None, thread_id: int | None = None
) -> bool:
    """Ждёт появления cookie-баннера и жмёт «Ок»/«Принять».

    Баннер Ozon рендерится уже после domcontentloaded, поэтому одной проверки
    сразу после загрузки мало: ждём до 3,5 секунд и ищем кнопку и по роли,
    и по тексту (иногда это div с role=button).
    """
    deadline = time.monotonic() + 3.5
    while time.monotonic() < deadline:
        try:
            text = (await page.inner_text("body"))[:6000].lower()
        except Exception:  # noqa: BLE001
            text = ""
        if not any(marker in text for marker in COOKIE_MARKERS):
            return False
        for label in ("Ок", "ОК", "OK", "Принять все", "Принять", "Согласен"):
            variants = (
                page.get_by_role("button", name=label, exact=False),
                page.locator("button", has_text=label),
                page.locator("[role=button]", has_text=label),
            )
            for locator in variants:
                try:
                    if await locator.count() and await locator.first.is_visible():
                        await human.click(page, locator.first)
                        await human.pause(0.4, 0.9)
                        if bus is not None:
                            await bus.log(
                                thread_id, f"Закрыли cookie-баннер «{label}»"
                            )
                        return True
                except Exception:  # noqa: BLE001
                    continue
        await asyncio.sleep(0.6)
    return False


async def _dismiss_overlays(
    page: Any, bus: EventBus | None = None, thread_id: int | None = None
) -> None:
    """Закрывает cookie-баннер и «Добавить адрес»: они перехватывают клики."""
    await _accept_cookie_banner(page, bus, thread_id)
    for label in OVERLAY_ACCEPT:
        try:
            button = page.get_by_role("button", name=label, exact=False)
            if await button.count() and await button.first.is_visible():
                await human.click(page, button.first)
                await human.pause(0.3, 0.8)
                if bus is not None:
                    await bus.log(thread_id, f"Закрыли баннер «{label}»")
                break
        except Exception:  # noqa: BLE001
            continue
    for label in OVERLAY_SKIP:
        try:
            button = page.get_by_role("button", name=label, exact=False)
            if await button.count() and await button.first.is_visible():
                await human.click(page, button.first)
                await human.pause(0.3, 0.8)
                break
        except Exception:  # noqa: BLE001
            continue


async def _confirm_size_dialog(
    page: Any, bus: EventBus | None = None, thread_id: int | None = None
) -> bool:
    """Дожим «В корзину» после модалки «Выберите размер».

    Ozon не кладёт товар в корзину, пока не выбран размер. В модалке размер —
    это ссылка на вариант товара с ``is_apparel_size_selected=true``: клик
    переводит на карточку нужного размера, там жмём «В корзину» ещё раз.
    """
    try:
        title = page.locator("text=Выберите размер")
        if not await title.count():
            return True
    except Exception:  # noqa: BLE001
        return True

    try:
        modal = page.locator('div[data-widget="modalLayout"]').last
        links = modal.locator(
            '[data-widget="universalAspects"] a[href*="is_apparel_size_selected=true"]'
        )
        total = await links.count()
        choices: list[tuple[Any, str]] = []
        for index in range(total):
            link = links.nth(index)
            try:
                if not await link.is_visible():
                    continue
                label = " ".join((await link.inner_text()).split())
                css = (await link.get_attribute("class")) or ""
                aria = (await link.get_attribute("aria-disabled")) or ""
                if "disabled" in css.lower() or aria == "true":
                    continue
                choices.append((link, label))
            except Exception:  # noqa: BLE001
                continue
        if not choices:
            if bus is not None:
                await bus.log(thread_id, "Модалка размера: нет доступных размеров", "warn")
            return False

        link, label = random.choice(choices)
        await human.click(page, link)
        await human.pause(2.0, 3.5)
        if bus is not None:
            await bus.log(thread_id, f"Выбрали размер: {label[:40]}")

        # После выбора размера модалка остаётся: в ней своя кнопка «В корзину».
        # Кликаем именно её, иначе клик уходит на перекрытую страницу.
        if await title.count():
            button = modal.locator('[data-widget="webAddToCart"] button').first
            if not await button.count():
                button = modal.get_by_role("button", name="В корзину", exact=False).first
            await human.click(page, button)
            await human.pause(1.0, 2.0)

        for _ in range(16):
            if not await title.count():
                return True
            await asyncio.sleep(0.5)
        return False
    except Exception as exc:  # noqa: BLE001 — не валим карточку из-за модалки
        if bus is not None:
            await bus.log(
                thread_id, f"Модалка размера: {type(exc).__name__}: {exc}", "warn"
            )
        return False


async def _wait_card_ready(
    page: Any, bus: EventBus, thread_id: int, timeout: int = 15000
) -> None:
    """Ждёт заголовок карточки: на медленном прокси DOM приходит позже."""
    try:
        await page.wait_for_selector(
            '[data-widget="webProductHeading"], [data-widget="webDetailSKU"], h1',
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001
        await bus.log(thread_id, f"Карточка: заголовок не появился за {timeout // 1000} с", "warn")
    await human.pause(0.8, 1.8)


def _url_markers(value: str) -> str:
    """URL без query/fragment: `captchaDone=true` в query — не челлендж.

    Ozon после решённой капчи оставляет в адресе `abt_att` и `captchaDone`,
    из-за чего проверка по полному URL навсегда считала страницу капчей.
    """
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    if not parts.scheme and not parts.netloc:
        return value
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


async def _find_challenge(page: Any) -> str | None:
    """Ищет челлендж в URL, заголовке, всех фреймах и тексте страницы.

    Проверять только title после загрузки мало: Variti подсовывает iframe и
    меняет разметку уже после первого рендера.
    """

    def hit(value: str) -> bool:
        text = (value or "").lower()
        return any(marker in text for marker in CHALLENGE_MARKERS)

    url = page.url
    if hit(_url_markers(url)):
        return f"URL {url[:180]}"

    try:
        frames = page.frames
    except Exception:  # noqa: BLE001
        frames = []
    for frame in frames:
        try:
            if hit(_url_markers(frame.url)):
                return f"фрейм {frame.url[:180]}"
        except Exception:  # noqa: BLE001
            continue
    for frame in frames:
        try:
            if frame == page.main_frame:
                continue
            text = (await frame.inner_text("body"))[:800]
            if hit(text):
                return f"фрейм {frame.url[:120]}: {text[:120].strip()}"
        except Exception:  # noqa: BLE001
            continue

    try:
        title = await page.title()
    except Exception:  # noqa: BLE001
        title = ""
    if hit(title):
        return f"заголовок «{title[:120]}»"

    try:
        body = (await page.inner_text("body"))[:2000]
    except Exception:  # noqa: BLE001
        body = ""
    if hit(body):
        return f"текст «{body[:160].strip()}»"
    return None


CHALLENGE_WAIT = 60.0
# Вход через главную и набор запроса. В фикстурах/офлайн-тестах выключается.
HUMAN_SEARCH = True
# Слайдер-пазл Ozon не решается сам: оператор двигает ползунок в окне браузера.
# После одного решения кука ставится и следующие заходы идут без капчи.
CAPTCHA_MANUAL_WAIT = 300.0
SLIDER_MARKERS = ("antibot captcha", "составьте пазл", "подтвердите, что вы не бот")
# Включается из run_ozon по настройке «перезапуск по капче»: пазл не ждём,
# а сразу отдаём сигнал supervisor — он закроет браузеры, сменит IP и
# запустит прогон заново.
ABORT_ON_SLIDER_CAPTCHA = False


async def _is_slider_captcha(page: Any) -> bool:
    """Отличает капчу-пазл (нужен человек) от авто-челленджа proof-of-work."""
    try:
        title = (await page.title()).lower()
    except Exception:  # noqa: BLE001
        title = ""
    if any(marker in title for marker in SLIDER_MARKERS):
        return True
    try:
        for frame in (page, *page.frames):
            if await frame.locator("#captcha-container, #slider-container, #puzzle").count():
                return True
    except Exception:  # noqa: BLE001
        pass
    try:
        body = (await page.inner_text("body"))[:1500].lower()
    except Exception:  # noqa: BLE001
        body = ""
    return any(marker in body for marker in SLIDER_MARKERS)


async def _challenge_blank(page: Any) -> bool:
    """Пустая капча: страница 403, пазл не отрисован.

    Ozon при отклонённом IP отдаёт HTML «Antibot Captcha», но `captcha_v12.js`
    и картинки не загружаются: контейнер остаётся `hidden`, `#image`/`#puzzle`
    имеют пустой `src`; текст-подсказка при этом бывает виден, но картинок нет.
    Ждать такую капчу 5 минут бессмысленно: это блок по IP, а не пазл.
    """
    try:
        state = await page.evaluate(
            "() => {"
            "  const text = (document.body ? document.body.innerText : '').trim();"
            "  const img = document.getElementById('image');"
            "  const puzzle = document.getElementById('puzzle');"
            "  return {"
            "    slider: !!document.getElementById('captcha-container'),"
            "    text: text.length,"
            "    image: (img && img.naturalWidth) || 0,"
            "    puzzle: (puzzle && puzzle.naturalWidth) || 0,"
            "  };"
            "}"
        )
    except Exception:  # noqa: BLE001
        return False
    return (
        bool(state.get("slider"))
        # Текст не показателен: подсказка видна и без загруженных картинок.
        and int(state.get("image") or 0) == 0
        and int(state.get("puzzle") or 0) == 0
    )


async def _challenge_ip(page: Any) -> str:
    try:
        return str(
            await page.evaluate(
                "() => { const el = document.getElementById('captcha-ip');"
                " return el ? el.value : ''; }"
            )
        )
    except Exception:  # noqa: BLE001
        return ""


async def _clear_ozon_state(page: Any) -> bool:
    """Удаляет куки и storage Ozon: профиль мог запомнить блокировку.

    Куки чистим целиком (`clear_cookies`): у Ozon блокировка ставится сразу на
    несколько доменов, и точечное удаление по `domain` её пропускает. Профили
    приложения всё равно заточены под Ozon; после сброса нужно один раз войти
    в аккаунт заново, если он использовался.
    """
    cleared = False
    try:
        await page.context.clear_cookies()
        cleared = True
    except Exception:  # noqa: BLE001
        pass
    try:
        context = page.context
        cdp = await context.new_cdp_session(page)
        for origin in ("https://www.ozon.ru", "https://ozon.ru"):
            await cdp.send(
                "Storage.clearDataForOrigin",
                {"origin": origin, "storageTypes": "all"},
            )
        cleared = True
        try:
            await cdp.detach()
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001 — не Chromium/CDP: куки уже почищены
        pass
    return cleared

async def _recover_blank(
    page: Any, bus: EventBus | None, thread_id: int | None
) -> bool:
    """Чистит состояние Ozon и перезагружает страницу.

    True — челленджа больше нет (обычно открылась главная/выдача).
    """
    if bus is not None:
        await bus.log(thread_id, "Пустая капча: чищу куки Ozon и перезагружаю", "warn")
    if not await _clear_ozon_state(page):
        return False
    try:
        await page.reload(wait_until="domcontentloaded", timeout=30000)
    except Exception:  # noqa: BLE001
        pass
    await asyncio.sleep(4.0)
    if not await _find_challenge(page):
        if bus is not None:
            await bus.log(thread_id, "После очистки куков Ozon открылся", "success")
        return True
    return False


async def _solve_with_2captcha(
    page: Any,
    where: str,
    bus: EventBus | None,
    thread_id: int | None,
    session: BrowserSession | None = None,
) -> bool:
    """Пробует решить слайдер-пазл через 2Captcha, если сервис включён."""
    try:
        captcha = (await asyncio.to_thread(load_settings)).captcha
    except Exception as exc:  # noqa: BLE001 — настройки не должны валить капчу
        if bus is not None:
            await bus.log(
                thread_id,
                f"2Captcha: настройки не прочитаны — {type(exc).__name__}: {exc}"[:300],
                "warn",
            )
        return False
    if not (captcha.enabled and (captcha.api_key or "").strip()):
        return False
    proxy = getattr(session, "proxy", None) if session is not None else None
    if proxy is not None and bus is not None:
        server = str(proxy.server or "").lower()
        if server.startswith(("http://", "https://")):
            await bus.log(
                thread_id,
                f"2Captcha: запросы идут через прокси {proxy.masked()}",
            )
        else:
            await bus.log(
                thread_id,
                "2Captcha: SOCKS-прокси для API не поддерживается — "
                "запросы пойдут с IP машины",
                "warn",
            )
    return await solve_slider(
        page,
        captcha,
        bus,
        thread_id,
        where=where,
        challenge_check=_find_challenge,
        proxy=proxy,
    )


async def _wait_challenge(
    page: Any,
    where: str,
    bus: EventBus | None = None,
    thread_id: int | None = None,
    timeout: float = CHALLENGE_WAIT,
    session: BrowserSession | None = None,
) -> None:
    """Даёт JS-челленджу Ozon (abt-challenge) пройти самому.

    Ozon отдаёт страницу «Antibot Challenge Page» с proof-of-work и через
    2–10 секунд сам делает `location.replace` на исходную выдачу. Если
    проверять заголовок сразу после `domcontentloaded`, любой челлендж
    выглядит как блок и прогон падает, хотя браузер его проходит.
    """
    challenge = await _find_challenge(page)
    if not challenge:
        return
    slider = await _is_slider_captcha(page)
    if slider and ABORT_ON_SLIDER_CAPTCHA:
        # Не рубим сразу: Ozon иногда сначала отдаёт промежуточный челлендж,
        # который через несколько секунд сам меняется на выдачу. Заодно
        # оператор успевает увидеть окно с капчей в превью.
        for _ in range(5):
            await asyncio.sleep(1.0)
            if not await _find_challenge(page):
                if bus is not None:
                    await bus.log(thread_id, "Проверка браузера пройдена")
                return
            if not await _is_slider_captcha(page):
                slider = False
                break
        if slider:
            if await _challenge_blank(page):
                if await _recover_blank(page, bus, thread_id):
                    return
                ip = await _challenge_ip(page)
                raise ScenarioError(
                    "ozon_blocked",
                    f"Ozon отдал пустую капчу (403) для IP {ip or '—'} ({where})",
                )
            if await _solve_with_2captcha(page, where, bus, thread_id, session=session):
                return
            raise ScenarioError("ozon_captcha", f"капча-пазл Ozon ({where})")
    if slider:
        # Пустая капча = Ozon отклонил IP (403). Даём JS и
        # картинкам шанс (до ~12 с), затем чистим куки Ozon
        # и перезагружаем: профиль мог запомнить блокировку.
        for _ in range(6):
            if not await _challenge_blank(page):
                break
            await asyncio.sleep(2.0)
        if await _challenge_blank(page):
            if await _recover_blank(page, bus, thread_id):
                return
            if await _challenge_blank(page):
                ip = await _challenge_ip(page)
                raise ScenarioError(
                    "ozon_blocked",
                    f"Ozon отдал пустую капчу (403) для IP {ip or '—'} ({where})",
                )
            slider = await _is_slider_captcha(page)
            if bus is not None:
                await bus.log(
                    thread_id,
                    "Капча перезагрузилась — ждём решения",
                    "warn",
                )
    if slider and await _solve_with_2captcha(page, where, bus, thread_id, session=session):
        return
    if slider and timeout < CAPTCHA_MANUAL_WAIT:
        timeout = CAPTCHA_MANUAL_WAIT
    was_visible = bool(session.visible) if session is not None else True
    if bus is not None:
        if slider:
            await bus.log(
                thread_id,
                "Ozon просит капчу-пазл: сдвиньте ползунок в окне браузера, "
                f"ждём до {int(timeout // 60)} мин…",
                "warn",
            )
        else:
            await bus.log(thread_id, f"Ozon проверяет браузер ({where}), ждём автопрохождение…")
    if slider:
        # Показываем окно, даже если оператор его спрятал.
        if session is not None:
            try:
                if win_window.set_visible(session.hwnd, True):
                    session.visible = True
            except Exception:  # noqa: BLE001
                pass
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        challenge = await _find_challenge(page)
        if not challenge:
            if slider and session is not None and not was_visible:
                try:
                    win_window.set_visible(session.hwnd, False)
                    session.visible = False
                except Exception:  # noqa: BLE001
                    pass
            if bus is not None:
                await bus.log(
                    thread_id,
                    "Капча решена, продолжаем" if slider else "Проверка браузера пройдена",
                    "success",
                )
            return
    raise ScenarioError(
        "ozon_blocked",
        f"антибот не пройден за {int(timeout)} с ({where}): {challenge}",
    )


async def _read_watch(
    page: Any,
    seconds: float,
    bus: EventBus | None = None,
    thread_id: int | None = None,
    session: BrowserSession | None = None,
) -> None:
    """Чтение с проверкой капчи: Ozon может показать пазл уже после клика."""
    remaining = max(0.0, seconds)
    while remaining > 0:
        chunk = min(remaining, random.uniform(4.0, 7.0))
        await read_for(page, chunk)
        remaining -= chunk
        if await _find_challenge(page):
            await _wait_challenge(page, "карточка", bus, thread_id, session=session)


async def _search_like_human(
    page: Any,
    query: str,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
) -> bool:
    """Заходит на главную и вводит запрос в строку поиска, как человек.

    Прямой `goto(/search/?text=...)` с холодного профиля — самый заметный
    признак скрипта: нет реферра, нет набора текста, выдача открывается за
    доли секунды. Возвращает False, если ввод не удался (тогда вызывающий
    код откроет выдачу по URL).
    """
    try:
        await page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
        await _wait_challenge(page, "главная", bus, thread_id, session=session)
        await _dismiss_overlays(page, bus, thread_id)
        await human.pause(1.2, 2.8)
        await _dismiss_overlays(page, bus, thread_id)
        try:
            cursor_x = random.randint(140, 1150)
            cursor_y = random.randint(120, 620)
            await page.mouse.move(cursor_x, cursor_y, steps=random.randint(10, 22))
            human.set_cursor(page, cursor_x, cursor_y)
        except Exception:  # noqa: BLE001
            pass
        await human.pause(0.4, 1.2)

        box = page.locator("input[name='text']").first
        if not await box.count():
            box = page.locator("[data-widget='searchBarDesktop'] input").first
        if not await box.count():
            await bus.log(thread_id, "Поиск: строка не найдена, открываем выдачу по ссылке", "warn")
            return False

        await human.scroll_to(page, box, bias=0.2)
        # type_text сам кликает, печатает по символу и иногда «ошибается».
        await human.type_text(page, box, query)
        await human.pause(0.4, 1.1)
        await page.keyboard.press("Enter")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:  # noqa: BLE001
            pass
        await human.pause(0.8, 1.8)
        if "text=" not in page.url and "/search" not in page.url:
            # Иногда первый Enter только выбирает подсказку.
            await page.keyboard.press("Enter")
            await human.pause(1.0, 2.0)
        # Ozon часто заменяет /search/ на предсказанную категорию (/category/...),
        # поэтому признак успеха — уход с главной, а не конкретный путь.
        if page.url.rstrip("/") != BASE and (
            "text=" in page.url or "/search" in page.url or "/category/" in page.url
        ):
            await bus.log(thread_id, "Поиск: запрос введён в строку Ozon")
            return True
        await bus.log(thread_id, "Поиск: ввод не привёл к выдаче, открываем по ссылке", "warn")
        return False
    except Exception as exc:  # noqa: BLE001
        await bus.log(
            thread_id,
            f"Поиск: ввод не удался ({type(exc).__name__}), открываем по ссылке",
            "warn",
        )
        return False


async def _open_search(
    page: Any,
    query: str,
    page_no: int,
    bus: EventBus,
    thread_id: int,
    listing_url: str | None = None,
    session: BrowserSession | None = None,
) -> None:
    # Ozon редиректит /search/ на предсказанную категорию. Дальше листаем уже
    # её, иначе страница 2 может уйти в другой набор товаров.
    url = listing_url or f"{BASE}/search/?text={quote(query)}&from_global=true"
    if page_no > 1:
        if "page=" in url:
            url = re.sub(r"([?&])page=\d+", rf"\g<1>page={page_no}", url)
        else:
            url += f"&page={page_no}"

    typed = False
    if page_no == 1 and not listing_url and session is not None and HUMAN_SEARCH:
        typed = await _search_like_human(page, query, bus, thread_id, session=session)
    if typed:
        status = 200
    else:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        status = response.status if response is not None else None
    await _wait_challenge(page, "выдача", bus, thread_id, session=session)
    try:
        await page.wait_for_selector('[data-widget="tileGridDesktop"]', timeout=SEARCH_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        challenge = await _find_challenge(page)
        if challenge:
            await _wait_challenge(page, "выдача", bus, thread_id, session=session)
            try:
                await page.wait_for_selector('[data-widget="tileGridDesktop"]', timeout=SEARCH_TIMEOUT)
            except Exception as retry_exc:  # noqa: BLE001
                raise ScenarioError(
                    "ozon_blocked", f"антибот на выдаче: {challenge}"
                ) from retry_exc
        else:
            body = ""
            try:
                body = (await page.inner_text("body"))[:1000].lower()
            except Exception:  # noqa: BLE001
                pass
            if (
                status == 403
                or "доступ ограничен" in body
                or "vpn" in body
                or "нет соединения" in body
                or "incident" in body
            ):
                raise ScenarioError(
                    "ozon_blocked",
                    f"Ozon ограничил доступ (HTTP {status}): нужен другой IP/прокси и пауза",
                ) from exc
            raise ScenarioError("search_empty", f"нет сетки результатов: {exc}") from exc
    # Ozon отдаёт HTML с первыми карточками раньше, чем завершает гидратацию
    # бесконечного скролла. Если начать прокрутку сразу, страница остаётся
    # на первых 24 карточках. Ждём load, но не держим поток дольше 15 с.
    try:
        await page.wait_for_load_state("load", timeout=15000)
    except Exception:  # noqa: BLE001
        pass
    await _dismiss_overlays(page, bus, thread_id)
    await human.pause(0.7, 1.5)


async def _apply_geo(
    page: Any,
    geo: str,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
) -> None:
    if not geo:
        return
    if geo.startswith("http"):
        await bus.log(thread_id, f"Гео: {geo}")
        await page.goto(geo, wait_until="domcontentloaded", timeout=45000)
        await _wait_challenge(page, "гео", bus, thread_id, session=session)
        await human.pause(1.0, 2.0)
        for label in ("Да, я здесь", "Продолжить", "Применить"):
            try:
                button = page.get_by_role("button", name=label)
                if await button.count() and await button.first.is_visible():
                    await human.click(page, button.first)
                    await human.pause(0.6, 1.2)
                    break
            except Exception:  # noqa: BLE001
                continue
    else:
        await bus.log(thread_id, f"Гео задано строкой («{geo[:40]}»), пропускаем навигацию", "warn")


async def find_position(
    page: Any,
    query: str,
    target_sku: str,
    max_pages: int,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
    use_api: bool = True,
) -> tuple[int | None, int, str | None]:
    # Ozon бесконечно прокручивает выдачу, но после ~500 карточек спиннер
    # зависает. Первую порцию собираем скроллом (как человек), а дальше
    # тянем страницы через тот же API, что использует infinite scroll:
    # навигация на `&page=N` канонизируется обратно на первую страницу.
    await _open_search(page, query, 1, bus, thread_id, session=session)
    cards: dict[str, str] = {}
    # Без API прокручиваем чуть дальше вручную, но не упираемся в зависший
    # спиннер: позиции за пределами этих экранов останутся неизвестными.
    batch = await _collect_cards(
        page, session=session, max_steps=10 if not use_api else 6
    )
    if not batch:
        raise ScenarioError("search_empty", "выдача пуста или не отрисовалась")
    found = _absorb(cards, batch, target_sku)
    await bus.log(thread_id, f"Страница 1: карточек {len(cards)}")
    if found is not None:
        return found[0], 1, found[1]

    if use_api and len(cards) < 40:
        # На медленном прокси первый экран иногда отдаёт только 24 карточки,
        # а пагинатор ещё не готов. Даём странице ещё несколько шагов прокрутки
        # перед переходом на API.
        before = len(cards)
        extra = await _collect_cards(page, session=session, max_steps=4)
        found = _absorb(cards, extra, target_sku)
        await bus.log(
            thread_id,
            f"Выдача загрузилась частично: карточек {len(cards)} "
            f"(+{len(cards) - before})",
        )
        if found is not None:
            return found[0], 1, found[1]

    if not use_api:
        await bus.log(
            thread_id,
            f"Догрузка через API выключена: просмотрено {len(cards)} карточек, "
            "позиция глубже не ищется",
            "warn",
        )
        return None, 0, None

    next_url = await _next_page_url(page)
    if not next_url:
        # Пагинатор ещё не отрисован: добираем прокруткой, как раньше.
        before = len(cards)
        batch = await _collect_cards(page, session=session)
        found = _absorb(cards, batch, target_sku)
        if found is not None:
            return found[0], 1, found[1]
        next_url = await _next_page_url(page)
        if not next_url or len(cards) == before:
            await bus.log(
                thread_id, "Подгрузка закончилась: новые карточки не появляются"
            )

    # Всегда идём с 2-й страницы, а не с nextPage после скролла: скролл мог
    # остановиться на середине страницы, и старт «с конца» пропустил бы хвост.
    if next_url:
        start_url = _listing_page_url(page.url, next_url, 2)
        if start_url:
            next_url = start_url

    dom_count = len(cards)
    page_size = await _grid_page_size(page) or 0
    if next_url and page_size:
        # Размер порции известен из DOM: сразу прыгаем на первую страницу,
        # которой ещё нет в накопленной выдаче. Это экономит запросы и
        # снижает шанс упереться в throttling Ozon.
        jump = dom_count // page_size + 1
        if jump > 2:
            await bus.log(
                thread_id,
                f"API: порция {page_size} карточек, страницы 2–{jump - 1} "
                f"уже в DOM — начинаю с {jump}",
            )
            jumped = _listing_page_url(next_url, next_url, jump)
            if jumped:
                next_url = jumped
    visited: set[str] = {_url_key(page.url)}
    api_page = 0
    # «Максимум страниц поиска» задан в обычных страницах (~40 карточек),
    # а API отдаёт по 8 карточек: переводим в порции API.
    api_limit = max(160, max_pages * 8)
    stale = 0
    prefer_request = False
    api_cache: dict[
        int, tuple[dict[str, str], str | None, dict[str, Any] | None, int | None]
    ] = {}
    # Бюджет считаем только на обход выдачи: первичная загрузка и прокрутка
    # первых экранов могут занять десятки секунд и не должны его съедать.
    deadline = time.monotonic() + POSITION_BUDGET_SEC
    while next_url and api_page < api_limit:
        if time.monotonic() >= deadline:
            await bus.log(
                thread_id,
                f"Поиск позиции: лимит {int(POSITION_BUDGET_SEC)} с — "
                "открываю карточку без позиции",
                "warn",
            )
            break
        key = _url_key(next_url)
        if key in visited:
            break
        visited.add(key)
        page_no = _page_number(next_url) or (api_page + 2)
        if not prefer_request and api_page >= 15:
            prefer_request = True
            await bus.log(
                thread_id,
                "API: дальше догружаю пачками через контекст браузера",
            )
        api_cards, api_next, raw, returned_page = await _fetch_api_cards(
            page, next_url, prefer_request=prefer_request, cache=api_cache
        )
        if isinstance(raw, dict) and raw.get("via_request"):
            if not prefer_request:
                await bus.log(
                    thread_id,
                    "API: соединение страницы зависло — продолжаю через "
                    "контекст браузера",
                    "warn",
                )
            prefer_request = True
        cached = bool(raw.get("_batch_cached")) if isinstance(raw, dict) else False
        status = raw.get("status") if isinstance(raw, dict) else None
        ctype = raw.get("ctype") if isinstance(raw, dict) else None
        if not api_cards:
            detail = ""
            if not status and isinstance(raw, dict):
                detail = f", {str(raw.get('text') or '')[:140]}"
            await bus.log(
                thread_id,
                f"API выдачи: страница {page_no} без карточек "
                f"(HTTP {status}, {ctype or '—'}{detail})",
                "warn",
            )
            before = len(cards)
            extra = await _collect_cards(page, session=session, max_steps=4)
            found = _absorb(cards, extra, target_sku)
            if len(cards) > before:
                await bus.log(
                    thread_id,
                    f"Догрузка прокруткой: карточек {len(cards)} "
                    f"(+{len(cards) - before})",
                )
            if found is not None:
                return found[0], page_no, found[1]
            break
        if returned_page is not None and returned_page != page_no:
            await bus.log(
                thread_id,
                f"API выдачи: запросили страницу {page_no}, вернулась "
                f"{returned_page} — останавливаю обход",
                "warn",
            )
            break

        if not page_size:
            # Узнали размер порции — можно перепрыгнуть страницы, которые
            # уже собраны скроллом, вместо того чтобы запрашивать их заново.
            page_size = len(api_cards)
            jump = dom_count // page_size + 1 if page_size else page_no + 1
            if jump > page_no:
                found = _absorb(cards, api_cards, target_sku)
                if found is not None:
                    return found[0], page_no, found[1]
                await bus.log(
                    thread_id,
                    f"API: порция {page_size} карточек, страницы "
                    f"{page_no}–{jump - 1} уже в DOM — продолжаю с {jump}",
                )
                next_url = _listing_page_url(next_url, next_url, jump)
                api_page += 1
                if not next_url:
                    break
                continue

        before = len(cards)
        found = _absorb(cards, api_cards, target_sku)
        grown = len(cards) - before
        api_page += 1
        await bus.log(
            thread_id, f"Страница {page_no}: карточек {len(cards)} (+{grown})"
        )
        if grown:
            stale = 0
        else:
            stale += 1
            if stale >= 5:
                await bus.log(
                    thread_id, "API выдачи: 5 порций подряд без новых карточек", "warn"
                )
                break
        if found is not None:
            return found[0], page_no, found[1]
        if api_next:
            next_url = api_next
        else:
            current = _page_number(next_url) or page_no
            next_url = _listing_page_url(next_url, next_url, current + 1)
        # Не долбим API очередью: страница сама подгружает эти порции при
        # прокрутке, поэтому держим человеческий темп и иногда двигаем мышь.
        if not cached:
            if api_page % 8 == 0:
                await human.jitter(page)
                step = random.randint(180, 420)
                await human.wheel(page, step)
                await human.wheel(page, -random.randint(120, 320))
            await asyncio.sleep(random.uniform(0.15, 0.35))

    if cards:
        await bus.log(
            thread_id,
            f"Поиск завершён: собрано {len(cards)} карточек, "
            f"SKU {target_sku} в выдаче не найден",
            "warn",
        )
    return None, 0, None


UNAVAILABLE_MARKERS = (
    "товар закончился",
    "товар не найден",
    "снят с продажи",
    "больше не продается",
    "больше не продаётся",
)


async def _product_unavailable(
    page: Any,
    url: str,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
) -> str | None:
    """Проверяет карточку, если SKU не нашёлся в выдаче.

    Ozon у снятого с продажи товара редиректит карточку в поиск и пишет
    «Товар закончился». Такую строку бессмысленно гонять 10 раз.
    """
    if not url:
        return None
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await _wait_challenge(page, "товар", bus, thread_id, session=session)
        await human.pause(1.0, 2.0)
        try:
            body = (await page.inner_text("body"))[:4000].lower()
        except Exception:  # noqa: BLE001
            body = ""
        for marker in UNAVAILABLE_MARKERS:
            if marker in body:
                return marker
        heading = 0
        try:
            heading = await page.locator('[data-widget="webProductHeading"]').count()
        except Exception:  # noqa: BLE001
            pass
        if "/search" in page.url and not heading:
            return "карточка перенаправляет в поиск (товар недоступен)"
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"Проверка наличия: {type(exc).__name__}: {exc}", "warn")
    return None


async def _open_card(
    page: Any,
    sku: str,
    href: str | None,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
) -> None:
    absolute = f"{BASE}{href}" if href and href.startswith("/") else (href or f"{BASE}/product/-{sku}/")
    locator = page.locator(f'a[href*="-{sku}/"]').first
    try:
        if await locator.count():
            # Ozon часто ставит target="_blank": клик открывает вторую вкладку,
            # а наш fallback goto — ещё одну с тем же товаром. Убираем target
            # и закрываем всё, что всё-таки открылось.
            try:
                await locator.evaluate(
                    "el => { el.removeAttribute('target'); el.removeAttribute('rel'); }"
                )
            except Exception:  # noqa: BLE001
                pass
            context = page.context
            before_pages = set(context.pages)
            await human.scroll_to(page, locator, bias=0.4)
            await human.click(page, locator)
            await human.pause(0.8, 1.6)
            opened_url = None
            for extra in [p for p in context.pages if p not in before_pages]:
                try:
                    await extra.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    if sku in extra.url:
                        opened_url = extra.url
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await extra.close()
                except Exception:  # noqa: BLE001
                    pass
            if opened_url and sku not in page.url:
                await page.goto(opened_url, wait_until="domcontentloaded", timeout=60000)
            await _wait_challenge(page, "карточка", bus, thread_id, session=session)
            if sku in page.url:
                await _dismiss_overlays(page, bus, thread_id)
                return
    except ScenarioError:
        raise
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"Клик по карточке не удался ({exc}), открываем URL", "warn")

    await page.goto(absolute, wait_until="domcontentloaded", timeout=60000)
    await human.pause(0.8, 1.6)
    await _wait_challenge(page, "карточка", bus, thread_id, session=session)
    await _dismiss_overlays(page, bus, thread_id)


async def _click_optional(
    registry: SelectorRegistry,
    page: Any,
    key: str,
    label: str,
    bus: EventBus,
    thread_id: int,
) -> bool:
    try:
        locator = await registry.first(page, key, timeout_ms=3000, required=False)
        if locator is None:
            await bus.log(thread_id, f"{label}: элемент не найден, пропускаем", "warn")
            return False
        await human.scroll_to(page, locator, bias=0.3)
        await human.click(page, locator)
        await human.pause(0.5, 1.2)
        return True
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"{label}: {type(exc).__name__}: {exc}", "warn")
        return False


def _favorite_label_active(label: str) -> bool:
    """Ozon называет активную кнопку и «Удалить…», и «Убрать…»."""
    text = (label or "").lower()
    return any(word in text for word in ("удалить", "убрать", "в избранном"))


async def _favorite_is_active(page: Any) -> bool:
    """Избранное уже стоит: кнопка подписана «Убрать/Удалить…» или aria-pressed=true."""
    try:
        buttons = page.locator('[data-widget="webAddToFavorite"] button')
        count = await buttons.count()
        for index in range(count):
            button = buttons.nth(index)
            label = (await button.get_attribute("aria-label")) or ""
            pressed = (await button.get_attribute("aria-pressed")) or ""
            if _favorite_label_active(label) or pressed.lower() == "true":
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


async def _ensure_favorite(
    registry: SelectorRegistry, page: Any, bus: EventBus, thread_id: int
) -> int:
    """Ставит лайк только если его ещё нет.

    Ozon-кнопка избранного — переключатель: повторный клик по активной кнопке
    снимает лайк. Поэтому состояние проверяется до клика (aria-label и
    aria-pressed), а после клика подтверждается.
    """
    if await _favorite_is_active(page) or await registry.exists(
        page, "favorite_active", timeout_ms=1200
    ):
        await bus.log(thread_id, "Товар уже в избранном — повторно не жмём")
        return 0
    locator = await registry.first(page, "add_to_favorite", timeout_ms=3000, required=False)
    if locator is None:
        await bus.log(thread_id, "Избранное: кнопка не найдена, пропускаем", "warn")
        return 0
    try:
        label = (await locator.get_attribute("aria-label")) or ""
        pressed = (await locator.get_attribute("aria-pressed")) or ""
        if _favorite_label_active(label) or pressed.lower() == "true":
            await bus.log(thread_id, "Товар уже в избранном (кнопка активна)")
            return 0
        await human.scroll_to(page, locator, bias=0.3)
        await human.click(page, locator)
        await human.pause(0.7, 1.4)
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"Избранное: {type(exc).__name__}: {exc}", "warn")
        return 0
    # Подтверждение приходит асинхронно: кнопка может перерисоваться чуть
    # позже клика, а aria-label меняется на «Убрать из избранного».
    for _ in range(10):
        if await _favorite_is_active(page) or await registry.exists(
            page, "favorite_active", timeout_ms=250
        ):
            return 1
        await asyncio.sleep(0.2)
    await bus.log(thread_id, "Избранное: клик не подтвердился", "warn")
    return 0


async def _cart_has_item(registry: SelectorRegistry, page: Any) -> bool:
    if await registry.exists(page, "cart_active", timeout_ms=1200):
        return True
    try:
        button = page.locator('[data-widget="webAddToCart"] button').first
        if await button.count():
            text = " ".join(((await button.inner_text()) or "").split()).lower()
            if "в корзине" in text:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


async def _ensure_cart(
    registry: SelectorRegistry, page: Any, bus: EventBus, thread_id: int
) -> bool:
    """Добавляет в корзину только если товара там ещё нет."""
    await _dismiss_overlays(page, bus, thread_id)
    if await _cart_has_item(registry, page):
        await bus.log(thread_id, "Товар уже в корзине — повторно не добавляем")
        return False
    if not await _click_optional(registry, page, "add_to_cart", "Корзина", bus, thread_id):
        return False
    if await _confirm_size_dialog(page, bus, thread_id):
        return True
    await bus.log(thread_id, "Корзина: модалка «Выберите размер» не закрылась", "warn")
    return False


async def _browse_block(
    registry: SelectorRegistry,
    page: Any,
    key: str,
    label: str,
    minutes: float,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None = None,
) -> bool:
    heading = await registry.first(page, key, timeout_ms=3500, required=False)
    if heading is None:
        await bus.log(thread_id, f"{label}: блок не найден", "warn")
        return False
    try:
        await human.scroll_to(page, heading, bias=0.3)
        await human.pause(0.5, 1.0)
        container = heading.locator("xpath=ancestor::div[.//a[contains(@href,'/product/')]][1]")
        link = container.locator("a[href*='/product/']").first
        if await link.count():
            await human.click(page, link)
            await human.pause(1.0, 2.0)
            await human.scroll(page, random.randint(2, 4))
            await _read_watch(page, minutes, bus, thread_id, session)
            await page.go_back(wait_until="domcontentloaded")
            await human.pause(0.8, 1.5)
        else:
            await bus.log(thread_id, f"{label}: товаров внутри не нашлось, только просмотр")
            await _read_watch(page, minutes, bus, thread_id, session)
        return True
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"{label}: {type(exc).__name__}: {exc}", "warn")
        return False


async def _view_photos(registry: SelectorRegistry, page: Any, bus: EventBus, thread_id: int) -> None:
    gallery = await registry.first(page, "gallery", timeout_ms=8000, required=False)
    if gallery is None:
        await bus.log(thread_id, "Фото: галерея ещё не догрузилась, ждём…", "warn")
        await human.pause(1.2, 2.2)
        gallery = await registry.first(page, "gallery", timeout_ms=8000, required=False)
    if gallery is None:
        await bus.log(thread_id, "Фото: галерея не найдена", "warn")
        return
    try:
        await human.scroll_to(page, gallery, bias=0.25)
        await human.pause(0.4, 0.9)

        imgs = gallery.locator("img")
        total = await imgs.count()
        main = None
        for index in range(min(total, 20)):
            box = await imgs.nth(index).bounding_box()
            if box and box["width"] > 150 and box["height"] > 150:
                main = imgs.nth(index)
                break
        if main is None:
            main = imgs.first
        # Клик по большой картинке открывает полноэкранный просмотрщик
        # (`img[src*='wc2500']`), а не просто выделяет миниатюру.
        viewed = 0
        opened = _chance(75)
        if opened:
            await human.click(page, main)
            await human.pause(0.8, 1.4)

            viewer = page.locator("img[src*='wc2500']")
            if await viewer.count():
                viewed = 1
                for _ in range(random.randint(1, 4)):
                    await page.keyboard.press("ArrowRight")
                    await human.pause(0.5, 0.9)
                    viewed += 1
            await page.keyboard.press("Escape")
            await human.pause(0.4, 0.8)
            # Просмотрщик иногда не закрывается с первого Escape: если оставить
            # его открытым, карточка «замирает» — клики и скролл уходят в оверлей.
            for _ in range(2):
                if not await page.locator(".vue-portal-target img").count():
                    break
                await page.keyboard.press("Escape")
                await human.pause(0.3, 0.7)
            if await page.locator(".vue-portal-target img").count():
                for selector in ("button[aria-label*='Закрыть']", ".vue-portal-target button[class*='close']"):
                    try:
                        button = page.locator(selector).first
                        if await button.count() and await button.is_visible():
                            await human.click(page, button)
                            break
                    except Exception:  # noqa: BLE001
                        continue
                await human.pause(0.3, 0.6)
                if await page.locator(".vue-portal-target img").count():
                    await bus.log(thread_id, "Фото: просмотрщик не закрылся, продолжаем", "warn")
        else:
            # Иногда достаточно посмотреть превью и пролистать, без просмотрщика.
            await human.pause(0.6, 1.4)
            await human.wheel(page, random.randint(150, 400))
            await human.pause(0.4, 1.0)
            await human.wheel(page, -random.randint(100, 300))
        await bus.log(thread_id, f"Просмотрели фото: {viewed or 'галерея'}")
    except Exception as exc:  # noqa: BLE001
        await bus.log(thread_id, f"Фото: {type(exc).__name__}: {exc}", "warn")


async def _between_card_actions(page: Any) -> None:
    """Короткая живая пауза между действиями на карточке."""
    roll = random.random()
    if roll < 0.35:
        await human.pause(0.5, 1.4)
    elif roll < 0.7:
        await human.jitter(page)
        await human.pause(0.4, 1.1)
    else:
        await human.wheel(page, random.choice((-1, 1)) * random.randint(90, 360))
        await human.pause(0.4, 1.0)


async def _read_reviews(
    registry: SelectorRegistry,
    page: Any,
    bus: EventBus,
    thread_id: int,
    session: BrowserSession | None,
    seconds_range: tuple[float, float],
) -> dict[str, Any] | None:
    """Читает отзывы разными способами: отдельная страница или блок на карточке."""
    dedicated = _chance(65)
    if dedicated:
        await bus.log(thread_id, "Открываем отзывы отдельной страницей…")
    else:
        await bus.log(thread_id, "Отзывы: смотрим блок прямо на карточке…")

    try:
        if dedicated:
            reviews_url = page.url.split("?")[0].split("#")[0].rstrip("/") + "/reviews/"
            await page.goto(reviews_url, wait_until="domcontentloaded", timeout=60000)
            await _wait_challenge(page, "отзывы", bus, thread_id, session=session)
            await human.pause(0.7, 1.6)

        reviews = await registry.first(page, "reviews", timeout_ms=7000, required=False)
        if reviews is None and not dedicated:
            # На карточке блок ещё не отрисован — открываем страницу отзывов.
            dedicated = True
            await bus.log(thread_id, "Блок отзывов не отрисован — открываем страницу отзывов")
            reviews_url = page.url.split("?")[0].split("#")[0].rstrip("/") + "/reviews/"
            await page.goto(reviews_url, wait_until="domcontentloaded", timeout=60000)
            await _wait_challenge(page, "отзывы", bus, thread_id, session=session)
            await human.pause(0.8, 1.8)
            reviews = await registry.first(page, "reviews", timeout_ms=8000, required=False)
        if reviews is None:
            await human.pause(1.0, 2.0)
            reviews = await registry.first(page, "reviews", timeout_ms=8000, required=False)
        if reviews is None:
            await bus.log(thread_id, "Отзывы: блок не найден", "warn")
            return None

        await human.scroll_to(page, reviews, bias=random.uniform(0.1, 0.45))
        await human.pause(0.4, 1.1)

        # Иногда меняем сортировку/фильтр или раскрываем длинный отзыв.
        if _chance(35):
            labels = ["Сначала новые", "Сначала полезные", "С фото", "Показать ещё", "Читать полностью"]
            random.shuffle(labels)
            for text in labels:
                try:
                    chip = reviews.get_by_text(text, exact=False).first
                    if await chip.count() and await chip.is_visible():
                        await human.click(page, chip)
                        await bus.log(thread_id, f"Отзывы: нажали «{text}»")
                        await human.pause(0.5, 1.2)
                        break
                except Exception:  # noqa: BLE001
                    continue

        read_seconds = random.uniform(*seconds_range)
        await bus.log(thread_id, f"Читаем отзывы ~{read_seconds:.0f} с…")
        chunks = random.randint(2, 5)
        remaining = read_seconds
        for index in range(chunks):
            part = remaining / (chunks - index) * random.uniform(0.7, 1.3)
            part = max(0.4, min(part, remaining))
            await _read_watch(page, part, bus, thread_id, session)
            remaining = max(0.0, remaining - part)
            if index < chunks - 1:
                # Иногда читаем не только вниз: возвращаемся к предыдущему отзыву.
                direction = -1 if _chance(25) else 1
                await human.wheel(page, direction * random.randint(220, 900))
                await human.pause(0.3, 1.1)
                if _chance(20):
                    await human.jitter(page)

        return {
            "mode": "reviews_page" if dedicated else "inline",
            "seconds": round(read_seconds, 1),
        }
    except Exception as exc:  # noqa: BLE001 — отзывы не должны ронять прогон
        await bus.log(thread_id, f"Отзывы: {type(exc).__name__}: {exc}", "warn")
        return None
    finally:
        if dedicated:
            try:
                await page.go_back(wait_until="domcontentloaded")
                await human.pause(0.7, 1.6)
            except Exception as exc:  # noqa: BLE001
                await bus.log(thread_id, f"Отзывы: не вернулись на карточку ({exc})", "warn")


async def run_ozon(
    session: BrowserSession,
    task: dict[str, Any],
    settings: AppSettings,
    bus: EventBus,
    thread_id: int,
) -> dict[str, Any]:
    registry = SelectorRegistry.load("ozon")
    page = session.page
    page.set_default_timeout(15000)

    global ABORT_ON_SLIDER_CAPTCHA
    ABORT_ON_SLIDER_CAPTCHA = bool(
        settings.ltespace.enabled and settings.ltespace.restart_on_captcha
    )

    view = settings.view
    steps: list[dict[str, Any]] = []
    started = time.monotonic()
    total_dwell = random.uniform(*view.card_time_sec)
    sku = str(task["sku"])
    query = str(task["query"])

    def mark(step: str, **extra: Any) -> None:
        steps.append({"step": step, "at": now_iso(), **extra})

    try:
        await _apply_geo(page, str(task.get("geo") or ""), bus, thread_id, session=session)
        mark("geo")

        mark("search_opened", query=query)

        try:
            start_position = int(task.get("start_position") or 0)
        except (TypeError, ValueError):
            start_position = 0
        # В задании известна стартовая позиция: гарантируем, что страниц
        # хватит, чтобы дойти до неё (≈36 карточек на страницу + запас).
        search_pages = view.max_search_pages
        if start_position > 0:
            search_pages = max(search_pages, min(start_position // 36 + 3, 50))
        position, found_page, href = await find_position(
            page,
            query,
            sku,
            search_pages,
            bus,
            thread_id,
            session=session,
            use_api=view.deep_position_api,
        )
        direct = str(task.get("url") or "").strip()
        if position is None:
            unavailable = await _product_unavailable(
                page, direct, bus, thread_id, session=session
            )
            if unavailable:
                raise ScenarioError(
                    "product_unavailable",
                    f"SKU {sku} недоступен: {unavailable}",
                )
            if not (view.direct_card_on_missing and direct):
                raise ScenarioError(
                    "position_not_found",
                    f"SKU {sku} не найден в выдаче по запросу «{query}»",
                )
            # Ozon не всегда отдаёт товар в поиске (регион, выдача, лимит
            # анонимных результатов), хотя карточка доступна по прямой ссылке.
            # Продолжаем визит без позиции: лайки/корзина важнее ранга.
            await bus.log(
                thread_id,
                "Товара нет в выдаче — открываю карточку по прямой ссылке, "
                "позиция не определена",
                "warn",
            )
            href = direct
            found_page = 0
            mark("position_missing", direct=True)
        else:
            await bus.log(
                thread_id, f"Позиция товара: {position} (стр. {found_page})", "success"
            )
            mark("position", position=position, page=found_page)

            # Не кликаем карточку сразу после скролла: человек изучает выдачу.
            await human.pause(1.5, 4.0)
            if _chance(50):
                await human.wheel(page, -random.randint(250, 700))
                await human.pause(0.5, 1.4)

        href = href or direct
        await _open_card(page, sku, href, bus, thread_id, session=session)
        await _wait_card_ready(page, bus, thread_id)
        await bus.log(thread_id, "Карточка открыта: действия в случайном порядке")
        mark("card_opened", url=page.url)

        liked = 0
        cart = 0

        async def action_photos() -> None:
            await bus.log(thread_id, "Фото: открываем галерею…")
            await _view_photos(registry, page, bus, thread_id)
            mark("photos")

        async def action_description() -> None:
            description = await registry.first(
                page, "description", timeout_ms=8000, required=False
            )
            if description is None:
                await bus.log(thread_id, "Описание: прокручиваем, блок ещё не догрузился…")
                await human.scroll(page, random.randint(1, 3))
                await human.pause(1.0, 2.0)
                description = await registry.first(
                    page, "description", timeout_ms=8000, required=False
                )
            if description is None:
                await bus.log(thread_id, "Описание: блок не найден", "warn")
                return
            await bus.log(thread_id, "Читаем описание…")
            await human.scroll_to(page, description, bias=random.uniform(0.2, 0.5))
            await _read_watch(
                page,
                total_dwell * random.uniform(0.12, 0.2),
                bus,
                thread_id,
                session,
            )
            await bus.log(thread_id, "Описание прочитано")
            mark("description")

        async def action_reviews() -> None:
            result = await _read_reviews(
                registry,
                page,
                bus,
                thread_id,
                session,
                view.reviews_time_sec,
            )
            if result is not None:
                mark("reviews", **result)

        async def action_favorite() -> None:
            nonlocal liked
            if profile_actions.already(session.profile.id, sku, "like"):
                await bus.log(thread_id, "Этот профиль уже лайкал товар — пропускаем")
                return
            liked = await _ensure_favorite(registry, page, bus, thread_id)
            if liked:
                profile_actions.remember(session.profile.id, sku, "like")
                mark("favorite")

        async def action_compare() -> None:
            if await _click_optional(
                registry, page, "add_to_compare", "Сравнение", bus, thread_id
            ):
                mark("compare")

        async def action_see_also() -> None:
            await _browse_block(
                registry,
                page,
                "see_also",
                "«Рекомендуем также»",
                random.uniform(8, 20),
                bus,
                thread_id,
                session=session,
            )
            mark("see_also")

        async def action_other_sellers() -> None:
            await _browse_block(
                registry,
                page,
                "other_sellers",
                "«Другие продавцы»",
                random.uniform(8, 20),
                bus,
                thread_id,
                session=session,
            )
            mark("other_sellers")

        async def action_cart() -> None:
            nonlocal cart
            # Cookie-баннер может всплыть уже на карточке и перекрыть кнопку.
            if profile_actions.already(session.profile.id, sku, "cart"):
                await bus.log(thread_id, "Этот профиль уже добавлял товар в корзину — пропускаем")
                return
            if await _ensure_cart(registry, page, bus, thread_id):
                cart = 1
                profile_actions.remember(session.profile.id, sku, "cart")
                mark("cart")

        card_actions: list[tuple[str, Any]] = []
        if settings.general.quick_actions.view_photos:
            if _chance(80):
                card_actions.append(("photos", action_photos))
            else:
                await bus.log(thread_id, "Фото: пропускаем в этом заходе")
        card_actions.append(("description", action_description))
        if _chance(75):
            card_actions.append(("reviews", action_reviews))
        else:
            await bus.log(thread_id, "Отзывы: пропускаем в этом заходе")
        if _chance(view.like_pct):
            card_actions.append(("favorite", action_favorite))
        if _chance(view.compare_pct):
            card_actions.append(("compare", action_compare))
        if _chance(view.see_also_pct):
            card_actions.append(("see_also", action_see_also))
        if _chance(view.other_sellers_pct):
            card_actions.append(("other_sellers", action_other_sellers))

        # Перемешиваем карточные действия: каждый прогон идёт своим маршрутом.
        random.shuffle(card_actions)
        for index, (_name, action) in enumerate(card_actions):
            await action()
            if index < len(card_actions) - 1:
                await _between_card_actions(page)

        # Корзина — на карточке, после «прогулки» возвращаемся.
        if sku not in page.url:
            await _open_card(page, sku, href, bus, thread_id, session=session)
        if _chance(view.cart_pct):
            await action_cart()

        elapsed = time.monotonic() - started
        remaining = total_dwell - elapsed
        if remaining > 3:
            await bus.log(thread_id, f"Дочитываем карточку ~{remaining:.0f} с…")
            await _read_watch(page, remaining, bus, thread_id, session)
            mark("dwell", seconds=round(elapsed + remaining, 1))
        where = f"позиция {position}" if position is not None else "позиция не определена"
        await bus.log(
            thread_id,
            f"Карточка отработана: {where}, корзина {cart}, избранное {liked}",
            "success",
        )
        return {
            "position": position,
            "page": found_page,
            "cart": cart,
            "liked": liked,
            "dwell": round(total_dwell, 1),
            "steps": steps,
        }

    except SelectorNotFound as exc:
        artifact = await capture_failure(page, f"ozon-{task['id']}-{exc.key}")
        raise ScenarioError("selector_not_found", str(exc), artifact) from exc
    except ScenarioError as exc:
        if exc.artifact is None:
            exc.artifact = await capture_failure(page, f"ozon-{task['id']}-{exc.code}")
        raise
    except Exception as exc:  # noqa: BLE001
        artifact = await capture_failure(page, f"ozon-{task['id']}-crash")
        raise ScenarioError("ozon_crash", f"{type(exc).__name__}: {exc}", artifact) from exc
