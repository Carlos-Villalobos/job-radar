from email.message import EmailMessage

from job_radar import store
from job_radar.normalize import build_job
from job_radar.sources.linkedin_email import parse_message

ALERT = """Your job alert for <strong>QA</strong> in Spain
Automation tester (m/f/d)
T-Systems Iberia
Madrid
This company is actively hiring
View job: https://www.linkedin.com/comm/jobs/view/4300000001/?trackingId=a
----------------------------------------
Ingeniero/A Pruebas De Software - €30.000 Al Año - Remoto
Landra Sistemas
A Coruña

1 school alum
View job: https://www.linkedin.com/comm/jobs/view/4300000002/
----------------------------------------
See all jobs: https://www.linkedin.com/jobs/search
"""


def _message(body: str = ALERT) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"], msg["Date"] = "QA: 2 nuevas ofertas", "Wed, 14 Oct 2026 08:00:00 +0200"
    msg.set_content(body)
    return msg


def test_parse_linkedin_alert():
    jobs = parse_message(_message())
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Automation tester", "T-Systems Iberia", "Madrid"),
        ("Ingeniero/A Pruebas De Software", "Landra Sistemas", "A Coruña")]
    second = jobs[1]
    assert second.work_mode == "remote" and second.salary_min == 30000 and second.salary_currency == "EUR"
    assert second.url == "https://www.linkedin.com/jobs/view/4300000002" and not second.complete
    assert second.posted_at.year == 2026


def test_non_alert_email_gives_nothing():
    assert parse_message(_message("Hola, tienes 3 invitaciones nuevas")) == []


def test_save_twice_does_not_duplicate(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    jobs = parse_message(_message())
    first = store.save(conn, jobs + jobs, "linkedin_email")  # repetidas dentro del mismo lote
    assert (first["fetched"], first["unique_in_batch"], first["inserted"], first["updated"]) == (4, 2, 2, 0)
    second = store.save(conn, parse_message(_message()), "linkedin_email")  # mismo correo otra vez
    assert (second["inserted"], second["updated"]) == (0, 2)
    assert conn.execute("SELECT count(*), count(DISTINCT id_hash) FROM jobs").fetchone() == (2, 2)
    assert conn.execute("SELECT count(*) FROM ingest_runs").fetchone()[0] == 2


def test_complete_version_from_ats_fills_incomplete(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, parse_message(_message()), "linkedin_email")
    ats = build_job(title="Automation Tester", company="T-Systems Iberia S.L.", location="Madrid (Hybrid)",
                    description="Part-time 25 hours per week. Python, Selenium.", source="greenhouse",
                    source_id="99", url="https://boards.greenhouse.io/tsystems/jobs/99", complete=True)
    summary = store.save(conn, [ats], "greenhouse")
    assert summary["inserted"] == 0 and summary["updated"] == 1
    row = conn.execute("SELECT complete, description, schedule, weekly_hours, work_mode, sources FROM jobs "
                       "WHERE company = 'T-Systems Iberia'").fetchone()
    assert row == (True, "Part-time 25 hours per week. Python, Selenium.", "part_time", 25, "hybrid",
                   ["linkedin_email", "greenhouse"])


def test_export_parquet(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, parse_message(_message()), "linkedin_email")
    paths = store.export_parquet(conn, tmp_path / "parquet")
    assert conn.execute(f"SELECT count(*) FROM '{paths[0]}'").fetchone()[0] == 2


def test_company_alumni_noise_and_same_url_is_same_job(tmp_path):
    body = ALERT.replace("This company is actively hiring", "3 company alumni")
    jobs = parse_message(_message(body))
    assert (jobs[0].title, jobs[0].company, jobs[0].location) == ("Automation tester", "T-Systems Iberia", "Madrid")
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, jobs, "linkedin_email")
    renamed = parse_message(_message(body.replace("Automation tester (m/f/d)", "Automation Tester QA")))
    summary = store.save(conn, renamed, "linkedin_email")  # misma URL, título distinto
    assert summary["inserted"] == 0
    assert conn.execute("SELECT count(*), count(DISTINCT url) FROM jobs").fetchone() == (2, 2)
