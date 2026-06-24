# trade-workforce

AI-powered trading crew running on Mac Mini #2 (M4 Pro, 24GB).

## What it does
Autonomous agents that analyse markets, generate trading signals,
enforce risk rules, and execute trades via Alpaca (stocks/ETFs)
and CCXT (crypto). Starts in paper trading mode — goes live only
after hitting all performance gates.

## Safety first
- Hard-coded risk rules in Python — NOT LLM decisions
- Max position: 2% of portfolio (€5 on €250 starting capital)
- Daily loss cap: 5% (€12.50) — triggers circuit breaker
- PAPER_MODE=true by default — you must explicitly change this
- All trades require operator approval above confidence threshold
- Symbol whitelist — agents can only trade approved assets

## Quick start (Mac Mini #2)
```bash
git clone https://github.com/YOUR_USERNAME/trade-workforce
cd trade-workforce
bash infra/setup-mac2.sh
cp trading-crew/.env.example trading-crew/.env
# Fill in Alpaca paper keys + Telegram tokens
```

## Architecture
```
You (Telegram) → bot/listener.py → Redis queue
                                       ↓
                              worker/trade_worker.py
                                       ↓
            Market Analysis → Strategy → Risk Guard → Execution
                                       ↓
                              Telegram alerts to you
```

## Go/no-go criteria for live trading
After 6 weeks paper trading ALL must be met:
- Sharpe ratio > 1.0
- Max drawdown < 8%
- Win rate > 52%
- > 50 trades executed

## Structure
```
trade-workforce/
  infra/               ← bootstrap scripts
  trading-crew/
    agents/            ← market analysis, strategy, risk, execution, monitor
    strategies/        ← RSI/MACD, sentiment, backtester
    risk/              ← hard Python rules — not LLM
    execution/         ← Alpaca + CCXT clients
    monitor/           ← Telegram alerts, daily report, Grafana metrics
    modelfiles/        ← Ollama Modelfiles for trading models
    state/             ← trade log, portfolio state in Postgres
    models/            ← Pydantic models for all data structures
  bot/                 ← Telegram listener (same pattern as dev-workforce)
  worker/              ← always-on trade worker
  services/            ← launchd plists
```
