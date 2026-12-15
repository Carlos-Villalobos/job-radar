"""Dictionary-based skill extraction (config/skills.yaml).

Rules:
  1. Whole word with its own boundaries: no letter or digit right before or right after the alias.
     (\\b does not work for "c#", "c++" or "node.js").
  2. Aliases are case-insensitive; the `regex` ones can ask for case sensitivity (case_sensitive).
  3. A skill counts ONCE per text, even if it appears many times.
  4. `exclude`: an excluded term must not make the skill count (e.g. "NoSQL" is not "SQL"), but if the skill
     also appears on its own, it does count.
  5. The name of the hiring company does not count: in GitLab's offers, "GitLab" is the company, not the skill.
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
    patterns: tuple[re.Pattern, ...]   # aliases + regex, already compiled
    excludes: tuple[re.Pattern, ...]


# Interchangeable separators inside an alias: "ci/cd" = "CI-CD" = "CI CD"; "apache spark" = "Apache  Spark"
SEPARATORS = re.compile(r"[\s/-]+")
LEFT, RIGHT = r"(?<![a-z0-9])", r"(?![a-z0-9])"


def alias_pattern(alias: str) -> re.Pattern:
    """Alias ("c#", "node.js", "apache spark") -> whole-word, case-insensitive regex."""
    parts = [re.escape(part) for part in SEPARATORS.split(alias.strip())]
    return re.compile(LEFT + r"[\s/-]+".join(parts) + RIGHT, re.IGNORECASE)


def load_skills(path: Path = SKILLS_FILE) -> list[Skill]:
    """Reads the YAML and returns the skills with their patterns compiled."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    skills = []
    for name, spec in data.items():
        flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
        patterns = [alias_pattern(a) for a in spec.get("aliases", [])]
        patterns += [re.compile(rx, flags) for rx in spec.get("regex", [])]
        if not patterns:
            raise ValueError(f"skills.yaml: '{name}' has no aliases or regex")
        excludes = [alias_pattern(term) for term in spec.get("exclude", [])]
        skills.append(Skill(str(name), spec["category"], tuple(patterns), tuple(excludes)))
    return skills


def extract_skills(text: str, skills: list[Skill] | None = None, company: str | None = None) -> set[str]:
    """Names of the skills that appear in `text` (once each).
    With `company`, its name is removed from the text first so the company does not count as a skill."""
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
        for exclude in skill.excludes:          # only for THIS skill: "no sql" does not count as "sql"
            clean = exclude.sub(" ", clean)
        if any(pattern.search(clean) for pattern in skill.patterns):
            found.add(skill.name)
    return found
