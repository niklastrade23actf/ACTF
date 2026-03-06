# Live Bot Completion Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Complete the live trading bot by adding full exit management (TP1 partial close, trend exit, exchange-native close detection), JSON state persistence with atomic writes, startup reconciliation against live exchange positions, 12h stop cooldown, and three minor bug fixes.

**Architecture:** `manage_open_trades()` is inserted before `run_strategy()` each cycle, mirroring the backtest engine's exit-before-entry loop. State is persisted atomically to `data/state.json` on every mutation. Two new `BybitClient` methods (`fetch_closed_pnl`, `modify_stop_loss`) wrap Bybit V5 private endpoints. All new code is TDD-first with mocked exchange calls.

**Tech Stack:** Python 3.11, ccxt 4.3, Bybit V5 API (private REST), unittest.mock, pytest

**Design doc:** `docs/plans/2026-03-05-live-bot-completion-design.md`

---

## Task 1: `BybitClient.fetch_closed_pnl()`

**Files:**
- Modify: `src/exchange/bybit_client.py` (append to class)
- Test: `tests/test_bybit_client.py` (append)

**Step 1: Write the failing tests**

Append to `tests/test_bybit_client.py`:

```python
def test_fetch_closed_pnl_returns_most_recent_record():
    """fetch_closed_pnl should return exit_price, realized_pnl and close_reason."""
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c._exchange = MagicMock()
    c._exchange.private_get_v5_position_closed_pnl.return_value = {
        "result": {"list": [
            {"avgExitPrice": "45000.0", "closedPnl": "150.75", "closeType": "TakeProfit"},
            {"avgExitPrice": "40000.0", "closedPnl": "-30.0",  "closeType": "StopLoss"},
        ]}
    }
    result = c.fetch_closed_pnl("BTC/USDT:USDT")
    assert result is not None
    assert result["exit_price"]    == 45000.0
    assert result["realized_pnl"]  == 150.75
    assert result["close_reason"]  == "TakeProfit"


def test_fetch_closed_pnl_returns_none_when_list_empty():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c._exchange = MagicMock()
    c._exchange.private_get_v5_position_closed_pnl.return_value = {"result": {"list": []}}
    assert c.fetch_closed_pnl("BTC/USDT:USDT") is None


def test_fetch_closed_pnl_returns_none_on_api_error():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c._exchange = MagicMock()
    c._exchange.private_get_v5_position_closed_pnl.side_effect = Exception("network error")
    assert c.fetch_closed_pnl("BTC/USDT:USDT") is None  # never raises
```

**Step 2: Run tests to confirm they fail**

```bash
python3 -m pytest tests/test_bybit_client.py::test_fetch_closed_pnl_returns_most_recent_record tests/test_bybit_client.py::test_fetch_closed_pnl_returns_none_when_list_empty tests/test_bybit_client.py::test_fetch_closed_pnl_returns_none_on_api_error -v
```

Expected: `FAILED` with `AttributeError: 'BybitClient' object has no attribute 'fetch_closed_pnl'`

**Step 3: Implement `fetch_closed_pnl` in `src/exchange/bybit_client.py`**

Add a private helper and the new method to the `BybitClient` class (before the closing line of the class, after the last existing method):

```python
def _bybit_symbol(self, symbol: str) -> str:
    """Convert CCXT symbol 'BTC/USDT:USDT' → Bybit native 'BTCUSDT'."""
    return symbol.split("/")[0] + "USDT"

def fetch_closed_pnl(self, symbol: str, limit: int = 5) -> Optional[Dict]:
    """
    Return the most recent closed-position record for *symbol*.

    Keys in the returned dict:
        exit_price    (float) — average exit fill price
        realized_pnl  (float) — net P&L after fees
        close_reason  (str)  — e.g. "StopLoss", "TakeProfit", "ReduceOnly"

    Returns None if no closed record is found or on any API error.
    """
    try:
        response = self._exchange.private_get_v5_position_closed_pnl({
            "category": "linear",
            "symbol": self._bybit_symbol(symbol),
            "limit": limit,
        })
        rows = response.get("result", {}).get("list", [])
        if not rows:
            return None
        row = rows[0]
        return {
            "exit_price":   float(row.get("avgExitPrice", 0) or 0),
            "realized_pnl": float(row.get("closedPnl",    0) or 0),
            "close_reason": row.get("closeType", "unknown"),
        }
    except Exception as exc:
        logger.warning("fetch_closed_pnl failed for %s: %s", symbol, exc)
        return None
```

**Step 4: Run tests — expect all pass**

