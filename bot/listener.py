"""
bot/listener.py — Telegram bot for trade-workforce.
Same pattern as dev-workforce bot — only responds to your chat_id.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import os
import redis
import requests
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

load_dotenv()

import logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = int(os.environ["TELEGRAM_CHAT_ID"])
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
STOP_FLAG = "trade_workforce:stop_flag"
APPROVAL_PREFIX = "trade_workforce:approval:"


def _authorized(update: Update) -> bool:
    return update.effective_chat and update.effective_chat.id == CHAT_ID


def _redis():
    return redis.from_url(REDIS_URL, decode_responses=True)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    from trading_crew.state.trade_state import calculate_performance, get_recent_trades
    metrics = calculate_performance()
    recent  = get_recent_trades(5)
    lines   = [f"*Trade Workforce Status*\n",
               f"Win rate: {metrics.win_rate:.1f}%",
               f"Sharpe:   {metrics.sharpe_ratio:.2f}",
               f"Max DD:   {metrics.max_drawdown_pct:.1f}%",
               f"Trades:   {metrics.total_trades}\n",
               "*Recent trades:*"]
    for t in recent:
        pnl = float(t.get("pnl") or 0)
        icon = "✅" if pnl >= 0 else "❌"
        lines.append(f"{icon} {t['symbol']} €{pnl:+.2f}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    _redis().set(STOP_FLAG, "1", ex=86400)
    await update.message.reply_text("⏸ Trading paused. Reply /resume to continue.")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    _redis().delete(STOP_FLAG)
    from trading_crew.risk.circuit_breaker import reset
    reset()
    await update.message.reply_text("▶️ Trading resumed.")


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    from trading_crew.risk.circuit_breaker import reset
    reset()
    await update.message.reply_text("🔄 Circuit breaker reset. Trading resumed.")


async def cmd_backtest(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    await update.message.reply_text("🔄 Running backtests... this may take a few minutes.")
    try:
        from trading_crew.strategies.backtester import run_all_backtests
        results = run_all_backtests()
        lines = ["*Backtest Results*\n"]
        for symbol, m in results.items():
            gate = "✅" if m.passes_go_live_gate else "❌"
            lines.append(f"{gate} {symbol}: Sharpe={m.sharpe_ratio:.2f} DD={m.max_drawdown_pct:.1f}% WR={m.win_rate:.1f}%")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
    except Exception as e:
        await update.message.reply_text(f"❌ Backtest failed: {e}")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    await update.message.reply_text(
        "*Trade Workforce Commands*\n\n"
        "*/status* — portfolio + performance\n"
        "*/stop* — pause trading\n"
        "*/resume* — resume trading\n"
        "*/reset* — reset circuit breaker\n"
        "*/backtest* — run strategy backtests\n"
        "*/help* — this message\n\n"
        "*Replies*\n"
        "`approve <signal_id>` — approve a high-confidence trade\n"
        "Anything else — ignored",
        parse_mode="Markdown"
    )


async def handle_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update): return
    text = update.message.text.strip().lower()
    if text.startswith("approve "):
        signal_id = text.split(" ", 1)[1].strip()
        _redis().set(f"{APPROVAL_PREFIX}{signal_id}", "approve", ex=600)
        await update.message.reply_text(f"✅ Trade `{signal_id}` approved.", parse_mode="Markdown")


async def post_init(application):
    from trading_crew.state.trade_state import init_db
    init_db()
    await application.bot.send_message(
        chat_id=CHAT_ID,
        text="📈 *Trade Workforce online*\nPaper trading active. Send /help for commands.",
        parse_mode="Markdown"
    )


def main():
    Path(__file__).parent.parent.joinpath("logs").mkdir(exist_ok=True)
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("status",   cmd_status))
    app.add_handler(CommandHandler("stop",     cmd_stop))
    app.add_handler(CommandHandler("resume",   cmd_resume))
    app.add_handler(CommandHandler("reset",    cmd_reset))
    app.add_handler(CommandHandler("backtest", cmd_backtest))
    app.add_handler(CommandHandler("help",     cmd_help))
    app.add_handler(CommandHandler("start",    cmd_help))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reply))
    logger.info("Trade bot polling — authorized: %d", CHAT_ID)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
