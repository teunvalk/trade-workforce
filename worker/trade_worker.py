"""
worker/trade_worker.py — Always-on trading worker.

Runs as a launchd service. Analyses markets on a schedule,
generates signals, enforces risk rules, executes approved trades.
Sends Telegram alerts at every decision point.

Schedule: every 30 minutes during market hours.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

import redis
from dotenv import load_dotenv

from trading_crew.models.trade_models import (
    AssetClass, Order, OrderSide, OrderStatus,
    TradeRecord, TradeSignal,
)
from trading_crew.risk.risk_rules import (
    evaluate_signal, requires_operator_approval,
    STOCK_WHITELIST, CRYPTO_WHITELIST,
)
from trading_crew.risk.circuit_breaker import (
    is_halted, check_and_trip_if_needed, trip
)
from trading_crew.execution.alpaca_client import (
    get_portfolio, get_open_positions, submit_order as alpaca_submit,
    get_bars, get_quote as alpaca_quote,
)
from trading_crew.execution.ccxt_client import (
    get_ohlcv, get_quote as ccxt_quote, submit_order as ccxt_submit,
)
from trading_crew.strategies.rsi_macd import generate_signal
from trading_crew.state.trade_state import (
    init_db, save_signal, save_order, save_trade,
    save_portfolio_snapshot, calculate_performance,
    count_recent_trades_for_symbol,
)
from trading_crew.monitor.telegram_alerts import (
    alert_signal_generated, alert_approval_required,
    alert_order_filled, alert_order_rejected,
    alert_circuit_breaker, alert_daily_report,
    alert_go_live_ready,
)

load_dotenv()

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            Path(__file__).parent.parent / "logs" / "worker.log",
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger(__name__)

REDIS_URL         = os.getenv("REDIS_URL", "redis://localhost:6379")
PAPER_MODE        = os.getenv("PAPER_MODE", "true").lower() == "true"
SCAN_INTERVAL     = int(os.getenv("SCAN_INTERVAL_MINUTES", "30")) * 60
APPROVAL_TIMEOUT  = 600   # 10 min to approve a trade before it expires
STOP_FLAG_KEY     = "trade_workforce:stop_flag"
APPROVAL_REPLY_KEY = "trade_workforce:approval:"
ET_ZONE           = ZoneInfo("America/New_York")

# Market hours (US Eastern)
MARKET_OPEN   = dtime(9, 30)
MARKET_CLOSE  = dtime(16, 0)


def _redis() -> redis.Redis:
    return redis.from_url(REDIS_URL, decode_responses=True)


def _is_market_open() -> bool:
    """Check if US stock market is currently open."""
    now_et = datetime.now(ET_ZONE)
    if now_et.weekday() >= 5:   # Saturday/Sunday
        return False
    t = now_et.time()
    return MARKET_OPEN <= t <= MARKET_CLOSE


def _should_stop() -> bool:
    return bool(_redis().get(STOP_FLAG_KEY))


def _wait_for_approval(signal_id: str) -> bool:
    """
    Wait for operator approval via Telegram.
    Returns True if approved, False if timed out or rejected.
    """
    key = f"{APPROVAL_REPLY_KEY}{signal_id}"
    r = _redis()
    deadline = time.time() + APPROVAL_TIMEOUT

    while time.time() < deadline:
        reply = r.get(key)
        if reply:
            r.delete(key)
            approved = reply.lower() in ("approve", "yes", "go", "ok")
            logger.info("Operator reply for %s: %s → %s", signal_id, reply, approved)
            return approved
        time.sleep(5)

    logger.info("Approval timeout for signal %s — skipping", signal_id)
    return False


def _get_candles(symbol: str, asset_class: AssetClass) -> list:
    """Fetch OHLCV candles for a symbol."""
    if asset_class == AssetClass.CRYPTO:
        return get_ohlcv(symbol, "1h", limit=100)
    else:
        from alpaca.data.timeframe import TimeFrame
        return get_bars(symbol, TimeFrame.Hour, days=30)


def _submit_order(order: Order) -> Order:
    """Route order to correct broker."""
    if order.asset_class == AssetClass.CRYPTO:
        return ccxt_submit(order)
    else:
        return alpaca_submit(order)


def analyse_and_trade() -> None:
    """
    Main analysis and trading cycle.
    Runs once per scan interval.
    """
    if _should_stop():
        logger.info("Stop flag set — skipping cycle")
        return

    if is_halted():
        logger.info("Circuit breaker active — trading halted")
        return

    # Get portfolio state
    try:
        portfolio = get_portfolio()
        save_portfolio_snapshot(portfolio)
    except Exception as e:
        logger.error("Failed to get portfolio: %s", e)
        return

    # Check circuit breaker
    if check_and_trip_if_needed(portfolio.daily_pnl_pct):
        alert_circuit_breaker(
            f"Daily loss: {portfolio.daily_pnl_pct:.2f}%"
        )
        return

    open_positions = get_open_positions()
    current_open = len(open_positions)

    logger.info(
        "Cycle start — equity=€%.2f daily_pnl=%.2f%% positions=%d",
        portfolio.equity, portfolio.daily_pnl_pct, current_open,
    )

    # ── Scan stocks (only during market hours) ────────────────────────────────
    if _is_market_open():
        for symbol in list(STOCK_WHITELIST)[:5]:  # Max 5 stocks per cycle
            if _should_stop():
                break
            try:
                _process_symbol(symbol, AssetClass.STOCK, portfolio, current_open)
            except Exception as e:
                logger.error("Error processing %s: %s", symbol, e)

    # ── Scan crypto (24/7) ────────────────────────────────────────────────────
    for symbol in CRYPTO_WHITELIST:
        if _should_stop():
            break
        try:
            _process_symbol(symbol, AssetClass.CRYPTO, portfolio, current_open)
        except Exception as e:
            logger.error("Error processing %s: %s", symbol, e)


def _process_symbol(
    symbol: str,
    asset_class: AssetClass,
    portfolio,
    current_open: int,
) -> None:
    """Analyse one symbol and potentially execute a trade."""
    candles = _get_candles(symbol, asset_class)
    if not candles:
        logger.warning("No candles for %s", symbol)
        return

    signal = generate_signal(symbol, asset_class, candles)
    if signal is None:
        logger.debug("No signal for %s", symbol)
        return

    logger.info("Signal: %s %s confidence=%.2f", signal.signal.value, symbol, signal.confidence)
    save_signal(signal)
    alert_signal_generated(signal)

    # Check cooldown
    recent = count_recent_trades_for_symbol(symbol, minutes=30)

    # Risk evaluation
    risk = evaluate_signal(signal, portfolio, current_open, recent)

    if not risk.approved:
        alert_order_rejected(signal, risk.rejection_reason)
        return

    # High-confidence signals require operator approval
    if requires_operator_approval(signal):
        alert_approval_required(signal, risk)
        approved = _wait_for_approval(signal.signal_id)
        if not approved:
            logger.info("Signal %s not approved by operator — skipping", signal.signal_id)
            return

    # Create and submit order
    order = Order(
        signal_id=signal.signal_id,
        symbol=symbol,
        asset_class=asset_class,
        side=OrderSide.BUY if signal.signal.value == "BUY" else OrderSide.SELL,
        quantity=risk.quantity,
        status=OrderStatus.APPROVED,
    )
    save_order(order)

    try:
        order = _submit_order(order)
        save_order(order)

        if order.status in (OrderStatus.SUBMITTED, OrderStatus.FILLED):
            alert_order_filled(order, signal)
            # Create trade record
            trade = TradeRecord(
                symbol=symbol,
                asset_class=asset_class,
                side=order.side,
                entry_price=order.filled_price or signal.entry_price,
                quantity=order.quantity,
                strategy=signal.strategy,
                signal_id=signal.signal_id,
            )
            save_trade(trade)

    except Exception as e:
        logger.error("Order execution failed for %s: %s", symbol, e)
        order.status = OrderStatus.FAILED
        save_order(order)


def send_daily_report() -> None:
    """Send end-of-day performance report."""
    try:
        portfolio  = get_portfolio()
        metrics    = calculate_performance(days=42)
        from trading_crew.state.trade_state import get_recent_trades
        trades_today = len([
            t for t in get_recent_trades(50)
            if t["entry_at"] and t["entry_at"].date() == datetime.utcnow().date()
        ])
        alert_daily_report(portfolio, metrics, trades_today)

        if metrics.passes_go_live_gate and PAPER_MODE:
            alert_go_live_ready(metrics)
    except Exception as e:
        logger.error("Daily report failed: %s", e)


def worker_loop() -> None:
    """Main worker loop — runs forever."""
    logger.info("Trade worker starting (paper_mode=%s)", PAPER_MODE)
    Path("logs").mkdir(exist_ok=True)
    init_db()

    last_report_date = None
    cycle = 0

    while True:
        try:
            if _should_stop():
                logger.info("Stop flag detected — worker paused")
                time.sleep(30)
                continue

            cycle += 1
            logger.info("=== Cycle %d ===", cycle)
            analyse_and_trade()

            # Send daily report once per day at market close
            today = datetime.utcnow().date()
            now_et = datetime.now(ET_ZONE)
            if (
                last_report_date != today
                and now_et.time() >= dtime(16, 5)  # 5 min after market close
            ):
                send_daily_report()
                last_report_date = today

            logger.info("Cycle %d complete — sleeping %ds", cycle, SCAN_INTERVAL)
            time.sleep(SCAN_INTERVAL)

        except KeyboardInterrupt:
            logger.info("Trade worker stopping")
            break
        except Exception as e:
            logger.error("Worker error: %s", e, exc_info=True)
            time.sleep(60)


if __name__ == "__main__":
    worker_loop()
