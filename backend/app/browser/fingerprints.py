"""Устройственный отпечаток для каждого профиля.

Что меняем:
  * экран и viewport (CSS-пиксели), DPR и глубина цвета;
  * число логических ядер и объём памяти (navigator.hardwareConcurrency /
    navigator.deviceMemory);
  * WebGL vendor/renderer, canvas-hash, audio-hash и ширину текста — с
    индивидуальным детерминированным шумом профиля.

Что НЕ меняем сознательно:
  * User-Agent и Sec-CH-UA — они должны совпадать с реальным Chrome, иначе
    получается рассинхрон с TLS/Client Hints.

Пресеты собраны по публичной статистике: useragents.me (доля Windows Chrome)
и StatCounter (популярные разрешения 1920x1080, 1366x768, 1536x864,
2560x1440). Значения закрепляются за профилем в fingerprints.json, поэтому
один и тот же профиль всегда выглядит одинаково.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..core.config import app_data_dir

STORE_VERSION = 2
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Device:
    preset: str
    viewport_w: int
    viewport_h: int
    screen_w: int
    screen_h: int
    dpr: float
    hardware: int
    memory: int
    gpu_vendor: str = "Google Inc. (Intel)"
    gpu_renderer: str = (
        "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)"
    )
    seed: int = 1
    color_depth: int = 24

    def playwright(self) -> dict[str, Any]:
        return {
            "viewport": {"width": self.viewport_w, "height": self.viewport_h},
            "screen": {"width": self.screen_w, "height": self.screen_h},
            "device_scale_factor": self.dpr,
        }

    def describe(self, hardware_spoofed: bool = False) -> str:
        parts = [
            f"{self.viewport_w}x{self.viewport_h} @{self.dpr:g}",
            f"экран {self.screen_w}x{self.screen_h}",
        ]
        if hardware_spoofed:
            parts.append(f"{self.hardware} ядер / {self.memory} ГБ")
        else:
            parts.append("ядра/память реальные")
        parts.append(self.preset)
        return " · ".join(parts)

    def report(self, hardware_spoofed: bool = False) -> dict[str, Any]:
        """Поля отпечатка для сводки в логе (совпадают с именами JS-пробы)."""
        data: dict[str, Any] = {
            "screen": f"{self.screen_w}x{self.screen_h}",
            "viewport": f"{self.viewport_w}x{self.viewport_h}",
            "dpr": self.dpr,
            "colorDepth": self.color_depth,
            "gpu": {"vendor": self.gpu_vendor, "renderer": self.gpu_renderer},
        }
        if hardware_spoofed:
            data["cores"] = self.hardware
            data["memory"] = self.memory
        return data

    def init_script(self) -> str:
        """Детерминированный шум отпечатка (canvas/audio/WebGL/шрифты)."""
        return f"""
