"""Score against a sample profile (conftest.PROFILE): each rule with its case."""
from conftest import PROFILE
from job_radar import digest, radar, scoring, store
from job_radar.normalize import build_job


def job(title="QA Engineer", location="Madrid", description="", work_mode="unknown", schedule="unknown",
        hours=None, complete=None, salary=(None, None, None, None)):
    return {"title": title, "location": location, "description": description, "work_mode": work_mode,
            "schedule": schedule, "weekly_hours": hours, "complete": bool(description) if complete is None else complete,
            "salary_min": salary[0], "salary_max": salary[1], "salary_currency": salary[2], "salary_period": salary[3]}


def score(j, role="qa_sdet", skills=()):
    return scoring.score(j, role, set(skills), PROFILE)


def test_qa_with_matching_skills_is_high():
    points, notes = score(job(description="x" * 300, work_mode="remote"), skills={"python", "selenium", "sql", "jira"})
    assert points == 8 and "Tienes: python, selenium, sql" in notes[0]       # 5 + 3 skills


def test_email_alert_without_description():
    assert score(job())[0] == 6                                    # your area: over the threshold
    assert score(job(title="Data Engineer"), role="data_engineering")[0] == 4   # adjacent with no data: does not pass


def test_adjacent_needs_skills_to_pass():
    desc = "x" * 300
    assert score(job("Data Engineer", description=desc, work_mode="remote"), "data_engineering", {"python", "sql"})[0] == 4
    assert score(job("Data Engineer", description=desc, work_mode="remote"), "data_engineering",
                 {"python", "sql", "selenium"})[0] == 6
    assert score(job("Data Engineer", description=desc, work_mode="remote"), "data_engineering", {"spark", "scala"})[0] == 3


def test_other_roles_never_pass():
    assert score(job("Treasury Analyst", description="x" * 300), role="other", skills={"python", "sql"})[0] < 5


def test_seniority_and_internships():
    assert score(job("Senior Data Engineer"), "data_engineering")[0] <= 3
    assert score(job("Senior QA Engineer"))[0] == 5
    assert score(job("Prácticas QA"))[0] == 7
    assert score(job("Junior QA Engineer"))[0] == 7


def test_location_caps():
    assert score(job(location="Barcelona", work_mode="hybrid"))[0] == 2
    assert score(job(location="Barcelona"))[0] == 4                   # someone else's city, work mode not confirmed
    assert score(job("QA Engineer | Teletrabajo", location="Barcelona"))[0] == 6
    assert score(job(location="United States (Remote)", work_mode="remote"))[0] == 2
    assert score(job(location="Europe", work_mode="remote"))[0] == 6


def test_language_and_salary_caps():
    assert score(job("QA Engineer (German Speaker)"))[0] == 3
    assert score(job(description="Fluent in French is required. " * 10))[0] == 3
    low = job(description="x" * 300, salary=(9000, 9000, "EUR", "year"))
    points, notes = score(low, skills={"python", "selenium"})
    assert points == 4 and any("Salary below" in n for n in notes)


def test_full_time_is_flagged_not_hidden():
    points, notes = score(job(schedule="full_time"))
    assert points == 6 and any("over your 30 h" in n for n in notes)


def test_red_flags():
    assert score(job(description="Commission-only role, great upside! " * 10))[0] == 0


def make_db(tmp_path):
    conn = store.connect(tmp_path / "jobs.duckdb")
    desc = "We need Python, Selenium and SQL for test automation. " * 6

    def j(title, n, location="Madrid", description=desc):
        return build_job(title=title, company="Acme", location=location, description=description, source="greenhouse",
                         source_id=str(n), url=f"https://example.com/{n}", complete=bool(description))
    store.save(conn, [j("QA Automation Engineer", 1), j("Senior Data Architect", 2),
                      j("QA Engineer", 3, location="Barcelona, Spain"), j("Treasury Analyst", 4)], "test")
    return conn


def test_digest_only_sends_offers_above_threshold(tmp_path, profile):
    conn = make_db(tmp_path)
    result = digest.send_daily(conn, None, None, dry_run=True)
    assert result["sent"] == 1 and "QA Automation Engineer" in result["message"]
    assert "🟢 <b>9</b>" in result["message"] and "· 1 offer ≥ 5 · 1 pending" in result["message"]
    assert "🟢 <b>9</b> #" in result["message"]


def test_without_profile_digest_works_as_before(tmp_path):
    conn = make_db(tmp_path)
    result = digest.send_daily(conn, None, None, dry_run=True)
    assert result["sent"] == 2 and "/10</b>" not in result["message"]             # radar families, without "Senior"