```bash
python3 -m pytest tests/test_bybit_client.py -v
```

Expected: all existing + 3 new pass.

**Step 5: Commit**

```bash
git add src/exchange/bybit_client.py tests/test_bybit_client.py
git commit -m "feat(exchange): add fetch_closed_pnl to BybitClient"
```

---

## Task 2: `BybitClient.modify_stop_loss()`

**Files:**
- Modify: `src/exchange/bybit_client.py` (append to class)
- Test: `tests/test_bybit_client.py` (append)

**Step 1: Write the failing tests**

Append to `tests/test_bybit_client.py`:

```python
def test_modify_stop_loss_calls_trading_stop_endpoint():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock, call
    c = BybitClient()
    c._exchange = MagicMock()
    c._exchange.private_post_v5_position_trading_stop.return_value = {"retCode": 0}

    result = c.modify_stop_loss("BTC/USDT:USDT", "long", 42000.0)

    assert result is True
    c._exchange.private_post_v5_position_trading_stop.assert_called_once_with({
        "category": "linear",
        "symbol": "BTCUSDT",
        "stopLoss": "42000.0",
        "slTriggerBy": "MarkPrice",
        "positionIdx": 0,
    })


def test_modify_stop_loss_returns_false_on_api_error():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c._exchange = MagicMock()
    c._exchange.private_post_v5_position_trading_stop.side_effect = Exception("rejected")
    assert c.modify_stop_loss("BTC/USDT:USDT", "long", 42000.0) is False  # never raises
```

**Step 2: Run tests to confirm they fail**

```bash
python3 -m pytest tests/test_bybit_client.py::test_modify_stop_loss_calls_trading_stop_endpoint tests/test_bybit_client.py::test_modify_stop_loss_returns_false_on_api_error -v
```

Expected: `FAILED` with `AttributeError`.

**Step 3: Implement in `src/exchange/bybit_client.py`**

Append after `fetch_closed_pnl`:

```python
def modify_stop_loss(self, symbol: str, direction: str, new_sl_price: float) -> bool:
    """
    Amend the stop-loss on an open position (e.g. move to breakeven after TP1).

    Args:
        symbol:       CCXT-format symbol, e.g. "BTC/USDT:USDT"
        direction:    "long" or "short"
        new_sl_price: New stop-loss price

    Returns True on success, False on any error (error is logged, not raised).
    """
    try:
        self._exchange.private_post_v5_position_trading_stop({
            "category":    "linear",
            "symbol":      self._bybit_symbol(symbol),
            "stopLoss":    str(new_sl_price),
            "slTriggerBy": "MarkPrice",
            "positionIdx": 0,   # one-way position mode
        })
        logger.info("SL amended for %s → %.4f", symbol, new_sl_price)
        return True
    except Exception as exc:
        logger.warning("modify_stop_loss failed for %s: %s", symbol, exc)
        return False
```

**Step 4: Run all bybit_client tests**

```bash
python3 -m pytest tests/test_bybit_client.py -v
```

Expected: all pass.

**Step 5: Commit**

```bash
git add src/exchange/bybit_client.py tests/test_bybit_client.py
git commit -m "feat(exchange): add modify_stop_loss to BybitClient"
```

---

## Task 3: State Persistence (`_save_state` / `_load_state`)

**Files:**
- Modify: `main.py`
- Create: `tests/test_main.py`

**Step 1: Write the failing tests**

Create `tests/test_main.py`:

```python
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
```

**Step 2: Run tests to confirm they fail**

```bash
python3 -m pytest tests/test_main.py::test_save_and_load_state_round_trips_all_fields tests/test_main.py::test_load_state_missing_file_starts_fresh tests/test_main.py::test_save_state_writes_atomically -v
```

Expected: `FAILED` with `AttributeError: module 'main' has no attribute '_save_state'`

**Step 3: Implement in `main.py`**

Add at the top of `main.py`, after the existing `from datetime import datetime, timezone` line:

```python
# NEW: extend datetime imports
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
```

Add after the `MAX_OPEN_TRADES` / `CIRCUIT_BREAKER_PCT` constants:

```python
STOP_COOLDOWN_HOURS = 12           # hours before re-entering after a stop loss
STATE_PATH = Path(__file__).parent / "data" / "state.json"

# avoid_until[symbol] = datetime (UTC) — no new entries before this time
avoid_until: dict = {}
```

Add the two new functions after `_wait_next_1h`:

```python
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
```

**Step 4: Run tests**

```bash
python3 -m pytest tests/test_main.py -v
```

