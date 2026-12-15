"""Almacenamiento en DuckDB (consultable con SQL) con copia en Parquet.

Deduplicación: `id_hash` es la clave primaria. Si una oferta ya existe, solo se actualiza `last_seen_at`, se
añade la fuente a `sources` y, si la nueva versión es completa y la guardada no, se completan sus datos.
"""
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from job_radar.config import DB_PATH, PARQUET_DIR
from job_radar.schema import COLUMNS, Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id_hash VARCHAR PRIMARY KEY,
    title VARCHAR NOT NULL,
    company VARCHAR,
    location VARCHAR,
    work_mode VARCHAR NOT NULL,
    schedule VARCHAR NOT NULL,
    weekly_hours INTEGER,
    salary_min DOUBLE,
    salary_max DOUBLE,
    salary_currency VARCHAR,
    salary_period VARCHAR,
    description VARCHAR,
    source VARCHAR NOT NULL,          -- primera fuente que la trajo
    source_id VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    complete BOOLEAN NOT NULL,
    posted_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ NOT NULL, -- primera vez que se guardó
    last_seen_at TIMESTAMPTZ NOT NULL,
    sources VARCHAR[] NOT NULL,       -- todas las fuentes donde apareció
    status VARCHAR NOT NULL DEFAULT 'nueva'   -- ver tracker.STATUSES
);
CREATE TABLE IF NOT EXISTS ingest_runs (
    run_at TIMESTAMPTZ NOT NULL,
    source VARCHAR NOT NULL,
    fetched INTEGER NOT NULL,         -- ofertas leídas (con repetidas)
    unique_in_batch INTEGER NOT NULL,
    inserted INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    error VARCHAR
);
-- Seguimiento (añadido en la fase 4; en bases anteriores se crea con la migración de abajo)
CREATE SEQUENCE IF NOT EXISTS job_number START 1;
CREATE TABLE IF NOT EXISTS job_scores (     -- derivada: scoring.build la recrea entera en cada corrida
    id_hash VARCHAR PRIMARY KEY, score INTEGER NOT NULL, notes VARCHAR[] NOT NULL
);
CREATE TABLE IF NOT EXISTS digest_items (   -- ofertas ya enviadas en un digest (no se repiten)
    id_hash VARCHAR PRIMARY KEY,
    sent_at TIMESTAMPTZ NOT NULL,
    message_id BIGINT
);
"""

# Cambios sobre bases ya creadas. Cada sentencia es idempotente: se pueden ejecutar en cada conexión.
MIGRATIONS = """
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS n BIGINT;            -- número fijo para el bot: /ver 123
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS notes VARCHAR;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ; -- último cambio de estado
UPDATE jobs SET status = 'postulada' WHERE status = 'aplicada';  -- nombre anterior (fase 3)
"""

UPSERT = f"""
INSERT INTO jobs ({", ".join(COLUMNS)}, last_seen_at, sources)
SELECT {", ".join(COLUMNS)}, ingested_at, [source] FROM batch
ON CONFLICT (id_hash) DO UPDATE SET
    last_seen_at = excluded.ingested_at,
    -- la misma fuente manda su ubicación más reciente (p. ej. si se mejoró cómo se lee)
    location = CASE WHEN excluded.source = jobs.source AND excluded.location <> '' THEN excluded.location
                    ELSE jobs.location END,
    -- la empresa cambió de portal (HP, 2026-12: Workday -> Eightfold): manda el enlace nuevo
    url = CASE WHEN jobs.source = 'workday' AND excluded.source = 'eightfold' THEN excluded.url ELSE jobs.url END,
    source_id = CASE WHEN jobs.source = 'workday' AND excluded.source = 'eightfold' THEN excluded.source_id ELSE jobs.source_id END,
    source = CASE WHEN jobs.source = 'workday' AND excluded.source = 'eightfold' THEN excluded.source ELSE jobs.source END,
    sources = CASE WHEN list_contains(jobs.sources, excluded.source) THEN jobs.sources
                   ELSE list_append(jobs.sources, excluded.source) END,
    description = CASE WHEN NOT jobs.complete AND excluded.complete THEN excluded.description ELSE jobs.description END,
    work_mode = CASE WHEN jobs.work_mode = 'unknown' THEN excluded.work_mode ELSE jobs.work_mode END,
    schedule = CASE WHEN jobs.schedule = 'unknown' THEN excluded.schedule ELSE jobs.schedule END,
    weekly_hours = coalesce(jobs.weekly_hours, excluded.weekly_hours),
    salary_min = coalesce(jobs.salary_min, excluded.salary_min),
    salary_max = coalesce(jobs.salary_max, excluded.salary_max),
    salary_currency = coalesce(jobs.salary_currency, excluded.salary_currency),
    salary_period = coalesce(jobs.salary_period, excluded.salary_period),
    complete = jobs.complete OR excluded.complete
