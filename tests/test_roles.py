"""Pruebas de asignación de rol. Los títulos salen de ofertas REALES de tu base de datos."""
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
    # QA gana aunque el título mencione datos o IA (primera familia del YAML)
    ("SDET / QA Engineer (+AI evaluation)", "qa_sdet"),
    ("QA Tester especializado/a en testing de migración de datos", "qa_sdet"),
    ("Prácticas - QA", "qa_sdet"),
    ("Software Quality Assurance Engineer", "qa_sdet"),
    ("Senior Data Engineer - Platform", "other"),                  # datos ya no es familia (2026-12)
    ("Data Engineer PySpark / Databricks – 100% Teletrabajo", "other"),            # "PySpark" no es la palabra "python"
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
    ("AI Developer / Software Engineer", "ai_engineering"),   # IA va antes que software
])
def test_real_titles(title, expected):
    assert role(title) == expected


@pytest.mark.parametrize("title", [
    "Graduate Programme 2027: Information Security Engineer (Appsec)",   # "security engineer" excluido
    "Treasury Analyst",
    "AI Search Innovation Lead",            # excluido en ai_engineering y no encaja en otra
    "Supplier Quality Engineer",            # calidad industrial, no de software
    "Product Assurance Engineer",           # "assurance" sola no es QA
    "Accounting Automation Engineer",       # automatización contable, no QA
    "Marketing Automation Specialist",
    "",
])
def test_other(title):
    assert role(title) == OTHER


def test_case_and_whole_word():
    assert role("qa automation engineer") == "qa_sdet"
    assert role("Aqua Engineer") == OTHER   # "qa" dentro de "Aqua" no cuenta


# ---- TODO: tus casos (al menos 5) ----


def test_data_titles_stay_out_of_python_but_ml_with_data_is_ai():
    roles = load_roles()
    for title in ("Data Engineer | Databricks & Python", "Ingeniero de datos Python"):
        assert assign_role(title, roles) == OTHER, title
    assert assign_role("Data & Machine Learning Engineer", roles) == "ai_engineering"   # ML pide datos: cuenta
    assert assign_role("Python Developer", roles) == "python_backend"
    assert assign_role("Machine Learning Engineer", roles) == "ai_engineering"


def test_focus_comes_from_roles_yaml(tmp_path, monkeypatch):
    """Quitar una familia de roles.yaml quita también su filtro de títulos y sus búsquedas en portales."""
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
