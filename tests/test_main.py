"""
Tests for main.py state persistence, reconciliation, and exit management.

All exchange/Excel/Telegram calls are mocked — no real network or file I/O
except for state.json (which is redirected to tmp_path by monkeypatching).
"""
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest
import main  # noqa: E402 — main initialises singletons on import


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reset_module_state():
    """Reset all module-level mutable state before every test."""
    main.open_trades.clear()
    main.avoid_until.clear()
    main.daily_stats.update(pnl=0.0, wins=0, losses=0, date=None)
    yield
    main.open_trades.clear()
    main.avoid_until.clear()


SAMPLE_TRADE = {
    "direction": "long",
    "entry_price": 42000.0,
    "stop_loss": 40500.0,
    "tp1": 45000.0,
    "tp2": 49500.0,
    "position_size_usdt": 150.0,
    "leverage": 5,
    "qty": 0.003571,
    "trade_id": 12,
    "tp1_hit": False,
    "be_active": False,
}


# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------

def test_save_and_load_state_round_trips_all_fields(tmp_path, monkeypatch):
    """_save_state + _load_state should perfectly round-trip open_trades and avoid_until."""
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")

    dt = datetime(2026, 3, 5, 18, 0, 0, tzinfo=timezone.utc)
    main.open_trades["BTC/USDT:USDT"] = dict(SAMPLE_TRADE)
    main.avoid_until["ETH/USDT:USDT"] = dt

    main._save_state()

    main.open_trades.clear()
    main.avoid_until.clear()
    main._load_state()

    assert "BTC/USDT:USDT" in main.open_trades
    assert main.open_trades["BTC/USDT:USDT"]["direction"] == "long"
    assert main.open_trades["BTC/USDT:USDT"]["tp1_hit"] is False
    assert "ETH/USDT:USDT" in main.avoid_until
    assert main.avoid_until["ETH/USDT:USDT"] == dt


def test_load_state_missing_file_starts_fresh(tmp_path, monkeypatch):
    """_load_state should silently start with empty dicts when no file exists."""
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "nonexistent.json")
    main._load_state()
    assert main.open_trades == {}
    assert main.avoid_until == {}


def test_save_state_writes_atomically(tmp_path, monkeypatch):
    """_save_state should write via a .tmp file then os.replace (no partial writes)."""
    state_path = tmp_path / "state.json"
    monkeypatch.setattr("main.STATE_PATH", state_path)
    main.open_trades["SOL/USDT:USDT"] = dict(SAMPLE_TRADE)

    main._save_state()

    # .tmp must be gone (replaced atomically)
    assert not (tmp_path / "state.json.tmp").exists()
    # state file must exist and be valid JSON
    data = json.loads(state_path.read_text())
    assert "SOL/USDT:USDT" in data["open_trades"]


# ---------------------------------------------------------------------------
# Startup reconciliation
# ---------------------------------------------------------------------------

def test_reconcile_removes_ghost_trade_closed_on_exchange(tmp_path, monkeypatch):
    """
    A trade tracked in open_trades but absent on exchange was closed while the
    bot was offline — it must be removed and a Telegram warning sent.
    """
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    main.open_trades["BTC/USDT:USDT"] = dict(SAMPLE_TRADE)

    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = []   # no live positions
    mock_client.get_usdt_balance.return_value = 1000.0

    with patch.object(main, "client",       mock_client), \
         patch.object(main, "telegram",     MagicMock()), \
         patch.object(main, "excel_logger", MagicMock()):
        main._reconcile_on_startup()

    assert "BTC/USDT:USDT" not in main.open_trades


def test_reconcile_keeps_unknown_manual_position_without_adding(tmp_path, monkeypatch):
    """
    A position on exchange NOT in open_trades is a manual/external trade —
    it must be logged as a warning only; never added to tracking.
    """
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    # open_trades is empty (no bot-tracked positions)

    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = [
        {"symbol": "ETH/USDT:USDT", "side": "long", "contracts": 1.0}
    ]

    with patch.object(main, "client", mock_client):
        main._reconcile_on_startup()

    # Must NOT have been added
    assert "ETH/USDT:USDT" not in main.open_trades


# ---------------------------------------------------------------------------
# manage_open_trades — exchange-native close
# ---------------------------------------------------------------------------

def test_manage_exchange_closed_stop_updates_stats_and_cooldown(tmp_path, monkeypatch):
    """
    When a position disappears from the exchange with negative PnL, it should
    be classified as a stop-loss, daily_stats updated, and a 12h cooldown set.
    """
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    main.open_trades["BTC/USDT:USDT"] = dict(SAMPLE_TRADE)

    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = []   # position gone
    mock_client.fetch_closed_pnl.return_value = {
        "exit_price": 40500.0, "realized_pnl": -35.0, "close_reason": "StopLoss"
    }
    mock_client.get_usdt_balance.return_value = 965.0

    with patch.object(main, "client",       mock_client), \
         patch.object(main, "excel_logger", MagicMock()), \
         patch.object(main, "telegram",     MagicMock()):
        main.manage_open_trades()

    assert "BTC/USDT:USDT" not in main.open_trades
    assert main.daily_stats["pnl"] == pytest.approx(-35.0)
    assert main.daily_stats["losses"] == 1
    assert main.daily_stats["wins"]   == 0
    assert "BTC/USDT:USDT" in main.avoid_until   # cooldown set


