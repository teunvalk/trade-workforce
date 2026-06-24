#!/bin/bash
# =============================================================================
# setup-mac2.sh — Bootstrap Mac Mini #2 for trade-workforce
# Run once after cloning: bash infra/setup-mac2.sh
# =============================================================================
set -e

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
log()  { echo -e "${GREEN}[setup]${NC} $1"; }
warn() { echo -e "${YELLOW}[warn]${NC}  $1"; }
fail() { echo -e "${RED}[error]${NC} $1"; exit 1; }

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
USERNAME=$(whoami)
PYTHON="/opt/homebrew/opt/python@3.12/bin/python3"
PIP="/opt/homebrew/opt/python@3.12/bin/pip3"

log "Bootstrapping Mac Mini #2 — trade-workforce"
log "Repo: $REPO_ROOT  User: $USERNAME"

# 1. Xcode CLI tools
xcode-select -p &>/dev/null || xcode-select --install

# 2. Homebrew
if ! command -v brew &>/dev/null; then
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zshrc
  eval "$(/opt/homebrew/bin/brew shellenv)"
else
  brew update --quiet
fi

# 3. Python 3.12
brew install python@3.12 --quiet
grep -q "python@3.12" ~/.zshrc || echo 'export PATH="/opt/homebrew/opt/python@3.12/bin:$PATH"' >> ~/.zshrc
export PATH="/opt/homebrew/opt/python@3.12/bin:$PATH"
$PYTHON --version | grep -q "3.12" || fail "Python 3.12 install failed"
log "Python: $($PYTHON --version)"

# 4. uv
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.zshrc 2>/dev/null || true

# 5. Ollama
brew install ollama --quiet 2>/dev/null || brew upgrade ollama --quiet 2>/dev/null || true
brew services start ollama; sleep 3
launchctl setenv OLLAMA_HOST "0.0.0.0"
launchctl setenv OLLAMA_KEEP_ALIVE "-1"
launchctl setenv OLLAMA_NUM_PARALLEL "2"
brew services restart ollama; sleep 5
curl -s http://localhost:11434 | grep -q "Ollama" || fail "Ollama not responding"
log "Ollama: $(ollama --version)"

# 6. Trading models
log "Pulling trading model (gemma4 9.6GB)..."
ollama pull gemma4
log "Creating trading analyst Modelfile..."
ollama create trading-analyst -f "$REPO_ROOT/trading-crew/modelfiles/trading_analyst.Modelfile"
log "Models:"; ollama list

# 7. Redis
brew install redis --quiet
brew services start redis; sleep 2
redis-cli ping | grep -q "PONG" || fail "Redis not responding"
log "Redis OK"

# 8. PostgreSQL 16
brew install postgresql@16 --quiet
grep -q "postgresql@16" ~/.zshrc || echo 'export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"' >> ~/.zshrc
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"
brew services start postgresql@16; sleep 5
psql postgres -c "CREATE DATABASE ai_workforce;" 2>/dev/null || true
psql postgres -c "CREATE USER crew WITH PASSWORD 'crewpass';" 2>/dev/null || true
psql postgres -c "GRANT ALL PRIVILEGES ON DATABASE ai_workforce TO crew;" 2>/dev/null || true
log "PostgreSQL OK"

# 9. Python packages
log "Installing Python packages..."
$PIP install --upgrade pip --quiet
$PIP install \
  alpaca-py ccxt vectorbt \
  pandas numpy psycopg2-binary redis \
  python-dotenv requests \
  "python-telegram-bot>=21.0" \
  pydantic pytest pytest-asyncio \
  --quiet
log "Packages installed"

# 10. Directories
mkdir -p "$REPO_ROOT/trading-crew/backtest_results"
mkdir -p "$REPO_ROOT/logs"

# 11. launchd services
log "Installing launchd services..."
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
mkdir -p "$LAUNCH_AGENTS"

for SERVICE in bot worker; do
  SRC="$REPO_ROOT/services/com.tradeworkforce.$SERVICE.plist"
  DST="$LAUNCH_AGENTS/com.tradeworkforce.$SERVICE.plist"
  sed "s|REPLACE_USERNAME|$USERNAME|g" "$SRC" > "$DST"
  sed -i '' "s|/opt/homebrew/opt/python@3.12/bin/python3|$PYTHON|g" "$DST"
  launchctl unload "$DST" 2>/dev/null || true
  launchctl load "$DST"
  log "Service loaded: com.tradeworkforce.$SERVICE"
done

# 12. .env
[ ! -f "$REPO_ROOT/trading-crew/.env" ] && cp "$REPO_ROOT/trading-crew/.env.example" "$REPO_ROOT/trading-crew/.env"

log ""
log "========================================================"
log "  Bootstrap complete!"
log "========================================================"
warn ""
warn "REQUIRED before services will work:"
warn "  nano $REPO_ROOT/trading-crew/.env"
warn "  → ALPACA_API_KEY, ALPACA_SECRET_KEY (paper keys from app.alpaca.markets)"
warn "  → TELEGRAM_TOKEN, TELEGRAM_CHAT_ID"
warn "  → KRAKEN_API_KEY, KRAKEN_SECRET (optional — needed for crypto)"
warn ""
warn "Reload services after filling .env:"
warn "  launchctl unload ~/Library/LaunchAgents/com.tradeworkforce.bot.plist && launchctl load ~/Library/LaunchAgents/com.tradeworkforce.bot.plist"
warn "  launchctl unload ~/Library/LaunchAgents/com.tradeworkforce.worker.plist && launchctl load ~/Library/LaunchAgents/com.tradeworkforce.worker.plist"
warn ""
warn "Run backtests before enabling live trading:"
warn "  cd $REPO_ROOT/trading-crew"
warn "  python3 -c \"from strategies.backtester import run_all_backtests; run_all_backtests()\""
warn ""
warn "Check logs:"
warn "  tail -f $REPO_ROOT/logs/worker.log"
warn ""
warn "PAPER_MODE=true is the default. NEVER change this until"
warn "all go/no-go criteria are met (6 weeks, Sharpe>1.0, DD<8%, WR>52%)."
