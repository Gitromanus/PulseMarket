"""REST: интеграция с 2Captcha (проверка ключа и баланса)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from ..core.config import load_settings
from ..integrations.twocaptcha import TwoCaptchaClient, TwoCaptchaError

router = APIRouter(prefix="/api/captcha", tags=["captcha"])


@router.get("/balance")
async def balance() -> dict:
    """Баланс 2Captcha. Сам ключ наружу не отдаётся."""
    settings = load_settings()
    captcha = settings.captcha
    if not (captcha.api_key or "").strip():
        return {
            "ok": False,
            "enabled": captcha.enabled,
            "balance": None,
            "currency": "USD",
            "error": "API-ключ 2Captcha не задан",
        }
    client = TwoCaptchaClient(captcha.api_key)
    try:
        value = await asyncio.to_thread(client.balance)
    except TwoCaptchaError as exc:
        return {
            "ok": False,
            "enabled": captcha.enabled,
            "balance": None,
            "currency": "USD",
            "error": str(exc),
        }
    return {
        "ok": True,
        "enabled": captcha.enabled,
        "balance": value,
        "currency": "USD",
        "error": None,
    }
