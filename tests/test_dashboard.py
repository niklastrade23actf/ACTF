import pytest


@pytest.fixture
def client():
    from src.dashboard.app import create_app
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_dashboard_loads(client):
    assert client.get("/").status_code == 200


def test_api_stats(client):
    data = client.get("/api/stats").get_json()
    assert "balance" in data and "daily_pnl" in data


def test_api_trades(client):
    assert isinstance(client.get("/api/trades").get_json(), list)


def test_api_equity(client):
    assert isinstance(client.get("/api/equity").get_json(), list)
