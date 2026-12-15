"""Role assignment tests. The titles come from REAL offers."""
import pytest

from job_radar.roles import OTHER, assign_role, load_roles

ROLES = None


def role(title: str) -> str:
    global ROLES
    ROLES = ROLES or load_roles()
    return assign_role(title, ROLES)


def test_order_is_kept():
    assert [r.key for r in load_roles()] == ["qa_sdet", "automation", "ai_engineering", "python_backend",
                                                 "software_dev"]


@pytest.mark.parametrize("title, expected", [
    # QA wins even if the title mentions data or AI (first family in the YAML)
    ("SDET / QA Engineer (+AI evaluation)", "qa_sdet"),
    ("QA Tester especializado/a en testing de migración de datos", "qa_sdet"),
    ("Prácticas - QA", "qa_sdet"),
    ("Software Quality Assurance Engineer", "qa_sdet"),
    ("Senior Data Engineer - Platform", "other"),                  # data is not a family
    ("Data Engineer PySpark / Databricks – 100% Teletrabajo", "other"),            # "PySpark" is not the word "python"
    ("Python Developer Junior", "python_backend"),
    ("Desarrollador Python", "python_backend"),
    ("Backend Developer (Node.js)", "python_backend"),
    ("API Test Engineer", "qa_sdet"),
    ("Software Engineer in Test - Python", "qa_sdet"),
    ("Automation Engineer", "automation"),
    ("RPA Developer UiPath", "automation"),
    ("Power Automate Developer", "automation"),
    ("Process Automation Specialist", "automation"),
    ("Test Automation Engineer", "qa_sdet"),
    ("Ingeniero de automatización industrial PLC", "other"),
    ("AI Engineer Python", "ai_engineering"),
    ("Gen AI Junior", "ai_engineering"),
    ("Senior Software Engineer - AI Agents & Developer Platform", "ai_engineering"),
    ("Graduate data scientist", "other"),
    ("Senior Growth Data Analyst", "other"),
    ("Ingeniero/a Devops", "software_dev"),
    ("Graduate Software Engineer", "software_dev"),
    ("AI Developer / Software Engineer", "ai_engineering"),   # AI goes before software
])
def test_real_titles(title, expected):
    assert role(title) == expected


@pytest.mark.parametrize("title", [
    "Graduate Programme 2027: Information Security Engineer (Appsec)",   # "security engineer" excluded
    "Treasury Analyst",
    "AI Search Innovation Lead",            # excluded in ai_engineering and fits no other
    "Supplier Quality Engineer",            # industrial quality, not software
    "Product Assurance Engineer",           # "assurance" alone is not QA
    "Accounting Automation Engineer",       # accounting automation, not QA
    "Marketing Automation Specialist",
    "",
])
def test_other(title):
    assert role(title) == OTHER


def test_case_and_whole_word():
    assert role("qa automation engineer") == "qa_sdet"
    assert role("Aqua Engineer") == OTHER   # "qa" inside "Aqua" does not count


# ---- more cases ----


def test_data_titles_stay_out_of_python_but_ml_with_data_is_ai():
    roles = load_roles()
    for title in ("Data Engineer | Databricks & Python", "Ingeniero de datos Python"):
        assert assign_role(title, roles) == OTHER, title
    assert assign_role("Data & Machine Learning Engineer", roles) == "ai_engineering"   # ML asks for data: it counts
    assert assign_role("Python Developer", roles) == "python_backend"
    assert assign_role("Machine Learning Engineer", roles) == "ai_engineering"


def test_focus_comes_from_roles_yaml(tmp_path, monkeypatch):
    """Removing a family from roles.yaml also removes its title filter and its board searches."""
    import yaml
    from job_radar import roles
    from job_radar.sources import ats
    data = yaml.safe_load(roles.ROLES_FILE.read_text(encoding="utf-8"))
    assert "uipath" in ats.load_config()["filters"]["title_include"]
    assert "uipath" in ats.load_config()["boards"]["queries"]
    del data["roles"]["automation"]
    path = tmp_path / "roles.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(roles, "ROLES_FILE", path)
    config = ats.load_config()
    assert "uipath" not in config["filters"]["title_include"] and "uipath" not in config["boards"]["queries"]
    assert "qa" in config["filters"]["title_include"] and "prácticas informática" in config["boards"]["queries"]
