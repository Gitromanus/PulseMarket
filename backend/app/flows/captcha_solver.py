"""Решение слайдер-пазла Ozon через 2Captcha (DragAndDropTask).

Задача Ozon — «соберите пазл»: на фоне ``#image`` вырезан фрагмент, а
``#puzzle`` двигается ползунком ``#slider`` по дорожке ``#slider-container``.
2Captcha принимает фон и фрагмент и возвращает координаты **центра** фрагмента
на фоне. Дальше модуль сам перетаскивает ползунок, сверяя фактическое
положение пазла с целью: шаг калибруется по движению, потому что связь
«ползунок → пазл» в JS Ozon нелинейная.

Модуль не импортирует ``flows.ozon`` (иначе получился бы цикл): проверка
«капча ещё на странице?» передаётся колбэком ``challenge_check``.
"""

from __future__ import annotations

import asyncio
import base64
import math
import random
import time
import urllib.request
from typing import Any, Awaitable, Callable

from .. import human
from ..core import events
from ..core.config import CaptchaSettings
from ..integrations.twocaptcha import TwoCaptchaClient, TwoCaptchaError

ChallengeCheck = Callable[[Any], Awaitable[str | None]]

# Допустимое расхождение центра фрагмента с целью, CSS-пиксели.
POSITION_TOLERANCE = 1.6
# Сколько ждать, пока страница после отпускания ползунка уйдёт с капчи.
SOLVED_WAIT = 25.0


async def solve_slider(
    page: Any,
    config: CaptchaSettings,
    bus: events.EventBus | None = None,
    thread_id: int | None = None,
    *,
    where: str = "",
    challenge_check: ChallengeCheck,
    proxy: Any | None = None,
) -> bool:
    """Пытается решить слайдер-пазл через 2Captcha.

    True — капча ушла со страницы. False — решить не удалось (нет ключа,
    сервис недоступен, пазл не совпал); вызывающий код продолжает как раньше:
    ждёт оператора или отдаёт ошибку supervisor'у.
    """
    if not config.enabled or not (config.api_key or "").strip():
        return False

    label = f" ({where})" if where else ""
    client = TwoCaptchaClient(
        config.api_key,
        poll_interval=float(config.poll_interval_sec),
        solve_timeout=float(config.solve_timeout_sec),
        proxy=proxy,
    )
    attempts = max(1, int(config.attempts))
    try:
        await page.bring_to_front()
    except Exception:  # noqa: BLE001
        pass

    for attempt in range(1, attempts + 1):
        if not await challenge_check(page):
            return True

        root, parts = await _locate_parts(page)
        if root is None or parts is None:
            detail = await _diagnose(page)
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: разметка пазла не найдена ({detail})",
                "warn",
            )
            return False

        try:
            background = await _image_base64(page, parts["image"]["src"])
            piece = await _image_base64(page, parts["piece"]["src"])
        except Exception as exc:  # noqa: BLE001
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: не удалось скачать картинки — "
                f"{type(exc).__name__}: {exc}"[:300],
                "warn",
            )
            return False

        await _log(
            bus,
            thread_id,
            f"2Captcha{label}: отправляю пазл "
            f"{parts['image']['nw']}×{parts['image']['nh']}, "
            f"ждём до {int(config.solve_timeout_sec)} с…",
        )
        loop = asyncio.get_running_loop()
        progress = None
        if bus is not None:
            def progress(message: str) -> None:  # type: ignore[misc]
                asyncio.run_coroutine_threadsafe(bus.log(thread_id, message), loop)

        try:
            coordinates = await asyncio.to_thread(
                client.solve_drag_drop,
                background,
                [piece],
                "Перетащите фрагмент пазла в подходящее место на фоне",
                progress,
            )
        except TwoCaptchaError as exc:
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: {exc}"[:400],
                "warn",
            )
            return False

        except Exception as exc:  # noqa: BLE001 — сервис не должен валить прогрев
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: {type(exc).__name__}: {exc}"[:300],
                "warn",
            )
            return False

        point = coordinates[0] if coordinates else None
        if point is None:
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: сервис не смог определить положение фрагмента",
                "warn",
            )
            return False

        await _log(
            bus,
            thread_id,
            f"2Captcha{label}: цель центра x={point['x']:.0f}, y={point['y']:.0f} — "
            "двигаю ползунок",
        )
        try:
            await _drag_to_target(page, root, parts, point)
        except Exception as exc:  # noqa: BLE001
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: не удалось перетащить ползунок — "
                f"{type(exc).__name__}: {exc}"[:300],
                "warn",
            )
            return False

        if await _wait_solved(page, challenge_check):
            await _log(bus, thread_id, f"2Captcha{label}: капча решена, продолжаем", "success")
            return True

        if attempt < attempts:
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: положение не подошло, пробую ещё раз "
                f"({attempt + 1}/{attempts})",
                "warn",
            )
            await asyncio.sleep(random.uniform(1.0, 2.0))
        else:
            await _log(
                bus,
                thread_id,
                f"2Captcha{label}: капча осталась на странице после решения",
                "warn",
            )
    return False


