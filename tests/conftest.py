"""Las pruebas no dependen de tu configuración personal:
  - perfil (config/profile.yaml): por defecto no hay; las de puntuación usan el fixture `profile`.
  - familias (config/roles.yaml): usan tests/fixtures/roles.yaml, una copia fija. Así puedes cambiar tu
    enfoque (quitar o añadir familias) sin romper las pruebas."""
from pathlib import Path

import pytest

from job_radar import roles, scoring
from job_radar.sources import ats

ROLES_FIXTURE = Path(__file__).parent / "fixtures" / "roles.yaml"

PROFILE = {"min_score": 5, "alert_score": 8, "target_roles": ["qa_sdet"],
           "adjacent_roles": ["ai_engineering", "data_engineering", "data_science", "software_dev"],
           "adjacent_min_skills": 3,
           "skills": ["python", "sql", "selenium", "pytest", "test automation"],
           "exclude_languages": ["java", "javascript", "typescript"], "languages": ["es", "en"],
           "cities": ["Salamanca", "Madrid"], "remote": True, "max_weekly_hours": 30, "min_monthly_salary": 1000,
           "internships": True}


@pytest.fixture(autouse=True)
def no_personal_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring, "PROFILE_FILE", tmp_path / "no-profile.yaml")
    monkeypatch.setattr(roles, "ROLES_FILE", ROLES_FIXTURE)
    monkeypatch.setattr(roles, "ROLES_LOCAL", tmp_path / "roles.local.yaml")       # nada de lo editado en el bot
    monkeypatch.setattr(ats, "COMPANIES_FILE", tmp_path / "empresas.yaml")         # ni tus empresas
    monkeypatch.setattr(ats, "LOCAL", tmp_path / "sources.local.yaml")


@pytest.fixture
def profile(tmp_path, monkeypatch):
    import yaml
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(PROFILE))
    monkeypatch.setattr(scoring, "PROFILE_FILE", path)
    return dict(PROFILE)
