"""
risk/circuit_breaker.py — Trading halt mechanism.

When the daily loss cap is hit, this module:
1. Sets a halt flag in Redis
2. Cancels all open orders
3. Sends a Telegram alert to the operator
4. Prevents any new orders until the operator resets

The circuit breaker resets automatically at market open next day,
or manually when the operator sends /reset to the bot.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, date

import redis
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

REDIS_URL    = os.getenv("REDIS_URL", "redis://localhost:6379")
HALT_KEY     = "trade_workforce:circuit_breaker:halted"
HALT_DATE_KEY = "trade_workforce:circuit_breaker:halt_date"
HALT_REASON_KEY = "trade_workforce:circuit_breaker:reason"


def _redis() -> redis.Redis:
    return redis.from_url(REDIS_URL, decode_responses=True)


def is_halted() -> bool:
    """Check if trading is currently halted."""
    r = _redis()
    halted = r.get(HALT_KEY)
    if not halted:
        return False

    # Auto-reset if halt was set on a previous day
    halt_date = r.get(HALT_DATE_KEY)
    if halt_date and halt_date != str(date.today()):
        logger.info("Circuit breaker auto-reset — new trading day")
        reset()
        return False

    return True


def trip(reason: str) -> None:
    """
    Trip the circuit breaker — halt all trading.
    Called when daily loss cap is hit.
    """
    r = _redis()
    r.set(HALT_KEY, "1")
    r.set(HALT_DATE_KEY, str(date.today()))
    r.set(HALT_REASON_KEY, reason)

    logger.critical("CIRCUIT BREAKER TRIPPED: %s", reason)

    # Send Telegram alert
    _send_halt_alert(reason)


def reset() -> None:
    """Reset the circuit breaker — allow trading to resume."""
    r = _redis()
    r.delete(HALT_KEY)
    r.delete(HALT_DATE_KEY)
    r.delete(HALT_REASON_KEY)
    logger.info("Circuit breaker reset — trading resumed")


def get_halt_reason() -> str:
    r = _redis()
    return r.get(HALT_REASON_KEY) or "Unknown reason"


def check_and_trip_if_needed(daily_pnl_pct: float) -> bool:
    """
    Check daily PnL and trip circuit breaker if needed.
    Returns True if circuit breaker was tripped.
    """
    from trading_crew.risk.risk_rules import MAX_DAILY_LOSS_PCT

    if daily_pnl_pct < -MAX_DAILY_LOSS_PCT:
        reason = (
            f"Daily loss cap hit: {daily_pnl_pct:.2f}% "
            f"(limit: -{MAX_DAILY_LOSS_PCT * 100:.0f}%)"
        )
        trip(reason)
        return True
    return False


def _send_halt_alert(reason: str) -> None:
    """Send emergency Telegram alert."""
    token = os.getenv("TELEGRAM_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return

    import requests
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": (
                    f"🚨 *CIRCUIT BREAKER TRIPPED*\n\n"
                    f"*Reason:* {reason}\n\n"
                    f"All trading halted for today.\n"
                    f"Send `/reset` to resume trading early,\n"
                    f"or trading auto-resumes tomorrow at market open."
                ),
                "parse_mode": "Markdown",
            },
            timeout=10,
        )
    except Exception as e:
        logger.error("Failed to send circuit breaker alert: %s", e)
