"""
strategies/rsi_macd.py — RSI + MACD combined strategy.

Entry: RSI oversold (< 35) AND MACD bullish crossover
Exit:  RSI overbought (> 65) OR MACD bearish crossover

Conservative parameters chosen for €250 starting capital.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pandas as pd
import numpy as np

from trading_crew.models.trade_models import (
    AssetClass,
    OHLCV,
    Signal,
    TechnicalIndicators,
    TradeSignal,
)

logger = logging.getLogger(__name__)

STRATEGY_NAME = "RSI_MACD_v1"

# ── Indicator parameters ──────────────────────────────────────────────────────
RSI_PERIOD   = 14
RSI_OVERSOLD = 35     # more conservative than standard 30
RSI_OVERBOUGHT = 65   # more conservative than standard 70
MACD_FAST    = 12
MACD_SLOW    = 26
MACD_SIGNAL  = 9
ATR_PERIOD   = 14
ATR_MULTIPLIER_SL = 1.5   # stop loss = entry - 1.5 * ATR
ATR_MULTIPLIER_TP = 3.0   # take profit = entry + 3.0 * ATR (2:1 R/R)


def _compute_rsi(closes: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = closes.diff()
    gain  = delta.clip(lower=0).rolling(period).mean()
    loss  = (-delta.clip(upper=0)).rolling(period).mean()
    rs    = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _compute_macd(closes: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    ema_fast   = closes.ewm(span=MACD_FAST, adjust=False).mean()
    ema_slow   = closes.ewm(span=MACD_SLOW, adjust=False).mean()
    macd_line  = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram  = macd_line - signal_line
    return macd_line, signal_line, histogram


def _compute_atr(
    highs: pd.Series,
    lows: pd.Series,
    closes: pd.Series,
    period: int = ATR_PERIOD,
) -> pd.Series:
    tr = pd.concat([
        highs - lows,
        (highs - closes.shift()).abs(),
        (lows - closes.shift()).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def compute_indicators(candles: list[OHLCV]) -> TechnicalIndicators | None:
    """
    Compute all technical indicators from OHLCV candles.
    Returns None if insufficient data.
    """
    if len(candles) < MACD_SLOW + MACD_SIGNAL + 5:
        logger.warning("Insufficient candles (%d) for indicator computation", len(candles))
        return None

    df = pd.DataFrame([{
        "open":   c.open,
        "high":   c.high,
        "low":    c.low,
        "close":  c.close,
        "volume": c.volume,
    } for c in candles])

    closes = df["close"]
    highs  = df["high"]
    lows   = df["low"]

    rsi              = _compute_rsi(closes)
    macd, sig, hist  = _compute_macd(closes)
    atr              = _compute_atr(highs, lows, closes)
    sma_20           = closes.rolling(20).mean()
    sma_50           = closes.rolling(50).mean()
    ema_12           = closes.ewm(span=12, adjust=False).mean()
    ema_26           = closes.ewm(span=26, adjust=False).mean()

    # Bollinger bands
    sma_20_val = sma_20.iloc[-1]
    std_20     = closes.rolling(20).std().iloc[-1]

    return TechnicalIndicators(
        symbol=candles[-1].timestamp.isoformat(),  # filled by caller
        rsi_14=float(rsi.iloc[-1]) if not pd.isna(rsi.iloc[-1]) else None,
        macd=float(macd.iloc[-1]) if not pd.isna(macd.iloc[-1]) else None,
        macd_signal=float(sig.iloc[-1]) if not pd.isna(sig.iloc[-1]) else None,
        macd_hist=float(hist.iloc[-1]) if not pd.isna(hist.iloc[-1]) else None,
        sma_20=float(sma_20.iloc[-1]) if not pd.isna(sma_20.iloc[-1]) else None,
        sma_50=float(sma_50.iloc[-1]) if not pd.isna(sma_50.iloc[-1]) else None,
        ema_12=float(ema_12.iloc[-1]) if not pd.isna(ema_12.iloc[-1]) else None,
        ema_26=float(ema_26.iloc[-1]) if not pd.isna(ema_26.iloc[-1]) else None,
        bb_upper=float(sma_20_val + 2 * std_20) if not pd.isna(std_20) else None,
        bb_lower=float(sma_20_val - 2 * std_20) if not pd.isna(std_20) else None,
        atr_14=float(atr.iloc[-1]) if not pd.isna(atr.iloc[-1]) else None,
    )


def generate_signal(
    symbol: str,
    asset_class: AssetClass,
    candles: list[OHLCV],
) -> TradeSignal | None:
    """
    Generate a trade signal from OHLCV candles.
    Returns None if conditions not met or data insufficient.
    """
    indicators = compute_indicators(candles)
    if indicators is None:
        return None

    indicators.symbol = symbol
    current_price = candles[-1].close
    atr = indicators.atr_14 or (current_price * 0.02)  # fallback: 2%

    # Previous bar indicators for crossover detection
    if len(candles) < 2:
        return None

    prev_indicators = compute_indicators(candles[:-1])
    if prev_indicators is None:
        return None

    signal = Signal.HOLD
    confidence = 0.0
    rationale_parts = []

    # ── BUY conditions ────────────────────────────────────────────────────────
    buy_signals = 0

    if indicators.rsi_14 and indicators.rsi_14 < RSI_OVERSOLD:
        buy_signals += 1
        rationale_parts.append(f"RSI oversold ({indicators.rsi_14:.1f})")

    if (indicators.macd_bullish_cross and
            prev_indicators.macd is not None and
            prev_indicators.macd_signal is not None and
            prev_indicators.macd <= prev_indicators.macd_signal):
        buy_signals += 1
        rationale_parts.append("MACD bullish crossover")

    if (indicators.sma_20 and indicators.sma_50 and
            indicators.sma_20 > indicators.sma_50):
        buy_signals += 1
        rationale_parts.append("SMA20 above SMA50 (uptrend)")

    if buy_signals >= 2:
        signal     = Signal.BUY
        confidence = min(0.5 + (buy_signals * 0.15), 0.90)

    # ── SELL conditions ───────────────────────────────────────────────────────
    sell_signals = 0

    if indicators.rsi_14 and indicators.rsi_14 > RSI_OVERBOUGHT:
        sell_signals += 1
        rationale_parts.append(f"RSI overbought ({indicators.rsi_14:.1f})")

    if (not indicators.macd_bullish_cross and
            prev_indicators.macd is not None and
            prev_indicators.macd_signal is not None and
            prev_indicators.macd >= prev_indicators.macd_signal):
        sell_signals += 1
        rationale_parts.append("MACD bearish crossover")

    if sell_signals >= 2 and signal != Signal.BUY:
        signal     = Signal.SELL
        confidence = min(0.5 + (sell_signals * 0.15), 0.90)

    if signal == Signal.HOLD:
        return None

    # ── Calculate entry, stop loss, take profit ───────────────────────────────
    entry_price = current_price
    if signal == Signal.BUY:
        stop_loss   = entry_price - (ATR_MULTIPLIER_SL * atr)
        take_profit = entry_price + (ATR_MULTIPLIER_TP * atr)
    else:  # SELL
        stop_loss   = entry_price + (ATR_MULTIPLIER_SL * atr)
        take_profit = entry_price - (ATR_MULTIPLIER_TP * atr)

    rationale = f"{STRATEGY_NAME}: " + " | ".join(rationale_parts)
    logger.info(
        "Signal generated: %s %s confidence=%.2f entry=%.4f sl=%.4f tp=%.4f",
        signal.value, symbol, confidence, entry_price, stop_loss, take_profit,
    )

    return TradeSignal(
        symbol=symbol,
        asset_class=asset_class,
        signal=signal,
        confidence=confidence,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        rationale=rationale,
        strategy=STRATEGY_NAME,
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
