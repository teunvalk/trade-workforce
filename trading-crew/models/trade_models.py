"""
models/trade_models.py — Pydantic models for all trading data.

Every piece of data between agents is typed and validated.
Nothing free-form passes between the trading pipeline stages.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


# ── Enumerations ──────────────────────────────────────────────────────────────

class Signal(str, Enum):
    BUY  = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class AssetClass(str, Enum):
    STOCK  = "stock"
    CRYPTO = "crypto"
    ETF    = "etf"


class OrderSide(str, Enum):
    BUY  = "buy"
    SELL = "sell"


class OrderStatus(str, Enum):
    PENDING   = "PENDING"
    APPROVED  = "APPROVED"   # passed risk gate
    REJECTED  = "REJECTED"   # blocked by risk gate
    SUBMITTED = "SUBMITTED"  # sent to broker
    FILLED    = "FILLED"
    CANCELLED = "CANCELLED"
    FAILED    = "FAILED"


class WorkerStatus(str, Enum):
    IDLE      = "IDLE"
    ANALYSING = "ANALYSING"
    PAUSED    = "PAUSED"      # circuit breaker triggered
    STOPPED   = "STOPPED"     # manual stop by operator


# ── Market data ───────────────────────────────────────────────────────────────

class OHLCV(BaseModel):
    """Single OHLCV candle."""
    timestamp: datetime
    open:   float
    high:   float
    low:    float
    close:  float
    volume: float


class MarketSnapshot(BaseModel):
    """Current market data for one symbol."""
    symbol:       str
    asset_class:  AssetClass
    price:        float
    change_pct:   float          # % change from previous close
    volume:       float
    bid:          float = 0.0
    ask:          float = 0.0
    fetched_at:   datetime = Field(default_factory=datetime.utcnow)

    @property
    def spread_pct(self) -> float:
        if self.bid <= 0:
            return 0.0
        return ((self.ask - self.bid) / self.bid) * 100


class TechnicalIndicators(BaseModel):
    """Computed indicators for one symbol."""
    symbol:       str
    rsi_14:       float | None = None
    macd:         float | None = None
    macd_signal:  float | None = None
    macd_hist:    float | None = None
    sma_20:       float | None = None
    sma_50:       float | None = None
    ema_12:       float | None = None
    ema_26:       float | None = None
    bb_upper:     float | None = None   # Bollinger band upper
    bb_lower:     float | None = None   # Bollinger band lower
    atr_14:       float | None = None   # Average True Range
    volume_sma_20: float | None = None
    computed_at:  datetime = Field(default_factory=datetime.utcnow)

    @property
    def rsi_oversold(self) -> bool:
        return self.rsi_14 is not None and self.rsi_14 < 30

    @property
    def rsi_overbought(self) -> bool:
        return self.rsi_14 is not None and self.rsi_14 > 70

    @property
    def macd_bullish_cross(self) -> bool:
        return (
            self.macd is not None
            and self.macd_signal is not None
            and self.macd > self.macd_signal
        )


# ── Signal generation ─────────────────────────────────────────────────────────

class TradeSignal(BaseModel):
    """Output of the strategy agent — one signal per symbol."""
    signal_id:    str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    symbol:       str
    asset_class:  AssetClass
    signal:       Signal
    confidence:   float = Field(ge=0.0, le=1.0)
    entry_price:  float
    stop_loss:    float
    take_profit:  float
    rationale:    str
    strategy:     str     # which strategy generated this
    timeframe:    str = "1h"
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at:   datetime | None = None

    @field_validator("stop_loss")
    @classmethod
    def stop_loss_below_entry_for_buy(cls, v: float, info: Any) -> float:
        # Basic sanity check — stop loss should make sense
        if hasattr(info, 'data') and info.data.get("signal") == Signal.BUY:
            if v >= info.data.get("entry_price", float("inf")):
                raise ValueError("Stop loss must be below entry price for BUY signals")
        return v

    @property
    def risk_reward_ratio(self) -> float:
        risk   = abs(self.entry_price - self.stop_loss)
        reward = abs(self.take_profit - self.entry_price)
        return reward / risk if risk > 0 else 0.0


# ── Risk management ───────────────────────────────────────────────────────────

class RiskDecision(BaseModel):
    """Output of the risk guard — approves or rejects a signal."""
    signal_id:      str
    approved:       bool
    rejection_reason: str = ""
    position_size:  float = 0.0   # in base currency (€/$ amount)
    quantity:       float = 0.0   # number of shares/coins
    max_loss:       float = 0.0   # maximum loss if stop hit
    risk_pct:       float = 0.0   # % of portfolio at risk
    decided_at:     datetime = Field(default_factory=datetime.utcnow)


class PortfolioState(BaseModel):
    """Current portfolio snapshot from broker."""
    equity:          float
    cash:            float
    buying_power:    float
    daily_pnl:       float = 0.0
    daily_pnl_pct:   float = 0.0
    open_positions:  int   = 0
    total_pnl:       float = 0.0
    fetched_at:      datetime = Field(default_factory=datetime.utcnow)

    @property
    def daily_loss_hit(self) -> bool:
        from trading_crew.risk.risk_rules import MAX_DAILY_LOSS_PCT
        return self.daily_pnl_pct < -MAX_DAILY_LOSS_PCT


# ── Order execution ───────────────────────────────────────────────────────────

class Order(BaseModel):
    """An order to be submitted to the broker."""
    order_id:    str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    signal_id:   str
    symbol:      str
    asset_class: AssetClass
    side:        OrderSide
    quantity:    float
    order_type:  str = "market"
    limit_price: float | None = None
    stop_price:  float | None = None   # stop loss attached
    status:      OrderStatus = OrderStatus.PENDING
    broker_id:   str = ""             # filled by broker on submission
    filled_price: float | None = None
    filled_at:   datetime | None = None
    created_at:  datetime = Field(default_factory=datetime.utcnow)


# ── Performance tracking ──────────────────────────────────────────────────────

class TradeRecord(BaseModel):
    """Completed trade — both entry and exit."""
    trade_id:     str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    symbol:       str
    asset_class:  AssetClass
    side:         OrderSide
    entry_price:  float
    exit_price:   float | None = None
    quantity:     float
    pnl:          float = 0.0
    pnl_pct:      float = 0.0
    strategy:     str = ""
    entry_at:     datetime = Field(default_factory=datetime.utcnow)
    exit_at:      datetime | None = None
    signal_id:    str = ""

    @property
    def is_closed(self) -> bool:
        return self.exit_price is not None

    @property
    def is_winner(self) -> bool:
        return self.pnl > 0


class PerformanceMetrics(BaseModel):
    """Calculated over the paper/live trading period."""
    total_trades:    int = 0
    winning_trades:  int = 0
    losing_trades:   int = 0
    win_rate:        float = 0.0
    total_pnl:       float = 0.0
    total_pnl_pct:   float = 0.0
    max_drawdown_pct: float = 0.0
    sharpe_ratio:    float = 0.0
    avg_win:         float = 0.0
    avg_loss:        float = 0.0
    profit_factor:   float = 0.0
    calculated_at:   datetime = Field(default_factory=datetime.utcnow)

    @property
    def passes_go_live_gate(self) -> bool:
        """All criteria must pass before going live."""
        return (
            self.sharpe_ratio > 1.0
            and self.max_drawdown_pct < 8.0
            and self.win_rate > 52.0
            and self.total_trades >= 50
        )

    def gate_status(self) -> dict[str, bool]:
        return {
            "sharpe_ratio > 1.0":    self.sharpe_ratio > 1.0,
            "max_drawdown < 8%":     self.max_drawdown_pct < 8.0,
            "win_rate > 52%":        self.win_rate > 52.0,
            "trades >= 50":          self.total_trades >= 50,
        }
