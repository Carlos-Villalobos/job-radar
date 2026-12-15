from datetime import datetime, timedelta, timezone

from job_radar import store
from job_radar.normalize import build_job
from job_radar.validate import validate

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)


def _job(n: int, **overrides):
    fields = dict(title=f"QA Engineer {n}", company="Acme", location="Madrid", description="Python",
                  source="greenhouse", source_id=str(n), url=f"https://example.com/jobs/{n}", complete=True,
                  posted_at=NOW - timedelta(days=2))
    fields.update(overrides)
    return build_job(**fields)


def _failures(rows):
    return {(r["suite"], r["expectation"], r["column_name"]) for r in rows if not r["success"]}


def test_clean_data_passes(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, [_job(n) for n in range(12)], "ats")  # ≥ 10 leídas: volumen correcto
    store.save(conn, [_job(99, source="linkedin_email", complete=False, description="")], "linkedin_email")
    rows = validate(conn, now=datetime.now(timezone.utc))
    assert _failures(rows) == set() and len(rows) > 15


def test_bad_data_is_detected(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, [_job(1), _job(2)], "ats")
    # Corrompemos a propósito lo que el código normal nunca dejaría pasar
    conn.execute("UPDATE jobs SET url = 'https://example.com/jobs/1' WHERE source_id = '2'")
    conn.execute("UPDATE jobs SET posted_at = ingested_at + INTERVAL 3 DAY WHERE source_id = '1'")
    conn.execute("UPDATE jobs SET salary_min = 50000, salary_max = 30000, weekly_hours = 90 WHERE source_id = '2'")
    conn.execute("UPDATE jobs SET description = '' WHERE source_id = '1'")
    failures = _failures(validate(conn, now=datetime.now(timezone.utc)))
    assert ("jobs", "expect_column_values_to_be_unique", "url") in failures
    assert ("jobs", "expect_column_pair_values_a_to_be_greater_than_b", "ingested_at/posted_at") in failures
    assert ("jobs", "expect_column_pair_values_a_to_be_greater_than_b", "salary_max/salary_min") in failures
    assert ("jobs", "expect_column_values_to_be_between", "weekly_hours") in failures
    assert ("jobs", "expect_column_values_to_not_be_null", "description_if_complete") in failures


def test_volume_check_flags_a_silent_source(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, [_job(n) for n in range(12)], "ats")    # el ATS leyó 12 ≥ 10
    store.save(conn, [], "linkedin_email", error="IMAP caído")  # el correo no leyó nada
    rows = validate(conn, now=datetime.now(timezone.utc))
    volume = [r for r in rows if r["suite"] == "volume_24h"][0]
    assert not volume["success"] and "linkedin_email: 0 < 1" in volume["detail"]
    stored = conn.execute("SELECT count(*), count(*) FILTER (WHERE NOT success) FROM validation_runs").fetchone()
    assert stored[0] == len(rows) and stored[1] == 1
