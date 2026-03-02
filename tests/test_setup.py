def test_imports():
    import ccxt
    import pandas_ta
    import openpyxl
    import flask
    import apscheduler
    from dotenv import load_dotenv
    assert True

def test_env_example_exists():
    from pathlib import Path
    assert Path(".env.example").exists()
