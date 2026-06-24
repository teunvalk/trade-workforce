"""
state/trade_state.py — Trade and portfolio state persistence.
All trades, signals, and portfolio snapshots stored in Postgres.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

from trading_crew.models.trade_models import (
    Order, PortfolioState, TradeRecord, PerformanceMetrics,
    TradeSignal, RiskDecision
)

load_dotenv()
logger = logging.getLogger(__name__)

POSTGRES_URL = os.getenv(
    "POSTGRES_URL",
    "postgresql://crew:crewpass@localhost:5432/ai_workforce",
)

CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS trade_signals (
    signal_id    TEXT PRIMARY KEY,
    symbol       TEXT NOT NULL,
    signal       TEXT NOT NULL,
    confidence   REAL NOT NULL,
    data         JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS orders (
    order_id     TEXT PRIMARY KEY,
    signal_id    TEXT,
    symbol       TEXT NOT NULL,
    side         TEXT NOT NULL,
    quantity     REAL NOT NULL,
    status       TEXT NOT NULL,
    data         JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS trades (
    trade_id     TEXT PRIMARY KEY,
    symbol       TEXT NOT NULL,
    side         TEXT NOT NULL,
    entry_price  REAL NOT NULL,
    exit_price   REAL,
    quantity     REAL NOT NULL,
    pnl          REAL DEFAULT 0,
    pnl_pct      REAL DEFAULT 0,
    strategy     TEXT DEFAULT '',
    data         JSONB NOT NULL,
    entry_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    exit_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id           SERIAL PRIMARY KEY,
    equity       REAL NOT NULL,
    cash         REAL NOT NULL,
    daily_pnl    REAL DEFAULT 0,
    daily_pnl_pct REAL DEFAULT 0,
    open_positions INT DEFAULT 0,
    snapped_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_signals_symbol    ON trade_signals(symbol);
CREATE INDEX IF NOT EXISTS idx_signals_created   ON trade_signals(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_symbol     ON orders(symbol);
CREATE INDEX IF NOT EXISTS idx_trades_symbol     ON trades(symbol);
CREATE INDEX IF NOT EXISTS idx_trades_entry      ON trades(entry_at DESC);
CREATE INDEX IF NOT EXISTS idx_portfolio_snapped ON portfolio_snapshots(snapped_at DESC);
"""


def _conn():
    return psycopg2.connect(POSTGRES_URL)


def init_db() -> None:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(CREATE_TABLES_SQL)
        conn.commit()
    logger.info("Trading database initialised")


# ── Signal storage ────────────────────────────────────────────────────────────

def save_signal(signal: TradeSignal) -> None:
    sql = """
        INSERT INTO trade_signals (signal_id, symbol, signal, confidence, data)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (signal_id) DO NOTHING
    """
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (
                signal.signal_id,
                signal.symbol,
                signal.signal.value,
                signal.confidence,
                json.dumps(signal.model_dump(mode="json")),
            ))
        conn.commit()


# ── Order storage ─────────────────────────────────────────────────────────────

def save_order(order: Order) -> None:
    sql = """
        INSERT INTO orders (order_id, signal_id, symbol, side, quantity, status, data, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
        ON CONFLICT (order_id) DO UPDATE SET
            status     = EXCLUDED.status,
            data       = EXCLUDED.data,
            updated_at = NOW()
    """
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (
                order.order_id,
                order.signal_id,
                order.symbol,
                order.side.value,
                order.quantity,
                order.status.value,
                json.dumps(order.model_dump(mode="json")),
            ))
        conn.commit()


# ── Trade storage ─────────────────────────────────────────────────────────────

