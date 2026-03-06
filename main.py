"""
ACTF Trading Bot — Main entry point.

Runs the 6-layer multi-confluence strategy on the top-10 USDT perpetuals every
1h candle close.  Starts a local Flask dashboard on port 5000.

Usage:
    python main.py           # uses BYBIT_TESTNET setting from .env (default: true)

Go-live checklist (set BYBIT_TESTNET=false in .env only after):
    - All tests pass
    - Backtest passes all 6 gates
    - 24 h testnet run with no errors
    - At least 1 paper trade logged to Excel correctly
    - Telegram alerts received
    - Dashboard equity curve and stats visible
"""

import logging
import os
import threading
import time
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger("actf.bot")

from src.data.fetcher import PAIRS  # noqa: E402 (after load_dotenv)
from src.strategy.trend_filter import compute_trend
from src.strategy.entry_signal import compute_entry_signals
from src.strategy.risk_manager import build_trade_setup
from src.exchange.bybit_client import BybitClient
from src.portfolio.excel_logger import ExcelLogger
from src.notifications import telegram
from src.dashboard.app import create_app, update_state

# ---------------------------------------------------------------------------
# Module-level singletons
# ---------------------------------------------------------------------------
client = BybitClient()
excel_logger = ExcelLogger()

# open_trades[symbol] = {
#   "direction", "entry_price", "stop_loss", "tp1", "tp2",
#   "position_size_usdt", "leverage", "qty", "trade_id"
# }
open_trades: dict = {}

daily_stats: dict = {
    "pnl": 0.0,
    "wins": 0,
    "losses": 0,
    "date": None,
}

MAX_OPEN_TRADES = 3
CIRCUIT_BREAKER_PCT = 0.03  # 3 % daily loss limit

STOP_COOLDOWN_HOURS = 12           # hours before re-entering after a stop loss
STATE_PATH = Path(__file__).parent / "data" / "state.json"

# avoid_until[symbol] = datetime (UTC) — no new entries before this time
avoid_until: dict = {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reset_daily() -> None:
    """Roll over daily stats at UTC midnight and send EOD Telegram summary."""
    today = datetime.now(timezone.utc).date()
    if daily_stats["date"] != today:
        if daily_stats["date"] is not None:
            bal = client.get_usdt_balance() or 0.0
            telegram.send_daily_summary(
                bal,
                daily_stats["pnl"],
                daily_stats["wins"],
                daily_stats["losses"],
            )
            logger.info(
                "Daily rollover: pnl=%.2f wins=%d losses=%d",
                daily_stats["pnl"],
                daily_stats["wins"],
                daily_stats["losses"],
            )
        daily_stats.update(pnl=0.0, wins=0, losses=0, date=today)


def _push_dashboard_state(balance: float) -> None:
    """Push live metrics to the Flask dashboard state."""
    update_state("balance", balance)
    update_state("daily_pnl", daily_stats["pnl"])
    update_state("open_positions", [
        {"symbol": sym, **info} for sym, info in open_trades.items()
    ])


def _wait_next_1h() -> None:
    """Sleep until 2 seconds after the next 1-hour candle close."""
    now = datetime.now(timezone.utc)
    seconds_into_hour = now.minute * 60 + now.second
    wait = max(0, 3600 - seconds_into_hour + 2)
    logger.info("Sleeping %.0f s until next 1h candle close…", wait)
    time.sleep(wait)


def _save_state() -> None:
    """
    Atomically persist open_trades and avoid_until to STATE_PATH.

    Uses a temp file + os.replace() so a crash mid-write never leaves a
    corrupt JSON file on disk.
    """
    payload = {
        "open_trades": open_trades,
        "avoid_until": {
            sym: ts.isoformat()
            for sym, ts in avoid_until.items()
        },
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str))
    os.replace(tmp, STATE_PATH)
    logger.debug("State saved: %d trades, %d cooldowns", len(open_trades), len(avoid_until))


