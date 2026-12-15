"""Asignación de cada oferta a UNA familia de roles del radar (config/roles.yaml), según su título.

Reglas:
  1. Las familias se prueban en el orden del YAML; la primera que coincide gana.
  2. Una familia coincide si el título contiene algún término de `include` (palabra completa, sin importar
     mayúsculas) y ninguno de su `exclude`. Si un exclude coincide, se sigue probando la siguiente familia.
  3. Si ninguna coincide, la oferta es "other" y no entra en el radar.
"""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from job_radar.config import ROOT
from job_radar.skills import alias_pattern

ROLES_FILE = ROOT / "config" / "roles.yaml"               # las de partida (en git)
ROLES_LOCAL = ROOT / "config" / "roles.local.yaml"        # las tuyas tras editarlas desde el bot (fuera de git)
FIELDS = {"titulos": "include", "excluir": "exclude", "busquedas": "queries"}
GENERAL = {"titulos": "keep_titles", "busquedas": "queries"}   # «general»: no son de una familia
OTHER = "other"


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
    """Añade/quita términos de una familia (o de «general») y guarda en roles.local.yaml. Devuelve la lista nueva.
    Una familia que no existe se crea al añadirle títulos."""
    data, family = _read(None), family.strip().lower()
    if family == "general":
        if field not in GENERAL:
            raise ValueError("en «general» solo hay titulos y busquedas")
        spec, key = data, GENERAL[field]
    else:
        if field not in FIELDS:
            raise ValueError(f"campo «{field}»: usa {', '.join(FIELDS)}")
        if family not in (data.get("roles") or {}) and not (field == "titulos" and add):
            raise ValueError(f"no hay familia «{family}» (para crearla, añádele titulos)")
        spec, key = data.setdefault("roles", {}).setdefault(family, {"label": family}), FIELDS[field]
    current = list(spec.get(key) or [])
    lower = {t.lower() for t in remove}
    current = [t for t in current if t.lower() not in lower] + [t for t in add if t.lower() not in {c.lower() for c in current}]
    if family != "general" and key == "include" and not current:
        raise ValueError("una familia necesita al menos un título (para quitarla: /familia clave borrar)")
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
    load_roles(None, data)       # valida antes de guardar
    ROLES_LOCAL.write_text("# Tus familias, editadas desde el bot (/familias). Manda sobre roles.yaml. No va a git.\n"
                           + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120), encoding="utf-8")


def title_terms(path: Path | None = None) -> list[str]:
    """Filtro de títulos de la ingesta: los `include` de todas las familias más `keep_titles`."""
    data = _read(path)
    terms = [t for spec in (data.get("roles") or {}).values() for t in spec.get("include", [])]
    return list(dict.fromkeys([*terms, *(data.get("keep_titles") or [])]))


def board_queries(path: Path | None = None) -> list[str]:
    """Búsquedas en los portales de empleo: las `queries` de cada familia más las generales."""
    data = _read(path)
    queries = [q for spec in (data.get("roles") or {}).values() for q in spec.get("queries", [])]
    return list(dict.fromkeys([*queries, *(data.get("queries") or [])]))


def load_roles(path: Path | None = None, raw: dict | None = None) -> list[Role]:
    """Lee el YAML y devuelve las familias en orden, con sus términos compilados."""
    data = (raw if raw is not None else _read(path)).get("roles") or {}
    roles = []
    for key, spec in data.items():
        include = tuple(alias_pattern(term) for term in spec.get("include", []))
        if not include:
            raise ValueError(f"roles.yaml: '{key}' no tiene términos en include")
        exclude = tuple(alias_pattern(term) for term in spec.get("exclude", []))
        roles.append(Role(str(key), spec.get("label", key), include, exclude))
    return roles


def assign_role(title: str, roles: list[Role] | None = None) -> str:
    """`key` de la primera familia que coincide con el título, u OTHER."""
    if not title:
        return OTHER
    if roles is None:
        roles = load_roles()
    for role in roles:
        if any(p.search(title) for p in role.include) and not any(p.search(title) for p in role.exclude):
            return role.key
    return OTHER
