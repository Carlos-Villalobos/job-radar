"""Validaciones de calidad con Great Expectations, sobre la tabla `jobs` y sobre las corridas de ingesta.

- Unicidad: id_hash y URL canónica.
- Campos obligatorios y valores permitidos (modalidad, jornada, fuente).
- Fechas coherentes: publicada ≤ guardada ≤ vista por última vez.
- Rangos: salario mínimo ≤ máximo, horas semanales razonables.
- Volumen esperado: cada fuente debe haber leído al menos N ofertas en las últimas 24 h (una fuente caída se nota).

Cada corrida queda en la tabla `validation_runs`; `python -m job_radar validate` termina con código 1 si algo falla.
"""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("GX_ANALYTICS_ENABLED", "false")
os.environ.setdefault("TQDM_DISABLE", "1")  # sin barras de progreso en los logs del servidor

import great_expectations as gx  # noqa: E402
import pandas as pd  # noqa: E402
from great_expectations.data_context.types.base import ProgressBarsConfig  # noqa: E402

from job_radar.schema import SCHEDULES, WORK_MODES  # noqa: E402
from job_radar.sources import ats, boards  # noqa: E402

KNOWN_SOURCES = ["linkedin_email", "manual", *ats.READERS, *ats.SPECIAL, *boards.READERS]
# Lectura mínima esperada por fuente en 24 h (con 5 ingestas al día, de 09:05 a 20:15). Ajustable si cambian las alertas.
MIN_FETCHED_24H = {"linkedin_email": 1, "ats": 10}

VALIDATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS validation_runs (
    run_at TIMESTAMPTZ NOT NULL,
    suite VARCHAR NOT NULL,
    expectation VARCHAR NOT NULL,
    column_name VARCHAR,
    success BOOLEAN NOT NULL,
    unexpected_count BIGINT,
    detail VARCHAR
);
"""


def _jobs_suite() -> gx.ExpectationSuite:
    e = gx.expectations
    suite = gx.ExpectationSuite(name="jobs")
    for column in ("id_hash", "url"):
        suite.add_expectation(e.ExpectColumnValuesToBeUnique(column=column))
    for column in ("id_hash", "title", "url", "source", "source_id", "work_mode", "schedule", "complete",
                   "ingested_at", "last_seen_at"):
        suite.add_expectation(e.ExpectColumnValuesToNotBeNull(column=column))
    suite.add_expectation(e.ExpectColumnValuesToBeInSet(column="work_mode", value_set=list(WORK_MODES)))
    suite.add_expectation(e.ExpectColumnValuesToBeInSet(column="schedule", value_set=list(SCHEDULES)))
    suite.add_expectation(e.ExpectColumnValuesToBeInSet(column="source", value_set=KNOWN_SOURCES))
    suite.add_expectation(e.ExpectColumnValuesToMatchRegex(column="url", regex=r"^https://"))
    suite.add_expectation(e.ExpectColumnValueLengthsToBeBetween(column="id_hash", min_value=16, max_value=16))
    # Fechas coherentes
    suite.add_expectation(e.ExpectColumnPairValuesAToBeGreaterThanB(
        column_A="ingested_at", column_B="posted_at", or_equal=True, ignore_row_if="either_value_is_missing"))
    suite.add_expectation(e.ExpectColumnPairValuesAToBeGreaterThanB(
        column_A="last_seen_at", column_B="ingested_at", or_equal=True, ignore_row_if="either_value_is_missing"))
    # Rangos
    suite.add_expectation(e.ExpectColumnPairValuesAToBeGreaterThanB(
        column_A="salary_max", column_B="salary_min", or_equal=True, ignore_row_if="either_value_is_missing"))
    suite.add_expectation(e.ExpectColumnValuesToBeBetween(column="weekly_hours", min_value=1, max_value=60))
    # Una oferta marcada como completa debe tener descripción
    suite.add_expectation(e.ExpectColumnValuesToNotBeNull(column="description_if_complete"))
    return suite


def _volume_suite() -> gx.ExpectationSuite:
    suite = gx.ExpectationSuite(name="volume_24h")
    suite.add_expectation(gx.expectations.ExpectColumnPairValuesAToBeGreaterThanB(
        column_A="fetched_24h", column_B="min_expected", or_equal=True))
    return suite


def _jobs_frame(conn) -> pd.DataFrame:
    df = conn.execute("SELECT * EXCLUDE (sources) FROM jobs").df()
    # NULL donde una oferta completa no tiene descripción; texto en el resto (la columna solo existe para validar)
    desc = df["description"].fillna("").str.strip()
    df["description_if_complete"] = desc.where(desc != "", None).where(df["complete"], "n/a")
    for col in ("posted_at", "ingested_at", "last_seen_at"):
        df[col] = pd.to_datetime(df[col], utc=True)
    return df


def _volume_frame(conn, now: datetime) -> pd.DataFrame:
    since = now - timedelta(hours=24)
    rows = conn.execute("""
        SELECT CASE WHEN source = 'linkedin_email' THEN 'linkedin_email' ELSE 'ats' END AS source,
               sum(fetched) AS fetched_24h
        FROM ingest_runs WHERE run_at >= ? GROUP BY 1""", [since]).fetchall()
    seen = dict(rows)
    return pd.DataFrame([{"source": s, "fetched_24h": int(seen.get(s, 0)), "min_expected": m}
                         for s, m in MIN_FETCHED_24H.items()])


def _run(context, name: str, frame: pd.DataFrame, suite: gx.ExpectationSuite):
    asset = context.data_sources.add_pandas(name).add_dataframe_asset(f"{name}_df")
    batch = asset.add_batch_definition_whole_dataframe("all").get_batch(batch_parameters={"dataframe": frame})
    return batch.validate(context.suites.add(suite))


def validate(conn, now: datetime | None = None) -> list[dict]:
    """Ejecuta las dos suites y guarda el resultado. Devuelve una fila por expectativa."""
    now = now or datetime.now(timezone.utc)
    conn.execute(VALIDATION_SCHEMA)
    context = gx.get_context(mode="ephemeral")
    context.variables.progress_bars = ProgressBarsConfig(globally=False, metric_calculations=False)
    rows = []
    jobs = _jobs_frame(conn)
    suites = [("volume_24h", _volume_frame(conn, now), _volume_suite())]
    if len(jobs):  # sin datos no hay nada que validar en la tabla (el volumen sí se revisa)
        suites.insert(0, ("jobs", jobs, _jobs_suite()))
    for name, frame, suite in suites:
        result = _run(context, name, frame, suite)
        for r in result.results:
            kwargs = r.expectation_config.kwargs
            column = kwargs.get("column") or "/".join(filter(None, [kwargs.get("column_A"), kwargs.get("column_B")]))
            unexpected = (r.result or {}).get("unexpected_count")
            examples = (r.result or {}).get("partial_unexpected_list") or []
            if name == "volume_24h" and not r.success:
                failing = frame[frame["fetched_24h"] < frame["min_expected"]]
                examples = [f"{s}: {f} < {m}" for s, f, m in failing[["source", "fetched_24h", "min_expected"]].values]
            rows.append({"run_at": now, "suite": name, "expectation": r.expectation_config.type,
                         "column_name": column, "success": bool(r.success), "unexpected_count": unexpected,
                         "detail": "; ".join(map(str, examples[:5])) or None})
    conn.executemany("INSERT INTO validation_runs VALUES (?, ?, ?, ?, ?, ?, ?)", [list(r.values()) for r in rows])
    return rows