(() => {{
  const seed = {self.seed} >>> 0 || 1;
  const hardware = {self.hardware};
  const memory = {self.memory};
  const colorDepth = {self.color_depth};
  const gpuVendor = {json.dumps(self.gpu_vendor)};
  const gpuRenderer = {json.dumps(self.gpu_renderer)};

  const mix = (a, b, c) => {{
    let x = (seed ^ (a | 0) ^ ((b | 0) << 1) ^ ((c | 0) << 2)) >>> 0;
    x = Math.imul(x ^ (x >>> 16), 2246822507) >>> 0;
    x = Math.imul(x ^ (x >>> 13), 3266489909) >>> 0;
    return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
  }};

  const define = (target, name, value) => {{
    try {{
      Object.defineProperty(target, name, {{
        get: () => value,
        configurable: true,
        enumerable: true,
      }});
    }} catch (e) {{}}
  }};

  define(Navigator.prototype, 'hardwareConcurrency', hardware);
  define(Navigator.prototype, 'deviceMemory', memory);

  try {{
    Object.defineProperty(Screen.prototype, 'colorDepth', {{
      get: () => colorDepth, configurable: true,
    }});
    Object.defineProperty(Screen.prototype, 'pixelDepth', {{
      get: () => colorDepth, configurable: true,
    }});
  }} catch (e) {{}}

  // WebGL vendor/renderer как у реальной видеокарты из пресета профиля.
  const patchGl = (proto) => {{
    if (!proto || !proto.getParameter) return;
    const original = proto.getParameter;
    const patched = function (parameter) {{
      if (parameter === 37445) return gpuVendor;
      if (parameter === 37446) return gpuRenderer;
      return original.call(this, parameter);
    }};
    try {{
      Object.defineProperty(patched, 'toString', {{
        value: () => original.toString(), configurable: true,
      }});
    }} catch (e) {{}}
    try {{ proto.getParameter = patched; }} catch (e) {{}}
  }};
  patchGl(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
  patchGl(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);

  // Canvas: сдвиг отрисовки текста на доли пикселя.
  // Шум «на чтении» (getImageData/toDataURL) ненадёжен: patchright сам
  // оборачивает toDataURL, а Fingerprint читает canvas именно им, и все
  // профили получали одинаковый хэш. Сдвиг при отрисовке попадает во все
  // пути чтения сразу и не виден глазу.
  try {{
    const shift = (text, x, y, extra) => {{
      const length = String(text).length;
      const dx = (mix(length, Math.round(x * 100), seed) - 0.5) * 0.7;
      const dy = (mix(length, Math.round(y * 100), seed + 1) - 0.5) * 0.7;
      return [x + dx, y + dy, extra];
    }};
    const fillText = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, x, y, maxWidth) {{
      try {{
        const [dx, dy, extra] = shift(text, x, y, maxWidth);
        return arguments.length > 3
          ? fillText.call(this, text, dx, dy, extra)
          : fillText.call(this, text, dx, dy);
      }} catch (e) {{
        return fillText.apply(this, arguments);
      }}
    }};
    const strokeText = CanvasRenderingContext2D.prototype.strokeText;
    if (strokeText) {{
      CanvasRenderingContext2D.prototype.strokeText = function (text, x, y, maxWidth) {{
        try {{
          const [dx, dy, extra] = shift(text, x, y, maxWidth);
          return arguments.length > 3
            ? strokeText.call(this, text, dx, dy, extra)
            : strokeText.call(this, text, dx, dy);
        }} catch (e) {{
          return strokeText.apply(this, arguments);
        }}
      }};
    }}
  }} catch (e) {{}}

  // Audio: шум заметен для хэша буфера, но не для слуха (-80 dBFS).
  try {{
    const original = AudioBuffer.prototype.getChannelData;
    AudioBuffer.prototype.getChannelData = function (channel) {{
      const data = original.call(this, channel);
      if (data) {{
        for (let i = 0; i < data.length; i += 997) {{
          data[i] = data[i] + (mix(i, channel, data.length) - 0.5) * 2e-4;
        }}
      }}
      return data;
    }};
  }} catch (e) {{}}

  // Ширина текста: разный хэш шрифтов у профилей без поломки вёрстки.
  try {{
    const original = CanvasRenderingContext2D.prototype.measureText;
    CanvasRenderingContext2D.prototype.measureText = function (text) {{
      const metrics = original.call(this, text);
      try {{
        const value = String(text);
        let hash = seed;
        for (let i = 0; i < value.length; i += 1) {{
          hash = (Math.imul(hash, 31) + value.charCodeAt(i)) >>> 0;
        }}
        const delta = (mix(hash, Math.round(metrics.width * 100), 1) - 0.5) * 1.0;
        return new Proxy(metrics, {{
          get(target, prop) {{
            if (prop === 'width') return target.width + delta;
            return target[prop];
          }},
        }});
      }} catch (e) {{
        return metrics;
      }}
    }};
  }} catch (e) {{}}
}})();
"""


# viewport <= screen; screen — CSS-пиксели (физическое разрешение / DPR).
PRESETS: tuple[Device, ...] = (
    Device("fhd-window-8", 1536, 864, 1920, 1080, 1.0, 8, 8),
    Device("fhd-125-8", 1366, 768, 1536, 864, 1.25, 8, 8),
    Device("fhd-150-4", 1280, 680, 1280, 720, 1.5, 4, 4),
    Device("fhd-max-12", 1920, 969, 1920, 1080, 1.0, 12, 8),
    Device("hdplus-8", 1600, 850, 1600, 900, 1.0, 8, 8),
    Device("hd-window-4", 1366, 650, 1366, 768, 1.0, 4, 4),
    Device("qhd-window-16", 1920, 1080, 2560, 1440, 1.0, 16, 8),
    Device("qhd-125-12", 1920, 1080, 2048, 1152, 1.25, 12, 8),
    Device("laptop-125-4", 1366, 768, 1536, 864, 1.25, 4, 4),
    Device("hdplus-window-8", 1440, 810, 1600, 900, 1.0, 8, 4),
    Device("wsxga-8", 1600, 900, 1680, 1050, 1.0, 8, 8),
    Device("uhd-150-16", 1920, 1080, 2560, 1440, 1.5, 16, 8),
    Device("fhd-full-6", 1920, 1040, 1920, 1080, 1.0, 6, 8),
    Device("qhd-full-12", 2560, 1360, 2560, 1440, 1.0, 12, 8),
    Device("uxga-125-8", 1600, 900, 1920, 1200, 1.25, 8, 8),
    Device("wxga-4", 1360, 740, 1440, 900, 1.0, 4, 4),
    Device("fhd-200-8", 1760, 990, 1920, 1080, 2.0, 8, 8),
    Device("qhd-150-16", 1706, 960, 1706, 960, 1.5, 16, 8),
    Device("wsxga-plus-6", 1680, 950, 1680, 1050, 1.0, 6, 8),
    Device("fhd-small-4", 1280, 720, 1920, 1080, 1.0, 4, 4),
)

# Реальные связки vendor/renderer Chrome на Windows.
GPU_PRESETS: tuple[tuple[str, str], ...] = (
    (
        "Google Inc. (Intel)",
        "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (Intel)",
        "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce GTX 1650 (0x00001F82) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002880) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (AMD)",
        "ANGLE (AMD, AMD Radeon RX 580 Series (0x000067DF) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (AMD)",
        "ANGLE (AMD, AMD Radeon(TM) Vega 8 Graphics (0x000015D8) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce GTX 1060 6GB (0x00001C03) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER (0x000021C4) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 2060 (0x00001F08) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (NVIDIA)",
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 3070 (0x00002484) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (Intel)",
        "ANGLE (Intel, Intel(R) HD Graphics 620 (0x00005916) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
    (
        "Google Inc. (AMD)",
        "ANGLE (AMD, AMD Radeon RX 6600 (0x000073FF) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)",
    ),
)


def spoof_hardware_enabled() -> bool:
    """PF_SPOOF_HARDWARE=0 оставляет реальные ядра/память (диагностика)."""
    return os.getenv("PF_SPOOF_HARDWARE", "1").strip() != "0"


def _store_path() -> Path:
    return app_data_dir() / "fingerprints.json"


def _seed_of(profile_id: str) -> int:
    return int(hashlib.sha256(profile_id.encode("utf-8")).hexdigest()[:8], 16)


def _gpu_for(seed: int) -> tuple[str, str]:
    return GPU_PRESETS[seed % len(GPU_PRESETS)]


def _load() -> dict[str, Any]:
    path = _store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data
    except Exception:  # noqa: BLE001 — битый файл пересоздаём
        pass
    return {"version": STORE_VERSION, "profiles": {}}


def _save(data: dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _device_from_entry(profile_id: str, entry: dict[str, Any]) -> Device | None:
    try:
        seed = int(entry.get("seed") or _seed_of(profile_id))
        gpu_vendor, gpu_renderer = _gpu_for(seed)
        return Device(
            preset=str(entry["preset"]),
            viewport_w=int(entry["viewport_w"]),
            viewport_h=int(entry["viewport_h"]),
            screen_w=int(entry["screen_w"]),
            screen_h=int(entry["screen_h"]),
            dpr=float(entry["dpr"]),
            hardware=int(entry["hardware"]),
            memory=int(entry["memory"]),
            gpu_vendor=str(entry.get("gpu_vendor") or gpu_vendor),
            gpu_renderer=str(entry.get("gpu_renderer") or gpu_renderer),
            seed=seed,
            color_depth=int(entry.get("color_depth") or 24),
        )
    except (KeyError, TypeError, ValueError):
        return None


def device_for(profile_id: str) -> Device:
    """Стабильный отпечаток профиля; при первом обращении назначаем пресет."""
    with _LOCK:
        data = _load()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        entry = profiles.get(profile_id)
        if isinstance(entry, dict) and entry.get("preset"):
            device = _device_from_entry(profile_id, entry)
            if device is not None:
                return device

        used = {
            str(item.get("preset"))
            for item in profiles.values()
            if isinstance(item, dict) and item.get("preset")
        }
        free = [preset for preset in PRESETS if preset.preset not in used]
        candidates = free or list(PRESETS)
        seed = _seed_of(profile_id)
        chosen = candidates[seed % len(candidates)]

        used_gpu: set[str] = set()
        for pid, item in profiles.items():
            if not isinstance(item, dict):
                continue
            known = _device_from_entry(str(pid), item)
            if known is not None:
                used_gpu.add(known.gpu_renderer)
        free_gpu = [gpu for gpu in GPU_PRESETS if gpu[1] not in used_gpu]
        if not free_gpu:
            free_gpu = list(GPU_PRESETS)
        gpu_vendor, gpu_renderer = free_gpu[seed % len(free_gpu)]
        device = Device(
            preset=chosen.preset,
            viewport_w=chosen.viewport_w,
            viewport_h=chosen.viewport_h,
            screen_w=chosen.screen_w,
            screen_h=chosen.screen_h,
            dpr=chosen.dpr,
            hardware=chosen.hardware,
            memory=chosen.memory,
            gpu_vendor=gpu_vendor,
            gpu_renderer=gpu_renderer,
            seed=seed,
        )
        profiles[profile_id] = asdict(device)
        data["version"] = STORE_VERSION
        _save(data)
        return device


def describe_store() -> dict[str, Any]:
    """Для диагностики/тестов: текущие назначения."""
    with _LOCK:
        return _load()


def forget(profile_id: str) -> bool:
    """Удаляет сохранённый отпечаток профиля (после удаления папки)."""
    with _LOCK:
        data = _load()
        profiles: dict[str, Any] = data.setdefault("profiles", {})
        if profile_id not in profiles:
            return False
        profiles.pop(profile_id, None)
        _save(data)
        return True


def audit_store() -> dict[str, Any]:
    """Сводка по уникальности: сколько профилей и какие GPU/экраны совпали."""
    data = describe_store()
    profiles: dict[str, Any] = data.get("profiles", {})
    devices: list[Device] = []
    for profile_id, entry in profiles.items():
        if not isinstance(entry, dict):
            continue
        device = _device_from_entry(profile_id, entry)
        if device is not None:
            devices.append(device)

    def groups(key: Any) -> dict[str, int]:
        result: dict[str, int] = {}
        for device in devices:
            label = str(key(device))
            result[label] = result.get(label, 0) + 1
        return result

    gpu_groups = groups(lambda device: device.gpu_renderer)
    screen_groups = groups(
        lambda device: f"{device.screen_w}x{device.screen_h}@{device.dpr:g}"
    )
    return {
        "profiles": len(devices),
        "unique_seeds": len({device.seed for device in devices}),
        "gpu": gpu_groups,
        "screens": screen_groups,
        "duplicate_gpu": {k: v for k, v in gpu_groups.items() if v > 1},
        "duplicate_screens": {k: v for k, v in screen_groups.items() if v > 1},
    }
