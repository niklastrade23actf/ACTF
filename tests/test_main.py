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
