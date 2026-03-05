# Live Bot Completion — Design Document

**Date:** 2026-03-05
**Status:** Approved
**Approach:** Full production hardening (Approach 2)

---

## Context

The ACTF backtest passes all 6 go-live gates (Sharpe 1.47, MaxDD −16.5%, PF 1.54, WR 42.8%,
AnnRet 43.1%, Trades 792). The live bot (`main.py`) correctly opens trades via Bybit but has
no exit management: TP1 partial close, trend exits, and detecting exchange-native closes (SL/TP2)
are all absent. The bot also loses all state on restart and has a port mismatch.

---

## Goals

1. Implement complete exit management so every close is logged and notified
2. Persist open-trade state to disk so the bot recovers cleanly after any restart
3. Reconcile state vs exchange on startup to detect positions closed while bot was down
4. Fix minor bugs (port, atr_multiplier, rsi_long_min missing from live calls)
5. Add unit tests for all new functions

---

## Architecture

### Main Loop Order (per 1h candle close)

```
1. _reset_daily()           # rollover stats at UTC midnight (unchanged)
2. manage_open_trades()     # NEW: process all exits first
3. run_strategy()           # open new trades (+ minor fixes)
4. _push_dashboard_state()  # update Flask dashboard (unchanged)
```

Exits before entries mirrors the backtest engine loop exactly.

### Startup Sequence

```
load_dotenv()
_load_state()               # populate open_trades + avoid_until from data/state.json
_reconcile_on_startup()     # cross-check state vs live exchange positions
run_strategy()              # first cycle
loop: _wait_next_1h() → manage_open_trades() → run_strategy()
```

---

## Component Design

### 1. State Persistence — `data/state.json`

Written atomically (temp file + `os.replace`) on every mutation of `open_trades` or `avoid_until`.

```json
{
  "open_trades": {
    "BTC/USDT:USDT": {
      "direction": "long",
      "entry_price": 42000.0,
      "stop_loss": 40500.0,
      "tp1": 45000.0,
      "tp2": 49500.0,
      "position_size_usdt": 150.0,
      "leverage": 5,
      "qty": 0.003571,
      "trade_id": 12,
      "tp1_hit": false,
      "be_active": false
    }
  },
  "avoid_until": {
    "ETH/USDT:USDT": "2026-03-05T18:00:00+00:00"
  }
}
```

**`_save_state()`** — serialises `open_trades` and `avoid_until` (ISO-format timestamps) and
writes atomically.

**`_load_state()`** — called once at startup. If file is missing or malformed, starts with empty
dicts and logs a warning. Parses `avoid_until` timestamps back to `datetime`.

### 2. Startup Reconciliation — `_reconcile_on_startup()`

Runs immediately after `_load_state()`:

- Fetch live Bybit positions via `client.get_open_positions()`
- For each symbol in `open_trades` **not** on exchange → closed while bot was down:
  log warning, send Telegram alert, remove from `open_trades`, save state
- For each symbol on exchange **not** in `open_trades` → unknown/manual position:
  log warning only, do NOT add (avoids managing trades placed manually)

### 3. Exit Management — `manage_open_trades()`

Called at the start of each cycle, iterates over a snapshot of `open_trades.items()`.

**Step 1 — Poll live positions**
```python
live_positions = {p["symbol"]: p for p in (client.get_open_positions() or [])}
```

**Step 2 — Exchange-native close (SL or TP2 triggered on Bybit)**

If `symbol not in live_positions`:
- Call `client.fetch_closed_pnl(symbol)` to get exit price and realized PnL
- Determine reason:
  - `tp1_hit=False and pnl <= 0` → `"stop"`, set 12h cooldown
  - `tp1_hit=False and pnl > 0` → `"tp2"`
  - `tp1_hit=True and pnl ≈ 0 (< small threshold)` → `"tp1_then_stop"`
  - `tp1_hit=True and pnl > 0` → `"tp2"`
- `excel_logger.log_trade_close(...)`
- `telegram.send_trade_close(...)`
- Update `daily_stats` (pnl, wins/losses)
- `del open_trades[symbol]`; `_save_state()`

**Step 3 — TP1 check (programmatic partial close)**

