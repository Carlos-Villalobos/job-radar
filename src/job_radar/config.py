"""Rutas y variables de entorno. Los secretos viven en .env (nunca en git)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("JOB_RADAR_DATA", ROOT / "data"))
DB_PATH = DATA_DIR / "jobs.duckdb"
PARQUET_DIR = DATA_DIR / "parquet"


def env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default