def _load_state() -> None:
    """
    Load open_trades and avoid_until from STATE_PATH on startup.

    If the file is missing or malformed, starts fresh with empty dicts.
    """
    if not STATE_PATH.exists():
        logger.info("No state file at %s — starting fresh", STATE_PATH)
        return
    try:
        data = json.loads(STATE_PATH.read_text())
        open_trades.update(data.get("open_trades", {}))
        for sym, ts_str in data.get("avoid_until", {}).items():
            avoid_until[sym] = datetime.fromisoformat(ts_str)
        logger.info(
            "State loaded: %d open trades, %d cooldowns",
            len(open_trades), len(avoid_until),
        )
    except Exception as exc:
        logger.warning("Failed to load state file (%s) — starting fresh: %s", STATE_PATH, exc)



def _reconcile_on_startup() -> None:
    """
    Cross-check state.json against live Bybit positions immediately on startup.

    - Tracked trade absent from exchange → closed while offline; remove + notify.
    - Exchange position absent from tracking → manual trade; warn only, do NOT add.
    """
    live_positions = {
        p["symbol"]: p
        for p in (client.get_open_positions() or [])
    }

    for symbol in list(open_trades.keys()):
        if symbol not in live_positions:
            logger.warning(
                "RECONCILE: %s in state but not on exchange — "
                "closed while bot was offline; removing from tracking.",
                symbol,
            )
            trade = open_trades[symbol]
            bal = client.get_usdt_balance() or 0.0
            telegram.send_trade_close(
                symbol, trade["direction"], trade["entry_price"],
                exit_price=0.0, pnl=0.0, balance=bal, reason="closed_offline",
            )
            del open_trades[symbol]

    for symbol in live_positions:
        if symbol not in open_trades:
            logger.warning(
                "RECONCILE: %s on exchange but not in state — "
                "possible manual trade; not adding to bot tracking.",
                symbol,
            )

    _save_state()
    logger.info("Reconciliation complete — tracking %d positions", len(open_trades))



