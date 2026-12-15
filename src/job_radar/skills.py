"""Extracción de skills por diccionario (config/skills.yaml).

Reglas:
  1. Palabra completa con límites propios: no hay letra ni número justo antes ni justo después del alias.
     (\\b no sirve para "c#", "c++" o "node.js").
  2. Sin distinguir mayúsculas en los aliases; las `regex` pueden pedir distinguirlas (case_sensitive).
  3. Una skill cuenta UNA vez por texto, aunque aparezca muchas veces.
  4. `exclude`: si el texto contiene un término excluido, ese término no debe hacer que la skill cuente
     (ej. "NoSQL" no es "SQL"), pero si la skill aparece también por separado, sí cuenta.
  5. El nombre de la empresa que publica no cuenta: en las ofertas de GitLab, "GitLab" es la empresa, no la skill.
"""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from job_radar.config import ROOT
from job_radar.normalize import clean_company

SKILLS_FILE = ROOT / "config" / "skills.yaml"


@dataclass(frozen=True)
class Skill:
    name: str
    category: str
    patterns: tuple[re.Pattern, ...]   # aliases + regex ya compilados
    excludes: tuple[re.Pattern, ...]


# Separadores intercambiables dentro de un alias: "ci/cd" = "CI-CD" = "CI CD"; "apache spark" = "Apache  Spark"
SEPARATORS = re.compile(r"[\s/-]+")
LEFT, RIGHT = r"(?<![a-z0-9])", r"(?![a-z0-9])"


def alias_pattern(alias: str) -> re.Pattern:
    """Alias ("c#", "node.js", "apache spark") -> regex de palabra completa, sin distinguir mayúsculas."""
    parts = [re.escape(part) for part in SEPARATORS.split(alias.strip())]
    return re.compile(LEFT + r"[\s/-]+".join(parts) + RIGHT, re.IGNORECASE)


def load_skills(path: Path = SKILLS_FILE) -> list[Skill]:
    """Lee el YAML y devuelve las skills con sus patrones compilados."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    skills = []
    for name, spec in data.items():
        flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
        patterns = [alias_pattern(a) for a in spec.get("aliases", [])]
        patterns += [re.compile(rx, flags) for rx in spec.get("regex", [])]
        if not patterns:
            raise ValueError(f"skills.yaml: '{name}' no tiene aliases ni regex")
        excludes = [alias_pattern(term) for term in spec.get("exclude", [])]
        skills.append(Skill(str(name), spec["category"], tuple(patterns), tuple(excludes)))
    return skills


def extract_skills(text: str, skills: list[Skill] | None = None, company: str | None = None) -> set[str]:
    """Nombres de las skills que aparecen en `text` (una vez cada una).
    Con `company`, se borra antes su nombre del texto para que la empresa no cuente como skill."""
    if skills is None:
        skills = load_skills()
    if not text:
        return set()
    name = clean_company(company or "")
    if len(name) >= 2:
        text = alias_pattern(name).sub(" ", text)
    found = set()
    for skill in skills:
        clean = text
        for exclude in skill.excludes:          # solo para ESTA skill: "no sql" no cuenta como "sql"
            clean = exclude.sub(" ", clean)
        if any(pattern.search(clean) for pattern in skill.patterns):
            found.add(skill.name)
    return found
