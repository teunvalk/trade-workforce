"""
execution/alpaca_client.py — Alpaca broker integration.

Handles both paper and live trading.
Paper mode is the default — PAPER_MODE=true in .env.
Never switches to live automatically — requires explicit config change.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (
    MarketOrderRequest,
    LimitOrderRequest,
    StopLossRequest,
    TakeProfitRequest,
)
from alpaca.trading.enums import OrderSide, TimeInForce
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestQuoteRequest
from alpaca.data.timeframe import TimeFrame
from dotenv import load_dotenv

from trading_crew.models.trade_models import (
    Order,
    OrderStatus,
    PortfolioState,
    MarketSnapshot,
    AssetClass,
    OHLCV,
)

load_dotenv()
logger = logging.getLogger(__name__)

API_KEY    = os.environ["ALPACA_API_KEY"]
SECRET_KEY = os.environ["ALPACA_SECRET_KEY"]
PAPER_MODE = os.getenv("PAPER_MODE", "true").lower() == "true"

if not PAPER_MODE:
    logger.warning(
        "LIVE TRADING MODE ACTIVE — real money at risk!"
    )


def _trading_client() -> TradingClient:
    return TradingClient(API_KEY, SECRET_KEY, paper=PAPER_MODE)


def _data_client() -> StockHistoricalDataClient:
    return StockHistoricalDataClient(API_KEY, SECRET_KEY)


# ── Account ───────────────────────────────────────────────────────────────────

def get_portfolio() -> PortfolioState:
    """Get current portfolio state from Alpaca."""
    client = _trading_client()
    account = client.get_account()

    return PortfolioState(
        equity=float(account.equity),
        cash=float(account.cash),
        buying_power=float(account.buying_power),
        daily_pnl=float(account.equity) - float(account.last_equity),
        daily_pnl_pct=(
            (float(account.equity) - float(account.last_equity))
            / float(account.last_equity) * 100
            if float(account.last_equity) > 0 else 0.0
        ),
        open_positions=len(client.get_all_positions()),
    )


def get_open_positions() -> list[dict]:
    """Get all open positions."""
    client = _trading_client()
    positions = client.get_all_positions()
    return [
        {
            "symbol": p.symbol,
            "qty": float(p.qty),
            "avg_entry": float(p.avg_entry_price),
            "current_price": float(p.current_price),
            "unrealized_pnl": float(p.unrealized_pl),
        }
        for p in positions
    ]


def get_open_orders() -> list[dict]:
    """Get all open/pending orders."""
    client = _trading_client()
    orders = client.get_orders()
    return [
        {
            "id": str(o.id),
            "symbol": o.symbol,
            "side": o.side.value,
            "qty": float(o.qty or 0),
            "status": o.status.value,
        }
        for o in orders
    ]


# ── Market data ───────────────────────────────────────────────────────────────

def get_quote(symbol: str) -> MarketSnapshot | None:
    """Get current quote for a stock symbol."""
    try:
        client = _data_client()
        request = StockLatestQuoteRequest(symbol_or_symbols=symbol)
        quotes = client.get_stock_latest_quote(request)
        quote = quotes[symbol]

        price = float(quote.ask_price or quote.bid_price or 0)
        return MarketSnapshot(
            symbol=symbol,
            asset_class=AssetClass.STOCK,
            price=price,
            change_pct=0.0,  # Not available in quote
            volume=0.0,
            bid=float(quote.bid_price or 0),
            ask=float(quote.ask_price or 0),
        )
    except Exception as e:
        logger.error("Failed to get quote for %s: %s", symbol, e)
        return None


def get_bars(
    symbol: str,
    timeframe: TimeFrame = TimeFrame.Hour,
    days: int = 30,
) -> list[OHLCV]:
    """Get historical OHLCV bars for a symbol."""
    try:
        client = _data_client()
        request = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=timeframe,
            start=datetime.utcnow() - timedelta(days=days),
            end=datetime.utcnow(),
        )
        bars = client.get_stock_bars(request)
        return [
            OHLCV(
                timestamp=bar.timestamp,
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            )
            for bar in bars[symbol]
        ]
    except Exception as e:
        logger.error("Failed to get bars for %s: %s", symbol, e)
        return []


# ── Order execution ───────────────────────────────────────────────────────────

def submit_order(order: Order) -> Order:
    """
    Submit an order to Alpaca.
    Updates order.status and order.broker_id on success.
    """
    client = _trading_client()
    side = OrderSide.BUY if order.side.value == "buy" else OrderSide.SELL

    try:
        request = MarketOrderRequest(
            symbol=order.symbol,
            qty=round(order.quantity, 6),
            side=side,
            time_in_force=TimeInForce.DAY,
        )
        submitted = client.submit_order(request)

        order.broker_id = str(submitted.id)
        order.status = OrderStatus.SUBMITTED
        logger.info(
            "Order submitted: %s %s %.4f @ market (broker_id=%s)",
            order.side.value.upper(), order.symbol,
            order.quantity, order.broker_id,
        )
        return order

    except Exception as e:
        order.status = OrderStatus.FAILED
        logger.error("Order submission failed for %s: %s", order.symbol, e)
        raise


def cancel_all_orders() -> int:
    """Cancel all open orders. Returns number cancelled."""
    client = _trading_client()
    cancel_responses = client.cancel_orders()
    count = len(cancel_responses) if cancel_responses else 0
    logger.info("Cancelled %d open orders", count)
    return count


def close_all_positions() -> None:
    """Close all open positions. Use in emergencies."""
    client = _trading_client()
    client.close_all_positions(cancel_orders=True)
    logger.warning("All positions closed")