async def _wait_solved(page: Any, challenge_check: ChallengeCheck) -> bool:
    deadline = time.monotonic() + SOLVED_WAIT
    while time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        try:
            if not await challenge_check(page):
                return True
        except Exception:  # noqa: BLE001 — страница могла перейти
            return True
    return False


async def _read_parts(page: Any) -> dict[str, Any] | None:
    """Геометрия и src картинок капчи на текущий момент."""
    return await page.evaluate(
        """() => {
            const image = document.getElementById('image');
            const piece = document.getElementById('puzzle');
            const slider = document.getElementById('slider');
            const track = document.getElementById('slider-container');
            if (!image || !piece || !slider || !track) return null;
            if (!image.naturalWidth || !piece.naturalWidth) return null;
            const rect = (el) => {
                const box = el.getBoundingClientRect();
                return { x: box.x, y: box.y, w: box.width, h: box.height };
            };
            return {
                image: {
                    src: image.currentSrc || image.src,
                    nw: image.naturalWidth,
                    nh: image.naturalHeight,
                    box: rect(image),
                },
                piece: {
                    src: piece.currentSrc || piece.src,
                    nw: piece.naturalWidth,
                    nh: piece.naturalHeight,
                    box: rect(piece),
                },
                slider: rect(slider),
                track: rect(track),
            };
        }"""
    )


async def _frame_offset(root: Any, page: Any) -> tuple[float, float] | None:
    """Смещение фрейма относительно главного окна (для mouse.move).

    ``getBoundingClientRect`` внутри iframe считает координаты от viewport
    самого фрейма, а ``page.mouse`` — от главного окна. Для вложенных фреймов
    складываем смещения всех уровней.
    """
    try:
        main = page.main_frame
    except Exception:  # noqa: BLE001
        return None
    if root is page or root == main:
        return 0.0, 0.0
    offset_x = 0.0
    offset_y = 0.0
    current = root
    for _ in range(8):
        if current is None or current == main:
            break
        try:
            element = await current.frame_element()
            box = await element.bounding_box()
        except Exception:  # noqa: BLE001
            return None
        if box is None:
            return None
        offset_x += float(box["x"])
        offset_y += float(box["y"])
        current = current.parent_frame
    return offset_x, offset_y


def _apply_offset(parts: dict[str, Any], offset: tuple[float, float]) -> None:
    dx, dy = offset
    parts["offset"] = {"x": dx, "y": dy}
    if not dx and not dy:
        return
    for key in ("image", "piece"):
        box = parts[key]["box"]
        box["x"] += dx
        box["y"] += dy
    for key in ("slider", "track"):
        parts[key]["x"] += dx
        parts[key]["y"] += dy