If position still open and `not trade["tp1_hit"]`:
- `current_price = float(live_positions[symbol]["markPrice"])`
- Condition: long `price >= tp1` or short `price <= tp1`
- If hit:
  - `client.close_half_position(symbol, direction, qty/2)`
  - `client.modify_stop_loss(symbol, direction, trade["entry_price"])`  ← move to breakeven
  - Set `trade["tp1_hit"] = True`, `trade["be_active"] = True`
  - `excel_logger.log_trade_close(..., action="TP1", qty=half_qty)`
  - `telegram.send_trade_close(..., reason="tp1")`
  - `_save_state()`

**Step 4 — Trend exit**

If position still open (after TP1 check):
- `df_4h = client.fetch_ohlcv_live(symbol, "4h", limit=100)`
- `current_trend = compute_trend(df_4h).iloc[-1]`
- If `current_trend != trade["direction"]`:
  - `remaining_qty = trade["qty"] / 2 if trade["tp1_hit"] else trade["qty"]`
  - `client.close_position(symbol, direction, remaining_qty)`
  - Log, notify, update stats
  - `del open_trades[symbol]`; `_save_state()`

### 4. New BybitClient Methods

**`fetch_closed_pnl(symbol, limit=5) → Optional[Dict]`**
- Calls `GET /v5/position/closed-pnl` via CCXT `private_get_v5_position_closed_pnl`
- Returns most recent record: `{"exit_price": float, "realized_pnl": float, "close_reason": str}`
- Returns `None` on error (logged, never raised)

**`modify_stop_loss(symbol, direction, new_sl_price) → bool`**
- Calls `POST /v5/position/trading-stop` via CCXT `private_post_v5_position_trading_stop`
- Amends the live stop-loss on an open position (used to move SL to breakeven after TP1)
- Returns `True` on success, `False` on error (logged, never raised)

### 5. Minor Fixes

| Issue | File | Fix |
|---|---|---|
| Port mismatch (app runs 5001, Dockerfile/banner say 5000) | `main.py` | Change `app.run(port=5001)` → `port=5000` |
| `atr_multiplier=2.5` missing from live `build_trade_setup()` call | `main.py` `run_strategy()` | Add kwarg |
| `rsi_long_min=55.0` missing from live `compute_entry_signals()` call | `main.py` `run_strategy()` | Add kwarg |

### 6. Tests — `tests/test_main.py` (new)

All exchange calls mocked with `unittest.mock.MagicMock`:

| Test | What it verifies |
|---|---|
| `test_save_and_load_state` | Round-trip JSON write/read preserves all fields |
| `test_load_state_missing_file` | Returns empty dicts gracefully |
| `test_reconcile_removes_ghost_trade` | Position in state but absent on exchange → removed |
| `test_reconcile_keeps_unknown_position` | Position on exchange but absent in state → not added |
| `test_manage_exchange_closed_stop` | Position disappears, PnL < 0 → stop, cooldown set, Excel+Telegram called |
| `test_manage_exchange_closed_tp2` | Position disappears, PnL > 0 → tp2 win logged |
| `test_manage_tp1_hit` | Price >= tp1 → close_half + modify_stop_loss called, flags set |
| `test_manage_trend_exit` | 4h trend flip → close_position called, trade removed |

---

## File Change Summary

| File | Type | Description |
|---|---|---|
| `main.py` | Modified | Add `manage_open_trades()`, `_save_state()`, `_load_state()`, `_reconcile_on_startup()`, `avoid_until` dict, port fix, atr_multiplier/rsi_long_min fixes |
| `src/exchange/bybit_client.py` | Modified | Add `fetch_closed_pnl()`, `modify_stop_loss()` |
| `tests/test_main.py` | New | 8 unit tests for all new functions |

---

## What Does NOT Change

- Strategy logic (`trend_filter.py`, `entry_signal.py`, `risk_manager.py`) — unchanged
- Backtest engine (`engine.py`) — unchanged
- Excel logger, Telegram, dashboard — unchanged (called via new exit paths)
- Docker configuration — unchanged (port 5000 already correct in Dockerfile)
- All 57 existing tests must continue to pass
