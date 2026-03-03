"""Web dashboard Flask app for the ACTF trading bot."""

import csv
from pathlib import Path

from flask import Flask, jsonify, render_template

# Project root: src/dashboard/app.py -> parent = dashboard, parent.parent = src,
# parent.parent.parent = ACTF root
_PROJECT_ROOT = Path(__file__).parent.parent.parent

_state = {
    "balance": 0.0,
    "daily_pnl": 0.0,
    "win_rate": 0.0,
    "sharpe": 0.0,
    "max_dd": 0.0,
    "open_positions": [],
    "recent_trades": [],
    "equity_curve": [],
}


def update_state(key: str, value) -> None:
    """Update a single key in the live state dict. Called by the bot loop."""
    _state[key] = value


def _read_backtest_trades() -> list[dict]:
    """Read last 50 trades from data/backtest_trades.csv."""
    csv_path = _PROJECT_ROOT / "data" / "backtest_trades.csv"
    if not csv_path.exists():
        return []
    trades = []
    with open(csv_path, newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            trades.append(dict(row))
    return trades[-50:]


def _read_equity_curve() -> list[dict]:
    """Read equity curve from data/equity_curve.csv as [{t, v}]."""
    csv_path = _PROJECT_ROOT / "data" / "equity_curve.csv"
    if not csv_path.exists():
        return []
    points = []
    with open(csv_path, newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            # Expect columns: timestamp (or t) and equity (or v)
            t = row.get("timestamp") or row.get("t") or ""
            v_raw = row.get("equity") or row.get("v") or "0"
            try:
                v = float(v_raw)
            except ValueError:
                v = 0.0
            points.append({"t": t, "v": v})
    return points


def create_app() -> Flask:
    """Application factory."""
    app = Flask(__name__, template_folder="templates")

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/api/stats")
    def api_stats():
        return jsonify(
            {
                "balance": _state["balance"],
                "daily_pnl": _state["daily_pnl"],
                "win_rate": _state["win_rate"],
                "sharpe": _state["sharpe"],
                "max_dd": _state["max_dd"],
            }
        )

    @app.route("/api/positions")
    def api_positions():
        return jsonify(_state["open_positions"])

    @app.route("/api/trades")
    def api_trades():
        if _state["recent_trades"]:
            return jsonify(_state["recent_trades"][-50:])
        return jsonify(_read_backtest_trades())

    @app.route("/api/equity")
    def api_equity():
        if _state["equity_curve"]:
            return jsonify(_state["equity_curve"])
        return jsonify(_read_equity_curve())

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=5000, debug=True)