def manage_open_trades() -> None:
    """
    Process exits for all currently tracked open trades.

    Called at the START of each cycle (before new entries) to mirror the
    backtest engine's exit-before-entry loop.

    Exit priority:
      1. Exchange-native close (SL or TP2 triggered by Bybit)
      2. TP1 partial close     (programmatic: 50% at 2R, move SL to BE)
      3. Trend exit            (4h macro trend no longer aligned)
    """
    if not open_trades:
        return

    live_positions = {
        p["symbol"]: p
        for p in (client.get_open_positions() or [])
    }

    for symbol, trade in list(open_trades.items()):
        direction = trade["direction"]

        # ── 1. Exchange-native close (SL or TP2 hit on Bybit) ──────────
        if symbol not in live_positions:
            closed     = client.fetch_closed_pnl(symbol) or {}
            exit_price = closed.get("exit_price",   0.0)
            pnl        = closed.get("realized_pnl", 0.0)
            tp1_hit    = trade.get("tp1_hit", False)

            if tp1_hit:
                reason = "tp2" if pnl > 0.01 else "tp1_then_stop"
            else:
                reason = "tp2" if pnl > 0.01 else "stop"

            bal = client.get_usdt_balance() or 0.0
            qty = trade["qty"] if not tp1_hit else round(trade["qty"] / 2, 6)
            excel_logger.log_trade_close(
                trade["trade_id"], symbol, reason.upper(),
                qty, exit_price, pnl, bal, notes="exchange_native",
            )
            telegram.send_trade_close(
                symbol, direction, trade["entry_price"], exit_price, pnl, bal, reason,
            )

            daily_stats["pnl"] += pnl
            if pnl > 0:
                daily_stats["wins"] += 1
            else:
                daily_stats["losses"] += 1
                if not tp1_hit:   # only full stops get a cooldown
                    avoid_until[symbol] = (
                        datetime.now(timezone.utc) + timedelta(hours=STOP_COOLDOWN_HOURS)
                    )
                    logger.info("12h stop cooldown set for %s", symbol)

            del open_trades[symbol]
            _save_state()
            logger.info("Exchange-closed %s: reason=%s pnl=%.2f", symbol, reason, pnl)
            continue   # nothing more to do for this symbol

        # ── 2. TP1 partial close (50% at 2R, SL → breakeven) ───────────
        if not trade.get("tp1_hit", False):
            mark_price = float(live_positions[symbol].get("markPrice", 0) or 0)
            tp1_reached = (
                (direction == "long"  and mark_price >= trade["tp1"]) or
                (direction == "short" and mark_price <= trade["tp1"])
            )
            if tp1_reached:
                half_qty = round(trade["qty"] / 2, 6)
                close_order = client.close_half_position(symbol, direction, half_qty)
                tp1_fill    = float(
                    (close_order or {}).get("average", trade["tp1"])
                )
                client.modify_stop_loss(symbol, direction, trade["entry_price"])

                tp1_pnl = (
                    abs(tp1_fill - trade["entry_price"])
                    / trade["entry_price"]
                    * trade["position_size_usdt"]
                    * 0.5
                )
                bal = client.get_usdt_balance() or 0.0
                excel_logger.log_trade_close(
                    trade["trade_id"], symbol, "TP1",
                    half_qty, tp1_fill, tp1_pnl, bal, notes="partial_50pct",
                )
                telegram.send_trade_close(
                    symbol, direction, trade["entry_price"],
                    tp1_fill, tp1_pnl, bal, "tp1",
                )

                open_trades[symbol]["tp1_hit"]   = True
                open_trades[symbol]["be_active"] = True
                _save_state()
                logger.info("TP1 hit for %s @ %.4f — runner continues", symbol, tp1_fill)

        # ── 3. Trend exit (4h macro trend no longer aligned) ───────────
        try:
            df_4h = client.fetch_ohlcv_live(symbol, "4h", limit=100)
        except Exception as exc:
            logger.warning("Cannot fetch 4h for trend-exit check (%s): %s", symbol, exc)
            continue

        if df_4h is None:
            continue

        try:
            current_trend = compute_trend(df_4h).iloc[-1]
        except Exception as exc:
            logger.warning("compute_trend failed for %s: %s", symbol, exc)
            continue
        if current_trend == direction:
            continue   # still aligned — nothing to do

        remaining_qty = (
            round(trade["qty"] / 2, 6) if trade.get("tp1_hit") else trade["qty"]
        )
        client.close_position(symbol, direction, remaining_qty)

        mark_price = float(live_positions[symbol].get("markPrice", trade["entry_price"]))
        pct_move   = (mark_price - trade["entry_price"]) / trade["entry_price"]
        if direction == "short":
            pct_move = -pct_move
        size_factor = 0.5 if trade.get("tp1_hit") else 1.0
        pnl_est = pct_move * trade["position_size_usdt"] * size_factor

        bal = client.get_usdt_balance() or 0.0
        excel_logger.log_trade_close(
            trade["trade_id"], symbol, "TREND_EXIT",
            remaining_qty, mark_price, pnl_est, bal,
            notes=f"trend_flipped_to_{current_trend}",
        )
        telegram.send_trade_close(
            symbol, direction, trade["entry_price"],
            mark_price, pnl_est, bal, "trend_exit",
        )

        daily_stats["pnl"] += pnl_est
        if pnl_est > 0:
            daily_stats["wins"] += 1
        else:
            daily_stats["losses"] += 1

        del open_trades[symbol]
        _save_state()
        logger.info("Trend exit %s: new_trend=%s pnl_est=%.2f", symbol, current_trend, pnl_est)

# ---------------------------------------------------------------------------
# Core strategy loop
# ---------------------------------------------------------------------------

