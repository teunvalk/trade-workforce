"""
strategies/backtester.py — Backtest strategies using VectorBT.

Run this before enabling live trading to validate strategy performance.
Generates a full performance report including Sharpe ratio,
max drawdown, win rate, and equity curve.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from trading_crew.models.trade_models import AssetClass, PerformanceMetrics
from trading_crew.strategies.rsi_macd import (
    MACD_FAST, MACD_SLOW, MACD_SIGNAL,
    RSI_PERIOD, RSI_OVERSOLD, RSI_OVERBOUGHT,
    ATR_PERIOD, ATR_MULTIPLIER_SL, ATR_MULTIPLIER_TP,
    _compute_rsi, _compute_macd, _compute_atr,
)

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path(__file__).parent.parent.parent / "backtest_results"


def _fetch_stock_data(symbol: str, days: int = 365) -> pd.DataFrame:
    """Fetch historical stock data via Alpaca."""
    from trading_crew.execution.alpaca_client import get_bars
    from alpaca.data.timeframe import TimeFrame

    candles = get_bars(symbol, TimeFrame.Hour, days=days)
    if not candles:
        raise ValueError(f"No data returned for {symbol}")

    df = pd.DataFrame([{
        "timestamp": c.timestamp,
        "open":   c.open,
        "high":   c.high,
        "low":    c.low,
        "close":  c.close,
        "volume": c.volume,
    } for c in candles])
    df.set_index("timestamp", inplace=True)
    return df


def _fetch_crypto_data(symbol: str, days: int = 365) -> pd.DataFrame:
    """Fetch historical crypto data via CCXT."""
    from trading_crew.execution.ccxt_client import get_ohlcv

    candles = get_ohlcv(symbol, "1h", limit=days * 24)
    if not candles:
        raise ValueError(f"No data returned for {symbol}")

    df = pd.DataFrame([{
        "timestamp": c.timestamp,
        "open":   c.open,
        "high":   c.high,
        "low":    c.low,
        "close":  c.close,
        "volume": c.volume,
    } for c in candles])
    df.set_index("timestamp", inplace=True)
    return df


def run_backtest(
    symbol: str,
    asset_class: AssetClass,
    initial_capital: float = 250.0,
    days: int = 365,
) -> PerformanceMetrics:
    """
    Run a full backtest for RSI/MACD strategy on a symbol.

    Args:
        symbol: Trading symbol (e.g. 'AAPL' or 'BTC/USDT')
        asset_class: Stock, crypto, or ETF
        initial_capital: Starting capital in EUR/USD
        days: Number of days of historical data to use

    Returns:
        PerformanceMetrics with all key statistics
    """
    try:
        import vectorbt as vbt
    except ImportError:
        logger.error("vectorbt not installed — run: pip install vectorbt")
        return PerformanceMetrics()

    logger.info("Backtesting %s over %d days with €%.2f capital", symbol, days, initial_capital)

    # Fetch data
    if asset_class == AssetClass.CRYPTO:
        df = _fetch_crypto_data(symbol, days)
    else:
        df = _fetch_stock_data(symbol, days)

    closes = df["close"]
    highs  = df["high"]
    lows   = df["low"]

    # Compute indicators
    rsi              = _compute_rsi(closes, RSI_PERIOD)
    macd, sig, hist  = _compute_macd(closes)
    atr              = _compute_atr(highs, lows, closes, ATR_PERIOD)

    # Generate entry/exit signals
    entries = (
        (rsi < RSI_OVERSOLD) &
        (macd > sig) &
        (macd.shift(1) <= sig.shift(1))
    )
    exits = (
        (rsi > RSI_OVERBOUGHT) |
        (macd < sig) &
        (macd.shift(1) >= sig.shift(1))
    )

    # Dynamic stop loss using ATR
    sl_stop = (atr * ATR_MULTIPLIER_SL / closes).fillna(0.02)

    # Run backtest
    pf = vbt.Portfolio.from_signals(
        closes,
        entries=entries,
        exits=exits,
        sl_stop=sl_stop,
        init_cash=initial_capital,
        fees=0.001,     # 0.1% per trade (realistic)
        slippage=0.001, # 0.1% slippage
        freq="1h",
    )

    # Extract metrics
    stats = pf.stats()

    total_return = float(stats.get("Total Return [%]", 0))
    max_dd       = abs(float(stats.get("Max Drawdown [%]", 0)))
    sharpe       = float(stats.get("Sharpe Ratio", 0))
    win_rate     = float(stats.get("Win Rate [%]", 0))
    total_trades = int(stats.get("Total Trades", 0))
    avg_win      = float(stats.get("Avg Winning Trade [%]", 0))
    avg_loss     = float(stats.get("Avg Losing Trade [%]", 0))

    metrics = PerformanceMetrics(
        total_trades=total_trades,
        winning_trades=int(total_trades * win_rate / 100),
        losing_trades=int(total_trades * (1 - win_rate / 100)),
        win_rate=win_rate,
        total_pnl=initial_capital * total_return / 100,
        total_pnl_pct=total_return,
        max_drawdown_pct=max_dd,
        sharpe_ratio=sharpe,
        avg_win=avg_win,
        avg_loss=avg_loss,
        profit_factor=abs(avg_win / avg_loss) if avg_loss != 0 else 0,
    )

    # Save report
    OUTPUT_DIR.mkdir(exist_ok=True)
    report_path = OUTPUT_DIR / f"{symbol.replace('/', '_')}_{datetime.now().strftime('%Y%m%d')}.txt"
    report_path.write_text(_format_report(symbol, metrics, stats))
    logger.info("Backtest report saved to %s", report_path)

    return metrics


def _format_report(symbol: str, metrics: PerformanceMetrics, stats: pd.Series) -> str:
    gate_status = metrics.gate_status()
    lines = [
        f"{'=' * 50}",
        f"BACKTEST REPORT — {symbol}",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"{'=' * 50}",
        f"",
        f"PERFORMANCE",
        f"  Total trades:   {metrics.total_trades}",
        f"  Win rate:       {metrics.win_rate:.1f}%",
        f"  Total PnL:      {metrics.total_pnl_pct:.2f}%",
        f"  Sharpe ratio:   {metrics.sharpe_ratio:.2f}",
        f"  Max drawdown:   {metrics.max_drawdown_pct:.2f}%",
        f"  Avg win:        {metrics.avg_win:.2f}%",
        f"  Avg loss:       {metrics.avg_loss:.2f}%",
        f"  Profit factor:  {metrics.profit_factor:.2f}",
        f"",
        f"GO/NO-GO GATE STATUS",
    ]
    for criterion, passed in gate_status.items():
        icon = "✅" if passed else "❌"
        lines.append(f"  {icon} {criterion}")

    overall = "✅ READY FOR LIVE TRADING" if metrics.passes_go_live_gate else "❌ NOT READY — extend paper phase"
    lines.extend(["", f"VERDICT: {overall}", ""])
    return "\n".join(lines)


def run_all_backtests(initial_capital: float = 250.0) -> dict[str, PerformanceMetrics]:
    """Run backtests on all whitelisted symbols."""
    from trading_crew.risk.risk_rules import STOCK_WHITELIST, CRYPTO_WHITELIST

    results = {}

    for symbol in list(STOCK_WHITELIST)[:3]:  # Start with top 3 stocks
        try:
            results[symbol] = run_backtest(symbol, AssetClass.STOCK, initial_capital)
        except Exception as e:
            logger.error("Backtest failed for %s: %s", symbol, e)

    for symbol in CRYPTO_WHITELIST:
        try:
            results[symbol] = run_backtest(symbol, AssetClass.CRYPTO, initial_capital)
        except Exception as e:
            logger.error("Backtest failed for %s: %s", symbol, e)

    return results