"""


def connect(path: Path = DB_PATH, wait: float = 0) -> duckdb.DuckDBPyConnection:
    """DuckDB admite un solo proceso escritor a la vez. Con `wait` > 0 reintenta hasta esos segundos si otro
    proceso (la ingesta o el bot) tiene la base abierta."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            conn = duckdb.connect(str(path))
            break
        except duckdb.IOException as e:
            if "lock" not in str(e).lower() or time.monotonic() >= deadline:
                raise
            time.sleep(1)
    conn.execute(SCHEMA)
    conn.execute(MIGRATIONS)
    number_new(conn)
    return conn


def number_new(conn) -> None:
    """Da su número fijo a las ofertas que aún no lo tienen, por orden de llegada."""
    conn.execute("""
        UPDATE jobs SET n = t.n FROM (
            SELECT id_hash, nextval('job_number') AS n FROM (
                SELECT id_hash FROM jobs WHERE n IS NULL ORDER BY ingested_at, id_hash)) t
        WHERE jobs.id_hash = t.id_hash""")


def known_urls(path: Path = DB_PATH) -> frozenset:
    """URLs guardadas con descripción; a las que no la tienen se les vuelve a pedir (abre y cierra la base enseguida para no bloquear al bot)."""
    if not path.exists():
        return frozenset()
    conn = connect(path, wait=60)
    try:
        return frozenset(u for (u,) in conn.execute("SELECT url FROM jobs WHERE complete").fetchall())
    finally:
        conn.close()


def save(conn, jobs: list[Job], source: str, error: str | None = None) -> dict:
    """Guarda un lote. Devuelve el resumen de la ingesta (también queda en ingest_runs)."""
    known_urls = dict(conn.execute("SELECT url, id_hash FROM jobs WHERE url IN (SELECT unnest(?))",
                                   [[j.url for j in jobs]]).fetchall()) if jobs else {}
    by_url: dict[str, str] = {}
    batch: dict[str, Job] = {}
    for job in jobs:
        # Segunda llave: la misma URL canónica es la misma oferta aunque el texto haya cambiado (p. ej. el título)
        job.id_hash = known_urls.get(job.url) or by_url.setdefault(job.url, job.id_hash)
        # dentro del lote, la versión completa gana a la incompleta
        if job.id_hash not in batch or (job.complete and not batch[job.id_hash].complete):
            batch[job.id_hash] = job
    existing = set()
    if batch:
        ids = list(batch)
        existing = {r[0] for r in conn.execute("SELECT id_hash FROM jobs WHERE id_hash IN (SELECT unnest(?))",
                                               [ids]).fetchall()}
        _load_batch(conn, [job.to_row() for job in batch.values()])
        conn.execute(UPSERT)
        number_new(conn)
    summary = {"run_at": datetime.now(timezone.utc), "source": source, "fetched": len(jobs),
               "unique_in_batch": len(batch), "inserted": len(batch) - len(existing), "updated": len(existing),
               "error": error}
    conn.execute("INSERT INTO ingest_runs VALUES (?, ?, ?, ?, ?, ?, ?)", list(summary.values()))
    return summary


def _load_batch(conn, rows: list[dict]) -> None:
    """Carga el lote en la tabla temporal `batch` con los mismos tipos que `jobs`."""
    conn.execute("CREATE OR REPLACE TEMP TABLE batch AS "
                 f"SELECT {', '.join(COLUMNS)} FROM jobs LIMIT 0")
    placeholders = ", ".join("?" * len(COLUMNS))
    conn.executemany(f"INSERT INTO batch VALUES ({placeholders})", [[r[c] for c in COLUMNS] for r in rows])


def export_parquet(conn, out_dir: Path = PARQUET_DIR) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    tables = {r[0] for r in conn.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    for table in [t for t in ("jobs", "ingest_runs", "job_roles", "job_skills") if t in tables]:
        path = out_dir / f"{table}.parquet"
        conn.execute(f"COPY {table} TO '{path}' (FORMAT parquet)")
        paths.append(str(path))
    return paths
