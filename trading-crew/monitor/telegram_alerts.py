"""
monitor/telegram_alerts.py — Telegram notifications for the trading crew.

Sends trade alerts, daily reports, circuit breaker warnings,
and go/no-go gate status to the operator.
"""
from __future__ import annotations

import logging
import os

import requests
from dotenv import load_dotenv

from trading_crew.models.trade_models import (
    Order, PerformanceMetrics, RiskDecision,
    TradeSignal, PortfolioState
)

load_dotenv()
logger = logging.getLogger(__name__)

TOKEN   = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
BASE    = f"https://api.telegram.org/bot{TOKEN}"


def _send(text: str, parse_mode: str = "Markdown") -> bool:
    if not TOKEN or not CHAT_ID:
        logger.warning("Telegram not configured")
        return False
    try:
        r = requests.post(
            f"{BASE}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text[:4096], "parse_mode": parse_mode},
            timeout=10,
        )
        return r.json().get("ok", False)
    except Exception as e:
        logger.error("Telegram send failed: %s", e)
        return False


# ── Signal alerts ─────────────────────────────────────────────────────────────

def alert_signal_generated(signal: TradeSignal) -> None:
    icon = "📈" if signal.signal.value == "BUY" else "📉"
    _send(
        f"{icon} *Signal: {signal.signal.value}* `{signal.symbol}`\n\n"
        f"Confidence: {signal.confidence:.0%}\n"
        f"Entry: `{signal.entry_price:.4f}`\n"
        f"Stop loss: `{signal.stop_loss:.4f}`\n"
        f"Take profit: `{signal.take_profit:.4f}`\n"
        f"R/R ratio: `{signal.risk_reward_ratio:.2f}`\n\n"
        f"_{signal.rationale}_"
    )


def alert_approval_required(signal: TradeSignal, risk: RiskDecision) -> None:
    """High-confidence signal — ask operator to approve."""
    icon = "📈" if signal.signal.value == "BUY" else "📉"
    _send(
        f"👋 *Approval required*\n\n"
        f"{icon} {signal.signal.value} `{signal.symbol}`\n"
        f"Confidence: {signal.confidence:.0%} (above auto-execute threshold)\n"
        f"Position size: €{risk.position_size:.2f}\n"
        f"Max loss: €{risk.max_loss:.2f}\n\n"
        f"_{signal.rationale}_\n\n"
        f"Reply `approve {signal.signal_id}` to execute, or ignore to skip."
    )


def alert_order_filled(order: Order, signal: TradeSignal) -> None:
    icon = "✅" if order.side.value == "buy" else "🔴"
    price = order.filled_price or signal.entry_price
    _send(
        f"{icon} *Order filled*\n\n"
        f"{order.side.value.upper()} `{order.symbol}`\n"
        f"Qty: `{order.quantity:.4f}`\n"
        f"Price: `{price:.4f}`\n"
        f"Value: €{order.quantity * price:.2f}"
    )


def alert_order_rejected(signal: TradeSignal, reason: str) -> None:
    _send(
        f"🚫 *Trade rejected*\n\n"
        f"`{signal.symbol}` — {signal.signal.value}\n"
        f"Reason: {reason}"
    )


# ── Portfolio alerts ──────────────────────────────────────────────────────────

def alert_circuit_breaker(reason: str) -> None:
    _send(
        f"🚨 *CIRCUIT BREAKER*\n\n"
        f"Trading halted for today.\n"
        f"Reason: {reason}\n\n"
        f"Auto-resets at market open tomorrow.\n"
        f"Reply `/reset` to resume early."
    )


def alert_daily_report(
    portfolio: PortfolioState,
    metrics: PerformanceMetrics,
    trades_today: int,
) -> None:
    gate_lines = []
    for criterion, passed in metrics.gate_status().items():
        icon = "✅" if passed else "❌"
        gate_lines.append(f"  {icon} {criterion}")

    pnl_icon = "📈" if portfolio.daily_pnl >= 0 else "📉"
    _send(
        f"📊 *Daily Trading Report*\n\n"
        f"{pnl_icon} Daily PnL: €{portfolio.daily_pnl:+.2f} ({portfolio.daily_pnl_pct:+.2f}%)\n"
        f"Portfolio: €{portfolio.equity:.2f}\n"
        f"Open positions: {portfolio.open_positions}\n"
        f"Trades today: {trades_today}\n\n"
        f"*Overall performance:*\n"
        f"  Win rate: {metrics.win_rate:.1f}% ({metrics.total_trades} trades)\n"
        f"  Sharpe: {metrics.sharpe_ratio:.2f}\n"
        f"  Max DD: {metrics.max_drawdown_pct:.1f}%\n\n"
        f"*Go/no-go gate:*\n" + "\n".join(gate_lines) + "\n\n"
        + ("✅ *READY FOR LIVE TRADING*" if metrics.passes_go_live_gate else "⏳ _Still in paper phase_")
    )


def alert_go_live_ready(metrics: PerformanceMetrics) -> None:
    _send(
        f"🎉 *ALL GO/NO-GO CRITERIA MET*\n\n"
        f"Sharpe: {metrics.sharpe_ratio:.2f} ✅\n"
        f"Max drawdown: {metrics.max_drawdown_pct:.1f}% ✅\n"
        f"Win rate: {metrics.win_rate:.1f}% ✅\n"
        f"Trades: {metrics.total_trades} ✅\n\n"
        f"The system is ready for live trading.\n\n"
        f"To go live:\n"
        f"1. Fund your Alpaca live account with €250\n"
        f"2. Generate live API keys\n"
        f"3. Update .env: ALPACA_PAPER=false, PAPER_MODE=false\n"
        f"4. Restart the trade worker\n\n"
        f"⚠️ _Only you can make this decision. Take your time._"
    )
