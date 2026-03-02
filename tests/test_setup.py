def test_imports():
    import ccxt
    import pandas
    import pandas_ta
    import numpy
    import openpyxl
    import flask
    import apscheduler
    import pyarrow
    import requests
    from dotenv import load_dotenv

def test_env_example_exists():
    from pathlib import Path
    project_root = Path(__file__).parent.parent
    assert (project_root / ".env.example").exists()