def run_strategy() -> None:
    """
    Scan all 10 pairs for new trade opportunities, then update dashboard state.
    Called once per 1h candle close.
    """
    _reset_daily()

    balance = client.get_usdt_balance()
    if not balance:
        logger.error("Could not fetch account balance — skipping this cycle")
        return

    # --- Circuit breaker ---------------------------------------------------
    if daily_stats["pnl"] <= -(balance * CIRCUIT_BREAKER_PCT):
        logger.warning(
            "Circuit breaker active: daily loss $%.2f (%.1f%% of balance)",
            abs(daily_stats["pnl"]),
            CIRCUIT_BREAKER_PCT * 100,
        )
        telegram.send_loss_limit(balance, abs(daily_stats["pnl"]))
        _push_dashboard_state(balance)
        return

    # --- Scan pairs -------------------------------------------------------
    for symbol in PAIRS:
        if len(open_trades) >= MAX_OPEN_TRADES:
            logger.debug("Max open trades (%d) reached — stopping scan", MAX_OPEN_TRADES)
            break
        if symbol in open_trades:
            continue

        # Respect 12h stop-loss cooldown
        now_utc = datetime.now(timezone.utc)
        if now_utc < avoid_until.get(symbol, datetime.min.replace(tzinfo=timezone.utc)):
            logger.debug("Stop cooldown active for %s — skipping", symbol)
            continue

        # Fetch live OHLCV
        try:
            df_4h = client.fetch_ohlcv_live(symbol, "4h", limit=300)
            df_1h = client.fetch_ohlcv_live(symbol, "1h", limit=300)
        except Exception as exc:
            logger.error("OHLCV fetch error for %s: %s", symbol, exc)
            continue

        if df_4h.empty or df_1h.empty:
            logger.warning("Empty OHLCV for %s — skipping", symbol)
            continue

        # Trend filter (4h)
        trend = compute_trend(df_4h).iloc[-1]
        if trend == "neutral":
            continue

        # Entry signal (1h, 6-layer)
        signals = compute_entry_signals(df_1h, trend, rsi_long_min=55.0)
        sig = signals["signal"].iloc[-1]
        # pandas returns NaN (float) not Python None when apply() returns None
        if not isinstance(sig, str):
            continue

        # Risk / position sizing
        entry_price = float(df_1h["close"].iloc[-1])
        setup = build_trade_setup(
            symbol, sig, entry_price, df_1h, balance, len(open_trades),
            atr_multiplier=2.5,
        )
        if setup is None:
            logger.debug("Risk manager blocked %s %s entry", sig, symbol)
            continue

        logger.info(
            "Signal: %s %s @ %.4f  lev=%dx  SL=%.4f  TP1=%.4f  TP2=%.4f",
            sig.upper(), symbol, entry_price,
            setup.leverage, setup.stop_loss, setup.tp1, setup.tp2,
        )

        # Place order
        order = client.open_trade(setup)
        if not order:
            logger.error("Order placement failed for %s", symbol)
            continue

        order_id = str(order.get("id", ""))

        # Log to Excel
        trade_id = excel_logger.log_trade_open(setup, balance, order_id=order_id)
        excel_logger.ensure_reference_data(symbol)

        # Track in-memory
        open_trades[symbol] = {
            "direction": sig,
            "entry_price": entry_price,
            "stop_loss": setup.stop_loss,
            "tp1": setup.tp1,
            "tp2": setup.tp2,
            "position_size_usdt": setup.position_size_usdt,
            "leverage": setup.leverage,
            "qty": round(setup.position_size_usdt / entry_price, 6),
            "trade_id": trade_id,
        }

        # Telegram alert
        telegram.send_trade_open(setup, balance)
        logger.info("Trade opened: %s %s  order_id=%s  trade_id=%s",
                    sig.upper(), symbol, order_id, trade_id)

    # --- Update dashboard -------------------------------------------------
    balance = client.get_usdt_balance() or balance
    _push_dashboard_state(balance)
    logger.info(
        "Cycle complete — balance=%.2f  open_trades=%d  daily_pnl=%.2f",
        balance, len(open_trades), daily_stats["pnl"],
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    testnet = os.getenv("BYBIT_TESTNET", "true").lower() == "true"
    mode = "TESTNET" if testnet else "LIVE"

    print("=" * 50)
    print("  ACTF Algorithmic Crypto Trading Bot")
    print(f"  Mode   : {mode}")
    print(f"  Balance: ${client.get_usdt_balance() or 0:.2f}")
    print("  Dashboard: http://localhost:5000")
    print("=" * 50)

    if not testnet:
        logger.warning("LIVE MODE ACTIVE — real money at risk!")

    # Start Flask dashboard in a background daemon thread
    app = create_app()
    dashboard_thread = threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False),
        daemon=True,
        name="dashboard",
    )
    dashboard_thread.start()
    logger.info("Dashboard started on http://localhost:5000")

    # Run immediately on startup, then every 1h candle close
    # Restore state and reconcile with live exchange before first cycle
    _load_state()
    _reconcile_on_startup()

    run_strategy()
    while True:
        _wait_next_1h()
        logger.info("[%s] Running strategy cycle…", datetime.now(timezone.utc).isoformat())
        try:
            manage_open_trades()   # exits first
            run_strategy()         # then entries
        except Exception as exc:
            logger.exception("Unhandled error in strategy cycle: %s", exc)
