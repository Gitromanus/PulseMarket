"""Прокси: разбор файла и выдача потоком по кругу."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class Proxy:
    raw: str
    server: str
    username: str | None = None
    password: str | None = None

    def playwright(self) -> dict[str, str]:
        data = {
            "server": self.server,
            # Playwright включает прокси и для 127.0.0.1: без bypass локальная
            # страница аудита уходит на прокси и возвращает его заглушку.
            "bypass": "127.0.0.1,localhost,<local>",
        }
        if self.username:
            data["username"] = self.username
        if self.password:
            data["password"] = self.password
        return data

    def masked(self) -> str:
        """Адрес прокси без логина/пароля.

        Раньше здесь были звёзды вместо учётных данных, но вместе с ними
        «прятался» и адрес: оператор не видел, с какого IP работает поток.
        Показываем ``scheme://host:port``, а внешний IP выводится отдельно.
        """
        return self.server


def parse_proxy(line: str) -> Proxy | None:
    raw = line.strip()
    if not raw or raw.startswith("#"):
        return None
    if "://" not in raw:
        raw = f"socks5://{raw}"
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    if not parsed.hostname or not parsed.port:
        return None
    scheme = parsed.scheme or "socks5"
    return Proxy(
        raw=raw,
        server=f"{scheme}://{parsed.hostname}:{parsed.port}",
        username=parsed.username,
        password=parsed.password,
    )


@dataclass
class ProxyPool:
    path: str | None = None
    items: list[Proxy] = field(default_factory=list)
    invalid: int = 0
    # Сколько потоков одновременно может использовать один и тот же прокси.
    max_per_proxy: int = 1
    _busy: dict[str, int] = field(default_factory=dict)
    _cursor: int = 0

    def __post_init__(self) -> None:
        if self.path and Path(self.path).exists():
            self.reload()
        # Стартуем с разного прокси при каждом запуске приложения, чтобы
        # соседние прогоны не начинались с одного и того же адреса.
        self._cursor = random.randrange(len(self.items)) if self.items else 0

    def reload(self) -> None:
        self.items.clear()
        self.invalid = 0
        text = Path(self.path).read_text(encoding="utf-8", errors="ignore")  # type: ignore[arg-type]
        for line in text.splitlines():
            proxy = parse_proxy(line)
            if proxy is None:
                if line.strip():
                    self.invalid += 1
                continue
            self.items.append(proxy)

    def keep_ports(self, ports: set[int]) -> int:
        """Оставляет в пуле только прокси с указанными портами (свежий IP).

        Используется после капчи: продолжаем на уже сменивших IP каналах,
        не дожидаясь ротации остальных.
        """
        self.items[:] = [
            proxy for proxy in self.items if urlparse(proxy.server).port in ports
        ]
        return self.size

    @property
    def size(self) -> int:
        return len(self.items)

    def find(self, raw: str | None) -> Proxy | None:
        if not raw:
            return None
        for proxy in self.items:
            if proxy.raw == raw:
                return proxy
        return None

    def acquire(self) -> Proxy | None:
        """Берёт следующий свободный прокси по кругу.

        Никаких закреплений за профилем нет: каждый заход получает очередной
        адрес из пула, поэтому подряд идущие прогоны идут с разных IP.
        """
        total = len(self.items)
        if total == 0:
            return None
        limit = max(1, self.max_per_proxy)
        for step in range(total):
            index = (self._cursor + step) % total
            chosen = self.items[index]
            if self._busy.get(chosen.raw, 0) >= limit:
                continue
            self._cursor = (index + 1) % total
            self._busy[chosen.raw] = self._busy.get(chosen.raw, 0) + 1
            return chosen
        return None

    def busy_count(self, proxy: Proxy | None) -> int:
        if proxy is None:
            return 0
        return self._busy.get(proxy.raw, 0)

    def release(self, proxy: Proxy | None) -> None:
        if proxy is None:
            return
        count = self._busy.get(proxy.raw, 0) - 1
        if count > 0:
            self._busy[proxy.raw] = count
        else:
            self._busy.pop(proxy.raw, None)

    def clear_leases(self) -> None:
        """Сбрасывает занятость перед новым прогоном (на случай зависших lease)."""
        self._busy.clear()

    def state(self) -> dict:
        return {
            "total": self.size,
            "busy": sum(self._busy.values()),
            "invalid": self.invalid,
            "file": self.path or "",
            "max_per_proxy": self.max_per_proxy,
        }