async def _locate_parts(
    page: Any, timeout: float = 12.0
) -> tuple[Any | None, dict[str, Any] | None]:
    """Ищет разметку пазла в главном документе и во всех фреймах.

    Ozon не всегда отдаёт капчу в основном фрейме, а после перезагрузки
    картинки могут догружаться пару секунд. Поэтому не сдаёмся после одного
    `evaluate`, а опрашиваем документы до ``timeout`` секунд.
    """
    deadline = time.monotonic() + timeout
    while True:
        roots: list[Any] = []
        try:
            roots.append(page)
        except Exception:  # noqa: BLE001
            pass
        try:
            roots.extend(page.frames)
        except Exception:  # noqa: BLE001
            pass
        seen: set[int] = set()
        for root in roots:
            marker = id(root)
            if marker in seen:
                continue
            seen.add(marker)
            try:
                parts = await _read_parts(root)
            except Exception:  # noqa: BLE001 — фрейм мог закрыться
                continue
            if parts is not None:
                offset = await _frame_offset(root, page)
                if offset is None:
                    continue
                _apply_offset(parts, offset)
                return root, parts
        if time.monotonic() >= deadline:
            return None, None
        await asyncio.sleep(0.5)


async def _diagnose(page: Any) -> str:
    """Короткая сводка, почему не нашлась разметка (для лога)."""
    details: list[str] = []
    roots: list[Any] = []
    try:
        roots.append(page)
    except Exception:  # noqa: BLE001
        pass
    try:
        roots.extend(page.frames)
    except Exception:  # noqa: BLE001
        pass
    seen: set[int] = set()
    for index, root in enumerate(roots):
        if id(root) in seen:
            continue
        seen.add(id(root))
        try:
            state = await root.evaluate(
                """() => {
                    const img = document.getElementById('image');
                    const piece = document.getElementById('puzzle');
                    const slider = document.getElementById('slider');
                    return {
                        image: img ? (img.naturalWidth || 0) : -1,
                        puzzle: piece ? (piece.naturalWidth || 0) : -1,
                        slider: !!slider,
                    };
                }"""
            )
        except Exception:  # noqa: BLE001
            continue
        details.append(
            f"#{index}: image={state.get('image')}, "
            f"puzzle={state.get('puzzle')}, slider={bool(state.get('slider'))}"
        )
        if len(details) >= 4:
            break
    return "; ".join(details) if details else "фреймы недоступны"


