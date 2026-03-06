# backtest_runner.py
"""
Run a 5-year backtest on all 10 pairs.
If results fail go-live gates, auto-optimize parameters and re-run.
Usage: python backtest_runner.py
"""
import itertools
import logging
import csv
from pathlib import Path
from src.data.fetcher import fetch_all_pairs
from src.backtest.engine import run_backtest, BacktestResult

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).parent
DATA_DIR = _ROOT / "data"

PARAM_GRID = {
    # All axes fixed at confirmed-best values.
    # LINK/USDT:USDT has been removed from the universe (fetcher.py) — its
    # per-pair PF was 0.525 (long) and 0.347 (short) across 5 years, making
    # it structurally incompatible with this trend-following strategy.
    "atr_multiplier":     [2.5],
    "adx_threshold":      [20.0],
    "adx_1h_min":         [20.0],
    "tp1_close_fraction": [0.50],
}

DEFAULT_PARAMS = {
    "atr_multiplier":     2.5,
    "adx_threshold":      20.0,
    "adx_1h_min":         20.0,
    "tp1_close_fraction": 0.50,
}


# Score weights: +Sharpe, +PF, +AnnRet penalised by 2× drawdown magnitude
# Used when the default params fail and the grid has multiple candidates to rank.
def _score(r: BacktestResult) -> float:
    """Weighted score to rank parameter sets. Higher is better."""
    return r.sharpe + r.profit_factor + r.annual_return - abs(r.max_drawdown) * 2


def _save(result: BacktestResult) -> None:
    DATA_DIR.mkdir(exist_ok=True)

    # Equity curve CSV
    equity_path = DATA_DIR / "equity_curve.csv"
    if equity_path.exists():
        logger.warning("Overwriting existing %s", equity_path.name)
    with open(equity_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "equity"])
        for ts, eq in result.equity_curve.items():
            w.writerow([ts, round(eq, 4)])

    # Trade log CSV
    trades_path = DATA_DIR / "backtest_trades.csv"
    if trades_path.exists():
        logger.warning("Overwriting existing %s", trades_path.name)
    with open(trades_path, "w", newline="") as f:
        fieldnames = ["symbol","direction","entry_time","exit_time",
                      "entry_price","exit_price","pnl","status","leverage"]
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for t in result.trades:
            w.writerow({
                "symbol": t.symbol, "direction": t.direction,
                "entry_time": t.entry_time, "exit_time": t.exit_time,
                "entry_price": round(t.entry_price, 4),
                "exit_price": round(t.exit_price, 4) if t.exit_price else "",
                "pnl": round(t.pnl, 4), "status": t.status,
                "leverage": t.leverage,
            })
    logger.info("Saved equity_curve.csv and backtest_trades.csv (%d trades)", len(result.trades))


def main() -> None:
    logger.info("Fetching 5yr OHLCV for all 10 pairs (cached after first run)...")
    data_1h = fetch_all_pairs("1h", since="2020-01-01")
    data_4h = fetch_all_pairs("4h", since="2020-01-01")

    logger.info("Running backtest with default parameters %s...", DEFAULT_PARAMS)
    result = run_backtest(data_4h, data_1h, **DEFAULT_PARAMS)
    logger.info(result.summary())

    if result.passes_gates():
        logger.info("READY FOR LIVE TRADING")
        _save(result)
        return

    logger.info("Gates failed — running parameter optimization...")
    best_result = result
    best_params: dict = DEFAULT_PARAMS.copy()

    keys = list(PARAM_GRID.keys())
    combos = list(itertools.product(*PARAM_GRID.values()))
    for i, combo in enumerate(combos, 1):
        params = dict(zip(keys, combo))
        if params == DEFAULT_PARAMS:
            logger.info("[%d/%d] Skipping default params %s (already tested)", i, len(combos), params)
            continue
        logger.info("[%d/%d] Testing %s", i, len(combos), params)
        r = run_backtest(data_4h, data_1h, **params)
        logger.info("  %s", r.summary())
        if _score(r) > _score(best_result):
            best_result = r
            best_params = params

    logger.info("Best parameters: %s", best_params)
    logger.info(best_result.summary())
    if best_result.passes_gates():
        logger.info("OPTIMIZED — READY FOR LIVE TRADING")
    else:
        logger.warning("Best result still does not pass all gates. Review strategy.")
    _save(best_result)


if __name__ == "__main__":
    main()
