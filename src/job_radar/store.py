"""Storage in DuckDB (queryable with SQL) with a Parquet copy.

Deduplication: `id_hash` is the primary key. If an offer already exists, only `last_seen_at` is updated, the source
is added to `sources` and, if the new version is complete and the saved one is not, its data is completed.
"""
import os
import shutil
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
    source VARCHAR NOT NULL,          -- first source that brought it
    source_id VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    complete BOOLEAN NOT NULL,
    posted_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ NOT NULL, -- first time it was saved
    last_seen_at TIMESTAMPTZ NOT NULL,
    sources VARCHAR[] NOT NULL,       -- every source where it appeared
    status VARCHAR NOT NULL DEFAULT 'nueva'   -- see tracker.STATUSES
);
CREATE TABLE IF NOT EXISTS ingest_runs (
    run_at TIMESTAMPTZ NOT NULL,
    source VARCHAR NOT NULL,
    fetched INTEGER NOT NULL,         -- offers read (with repeats)
    unique_in_batch INTEGER NOT NULL,
    inserted INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    error VARCHAR
);
-- Tracker (older databases get it through the migration below)
CREATE SEQUENCE IF NOT EXISTS job_number START 1;
CREATE TABLE IF NOT EXISTS job_scores (     -- derived: scoring.build rebuilds it on every run
    id_hash VARCHAR PRIMARY KEY, score INTEGER NOT NULL, notes VARCHAR[] NOT NULL
);
CREATE TABLE IF NOT EXISTS digest_items (   -- offers already sent in a digest (not repeated)
    id_hash VARCHAR PRIMARY KEY,
    sent_at TIMESTAMPTZ NOT NULL,
    message_id BIGINT
);
"""

# Changes on existing databases. Each statement is idempotent: they can run on every connection.
MIGRATIONS = """
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS n BIGINT;            -- fixed number for the bot: /show 123
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS notes VARCHAR;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS status_at TIMESTAMPTZ; -- last status change
UPDATE jobs SET status = 'postulada' WHERE status = 'aplicada';  -- earlier name
"""

UPSERT = f"""
INSERT INTO jobs ({", ".join(COLUMNS)}, last_seen_at, sources)
SELECT {", ".join(COLUMNS)}, ingested_at, [source] FROM batch
ON CONFLICT (id_hash) DO UPDATE SET
    last_seen_at = excluded.ingested_at,
    -- the same source provides its latest location (e.g. if the way it is read improved)
    location = CASE WHEN excluded.source = jobs.source AND excluded.location <> ''
                         AND NOT list_contains(jobs.sources, 'manual') THEN excluded.location   -- not if you pasted the ad
                    ELSE jobs.location END,
    -- the company moved to another portal (HP, 2026-12: Workday -> Eightfold): the new link wins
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
    """DuckDB allows a single writer process at a time. With `wait` > 0 it retries for up to that many seconds if
    another process (the ingest or the bot) has the database open."""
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
    """Gives a fixed number to the offers that still lack one, in order of arrival."""
    conn.execute("""
        UPDATE jobs SET n = t.n FROM (
            SELECT id_hash, nextval('job_number') AS n FROM (
                SELECT id_hash FROM jobs WHERE n IS NULL ORDER BY ingested_at, id_hash)) t
        WHERE jobs.id_hash = t.id_hash""")


def known_urls(path: Path = DB_PATH) -> frozenset:
    """URLs saved with a description; those without one are requested again (opens and closes the database right away so the bot is not blocked)."""
    if not path.exists():
        return frozenset()
    conn = connect(path, wait=60)
    try:
        return frozenset(u for (u,) in conn.execute("SELECT url FROM jobs WHERE complete").fetchall())
    finally:
        conn.close()


def save(conn, jobs: list[Job], source: str, error: str | None = None) -> dict:
    """Saves a batch. Returns the ingest summary (also kept in ingest_runs)."""
    known_urls = dict(conn.execute("SELECT url, id_hash FROM jobs WHERE url IN (SELECT unnest(?))",
                                   [[j.url for j in jobs]]).fetchall()) if jobs else {}
    by_url: dict[str, str] = {}
    batch: dict[str, Job] = {}
    for job in jobs:
        # Second key: the same canonical URL is the same offer even if the text changed (e.g. the title)
        job.id_hash = known_urls.get(job.url) or by_url.setdefault(job.url, job.id_hash)
        # within the batch, the complete version beats the incomplete one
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
    """Loads the batch into the temporary table `batch` with the same types as `jobs`."""
    conn.execute("CREATE OR REPLACE TEMP TABLE batch AS "
                 f"SELECT {', '.join(COLUMNS)} FROM jobs LIMIT 0")
    placeholders = ", ".join("?" * len(COLUMNS))
    conn.executemany(f"INSERT INTO batch VALUES ({placeholders})", [[r[c] for c in COLUMNS] for r in rows])


CLOSED_DAYS = 3
# Portals that list every open job (not boards or feeds, which only show the latest)
PORTALS = ("greenhouse", "lever", "ashby", "recruitee", "pinpoint", "workday", "eightfold", "amazon", "oracle", "sitemap", "manfred")


