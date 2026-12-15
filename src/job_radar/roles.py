"""Assigns each offer to ONE role family of the radar (config/roles.yaml), by its title.

Rules:
  1. Families are tried in YAML order; the first match wins.
  2. A family matches if the title contains any `include` term (whole word, case-insensitive) and none of its
     `exclude`. If an exclude matches, the next family is tried.
  3. If none matches, the offer is "other" and stays out of the radar.
"""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from job_radar.config import ROOT
from job_radar.skills import alias_pattern

ROLES_FILE = ROOT / "config" / "roles.yaml"               # the starting ones (in git)
ROLES_LOCAL = ROOT / "config" / "roles.local.yaml"        # yours, after editing them from the bot (not in git)
FIELDS = {"titles": "include", "exclude": "exclude", "searches": "queries"}
GENERAL = {"titles": "keep_titles", "searches": "queries"}   # "general": they belong to no family
OTHER = "other"
LANGUAGES = {"en": "English", "es": "Spanish"}


@dataclass(frozen=True)
class Role:
    key: str                           # "qa_sdet"
    label: str                         # "QA / SDET"
    include: tuple[re.Pattern, ...]
    exclude: tuple[re.Pattern, ...]


def _read(path: Path | None) -> dict:
    path = path or (ROLES_LOCAL if ROLES_LOCAL.exists() else ROLES_FILE)
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def edit(family: str, field: str, add: list[str] = (), remove: list[str] = ()) -> list[str]:
    """Adds/removes terms of a family (or of "general") and saves to roles.local.yaml. Returns the new list.
    A family that does not exist is created when you add titles to it."""
    data, family = _read(None), family.strip().lower()
    if family == "general":
        if field not in GENERAL:
            raise ValueError("“general” only has titles and searches")
        spec, key = data, GENERAL[field]
    else:
        if field not in FIELDS:
            raise ValueError(f"field “{field}”: use {', '.join(FIELDS)}")
        if family not in (data.get("roles") or {}) and not (field == "titles" and add):
            raise ValueError(f"there is no family “{family}” (to create it, add titles to it)")
        spec, key = data.setdefault("roles", {}).setdefault(family, {"label": family}), FIELDS[field]
    current = list(spec.get(key) or [])
    lower = {t.lower() for t in remove}
    current = [t for t in current if t.lower() not in lower] + [t for t in add if t.lower() not in {c.lower() for c in current}]
    if family != "general" and key == "include" and not current:
        raise ValueError("a family needs at least one title (to remove it: /family key delete)")
    spec[key] = current
    _save(data)
    return current


def remove_family(family: str) -> bool:
    data = _read(None)
    if (data.get("roles") or {}).pop(family.strip().lower(), None) is None:
        return False
    _save(data)
    return True


def _save(data: dict) -> None:
    load_roles(None, data)       # validates before saving
    ROLES_LOCAL.write_text("# Your families, edited from the bot (/families). Overrides roles.yaml. Not in git.\n"
                           + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120), encoding="utf-8")


def search_languages(data: dict | None = None) -> list[str]:
    """Languages of the search words (/language in the bot). Both by default."""
    return (_read(None) if data is None else data).get("search_languages") or list(LANGUAGES)


def set_search_languages(codes: list[str]) -> None:
    data = _read(None)
    data["search_languages"] = codes
    _save(data)


def _in_search_languages(terms: list[str], data: dict) -> list[str]:
    """Without the words that only belong to a language you did not choose (`only_in` in roles.yaml)."""
    only_in = data.get("only_in") or _read(ROLES_FILE).get("only_in") or {}     # an older roles.local.yaml lacks it
    chosen = search_languages(data)
    dropped = {t.lower() for code, words in only_in.items() if code not in chosen for t in words}
    return [t for t in dict.fromkeys(terms) if t.lower() not in dropped]


def title_terms(path: Path | None = None) -> list[str]:
    """Title filter of the ingest: the `include` of every family plus `keep_titles`."""
    data = _read(path)
    terms = [t for spec in (data.get("roles") or {}).values() for t in spec.get("include", [])]
    return _in_search_languages([*terms, *(data.get("keep_titles") or [])], data)


def board_queries(path: Path | None = None) -> list[str]:
    """Searches on the job boards: each family's `queries` plus the general ones."""
    data = _read(path)
    queries = [q for spec in (data.get("roles") or {}).values() for q in spec.get("queries", [])]
    return _in_search_languages([*queries, *(data.get("queries") or [])], data)


def load_roles(path: Path | None = None, raw: dict | None = None) -> list[Role]:
    """Reads the YAML and returns the families in order, with their terms compiled."""
    data = (raw if raw is not None else _read(path)).get("roles") or {}
    roles = []
    for key, spec in data.items():
        include = tuple(alias_pattern(term) for term in spec.get("include", []))
        if not include:
            raise ValueError(f"roles.yaml: '{key}' has no terms in include")
        exclude = tuple(alias_pattern(term) for term in spec.get("exclude", []))
        roles.append(Role(str(key), spec.get("label", key), include, exclude))
    return roles


def assign_role(title: str, roles: list[Role] | None = None) -> str:
    """`key` of the first family that matches the title, or OTHER."""
    if not title:
        return OTHER
    if roles is None:
        roles = load_roles()
    for role in roles:
        if any(p.search(title) for p in role.include) and not any(p.search(title) for p in role.exclude):
            return role.key
    return OTHER
