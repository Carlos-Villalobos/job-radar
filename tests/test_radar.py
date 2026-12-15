"""Radar: roles + skills sobre una base temporal con ofertas inventadas."""
from job_radar import radar, store
from job_radar.normalize import build_job
from job_radar.roles import Role
from job_radar.skills import alias_pattern


def job(title, company, description="", complete=True, n=1):
    return build_job(title=title, company=company, location="Madrid", description=description,
                     source="greenhouse" if complete else "linkedin_email", source_id=str(n),
                     url=f"https://example.com/jobs/{n}", complete=complete)


def make_db(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, [
        job("QA Automation Engineer", "Acme", "We test with Python, Pytest and Selenium. Python again.", n=1),
        job("QA Engineer", "Beta", complete=False, n=2),                       # correo: sin descripción
        job("Senior Python Developer", "GitLab", "SQL and Spark. GitLab is remote-first.", n=3),
        job("Treasury Analyst", "Acme", "Excel and SQL", n=4),                 # other: no entra en el radar
    ], "test")
    return conn


def test_build_assigns_roles_and_skills(tmp_path):
    conn = make_db(tmp_path)
    summary = radar.build(conn)
    assert summary == {"jobs": 4, "in_radar": 3, "with_skills": 2, "mentions": 5}
    roles = dict(conn.execute("SELECT j.title, r.role FROM jobs j JOIN job_roles r USING (id_hash)").fetchall())
    assert roles == {"QA Automation Engineer": "qa_sdet", "QA Engineer": "qa_sdet",
                     "Senior Python Developer": "python_backend", "Treasury Analyst": "other"}
    skills = {s for (s,) in conn.execute("SELECT skill FROM job_skills").fetchall()}
    assert skills == {"python", "pytest", "selenium", "sql", "spark"}   # sin "gitlab" (es la empresa) ni "excel"


def test_build_is_idempotent(tmp_path):
    conn = make_db(tmp_path)
    assert radar.build(conn) == radar.build(conn)


def test_changing_roles_reclassifies_history(tmp_path):
    conn = make_db(tmp_path)
    radar.build(conn)
    finance = Role("finance", "Finanzas", (alias_pattern("treasury"),), ())
    radar.build(conn, roles=[finance])
    assert conn.execute("SELECT count(*) FROM job_roles WHERE role = 'finance'").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM job_roles WHERE role = 'qa_sdet'").fetchone()[0] == 0


def test_report_uses_described_jobs_for_pct(tmp_path):
    conn = make_db(tmp_path)
    radar.build(conn)
    qa = radar.report(conn, role="qa_sdet")[0]
    assert (qa["jobs"], qa["described"], qa["reliable"]) == (2, 1, False)
    assert [(s["skill"], s["pct"]) for s in qa["skills"]] == [("pytest", 1.0), ("python", 1.0), ("selenium", 1.0)]


def test_report_lists_every_role_in_yaml_order(tmp_path):
    conn = make_db(tmp_path)
    radar.build(conn)
    rows = radar.report(conn, top=1)
    assert [r["role"] for r in rows] == ["qa_sdet", "automation", "ai_engineering", "python_backend", "software_dev"]
    assert rows[2]["jobs"] == 0 and rows[2]["skills"] == []
    assert len(rows[0]["skills"]) == 1