def test_alerts_only_very_good_and_once(tmp_path, profile):
    class Client:
        sent = []

        def send_message(self, chat_id, text, keyboard=None):
            self.sent.append(text)
            return {"message_id": 1}
    conn = make_db(tmp_path)
    radar.refresh(conn)
    client = Client()
    assert digest.send_alerts(conn, client, 42) == 1 and "very good" in client.sent[0]
    assert digest.send_alerts(conn, client, 42) == 0                          # not repeated


def test_skills_from_cv_uses_same_extractor():
    cv = "QA Engineer. Python (Pandas), SQL (MySQL), Selenium WebDriver y Azure DevOps. Ciclo de regresión."
    assert scoring.skills_from_cv(cv, extra=["regression testing"], exclude=["azure"]) == [
        "azure devops", "mysql", "pandas", "python", "regression testing", "selenium", "sql"]


def test_skills_from_cv_rejects_unknown_names():
    import pytest
    with pytest.raises(ValueError, match="not in config/skills.yaml"):
        scoring.skills_from_cv("Python", extra=["cobol antiguo"])


def test_update_profile_keeps_the_rest_of_the_file(tmp_path):
    path, cv = tmp_path / "profile.yaml", tmp_path / "cv.md"
    path.write_text("# mi perfil\nmin_score: 6\nskills_exclude: [azure]\nskills: [java,\n         go]\ncities: [Madrid]\n")
    cv.write_text("Python, SQL y Azure DevOps")
    skills, added, removed = scoring.update_profile_skills(cv, path)
    text = path.read_text()
    assert skills == ["azure devops", "python", "sql"] and removed == ["go", "java"]
    assert text.startswith("# mi perfil\nmin_score: 6\n") and "cities: [Madrid]" in text and "go]" not in text


def test_excluded_languages_only_when_alone():
    desc = job(description="x" * 300, work_mode="remote")
    assert score(desc, skills={"selenium", "test automation"})[0] == 7
    only_java = scoring.score(desc, "qa_sdet", {"selenium", "test automation", "java"}, PROFILE, {"java"})
    assert only_java[0] == 3 and "Only asks for languages you excluded: java" in only_java[1]
    java_or_python = scoring.score(desc, "qa_sdet", {"selenium", "java", "python"}, PROFILE, {"java", "python"})
    assert java_or_python[0] >= 5


def test_excluded_language_in_title_of_email_alert(tmp_path, profile):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, [build_job(title=t, company="Acme", location="Madrid", description="", source="linkedin_email",
                                source_id=str(i), url=f"https://example.com/l{i}", complete=False)
                      for i, t in enumerate(["QA Automation Java", "QA Automation Python", "QA Engineer"])], "t")
    radar.refresh(conn)
    scores = dict(conn.execute("SELECT j.title, s.score FROM jobs j JOIN job_scores s USING (id_hash)").fetchall())
    assert scores == {"QA Automation Java": 3, "QA Automation Python": 6, "QA Engineer": 6}


def test_azure_devops_is_not_the_azure_cloud():
    from job_radar.skills import extract_skills
    assert extract_skills("We track work in Azure DevOps") == {"azure devops"}
    assert extract_skills("Deploy on Azure; CI in Azure DevOps") >= {"azure", "azure devops"}
    assert "page object model" not in extract_skills("Maven pom.xml")


def test_top_company_technical_jobs_never_fall_below_min_score():
    profile = {**PROFILE, "top_companies": ["HP", "Google"]}

    def top(title, role, company="google", **kw):
        return scoring.score({**job(title, **kw), "company": company}, role, set(), profile)
    points, notes = top("Applied AI Engineer", "ai_engineering")
    assert points == profile["min_score"] and notes[0] == "⭐ Top company"
    assert top("QA Engineer", "qa_sdet")[0] == 6                                       # does not lower what was already better
    assert top("Applied AI Engineer", "ai_engineering", company="HP España")[0] == 4   # exact name only
    assert top("Account Executive", "other")[0] < 5
    assert top("Senior Data Engineer", "data_engineering")[0] < 5
    assert top("Data Engineer", "data_engineering", location="Guadalajara, Mexico, Spain", work_mode="onsite")[0] <= 2
    assert top("Data Engineer with fluent German", "data_engineering")[0] <= 3
    assert top("Data Engineer (unpaid)", "data_engineering")[0] == 0


def test_software_development_engineer_is_software():
    roles = radar.load_roles()
    for title in ("Software Development Engineer – 2026", "2027 Software Dev Engineer Intern - Spain"):
        assert radar.assign_role(title, roles) == "software_dev"
    assert radar.assign_role("SDET (Software Development Engineer in Test)", roles) == "qa_sdet"
