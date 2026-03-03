"""
Telegram alert sender for the ACTF trading bot.

All alerts are HTML-formatted; failures are logged, never raised.
If TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing the message is
logged locally only.  Credentials are read inside _send() so they are
always fresh (supports runtime env changes and test isolation).
"""
import logging
import os

import requests

from src.strategy.risk_manager import TradeSetup

logger = logging.getLogger(__name__)

_TIMEOUT = 10  # seconds


def _fmt_symbol(s: str) -> str:
    """Normalise a perpetual symbol to a spot-style ticker for display."""
    return s.replace("/USDT:USDT", "/USDT")


def _send(text: str) -> None:
    """Send an HTML-formatted message. Logs and returns on any error."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id   = os.getenv("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        logger.info("[Telegram] (no token) %s", text[:120])
        return
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=_TIMEOUT,
        )
        if not resp.ok:
            logger.warning("Telegram send failed: %s %s", resp.status_code, resp.content[:100])
    except Exception as exc:
        logger.error("[Telegram] send error: %s", exc)


# ── Formatters (return str, never send) ───────────────────────────────

def format_trade_open(setup: TradeSetup, balance: float) -> str:
    d = "LONG" if setup.direction == "long" else "SHORT"
    t = _fmt_symbol(setup.symbol)
    return (
        f"[{d}] {t}\n"
        f"Entry : {setup.entry_price:.4f}\n"
        f"Stop  : {setup.stop_loss:.4f}\n"
        f"TP1   : {setup.tp1:.4f}  (2R)\n"
        f"TP2   : {setup.tp2:.4f}  (3R)\n"
        f"Lev   : {setup.leverage}x\n"
        f"Risk  : ${setup.risk_amount:.2f}\n"
        f"Size  : ${setup.position_size_usdt:.2f}\n"
        f"Bal   : ${balance:.2f}"
    )


def format_trade_close(
    symbol: str,
    direction: str,
    entry: float,
    exit_price: float,
    pnl: float,
    balance: float,
    reason: str,
) -> str:
    t    = _fmt_symbol(symbol)
    sign = "+" if pnl >= 0 else ""
    return (
        f"[CLOSED {direction.upper()}] {t} [{reason.upper()}]\n"
        f"Entry : {entry:.4f} -> Exit: {exit_price:.4f}\n"
        f"PnL   : {sign}${pnl:.2f}\n"
        f"Bal   : ${balance:.2f}"
    )


def format_daily_summary(balance: float, daily_pnl: float, wins: int, losses: int) -> str:
    sign = "+" if daily_pnl >= 0 else ""
    return (
        f"[DAILY SUMMARY]\n"
        f"Balance : ${balance:.2f}\n"
        f"Day PnL : {sign}${daily_pnl:.2f}\n"
        f"W:{wins} / L:{losses}"
    )


def format_loss_limit(balance: float, daily_loss: float) -> str:
    return (
        f"[CIRCUIT BREAKER TRIGGERED]\n"
        f"Daily loss : ${daily_loss:.2f}  (3% limit)\n"
        f"Balance    : ${balance:.2f}\n"
        f"Bot paused until next UTC day."
    )


# ── Send helpers ──────────────────────────────────────────────────────

def send_trade_open(setup: TradeSetup, balance: float) -> None:
    _send(format_trade_open(setup, balance))


def send_trade_close(
    symbol: str, direction: str, entry: float,
    exit_price: float, pnl: float, balance: float, reason: str,
) -> None:
    _send(format_trade_close(symbol, direction, entry, exit_price, pnl, balance, reason))


def send_daily_summary(balance: float, daily_pnl: float, wins: int, losses: int) -> None:
    _send(format_daily_summary(balance, daily_pnl, wins, losses))


def send_loss_limit(balance: float, daily_loss: float) -> None:
    _send(format_loss_limit(balance, daily_loss))
