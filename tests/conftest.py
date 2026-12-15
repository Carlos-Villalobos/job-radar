"""The tests do not depend on your personal settings:
  - profile (config/profile.yaml): none by default; the scoring tests use the `profile` fixture.
  - families (config/roles.yaml): they use tests/fixtures/roles.yaml, a fixed copy. That way you can change your
    focus (remove or add families) without breaking the tests."""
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
    monkeypatch.setattr(roles, "ROLES_LOCAL", tmp_path / "roles.local.yaml")       # nothing edited in the bot
    monkeypatch.setattr(ats, "COMPANIES_FILE", tmp_path / "empresas.yaml")         # nor your companies
    monkeypatch.setattr(ats, "LOCAL", tmp_path / "sources.local.yaml")


@pytest.fixture
def profile(tmp_path, monkeypatch):
    import yaml
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(PROFILE))
    monkeypatch.setattr(scoring, "PROFILE_FILE", path)
    return dict(PROFILE)