async def _image_base64(page: Any, src: str) -> str:
    """Скачивает картинку капчи в base64: data-URI, контекст браузера, urllib."""
    if not src:
        raise ValueError("пустой src картинки")
    if src.startswith("data:"):
        header, _, payload = src.partition(",")
        if ";base64" not in header:
            raise ValueError("data-URI без base64")
        return payload

    try:
        response = await page.context.request.get(src, timeout=20000)
        if response.ok:
            return base64.b64encode(await response.body()).decode("ascii")
    except Exception:  # noqa: BLE001 — пробуем напрямую из Python
        pass

    def _download() -> bytes:
        request = urllib.request.Request(
            src, headers={"user-agent": "Mozilla/5.0", "accept": "image/*,*/*"}
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()

    raw = await asyncio.to_thread(_download)
    return base64.b64encode(raw).decode("ascii")


async def _piece_left(root: Any, offset_x: float = 0.0) -> float | None:
    try:
        value = await root.evaluate(
            "() => { const el = document.getElementById('puzzle');"
            " return el ? el.getBoundingClientRect().x : null; }"
        )
    except Exception:  # noqa: BLE001
        return None
    try:
        return float(value) + float(offset_x)
    except (TypeError, ValueError):
        return None


async def _drag_to_target(
    page: Any, root: Any, parts: dict[str, Any], point: dict[str, float]
) -> None:
    """Тянет ползунок, пока центр фрагмента не совпадёт с целью 2Captcha."""
    image = parts["image"]
    piece = parts["piece"]
    offset_x = float(parts.get("offset", {}).get("x") or 0.0)
    scale = image["box"]["w"] / max(1.0, float(image["nw"]))
    piece_display_w = float(piece["nw"]) * scale

    target_left = float(image["box"]["x"]) + (point["x"] - float(piece["nw"]) / 2.0) * scale
    min_left = float(image["box"]["x"])
    max_left = float(image["box"]["x"]) + float(image["box"]["w"]) - piece_display_w
    target_left = min(max(target_left, min_left), max_left)

    current_left = await _piece_left(root, offset_x)
    if current_left is None:
        raise RuntimeError("не читается положение #puzzle")
    if abs(target_left - current_left) <= POSITION_TOLERANCE:
        return

    slider = parts["slider"]
    track = parts["track"]
    knob_w = max(1.0, float(slider["w"]))
    min_center = float(track["x"]) + knob_w / 2.0
    max_center = float(track["x"]) + float(track["w"]) - knob_w / 2.0
    if max_center < min_center:
        min_center = max_center = float(track["x"]) + float(track["w"]) / 2.0
    cursor_x = min(max(float(slider["x"]) + knob_w / 2.0, min_center), max_center)
    cursor_y = float(slider["y"]) + float(slider["h"]) / 2.0

    await human.move(page, cursor_x, cursor_y)
    await human.pause(0.10, 0.22)
    await page.mouse.down()
    await asyncio.sleep(random.uniform(0.08, 0.16))

    try:
        remaining = target_left - current_left
        direction = 1.0 if remaining >= 0 else -1.0

        # Первый небольшой шаг калибрует связь «ползунок → пазл».
        probe = direction * min(14.0, max(4.0, abs(remaining) * 0.2))
        probe_x = min(max(cursor_x + probe, min_center), max_center)
        ratio: float | None = None
        if abs(probe_x - cursor_x) >= 1.0:
            await _slide(page, probe_x, cursor_y, steps=random.randint(4, 7))
            await asyncio.sleep(random.uniform(0.10, 0.18))
            moved_left = await _piece_left(root, offset_x)
            if moved_left is not None:
                ratio = _ratio(moved_left - current_left, probe_x - cursor_x)
                current_left = moved_left
            cursor_x = probe_x

        for _ in range(16):
            remaining = target_left - current_left
            if abs(remaining) <= POSITION_TOLERANCE:
                break
            if ratio is None:
                step = math.copysign(min(10.0, abs(remaining)), remaining)
            else:
                step = (remaining * 0.97) / ratio
                step = math.copysign(min(abs(step), 55.0), step)
            next_x = min(max(cursor_x + step, min_center), max_center)
            moved = next_x - cursor_x
            if abs(moved) < 0.35:
                break
            await _slide(page, next_x, cursor_y, steps=random.randint(7, 14))
            await asyncio.sleep(random.uniform(0.09, 0.17))
            moved_left = await _piece_left(root, offset_x)
            if moved_left is not None:
                local = _ratio(moved_left - current_left, moved)
                if local is not None:
                    # Связь нелинейная: доверяем последнему отрезку.
                    ratio = local
                current_left = moved_left
            cursor_x = next_x

        await asyncio.sleep(random.uniform(0.15, 0.30))
    finally:
        await page.mouse.up()


def _ratio(puzzle_delta: float, slider_delta: float) -> float | None:
    if abs(slider_delta) < 0.5 or abs(puzzle_delta) < 0.2:
        return None
    value = puzzle_delta / slider_delta
    if not math.isfinite(value) or value <= 0.05:
        return None
    return value


async def _slide(page: Any, x: float, y: float, steps: int) -> None:
    """Плавное горизонтальное движение с минимальным вертикальным шумом."""
    start = human.cursor(page) or (x, y)
    start_x, start_y = start
    steps = max(2, steps)
    for index in range(1, steps + 1):
        t = index / steps
        eased = t * t * (3 - 2 * t)
        px = start_x + (x - start_x) * eased + random.uniform(-0.5, 0.5)
        py = start_y + (y - start_y) * eased + random.uniform(-0.6, 0.6)
        await page.mouse.move(px, py)
        human.set_cursor(page, px, py)
        await asyncio.sleep(random.uniform(0.010, 0.028))


async def _log(
    bus: events.EventBus | None,
    thread_id: int | None,
    message: str,
    level: str = "info",
) -> None:
    if bus is not None:
        await bus.log(thread_id, message, level)