def archive_closed(conn, jobs: list[Job], errors: dict[str, str]) -> tuple[int, int]:
    """After reading the portals (`jobs`, `errors` from ats.fetch): archives the new offers their portal has not listed for
    CLOSED_DAYS days, and brings back those listed again. Only portals read in full in this run, and never the ones you
    marked, annotated or added. status_at stays empty: that tells them from the ones you archive. (archived, back)"""
    read = {(j.source, j.source_id.split(":")[0]) for j in jobs if j.source in PORTALS}
    read = [f"{source}:{name}" for source, name in read if name not in errors and f"{name} ({source})" not in errors]
    back = conn.execute("""UPDATE jobs SET status = 'nueva' WHERE status = 'archivada' AND status_at IS NULL
                           AND last_seen_at >= now() - to_days(?) RETURNING n""", [CLOSED_DAYS]).fetchall()
    closed = conn.execute("""
        UPDATE jobs SET status = 'archivada'
        WHERE status = 'nueva' AND status_at IS NULL AND coalesce(notes, '') = '' AND NOT list_contains(sources, 'manual')
          AND source || ':' || split_part(source_id, ':', 1) IN (SELECT unnest(?::VARCHAR[]))
          AND last_seen_at < now() - to_days(?) RETURNING n""", [read, CLOSED_DAYS]).fetchall()
    return len(closed), len(back)


STALE = """
SELECT j.id_hash, j.n, s.score, j.title, j.company FROM jobs j JOIN job_scores s USING (id_hash)
WHERE s.score < ? AND j.status IN ('nueva', 'archivada') AND j.status_at IS NULL AND coalesce(j.notes, '') = ''
  AND NOT list_contains(j.sources, 'manual')
  -- counted from the last ingest, not from today: nothing goes stale while the machine is off
  AND j.last_seen_at < (SELECT max(run_at) FROM ingest_runs) - to_days(CAST(? AS INTEGER))
ORDER BY s.score DESC, j.n"""


def stale(conn, below: int, days: int) -> list[tuple]:
    """Low-score offers no source has shown for `days` days: (id_hash, n, score, title, company). Never the ones you
    marked, annotated or added yourself."""
    return conn.execute(STALE, [below, days]).fetchall()


def prune(conn, below: int, days: int) -> int:
    """Deletes the stale offers for good. Those still published stay: they would come back in the next ingest."""
    ids = [row[0] for row in stale(conn, below, days)]
    if ids:
        conn.begin()
        try:
            for table in ("job_scores", "job_roles", "job_skills", "digest_items", "jobs"):
                conn.execute(f"DELETE FROM {table} WHERE id_hash IN (SELECT unnest(?))", [ids])
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return len(ids)


def compact(path: Path = DB_PATH, min_mb: float = 100) -> tuple[int, int] | None:
    """Rewrites the database without the empty space that every ingest leaves (DuckDB does not give it back). Returns
    (bytes before, after), or None if it is under `min_mb`. The original is only replaced by an identical copy."""
    before = path.stat().st_size
    if before < min_mb * 1e6:
        return None
    copy = path.with_name(path.name + ".compact")
    wal = copy.with_name(copy.name + ".wal")
    copy.unlink(missing_ok=True)
    wal.unlink(missing_ok=True)
    conn = connect(path, wait=120)          # held until the end: nobody else can write meanwhile
    try:
        conn.execute("CHECKPOINT")
        source = conn.execute("SELECT current_database()").fetchone()[0]
        conn.execute(f"ATTACH '{copy}' AS compacted")
        conn.execute(f'COPY FROM DATABASE "{source}" TO compacted')
        conn.execute("CHECKPOINT compacted")
        conn.execute("DETACH compacted")
        # checked on the closed file, as the next program will find it: nothing may be left in its .wal
        if wal.exists():
            raise RuntimeError("the compacted copy was not fully written: the original is kept")
        conn.execute(f"ATTACH '{copy}' AS compacted (READ_ONLY)")
        if _fingerprint(conn, source) != _fingerprint(conn, "compacted"):
            raise RuntimeError("the compacted copy is not identical: the original is kept")
        conn.execute("DETACH compacted")
        conn.execute("PRAGMA disable_checkpoint_on_shutdown")       # the old file is not touched again
        shutil.copymode(path, copy)
        os.replace(copy, path)
    finally:
        conn.close()
        copy.unlink(missing_ok=True)
        wal.unlink(missing_ok=True)
    return before, path.stat().st_size


def _fingerprint(conn, database: str) -> list:
    tables = [t for (t,) in conn.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = ? AND NOT temporary "
                                         "ORDER BY 1", [database]).fetchall()]
    rows = [(t, *conn.execute(f'SELECT count(*), bit_xor(hash(t)) FROM "{database}"."{t}" t').fetchone()) for t in tables]
    return rows + conn.execute("SELECT sequence_name, last_value FROM duckdb_sequences() WHERE database_name = ? ORDER BY 1",
                               [database]).fetchall()


def export_parquet(conn, out_dir: Path = PARQUET_DIR) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    tables = {r[0] for r in conn.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    for table in [t for t in ("jobs", "ingest_runs", "job_roles", "job_skills") if t in tables]:
        path = out_dir / f"{table}.parquet"
        conn.execute(f"COPY {table} TO '{path}' (FORMAT parquet)")
        paths.append(str(path))
    return paths
