"""Отпечаток запущенной сессии для лога «Важные».

Показываем то, что реально видит сайт: разрешение экрана и окна, DPR, глубину
цвета, число ядер, память, видеокарту (WebGL vendor/renderer), язык, часовой
пояс, платформу, touch и User-Agent. Значения снимаются JS-пробой со страницы,
поэтому одинаково работают для Chromium, Camoufox и внешних движков
(CDP/AdsPower/ShardX), а не только для нашего vanilla-провайдера.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..core.events import EventBus
from .session import BrowserSession

PROBE_TIMEOUT_SEC = 5

# Поля, которым доверяем из настроек провайдера больше, чем JS-пробе: в
# изолированном мире `page.evaluate` JS-подмена не видна, а экран/ядра/GPU
# должны совпадать с тем, что реально отдаёт движок.
PROVIDER_PRIORITY = frozenset(
    {"screen", "avail", "viewport", "dpr", "colorDepth", "cores", "memory", "gpu"}
)

PROBE_JS = r"""() => {
  const gpu = () => {
    try {
      const canvas = document.createElement('canvas');
      const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
      if (!gl) return null;
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      return {
        vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
        renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      };
    } catch (e) {
      return null;
    }
  };
  return {
    screen: `${screen.width}x${screen.height}`,
    avail: `${screen.availWidth}x${screen.availHeight}`,
    viewport: `${window.innerWidth}x${window.innerHeight}`,
    dpr: window.devicePixelRatio,
    colorDepth: screen.colorDepth,
    cores: navigator.hardwareConcurrency,
    memory: navigator.deviceMemory || null,
    gpu: gpu(),
    platform: navigator.platform,
    language: navigator.language,
    languages: navigator.languages,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    touch: navigator.maxTouchPoints,
    ua: navigator.userAgent,
  };
}"""


def _text(value: Any) -> str:
    if value is None:
        return "—"
    rendered = str(value).strip()
    return rendered or "—"


def _dpr(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return "—"


def _gpu_text(gpu: Any) -> str:
    if isinstance(gpu, dict):
        vendor = _text(gpu.get("vendor")).removeprefix("—")
        renderer = _text(gpu.get("renderer")).removeprefix("—")
    elif isinstance(gpu, str):
        vendor, renderer = "", gpu.strip()
    else:
        return "—"
    parts = [part for part in (vendor, renderer) if part]
    return " · ".join(parts) if parts else "—"


async def _probe(session: BrowserSession) -> dict[str, Any] | None:
    page = getattr(session, "page", None)
    if page is None:
        return None
    try:
        data = await asyncio.wait_for(
            page.evaluate(PROBE_JS), timeout=PROBE_TIMEOUT_SEC
        )
    except Exception:  # noqa: BLE001 — отчёт не должен ломать запуск браузера
        return None
    return data if isinstance(data, dict) else None


def format_fingerprint(
    session: BrowserSession, data: dict[str, Any] | None
) -> list[str]:
    """Строки отчёта по уже снятой пробе (отдельно — удобно тестировать)."""
    label = getattr(getattr(session, "profile", None), "label", None) or "—"
    engine = getattr(session, "kind", "") or "browser"
    if not data:
        detail = getattr(session, "fingerprint", "") or "не удалось прочитать"
        return [f"Отпечаток {label} ({engine}): {detail}"]

    screen = _text(data.get("screen"))
    avail = _text(data.get("avail"))
    viewport = _text(data.get("viewport"))
    color_depth = _text(data.get("colorDepth"))
    memory = _text(data.get("memory"))
    memory_text = f"{memory} ГБ" if memory != "—" else "—"
    lines = [
        f"Отпечаток {label} ({engine}): экран {screen} "
        f"(доступно {avail}), окно {viewport} @{_dpr(data.get('dpr'))}, "
        f"цвет {color_depth} бит",
        f"Отпечаток {label} ({engine}): ядра {_text(data.get('cores'))}, "
        f"память {memory_text}, "
        f"GPU {_gpu_text(data.get('gpu'))}",
        f"Отпечаток {label} ({engine}): язык {_text(data.get('language'))}, "
        f"пояс {_text(data.get('timezone'))}, "
        f"платформа {_text(data.get('platform'))}, "
        f"touch {_text(data.get('touch'))}",
    ]
    ua = _text(data.get("ua"))
    if ua != "—":
        lines.append(f"Отпечаток {label} ({engine}): UA {ua}")
    return lines


async def fingerprint_lines(session: BrowserSession) -> list[str]:
    """Сводка отпечатка запущенной сессии для лога.

    Живая проба показывает то, что видит сайт; известные провайдеру поля
    (экран/ядра/GPU для vanilla и Camoufox) имеют приоритет, потому что
    `page.evaluate` в изолированном мире может не видеть JS-подмену.
    """
    data: dict[str, Any] = {}
    probe = await _probe(session)
    if isinstance(probe, dict):
        data.update(probe)
    known = getattr(session, "fingerprint_data", None)
    if isinstance(known, dict):
        for key, value in known.items():
            if value is None:
                continue
            if key in PROVIDER_PRIORITY or key not in data or data[key] in (None, ""):
                data[key] = value
    return format_fingerprint(session, data or None)


async def log_fingerprint(
    bus: EventBus, session: BrowserSession, thread: int | None = None
) -> None:
    """Пишет отпечаток в лог уровнем «warn» (вкладка «Важные»)."""
    for line in await fingerprint_lines(session):
        await bus.log(thread, line, "warn")
