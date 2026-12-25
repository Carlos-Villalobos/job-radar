import pytest

from job_radar.normalize import (build_job, canonical_url, clean_title, make_id_hash, salary, schedule,
                                 work_mode)


def test_same_job_from_two_sources_gets_same_id():
    linkedin = make_id_hash("Automation tester (m/f/d)", "T-Systems Iberia S.L.", "Madrid, Comunidad de Madrid, España")
    ats = make_id_hash("Automation Tester", "T-Systems Iberia", "Madrid (Hybrid)")
    assert linkedin == ats


def test_different_city_or_company_changes_id():
    base = make_id_hash("QA Engineer", "Acme", "Madrid")
    assert base != make_id_hash("QA Engineer", "Acme", "Barcelona")
    assert base != make_id_hash("QA Engineer", "Other", "Madrid")


@pytest.mark.parametrize("raw, clean", [
    ("Ingeniero/A Pruebas De Software - €30.000 Al Año - Remoto", "Ingeniero/A Pruebas De Software"),
    ("Performance QA Analytst | €40K - €42K", "Performance QA Analytst"),
    ("Software Engineer Intern (x/f/m)", "Software Engineer Intern"),
    ("QA Engineer", "QA Engineer"),
])
def test_clean_title(raw, clean):
    assert clean_title(raw) == clean


def test_canonical_url_strips_tracking():
    assert canonical_url("https://www.linkedin.com/comm/jobs/view/4300000002/?trackingId=abc&refId=x") == \
        "https://www.linkedin.com/jobs/view/4300000002"
    assert canonical_url("https://Jobs.Lever.co/acme/123/?utm_source=x&lever-origin=applied") == \
        "https://jobs.lever.co/acme/123?lever-origin=applied"


@pytest.mark.parametrize("texts, mode", [
    (("QA Engineer", "Madrid (Hybrid)", ""), "hybrid"),
    (("Ingeniero de pruebas - Remoto", "A Coruña", ""), "remote"),
    (("Tester", "Madrid", "Trabajo 100% presencial en oficina"), "onsite"),
    (("Tester", "Madrid", ""), "unknown"),
])
def test_work_mode(texts, mode):
    assert work_mode(*texts) == mode


@pytest.mark.parametrize("text, expected", [
    ("Jornada parcial de 20 horas semanales", ("part_time", 20)),
    ("Full-time position", ("full_time", None)),
    ("40 h/semana", ("full_time", 40)),
    ("Working student (Werkstudent)", ("part_time", None)),
    ("Sin datos", ("unknown", None)),
])
def test_schedule(text, expected):
    assert schedule(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Ingeniero - €30.000 Al Año - Remoto", (30000, 30000, "EUR", "year")),
    ("Performance QA | €40K - €42K", (40000, 42000, "EUR", "year")),
    ("Audio Engineer | $35/hr | Remote", (35, 35, "USD", "hour")),
    ("Salario 1.500 € al mes", (1500, 1500, "EUR", "month")),
    ("Experiencia de 3 años en 2024", (None, None, None, None)),
])
def test_salary(text, expected):
    assert salary(text) == expected


def test_salary_is_not_searched_in_the_description():
    ad = dict(title="Full Stack Engineer", company="Wayflyer", location="Europe", source="x", source_id="1", url="https://a",
              description="We've deployed over $6bn to thousands of businesses", complete=True)
    assert build_job(**ad).salary_min is None
    assert build_job(**ad, salary_text="35.000 € al año").salary_min == 35000


def test_build_job_requires_title_and_url():
    with pytest.raises(ValueError):
        build_job(title="", company="A", location="", description="", source="x", source_id="1",
                  url="https://a", complete=False)