Expected: 3 new tests pass. (Others will fail — not yet implemented. That's fine.)

**Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat(bot): JSON state persistence (_save_state / _load_state)"
```

---

## Task 4: Startup Reconciliation (`_reconcile_on_startup`)

**Files:**
- Modify: `main.py`
- Modify: `tests/test_main.py`

**Step 1: Write the failing tests**

Append to `tests/test_main.py`:

```python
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
```

**Step 2: Run to confirm failure**

```bash
python3 -m pytest tests/test_main.py::test_reconcile_removes_ghost_trade_closed_on_exchange tests/test_main.py::test_reconcile_keeps_unknown_manual_position_without_adding -v
```

Expected: `FAILED` with `AttributeError: module 'main' has no attribute '_reconcile_on_startup'`

**Step 3: Implement in `main.py`**

Add after `_load_state`:

```python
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
```

**Step 4: Run tests**

```bash
python3 -m pytest tests/test_main.py -v
```

Expected: 5 tests pass (3 from Task 3 + 2 new).

**Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat(bot): startup reconciliation against live exchange positions"
```

---

## Task 5: Exit Management — Exchange-Native Close Detection

**Files:**
- Modify: `main.py`
- Modify: `tests/test_main.py`

**Step 1: Write the failing tests**

Append to `tests/test_main.py`:

```python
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
```

**Step 2: Run to confirm failure**

```bash
python3 -m pytest tests/test_main.py::test_manage_exchange_closed_stop_updates_stats_and_cooldown tests/test_main.py::test_manage_exchange_closed_tp2_logged_as_win -v
```

Expected: `FAILED` with `AttributeError: module 'main' has no attribute 'manage_open_trades'`

**Step 3: Implement the shell + exchange-close branch in `main.py`**

Add after `_reconcile_on_startup`:

```python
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
            closed    = client.fetch_closed_pnl(symbol) or {}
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

        # ── 2 & 3 handled in Tasks 6 & 7 ──────────────────────────────
```

**Step 4: Run tests**

```bash
python3 -m pytest tests/test_main.py -v
```

Expected: 7 tests pass (5 prior + 2 new).

**Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat(bot): exchange-native close detection in manage_open_trades"
```

---

## Task 6: Exit Management — TP1 Partial Close

**Files:**
- Modify: `main.py` (extend `manage_open_trades`)
- Modify: `tests/test_main.py`

**Step 1: Write the failing test**

Append to `tests/test_main.py`:

```python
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
```

Add `SAMPLE_TRADE` reference access to the import needed for the test:

```python
# near top of tests/test_main.py, ensure this exists (already added in Task 3)
import main
```

**Step 2: Run to confirm failure**

```bash
python3 -m pytest tests/test_main.py::test_manage_tp1_hit_closes_half_and_moves_sl_to_be -v
```

Expected: `FAILED` — TP1 branch not yet implemented.

**Step 3: Add TP1 branch to `manage_open_trades` in `main.py`**

Inside `manage_open_trades()`, replace the `# ── 2 & 3 handled in Tasks 6 & 7` comment with:

```python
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

        # ── 3. Trend exit ───────────────────────────────────────────────
        # (implemented in Task 7)
```

**Step 4: Run tests**

```bash
python3 -m pytest tests/test_main.py -v
```

Expected: 8 tests pass.

**Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat(bot): TP1 partial close with breakeven SL amendment"
```

---

## Task 7: Exit Management — Trend Exit

**Files:**
- Modify: `main.py` (complete `manage_open_trades`)
- Modify: `tests/test_main.py`

**Step 1: Write the failing test**

Append to `tests/test_main.py`:

```python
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
    import pandas as pd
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
```

**Step 2: Run to confirm failure**

```bash
python3 -m pytest tests/test_main.py::test_manage_trend_exit_closes_position_when_4h_trend_flips -v
```

Expected: `FAILED`.

**Step 3: Complete trend exit in `manage_open_trades` in `main.py`**

Replace the `# ── 3. Trend exit` placeholder comment with:

```python
        # ── 3. Trend exit (4h macro trend no longer aligned) ───────────
        try:
            df_4h = client.fetch_ohlcv_live(symbol, "4h", limit=100)
        except Exception as exc:
            logger.warning("Cannot fetch 4h for trend-exit check (%s): %s", symbol, exc)
            continue

        if df_4h is None or (hasattr(df_4h, "empty") and df_4h.empty):
            continue

        current_trend = compute_trend(df_4h).iloc[-1]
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
```

**Step 4: Run all tests**

```bash
python3 -m pytest tests/test_main.py -v
```

Expected: all 9 tests pass.

**Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat(bot): trend exit in manage_open_trades (4h flip closes position)"
```

---

## Task 8: Wire Up Main Loop + Minor Fixes

**Files:**
- Modify: `main.py` only (no new tests — covered by existing suite)

**Step 1: Add cooldown check to `run_strategy()`**

Inside `run_strategy()`, after the `if symbol in open_trades: continue` guard, add:

```python
        # Respect 12h stop-loss cooldown
        now_utc = datetime.now(timezone.utc)
        if now_utc < avoid_until.get(symbol, datetime.min.replace(tzinfo=timezone.utc)):
            logger.debug("Stop cooldown active for %s — skipping", symbol)
            continue
```

**Step 2: Fix `atr_multiplier` and `rsi_long_min` in `run_strategy()`**

In `run_strategy()`, find these two calls and update:

```python
        # BEFORE:
        signals = compute_entry_signals(df_1h, trend)
        # AFTER:
        signals = compute_entry_signals(df_1h, trend, rsi_long_min=55.0)
```

```python
        # BEFORE:
        setup = build_trade_setup(
            symbol, sig, entry_price, df_1h, balance, len(open_trades)
        )
        # AFTER:
        setup = build_trade_setup(
            symbol, sig, entry_price, df_1h, balance, len(open_trades),
            atr_multiplier=2.5,
        )
```

**Step 3: Fix port mismatch**

In `main.py` `__main__` block, change:

```python
        # BEFORE:
        target=lambda: app.run(host="0.0.0.0", port=5001, debug=False, use_reloader=False),
        # AFTER:
        target=lambda: app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False),
