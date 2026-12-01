"""Клиент 2Captcha API v2: решение капчи-пазла Ozon (DragAndDropTask).

Ozon на странице «Antibot Captcha» показывает слайдер-пазл: фон ``#image`` и
вырезанный фрагмент ``#puzzle``, который двигается ползунком. 2Captcha умеет
решать такие задачи методом Drag & Drop: на вход уходят фон и картинки,
которые нужно перетащить, а возвращаются координаты **центра** каждой картинки
относительно фона.

Документация: https://2captcha.com/api-docs/drag-and-drop

Модуль синхронный (urllib, как ``core/license.py`` и ``ltespace.py``). Из
async-кода его вызывают через ``asyncio.to_thread``: опрос задачи спит между
запросами и не должен блокировать событийный цикл.
"""

from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

DEFAULT_BASE = "https://api.2captcha.com"

# 2Captcha просит опрашивать getTaskResult не чаще, чем раз в 5 секунд.
MIN_POLL_INTERVAL = 5.0


class TwoCaptchaError(Exception):
    """Ошибка 2Captcha: текст пригоден для лога оператору."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class TwoCaptchaClient:
    """Тонкая обёртка над API 2Captcha (createTask/getTaskResult/getBalance)."""

    def __init__(
        self,
        api_key: str,
        base: str = DEFAULT_BASE,
        timeout: float = 30.0,
        poll_interval: float = 5.0,
        solve_timeout: float = 180.0,
        proxy: Any | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.poll_interval = max(MIN_POLL_INTERVAL, float(poll_interval))
        self.solve_timeout = max(self.poll_interval, float(solve_timeout))
        self.proxy = proxy

    # ---------- транспорт ----------

    def _proxy_usable(self) -> bool:
        proxy = self.proxy
        if proxy is None:
            return False
        try:
            parsed = urllib.parse.urlparse(str(getattr(proxy, "server", "")))
        except ValueError:
            return False
        return parsed.scheme in ("http", "https") and bool(parsed.hostname and parsed.port)

    def _post_direct(self, path: str, body: bytes) -> str:
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=body,
            headers={"content-type": "application/json", "accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return response.read().decode("utf-8", errors="replace")

    def _post_via_proxy(self, path: str, body: bytes) -> str:
        """POST через тот же HTTP-прокси, что и браузер потока.

        Тогда в кабинете 2Captcha виден IP прокси, а не IP машины оператора.
        SOCKS здесь не поддерживаем: LTESpace по умолчанию отдаёт HTTP.
        """
        proxy = self.proxy
        parsed_proxy = urllib.parse.urlparse(str(getattr(proxy, "server", "")))
        target = urllib.parse.urlparse(self.base)
        if not target.hostname:
            raise TwoCaptchaError("2Captcha: некорректный адрес API")
        proxy_headers: dict[str, str] = {}
        username = getattr(proxy, "username", None)
        password = getattr(proxy, "password", None)
        if username:
            token = base64.b64encode(
                f"{username}:{password or ''}".encode("utf-8")
            ).decode("ascii")
            proxy_headers["Proxy-Authorization"] = f"Basic {token}"
        conn = http.client.HTTPSConnection(
            parsed_proxy.hostname, parsed_proxy.port or 443, timeout=self.timeout
        )
        try:
            conn.set_tunnel(
                target.hostname, target.port or 443, headers=proxy_headers
            )
            headers = {
                "Host": target.netloc,
                "content-type": "application/json",
                "accept": "application/json",
                "User-Agent": "PulseMarket/1.0",
            }
            conn.request(
                "POST",
                f"{target.path.rstrip('/')}{path}",
                body=body,
                headers=headers,
            )
            response = conn.getresponse()
            text = response.read().decode("utf-8", errors="replace")
            if response.status >= 400:
                raise TwoCaptchaError(
                    f"2Captcha отклонил запрос (HTTP {response.status}) {text[:200]}".strip()
                )
            return text
        except TwoCaptchaError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise TwoCaptchaError(f"2Captcha через прокси недоступен: {exc}") from exc
        finally:
            conn.close()

    def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            raise TwoCaptchaError("Не задан API-ключ 2Captcha")
        body = json.dumps(payload).encode("utf-8")
        try:
            if self._proxy_usable():
                raw = self._post_via_proxy(path, body)
            else:
                raw = self._post_direct(path, body)
        except TwoCaptchaError:
            raise
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:200]
            except OSError:
                pass
            raise TwoCaptchaError(
                f"2Captcha отклонил запрос (HTTP {exc.code}) {detail}".strip()
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TwoCaptchaError(f"2Captcha недоступен: {exc}") from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TwoCaptchaError(
                f"2Captcha вернул не JSON: {raw[:160]}"
            ) from exc
        if not isinstance(data, dict):
            raise TwoCaptchaError("2Captcha вернул неожиданный ответ")
        error_id = int(data.get("errorId") or 0)
        if error_id:
            code = str(data.get("errorCode") or "").strip() or None
            description = str(data.get("errorDescription") or "").strip()
            raise TwoCaptchaError(
                f"2Captcha: {description or code or f'ошибка {error_id}'}", code
            )
        return data

    # ---------- методы API ----------

    def balance(self) -> float:
        """Баланс аккаунта в USD."""
        data = self._call("/getBalance", {"clientKey": self.api_key})
        try:
            return float(data.get("balance") or 0)
        except (TypeError, ValueError):
            return 0.0

    def create_drag_drop(
        self,
        background_b64: str,
        images_b64: list[str],
        comment: str = "",
    ) -> int:
        """Ставит DragAndDropTask и возвращает taskId."""
        if not background_b64 or not images_b64:
            raise TwoCaptchaError("2Captcha: пустые изображения капчи")
        task: dict[str, Any] = {
            "type": "DragAndDropTask",
            "background": background_b64,
            "images": images_b64,
        }
        if comment:
            task["comment"] = comment
        data = self._call(
            "/createTask", {"clientKey": self.api_key, "task": task}
        )
        try:
            task_id = int(data.get("taskId") or 0)
        except (TypeError, ValueError):
            task_id = 0
        if task_id <= 0:
            raise TwoCaptchaError("2Captcha не вернул taskId")
        return task_id

    def task_result(self, task_id: int) -> dict[str, Any] | None:
        """Возвращает solution, когда задача готова, иначе None."""
        data = self._call(
            "/getTaskResult", {"clientKey": self.api_key, "taskId": int(task_id)}
        )
        status = str(data.get("status") or "").lower()
        if status == "ready":
            solution = data.get("solution")
            return solution if isinstance(solution, dict) else {}
        if status == "processing":
            return None
        # Для части ошибок errorId = 0, но статус всё равно неожиданный.
        raise TwoCaptchaError(
            f"2Captcha: неизвестный статус задачи «{status or '—'}»"
        )

    def solve_drag_drop(
        self,
        background_b64: str,
        images_b64: list[str],
        comment: str = "",
        on_progress: Callable[[str], None] | None = None,
    ) -> list[dict[str, float] | None]:
        """Ставит задачу и ждёт её решения.

        Возвращает список координат в том же порядке, что и ``images_b64``.
        ``None`` на месте элемента означает, что эту картинку не перемещали.
        """
        task_id = self.create_drag_drop(background_b64, images_b64, comment)
        if on_progress is not None:
            on_progress(f"2Captcha: задача {task_id} принята, ждём решение")
        deadline = time.monotonic() + self.solve_timeout
        while time.monotonic() < deadline:
            time.sleep(min(self.poll_interval, max(0.0, deadline - time.monotonic())))
            solution = self.task_result(task_id)
            if solution is None:
                continue
            coordinates = solution.get("coordinates")
            if not isinstance(coordinates, list):
                raise TwoCaptchaError("2Captcha: в ответе нет coordinates")
            return [normalize_coordinate(item) for item in coordinates]
        raise TwoCaptchaError(
            f"2Captcha: решение не получено за {int(self.solve_timeout)} с",
            "TIMEOUT",
        )

    def report_incorrect(self, task_id: int) -> None:
        """Сообщает сервису, что решение не подошло (не критично)."""
        try:
            self._call(
                "/reportIncorrect",
                {"clientKey": self.api_key, "taskId": int(task_id)},
            )
        except TwoCaptchaError:
            pass


def normalize_coordinate(value: Any) -> dict[str, float] | None:
    """Приводит координату из ответа к ``{"x": float, "y": float}``.

    ``null`` в ответе — легальное значение «картинку не двигали», а не ошибка.
    """
    if not isinstance(value, dict):
        return None
    try:
        return {"x": float(value.get("x")), "y": float(value.get("y"))}
    except (TypeError, ValueError):
        return None
