"""
execution/ccxt_client.py — Crypto trading via CCXT.

Supports Kraken (default — regulated, EU-friendly) and Binance.
Paper mode simulates orders without real execution.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

import ccxt
from dotenv import load_dotenv

from trading_crew.models.trade_models import (
    AssetClass,
    OHLCV,
    MarketSnapshot,
    Order,
    OrderStatus,
)

load_dotenv()
logger = logging.getLogger(__name__)

PAPER_MODE      = os.getenv("PAPER_MODE", "true").lower() == "true"
CRYPTO_EXCHANGE = os.getenv("CRYPTO_EXCHANGE", "kraken")
KRAKEN_API_KEY  = os.getenv("KRAKEN_API_KEY", "")
KRAKEN_SECRET   = os.getenv("KRAKEN_SECRET", "")
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
BINANCE_SECRET  = os.getenv("BINANCE_SECRET", "")


def _exchange() -> ccxt.Exchange:
    """Get configured exchange instance."""
    if CRYPTO_EXCHANGE == "kraken":
        exchange = ccxt.kraken({
            "apiKey": KRAKEN_API_KEY,
            "secret": KRAKEN_SECRET,
            "enableRateLimit": True,
        })
    elif CRYPTO_EXCHANGE == "binance":
        exchange = ccxt.binance({
            "apiKey": BINANCE_API_KEY,
            "secret": BINANCE_SECRET,
            "enableRateLimit": True,
        })
    else:
        raise ValueError(f"Unsupported exchange: {CRYPTO_EXCHANGE}")
    return exchange


def get_quote(symbol: str) -> MarketSnapshot | None:
    """Get current crypto price."""
    try:
        exchange = _exchange()
        ticker = exchange.fetch_ticker(symbol)
        return MarketSnapshot(
            symbol=symbol,
            asset_class=AssetClass.CRYPTO,
            price=float(ticker["last"] or 0),
            change_pct=float(ticker.get("percentage") or 0),
            volume=float(ticker.get("baseVolume") or 0),
            bid=float(ticker.get("bid") or 0),
            ask=float(ticker.get("ask") or 0),
        )
    except Exception as e:
        logger.error("Failed to get crypto quote for %s: %s", symbol, e)
        return None


def get_ohlcv(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 100,
) -> list[OHLCV]:
    """Get OHLCV candles from exchange."""
    try:
        exchange = _exchange()
        raw = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        return [
            OHLCV(
                timestamp=datetime.utcfromtimestamp(c[0] / 1000),
                open=float(c[1]),
                high=float(c[2]),
                low=float(c[3]),
                close=float(c[4]),
                volume=float(c[5]),
            )
            for c in raw
        ]
    except Exception as e:
        logger.error("Failed to get OHLCV for %s: %s", symbol, e)
        return []


def submit_order(order: Order) -> Order:
    """
    Submit a crypto order.
    In paper mode: simulates the order without real execution.
    """
    if PAPER_MODE:
        logger.info(
            "[PAPER] Crypto order simulated: %s %s %.6f",
            order.side.value.upper(), order.symbol, order.quantity,
        )
        order.status = OrderStatus.FILLED
        order.filled_price = _get_current_price(order.symbol)
        order.filled_at = datetime.utcnow()
        order.broker_id = f"paper_{order.order_id}"
        return order

    try:
        exchange = _exchange()
        side = order.side.value  # "buy" or "sell"

        result = exchange.create_market_order(
            symbol=order.symbol,
            side=side,
            amount=order.quantity,
        )

        order.broker_id = str(result.get("id", ""))
        order.status = OrderStatus.SUBMITTED
        logger.info(
            "Crypto order submitted: %s %s %.6f broker_id=%s",
            side.upper(), order.symbol, order.quantity, order.broker_id,
        )
        return order

    except Exception as e:
        order.status = OrderStatus.FAILED
        logger.error("Crypto order failed for %s: %s", order.symbol, e)
        raise


def _get_current_price(symbol: str) -> float:
    """Get current price for paper trade fill simulation."""
    quote = get_quote(symbol)
    return quote.price if quote else 0.0


def get_balance() -> dict[str, float]:
    """Get crypto account balances."""
    if PAPER_MODE:
        return {"USDT": float(os.getenv("STARTING_CAPITAL", "250"))}
    try:
        exchange = _exchange()
        balance = exchange.fetch_balance()
        return {
            currency: float(amount["free"])
            for currency, amount in balance["free"].items()
            if float(amount) > 0
        }
    except Exception as e:
        logger.error("Failed to get crypto balance: %s", e)
        return {}
