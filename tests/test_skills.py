"""Pruebas del extractor. Las frases salen de descripciones REALES de tu base de datos.

Cuando termines los TODO de skills.py, todas deben pasar:  .venv/bin/python -m pytest tests/test_skills.py -v
Después agrega al final al menos 10 casos tuyos (positivos y negativos) para las skills que añadas.
"""
import pytest

from job_radar.skills import alias_pattern, extract_skills, load_skills

SKILLS = None


def found(text: str) -> set[str]:
    global SKILLS
    SKILLS = SKILLS or load_skills()
    return extract_skills(text, SKILLS)


# ---- casos reales de tus 119 descripciones ----

def test_list_of_languages():
    assert {"sql", "r", "python"} <= found("Understanding any coding language is preferred (SQL, R, Python…)")


def test_go_as_verb_is_not_the_language():
    assert "go" not in found("But we've still got a long way to go… fancy joining us?")
    assert "go" not in found("Go from idea to working prototype without waiting for engineering.")


def test_go_in_a_list_is_the_language():
    assert "go" in found("Experience with Python, Go, or Rust.")
    assert "go" in found("Backend services written in Golang")


def test_r_and_d_is_not_r():
    assert "r" not in found("Product and wider R&D teams work together.")


def test_spark_synonyms():
    assert "spark" in found("Familiarity with SQL, Spark, Snowflake, or other data processing technologies.")
    assert "spark" in found("Pipelines in PySpark on Databricks")


def test_nosql_alone_is_not_sql():
    assert "sql" not in found("Experience with NoSQL databases like MongoDB")
    assert "sql" in found("Strong SQL and some NoSQL")


def test_counts_once_per_text():
    assert found("Python, python, PYTHON and more Python") == {"python"}


def test_whole_word_only():
    assert "python" not in found("pythonic is not the same as the skill")
    assert "spark" not in found("We want to sparkle")


@pytest.mark.parametrize("alias, text, hit", [
    ("c#", "Strong C# and .NET", True),
    ("c#", "C programming", False),
    ("node.js", "APIs in Node.js", True),
    ("apache spark", "built on Apache  Spark", True),    # espacios repetidos o saltos de línea siguen contando
    ("ci/cd", "CI-CD pipelines", True),
    ("ci/cd", "CI CD", True),
])
def test_alias_pattern(alias, text, hit):
    assert bool(alias_pattern(alias).search(text)) is hit


def test_company_name_is_not_a_skill():
    text = "At GitLab, we build the DevSecOps platform. GitLab is remote-first."
    assert "gitlab" in found(text)
    assert "gitlab" not in extract_skills(text, load_skills(), company="GitLab")
    assert "gitlab" not in extract_skills("Join Datadog and GitLab", load_skills(), company="GitLab Inc.")
    assert "python" in extract_skills("At GitLab we use Python", load_skills(), company="GitLab")


def test_company_does_not_hide_other_skills():
    assert "datadog" in extract_skills("We monitor with Datadog", load_skills(), company="Celonis")


# ---- TODO: tus casos (al menos 10) ----