def save_trade(trade: TradeRecord) -> None:
    sql = """
        INSERT INTO trades
            (trade_id, symbol, side, entry_price, exit_price, quantity, pnl, pnl_pct, strategy, data, entry_at, exit_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (trade_id) DO UPDATE SET
            exit_price = EXCLUDED.exit_price,
            pnl        = EXCLUDED.pnl,
            pnl_pct    = EXCLUDED.pnl_pct,
            exit_at    = EXCLUDED.exit_at,
            data       = EXCLUDED.data
    """
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (
                trade.trade_id, trade.symbol, trade.side.value,
                trade.entry_price, trade.exit_price, trade.quantity,
                trade.pnl, trade.pnl_pct, trade.strategy,
                json.dumps(trade.model_dump(mode="json")),
                trade.entry_at, trade.exit_at,
            ))
        conn.commit()


# ── Portfolio snapshots ───────────────────────────────────────────────────────

def save_portfolio_snapshot(portfolio: PortfolioState) -> None:
    sql = """
        INSERT INTO portfolio_snapshots
            (equity, cash, daily_pnl, daily_pnl_pct, open_positions)
        VALUES (%s, %s, %s, %s, %s)
    """
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (
                portfolio.equity, portfolio.cash,
                portfolio.daily_pnl, portfolio.daily_pnl_pct,
                portfolio.open_positions,
            ))
        conn.commit()


# ── Performance calculation ───────────────────────────────────────────────────

def calculate_performance(days: int = 42) -> PerformanceMetrics:
    """Calculate performance metrics over the last N days."""
    since = datetime.utcnow() - timedelta(days=days)
    sql = """
        SELECT pnl, pnl_pct, side
        FROM trades
        WHERE exit_at IS NOT NULL AND entry_at > %s
        ORDER BY entry_at
    """
    with _conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, (since,))
            rows = cur.fetchall()

    if not rows:
        return PerformanceMetrics()

    pnls       = [float(r["pnl"]) for r in rows]
    pnl_pcts   = [float(r["pnl_pct"]) for r in rows]
    winners    = [p for p in pnls if p > 0]
    losers     = [p for p in pnls if p <= 0]
    total      = len(pnls)
    win_rate   = (len(winners) / total * 100) if total > 0 else 0

    # Max drawdown
    cumulative = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnl_pcts:
        cumulative += p
        peak = max(peak, cumulative)
        dd = peak - cumulative
        max_dd = max(max_dd, dd)

    # Sharpe ratio (simplified annualised)
    if len(pnl_pcts) > 1:
        import statistics
        mean_r = statistics.mean(pnl_pcts)
        std_r  = statistics.stdev(pnl_pcts) or 1
        sharpe = (mean_r / std_r) * (252 ** 0.5)  # annualised
    else:
        sharpe = 0.0

    profit_factor = (
        abs(sum(winners)) / abs(sum(losers))
        if losers and sum(losers) != 0 else 0
    )

    return PerformanceMetrics(
        total_trades=total,
        winning_trades=len(winners),
        losing_trades=len(losers),
        win_rate=win_rate,
        total_pnl=sum(pnls),
        total_pnl_pct=sum(pnl_pcts),
        max_drawdown_pct=max_dd,
        sharpe_ratio=sharpe,
        avg_win=sum(winners) / len(winners) if winners else 0,
        avg_loss=sum(losers) / len(losers) if losers else 0,
        profit_factor=profit_factor,
    )


def get_recent_trades(limit: int = 20) -> list[dict]:
    sql = """
        SELECT trade_id, symbol, side, entry_price, exit_price, pnl, pnl_pct, entry_at, exit_at
        FROM trades ORDER BY entry_at DESC LIMIT %s
    """
    with _conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, (limit,))
            return [dict(r) for r in cur.fetchall()]


def count_recent_trades_for_symbol(symbol: str, minutes: int = 5) -> int:
    """Count trades on a symbol in the last N minutes — used for cooldown check."""
    since = datetime.utcnow() - timedelta(minutes=minutes)
    sql = "SELECT COUNT(*) FROM orders WHERE symbol=%s AND created_at > %s"
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (symbol, since))
            return cur.fetchone()[0]
