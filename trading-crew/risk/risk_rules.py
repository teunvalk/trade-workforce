"""
risk/risk_rules.py — Hard risk rules enforced in Python code.

These are NOT LLM decisions. Every rule here is deterministic,
tested, and runs before any order reaches the broker.
Changing these requires a code commit — not a prompt change.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from trading_crew.models.trade_models import (
    AssetClass,
    Order,
    PortfolioState,
    RiskDecision,
    Signal,
    TradeSignal,
)

logger = logging.getLogger(__name__)

# ── Risk constants — edit carefully ──────────────────────────────────────────
MAX_POSITION_PCT    = 0.02    # 2% of portfolio per trade (€5 on €250)
MAX_DAILY_LOSS_PCT  = 0.05    # 5% daily drawdown triggers circuit breaker
MAX_OPEN_POSITIONS  = 5       # never hold more than 5 positions
MIN_CONFIDENCE      = 0.65    # minimum signal confidence to trade
MIN_RISK_REWARD     = 1.5     # minimum risk/reward ratio
MAX_SPREAD_PCT      = 0.5     # skip if bid/ask spread > 0.5%
OPERATOR_APPROVAL_THRESHOLD = 0.80  # signals above this ask operator approval

# ── Allowed symbols ───────────────────────────────────────────────────────────
STOCK_WHITELIST = {
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN",
    "SPY", "QQQ", "VTI",                      # ETFs
}

CRYPTO_WHITELIST = {
    "BTC/USDT", "ETH/USDT",
}

ALL_SYMBOLS = STOCK_WHITELIST | CRYPTO_WHITELIST


@dataclass
class RejectionReason:
    code: str
    message: str


def _reject(code: str, message: str, signal_id: str) -> RiskDecision:
    logger.warning("RISK REJECTION [%s] signal=%s: %s", code, signal_id, message)
    return RiskDecision(
        signal_id=signal_id,
        approved=False,
        rejection_reason=f"[{code}] {message}",
    )


def evaluate_signal(
    signal: TradeSignal,
    portfolio: PortfolioState,
    current_open_positions: int,
    recent_trades_same_symbol: int = 0,
) -> RiskDecision:
    """
    Run all risk checks against a trade signal.
    Returns RiskDecision with approved=True only if ALL checks pass.

    Args:
        signal: The trade signal to evaluate
        portfolio: Current portfolio state from broker
        current_open_positions: Number of currently open positions
        recent_trades_same_symbol: Trades on this symbol in last 5 minutes

    Returns:
        RiskDecision — approved or rejected with reason
    """
    sid = signal.signal_id

    # 1. HOLD signals are never executed
    if signal.signal == Signal.HOLD:
        return _reject("HOLD", "HOLD signals are not executed", sid)

    # 2. Symbol whitelist
    if signal.symbol not in ALL_SYMBOLS:
        return _reject(
            "WHITELIST",
            f"{signal.symbol} is not in the approved symbol whitelist",
            sid,
        )

    # 3. Daily loss cap — circuit breaker
    if portfolio.daily_pnl_pct < -MAX_DAILY_LOSS_PCT:
        return _reject(
            "DAILY_LOSS_CAP",
            f"Daily loss cap hit: {portfolio.daily_pnl_pct:.2f}% "
            f"(limit: -{MAX_DAILY_LOSS_PCT * 100:.0f}%)",
            sid,
        )

    # 4. Too many open positions
    if current_open_positions >= MAX_OPEN_POSITIONS:
        return _reject(
            "MAX_POSITIONS",
            f"Already at max open positions ({MAX_OPEN_POSITIONS})",
            sid,
        )

    # 5. Confidence threshold
    if signal.confidence < MIN_CONFIDENCE:
        return _reject(
            "LOW_CONFIDENCE",
            f"Signal confidence {signal.confidence:.2f} < minimum {MIN_CONFIDENCE}",
            sid,
        )

    # 6. Risk/reward ratio
    if signal.risk_reward_ratio < MIN_RISK_REWARD:
        return _reject(
            "RISK_REWARD",
            f"Risk/reward {signal.risk_reward_ratio:.2f} < minimum {MIN_RISK_REWARD}",
            sid,
        )

    # 7. Cooldown — prevent rapid trading same symbol
    if recent_trades_same_symbol > 0:
        return _reject(
            "COOLDOWN",
            f"Cooldown active for {signal.symbol} — {recent_trades_same_symbol} recent trade(s)",
            sid,
        )

    # 8. Position sizing — 2% rule
    position_value = portfolio.equity * MAX_POSITION_PCT
    if position_value > portfolio.cash:
        return _reject(
            "INSUFFICIENT_CASH",
            f"Insufficient cash: need €{position_value:.2f}, have €{portfolio.cash:.2f}",
            sid,
        )

    # Calculate quantity
    if signal.entry_price <= 0:
        return _reject("INVALID_PRICE", "Entry price must be positive", sid)

    quantity = position_value / signal.entry_price
    max_loss = abs(signal.entry_price - signal.stop_loss) * quantity
    risk_pct = (max_loss / portfolio.equity) * 100

    logger.info(
        "RISK APPROVED signal=%s symbol=%s qty=%.4f "
        "value=€%.2f max_loss=€%.2f risk=%.2f%% rr=%.2f",
        sid, signal.symbol, quantity, position_value,
        max_loss, risk_pct, signal.risk_reward_ratio,
    )

    return RiskDecision(
        signal_id=sid,
        approved=True,
        position_size=position_value,
        quantity=quantity,
        max_loss=max_loss,
        risk_pct=risk_pct,
    )


def requires_operator_approval(signal: TradeSignal) -> bool:
    """
    Returns True if this signal should be sent to Telegram for
    operator approval before execution.
    High-confidence signals above the threshold are auto-executed.
    """
    return signal.confidence >= OPERATOR_APPROVAL_THRESHOLD
