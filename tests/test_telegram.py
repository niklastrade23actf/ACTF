from src.notifications.telegram import (
    format_trade_open, format_trade_close,
    format_daily_summary, format_loss_limit,
)
from src.strategy.risk_manager import TradeSetup

def _setup():
    return TradeSetup("BTC/USDT:USDT","long",50000,49000,52000,53000,100,5,20,10)

def test_format_trade_open_contains_key_fields():
    msg = format_trade_open(_setup(), 1000.0)
    assert "BTC" in msg
    assert "50000" in msg
    assert "49000" in msg
    assert "52000" in msg
    assert "53000" in msg
    assert "5x" in msg

def test_format_trade_close_contains_pnl():
    msg = format_trade_close("BTC/USDT:USDT", "long", 50000, 52000, 40.0, 1040.0, "tp2")
    assert "40" in msg
    assert "BTC" in msg

def test_format_daily_summary():
    msg = format_daily_summary(1050.0, 50.0, 3, 1)
    assert "1050" in msg
    assert "50" in msg
    assert "3" in msg

def test_format_loss_limit():
    msg = format_loss_limit(970.0, 30.0)
    assert "30" in msg
    assert "970" in msg

def test_send_does_not_raise_without_token(monkeypatch):
    # Credentials are now read inside _send(); patching the env is sufficient.
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    from src.notifications import telegram
    # Should log and return without raising
    telegram.send_trade_open(_setup(), 1000.0)