```

**Step 4: Wire `_load_state`, `_reconcile_on_startup`, and `manage_open_trades` into the main loop**

In `__main__` block, change the startup sequence from:

```python
    run_strategy()
    while True:
        _wait_next_1h()
        ...
        run_strategy()
```

To:

```python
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
```

**Step 5: Run the full test suite**

```bash
python3 -m pytest tests/ -v
```

Expected: all 57 existing + 9 new = **66 tests pass**, 0 failures.

**Step 6: Commit**

```bash
git add main.py
git commit -m "feat(bot): wire up exit management, state persistence, startup reconciliation; fix port/atr/rsi params"
```

---

## Task 9: Commit Backtest Changes + Final Verification

**Files:** `backtest_runner.py`, `src/backtest/engine.py`, `src/data/fetcher.py`, `src/strategy/entry_signal.py`, `src/strategy/risk_manager.py`, `tests/test_backtest.py`, `tests/test_entry_signal.py`

These files were modified across the prior backtest-optimisation sessions but never committed.

**Step 1: Run full suite one final time**

```bash
python3 -m pytest tests/ -q
```

Expected: **66 passed**, 0 failed.

**Step 2: Run backtest to confirm gates still pass**

```bash
python3 backtest_runner.py 2>&1 | grep -E "PASSES|FAILS|Sharpe"
```

Expected output:
```
[PASSES] Sharpe:1.47 MaxDD:-16.5% PF:1.54 WR:42.8% AnnRet:43.1% Trades:792
```

**Step 3: Commit all backtest changes**

```bash
git add backtest_runner.py src/backtest/engine.py src/data/fetcher.py \
        src/strategy/entry_signal.py src/strategy/risk_manager.py \
        tests/test_backtest.py tests/test_entry_signal.py
git commit -m "feat(strategy): passing all 6 gates — rsi_long_min=55, LINK excluded, post-exit equity recording

Backtest result: Sharpe=1.47 MaxDD=-16.5% PF=1.54 WR=42.8% AnnRet=43.1% Trades=792
All 6 go-live gates pass."
```

---

## Completion Checklist

- [ ] `fetch_closed_pnl` and `modify_stop_loss` added to `BybitClient`
- [ ] `_save_state` / `_load_state` persist `open_trades` and `avoid_until` atomically
- [ ] `_reconcile_on_startup` cross-checks state vs live exchange on boot
- [ ] `manage_open_trades` handles all 3 exit types (exchange close, TP1, trend flip)
- [ ] 12h stop cooldown enforced in `run_strategy`
- [ ] Port 5000, `atr_multiplier=2.5`, `rsi_long_min=55.0` fixed in live call
- [ ] `_load_state` → `_reconcile_on_startup` → `manage_open_trades` wired into loop
- [ ] All 66 tests pass (`pytest tests/ -q`)
- [ ] Backtest still `[PASSES]` with Sharpe ≥ 1.47