def test_manage_exchange_closed_tp2_logged_as_win(tmp_path, monkeypatch):
    """A positive PnL exchange close should be a win with no cooldown."""
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    main.open_trades["SOL/USDT:USDT"] = dict(SAMPLE_TRADE)

    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = []
    mock_client.fetch_closed_pnl.return_value = {
        "exit_price": 49500.0, "realized_pnl": 200.0, "close_reason": "TakeProfit"
    }
    mock_client.get_usdt_balance.return_value = 1200.0

    with patch.object(main, "client",       mock_client), \
         patch.object(main, "excel_logger", MagicMock()), \
         patch.object(main, "telegram",     MagicMock()):
        main.manage_open_trades()

    assert "SOL/USDT:USDT" not in main.open_trades
    assert main.daily_stats["wins"]   == 1
    assert main.daily_stats["losses"] == 0
    assert "SOL/USDT:USDT" not in main.avoid_until  # no cooldown for wins


# ---------------------------------------------------------------------------
# manage_open_trades — TP1 partial close
# ---------------------------------------------------------------------------

def test_manage_tp1_hit_closes_half_and_moves_sl_to_be(tmp_path, monkeypatch):
    """
    When current mark price reaches TP1, close_half_position and
    modify_stop_loss (to entry = breakeven) must be called.
    tp1_hit and be_active flags must be set and persisted.
    """
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    main.open_trades["BTC/USDT:USDT"] = dict(SAMPLE_TRADE)  # tp1_hit=False

    # Position still open, mark price at TP1
    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = [
        {"symbol": "BTC/USDT:USDT", "markPrice": "45000.0"}
    ]
    mock_client.close_half_position.return_value = {"average": "45000.0"}
    mock_client.modify_stop_loss.return_value = True
    mock_client.get_usdt_balance.return_value = 1100.0

    mock_telegram = MagicMock()
    mock_excel    = MagicMock()

    with patch.object(main, "client",       mock_client), \
         patch.object(main, "excel_logger", mock_excel), \
         patch.object(main, "telegram",     mock_telegram):
        main.manage_open_trades()

    # Half position closed
    mock_client.close_half_position.assert_called_once()
    # SL moved to entry price (breakeven)
    mock_client.modify_stop_loss.assert_called_once_with(
        "BTC/USDT:USDT", "long", SAMPLE_TRADE["entry_price"]
    )
    # Flags updated in state
    assert main.open_trades["BTC/USDT:USDT"]["tp1_hit"]   is True
    assert main.open_trades["BTC/USDT:USDT"]["be_active"] is True
    # Telegram and Excel called
    mock_telegram.send_trade_close.assert_called_once()
    mock_excel.log_trade_close.assert_called_once()


# ---------------------------------------------------------------------------
# manage_open_trades — trend exit
# ---------------------------------------------------------------------------

def test_manage_trend_exit_closes_position_when_4h_trend_flips(tmp_path, monkeypatch):
    """
    When the 4h trend no longer matches the trade direction, the position
    must be closed immediately (trend exit), logged, and removed from tracking.
    """
    monkeypatch.setattr("main.STATE_PATH", tmp_path / "state.json")
    main.open_trades["ETH/USDT:USDT"] = {**SAMPLE_TRADE, "direction": "long"}

    mock_client = MagicMock()
    mock_client.get_open_positions.return_value = [
        {"symbol": "ETH/USDT:USDT", "markPrice": "3100.0"}
    ]
    mock_client.close_position.return_value = {"average": "3100.0"}
    mock_client.get_usdt_balance.return_value = 990.0

    # compute_trend must return "short" (opposite of trade direction)
    mock_trend_series = MagicMock()
    mock_trend_series.iloc.__getitem__ = MagicMock(return_value="short")

    with patch.object(main, "client",       mock_client), \
         patch.object(main, "excel_logger", MagicMock()), \
         patch.object(main, "telegram",     MagicMock()), \
         patch("main.compute_trend", return_value=mock_trend_series):
        main.manage_open_trades()

    # Position removed from tracking
    assert "ETH/USDT:USDT" not in main.open_trades
    # close_position called with full qty (tp1 not hit)
    mock_client.close_position.assert_called_once_with(
        "ETH/USDT:USDT", "long", SAMPLE_TRADE["qty"]
    )
