"""Пагинация выдачи Ozon: DOM-старт, затем API бесконечного скролла."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.flows import ozon  # noqa: E402
from app.flows.ozon import (  # noqa: E402
    PAGINATOR_NEXT_JS,
    _absolute_url,
    _absorb,
    _api_cards,
    _api_url,
    _listing_page_url,
    _next_page_from_text,
    _parse_widgets,
)

NEXT_PAGE = (
    "/category/lampochki-15101/?layout_page_index=2&page=2"
    "&paginator_token=3618992&search_page_state=abc"
    "&text=%D0%BB%D0%B0%D0%BC%D0%BF%D0%BE%D1%87%D0%BA%D0%B0"
)


def test_next_page_from_paginator_state() -> None:
    raw = json.dumps(
        {
            "prevPage": "/category/lampochki-15101/?page=2&paginator_token=1",
            "nextPage": NEXT_PAGE,
            "size": 10,
            "fetchType": "virtualScroll",
        }
    )
    state = json.loads(raw)
    url = _absolute_url(state["nextPage"])
    assert url.startswith("https://www.ozon.ru/category/lampochki-15101/")
    assert "paginator_token=3618992" in url


def test_next_page_escaped_slashes() -> None:
    assert _absolute_url(
        "\\u002Fcategory\\u002Flampochki-15101\\u002F?page=3"
    ) == "https://www.ozon.ru/category/lampochki-15101/?page=3"
    assert _absolute_url("//www.ozon.ru/category/x-1/?page=2") == (
        "https://www.ozon.ru/category/x-1/?page=2"
    )


def test_listing_page_url_overrides_stale_page_number() -> None:
    current = (
        "https://www.ozon.ru/category/lampochki-15101/"
        "?category_was_predicted=true&from_global=true&text=abc"
    )
    state_url = "https://www.ozon.ru" + NEXT_PAGE
    url = _listing_page_url(current, state_url, 13)
    assert url is not None
    assert "page=13" in url
    assert "layout_page_index=13" in url
    assert "paginator_token=3618992" in url
    assert "search_page_state=abc" in url
    assert "text=abc" in url
    assert "page=2" not in url


def test_api_url_encodes_listing_path() -> None:
    url = _api_url("https://www.ozon.ru" + NEXT_PAGE)
    assert url.startswith("https://www.ozon.ru/api/entrypoint-api.bx/page/json/v2?url=")
    assert "%2Fcategory%2Flampochki-15101%2F" in url
    assert "paginator_token%3D3618992" in url


def test_api_cards_parses_widget_states() -> None:
    widgets = _parse_widgets(
        json.dumps(
            {
                "widgetStates": {
                    "tileGridDesktop-1-default-1": json.dumps(
                        {
                            "page": 2,
                            "items": [
                                {
                                    "skuId": 111,
                                    "action": {"link": "/product/a-111/?at=1"},
                                },
                                {
                                    "sku": 222,
                                    "mainState": [
                                        {"atom": {"link": "/product/b-222/?at=2"}}
                                    ],
                                },
                            ],
                        }
                    ),
                    "infiniteVirtualPaginator-1-default-1": json.dumps(
                        {"nextPage": NEXT_PAGE}
                    ),
                }
            }
        )
    )
    cards, next_url = _api_cards(widgets)
    assert list(cards) == ["111", "222"]
    assert cards["111"] == "/product/a-111/?at=1"
    assert next_url and next_url.endswith(NEXT_PAGE)


def test_next_page_from_escaped_text() -> None:
    payload = '{"widget":"{\\"nextPage\\":\\"/category/x-1/?page=2\\"}"}'
    current = "https://www.ozon.ru/category/x-1/?page=1"
    assert _next_page_from_text(payload, current) == (
        "https://www.ozon.ru/category/x-1/?page=2"
    )
    # Карусель с другим путём не должна подменять пагинацию выдачи.
    assert _next_page_from_text(payload, "https://www.ozon.ru/category/y-2/") is None


def test_absorb_keeps_listing_order() -> None:
    cards: dict[str, str] = {}
    assert _absorb(cards, {"111": "/product/a-111/", "222": "/product/b-222/"}, "999") is None
    assert list(cards) == ["111", "222"]
    found = _absorb(cards, {"222": "/product/b-222/", "999": "/product/c-999/"}, "999")
    assert found == (3, "/product/c-999/")
    assert list(cards) == ["111", "222", "999"]


def test_paginator_js_reads_state_node() -> None:
    assert "state-infiniteVirtualPaginator" in PAGINATOR_NEXT_JS
    assert "nextPage" in PAGINATOR_NEXT_JS


def test_favorite_active_accepts_ozon_labels() -> None:
    assert ozon._favorite_label_active("Убрать из избранного")
    assert ozon._favorite_label_active("Удалить из избранного")
    assert not ozon._favorite_label_active("Добавить в избранное")


class _Bus:
    async def log(self, *args: object, **kwargs: object) -> None:
        pass


class _Page:
    def __init__(self) -> None:
        self.url = "https://www.ozon.ru/category/x-1/?text=q"


def _page_no(url: str) -> int:
    match = re.search(r"[?&]page=(\d+)", url or "")
    return int(match.group(1)) if match else 1


def _cards_for(num: int) -> dict[str, str]:
    return {
        f"{num}{index:03d}": f"/product/x-{num}{index:03d}/"
        for index in range(1, 41)
    }


def test_find_position_uses_api_after_scroll(monkeypatch) -> None:
    page = _Page()

    async def fake_open_search(
        page, query, page_no, bus, thread_id, listing_url=None, session=None
    ):  # noqa: ANN001
        page.url = "https://www.ozon.ru/category/x-1/?text=q"

    async def fake_collect(page, session=None, **kwargs):  # noqa: ANN001
        return _cards_for(1)

    async def fake_next(page):  # noqa: ANN001
        return "https://www.ozon.ru/category/x-1/?page=2&paginator_token=t&search_page_state=s"

    async def fake_fetch(page, listing_url, **kwargs):  # noqa: ANN001
        num = _page_no(listing_url)
        nxt = None
        if num < 4:
            nxt = f"https://www.ozon.ru/category/x-1/?page={num + 1}&paginator_token=t&search_page_state=s"
        return _cards_for(num), nxt, {"status": 200}, num

    async def no_sleep(*args, **kwargs):  # noqa: ANN001
        return None

    monkeypatch.setattr(ozon, "_open_search", fake_open_search)
    monkeypatch.setattr(ozon, "_collect_cards", fake_collect)
    monkeypatch.setattr(ozon, "_next_page_url", fake_next)
    monkeypatch.setattr(ozon, "_fetch_api_cards", fake_fetch)
    monkeypatch.setattr(ozon.asyncio, "sleep", no_sleep)

    position, found_page, href = asyncio.run(
        ozon.find_position(page, "q", "3005", 20, _Bus(), 0)
    )
    assert (position, found_page) == (2 * 40 + 5, 3)
    assert href == "/product/x-3005/"


def test_find_position_jumps_over_dom_pages(monkeypatch) -> None:
    page = _Page()
    fetched: list[int] = []

    def page_cards(num: int) -> dict[str, str]:
        return {
            f"{1000 + (num - 1) * 8 + index:05d}": f"/product/x-{num}-{index}/"
            for index in range(1, 9)
        }

    dom_cards: dict[str, str] = {}
    for num in range(1, 9):
        dom_cards.update(page_cards(num))

    async def fake_open_search(
        page, query, page_no, bus, thread_id, listing_url=None, session=None
    ):  # noqa: ANN001
        page.url = "https://www.ozon.ru/category/x-1/?text=q"

    async def fake_collect(page, session=None, **kwargs):  # noqa: ANN001
        return dom_cards

    async def fake_next(page):  # noqa: ANN001
        return "https://www.ozon.ru/category/x-1/?page=2&paginator_token=t&search_page_state=s"

    async def fake_fetch(page, listing_url, **kwargs):  # noqa: ANN001
        num = _page_no(listing_url)
        fetched.append(num)
        nxt = f"https://www.ozon.ru/category/x-1/?page={num + 1}&paginator_token=t&search_page_state=s"
        return page_cards(num), nxt, {"status": 200}, num

    async def no_sleep(*args, **kwargs):  # noqa: ANN001
        return None

    monkeypatch.setattr(ozon, "_open_search", fake_open_search)
    monkeypatch.setattr(ozon, "_collect_cards", fake_collect)
    monkeypatch.setattr(ozon, "_next_page_url", fake_next)
    monkeypatch.setattr(ozon, "_fetch_api_cards", fake_fetch)
    monkeypatch.setattr(ozon.asyncio, "sleep", no_sleep)

    target = list(page_cards(10))[0]
    position, found_page, _href = asyncio.run(
        ozon.find_position(page, "q", target, 20, _Bus(), 0)
    )
    assert (position, found_page) == (73, 10)
    # Страницы 3–8 запрашивать не нужно: они уже собраны скроллом.
    assert fetched == [2, 9, 10]


def test_find_position_skips_loaded_pages_from_dom_size(monkeypatch) -> None:
    page = _Page()
    fetched: list[int] = []

    def page_cards(num: int) -> dict[str, str]:
        return {
            f"{1000 + (num - 1) * 8 + index:05d}": f"/product/x-{num}-{index}/"
            for index in range(1, 9)
        }

    dom_cards: dict[str, str] = {}
    for num in range(1, 9):
        dom_cards.update(page_cards(num))

    async def fake_open_search(
        page, query, page_no, bus, thread_id, listing_url=None, session=None
    ):  # noqa: ANN001
        page.url = "https://www.ozon.ru/category/x-1/?text=q"

    async def fake_collect(page, session=None, **kwargs):  # noqa: ANN001
        return dom_cards

    async def fake_next(page):  # noqa: ANN001
        return "https://www.ozon.ru/category/x-1/?page=2&paginator_token=t&search_page_state=s"

    async def fake_grid_size(page):  # noqa: ANN001
        return 8

    async def fake_fetch(page, listing_url, **kwargs):  # noqa: ANN001
        num = _page_no(listing_url)
        fetched.append(num)
        nxt = f"https://www.ozon.ru/category/x-1/?page={num + 1}&paginator_token=t&search_page_state=s"
        return page_cards(num), nxt, {"status": 200}, num

    async def no_sleep(*args, **kwargs):  # noqa: ANN001
        return None

    monkeypatch.setattr(ozon, "_open_search", fake_open_search)
    monkeypatch.setattr(ozon, "_collect_cards", fake_collect)
    monkeypatch.setattr(ozon, "_next_page_url", fake_next)
    monkeypatch.setattr(ozon, "_grid_page_size", fake_grid_size)
    monkeypatch.setattr(ozon, "_fetch_api_cards", fake_fetch)
    monkeypatch.setattr(ozon.asyncio, "sleep", no_sleep)

    target = list(page_cards(10))[0]
    position, found_page, _href = asyncio.run(
        ozon.find_position(page, "q", target, 20, _Bus(), 0)
    )
    assert (position, found_page) == (73, 10)
    # page=2 не нужен: размер порции и уже собранные страницы известны из DOM.
    assert fetched == [9, 10]


class _JsonResponse:
    status = 200
    headers = {"content-type": "application/json"}

    def __init__(self, text: str) -> None:
        self._text = text

    async def text(self) -> str:
        return self._text


class _Request:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    async def get(self, url: str, **kwargs: object) -> _JsonResponse:  # noqa: ANN401
        self.calls += 1
        return _JsonResponse(self.text)


class _StalledPage:
    def __init__(self, payload: str) -> None:
        self.request = _Request(payload)

    async def evaluate(self, script: str, arg: object | None = None):  # noqa: ANN201
        if "o3Params" in script:
            return {"x-o3-app-name": "entrypoint-api"}
        return {"status": 0, "text": "AbortError: aborted", "ctype": ""}


def test_api_falls_back_to_browser_request_on_stalled_fetch() -> None:
    payload = json.dumps(
        {
            "widgetStates": {
                "tileGridDesktop-1-default-2": json.dumps(
                    {
                        "page": 2,
                        "items": [
                            {
                                "skuId": 777,
                                "action": {"link": "/product/a-777/"},
                            }
                        ],
                    }
                )
            }
        }
    )
    page = _StalledPage(payload)
    cards, _next_url, raw, returned_page = asyncio.run(
        ozon._fetch_api_cards(page, "https://www.ozon.ru/category/x-1/?page=2")
    )
    assert cards == {"777": "/product/a-777/"}
    assert returned_page == 2
    assert raw and raw["via_request"] is True
    assert page.request.calls == 1


class _BatchRequest:
    def __init__(self) -> None:
        self.calls = 0

    async def get(self, url: str, **kwargs: object) -> _JsonResponse:  # noqa: ANN401
        self.calls += 1
        from urllib.parse import unquote

        match = re.search(r"[?&]page=(\d+)", unquote(url))
        number = int(match.group(1)) if match else 1
        payload = json.dumps(
            {
                "widgetStates": {
                    f"tileGridDesktop-1-default-{number}": json.dumps(
                        {
                            "page": number,
                            "items": [
                                {
                                    "skuId": number * 100 + 1,
                                    "action": {"link": f"/product/a-{number}/"},
                                }
                            ],
                        }
                    )
                }
            }
        )
        return _JsonResponse(payload)


class _BatchPage:
    url = "https://www.ozon.ru/category/x-1/?text=q"

    def __init__(self) -> None:
        self.request = _BatchRequest()

    async def evaluate(self, script: str, arg: object | None = None):  # noqa: ANN201
        if "o3Params" in script:
            return {"x-o3-app-name": "entrypoint-api"}
        raise AssertionError("in-page fetch не должен использоваться в batch-режиме")


def test_batch_request_fetches_pages_and_caches_them() -> None:
    page = _BatchPage()
    cache: dict[int, tuple[dict[str, str], str | None, dict[str, object] | None, int | None]] = {}
    url = "https://www.ozon.ru/category/x-1/?page=2&text=q"
    cards, _next_url, raw, returned = asyncio.run(
        ozon._fetch_api_cards(page, url, prefer_request=True, cache=cache)
    )
    assert cards == {"201": "/product/a-2/"}
    assert returned == 2
    assert len(cache) == ozon.API_BATCH_SIZE
    assert page.request.calls == ozon.API_BATCH_SIZE
    assert not (raw or {}).get("_batch_cached")

    cached_cards, _next_url, cached_raw, cached_page = asyncio.run(
        ozon._fetch_api_cards(
            page,
            "https://www.ozon.ru/category/x-1/?page=3&text=q",
            prefer_request=True,
            cache=cache,
        )
    )
    assert cached_cards == {"301": "/product/a-3/"}
    assert cached_page == 3
    assert (cached_raw or {}).get("_batch_cached") is True
    assert page.request.calls == ozon.API_BATCH_SIZE


def test_find_position_without_api_only_scrolls(monkeypatch) -> None:
    page = _Page()
    seen_steps: list[int] = []

    async def fake_open_search(
        page, query, page_no, bus, thread_id, listing_url=None, session=None
    ):  # noqa: ANN001
        page.url = "https://www.ozon.ru/category/x-1/?text=q"

    async def fake_collect(page, session=None, **kwargs):  # noqa: ANN001
        seen_steps.append(kwargs.get("max_steps"))
        return _cards_for(1)

    async def fake_next(page):  # noqa: ANN001
        raise AssertionError("nextPage не нужен при выключенном API")

    async def fake_fetch(page, listing_url, **kwargs):  # noqa: ANN001
        raise AssertionError("API не должен вызываться при выключенной опции")

    monkeypatch.setattr(ozon, "_open_search", fake_open_search)
    monkeypatch.setattr(ozon, "_collect_cards", fake_collect)
    monkeypatch.setattr(ozon, "_next_page_url", fake_next)
    monkeypatch.setattr(ozon, "_fetch_api_cards", fake_fetch)

    position, found_page, href = asyncio.run(
        ozon.find_position(page, "q", "999", 20, _Bus(), 0, use_api=False)
    )
    assert (position, found_page, href) == (None, 0, None)
    assert seen_steps == [10]


def test_find_position_stops_when_no_next_page(monkeypatch) -> None:
    page = _Page()

    async def fake_open_search(
        page, query, page_no, bus, thread_id, listing_url=None, session=None
    ):  # noqa: ANN001
        page.url = "https://www.ozon.ru/category/x-1/?text=q"

    async def fake_collect(page, session=None, **kwargs):  # noqa: ANN001
        return _cards_for(1)

    async def fake_next(page):  # noqa: ANN001
        return None

    async def fake_fetch(page, listing_url, **kwargs):  # noqa: ANN001
        raise AssertionError("API не должен вызываться без nextPage")

    monkeypatch.setattr(ozon, "_open_search", fake_open_search)
    monkeypatch.setattr(ozon, "_collect_cards", fake_collect)
    monkeypatch.setattr(ozon, "_next_page_url", fake_next)
    monkeypatch.setattr(ozon, "_fetch_api_cards", fake_fetch)

    position, found_page, href = asyncio.run(
        ozon.find_position(page, "q", "999", 20, _Bus(), 0)
    )
    assert (position, found_page, href) == (None, 0, None)
