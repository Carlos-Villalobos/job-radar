"""Puntuación 0-10 de cada oferta frente a tu perfil (config/profile.yaml), con reglas explicables.

Imita al puntuador del sistema anterior (umbral 5), pero sin modelo: es gratis, da siempre lo mismo y cada punto
tiene su motivo. La tabla `job_scores` es DERIVADA, como el radar: se recalcula entera en cada corrida, así que
cambiar el perfil o los YAML repuntúa todo el histórico.

  Familia de rol      tu área +5 · cercana +3 · otra +1
  Match con tu CV     +1 por skill de la oferta que tienes (máx. +4) · −1 si pide 6+ que no tienes
                      En las cercanas hacen falta adjacent_min_skills (3) tuyas para pasar; si no, máximo 4
  Sin descripción     +1 y máximo 8 (alertas de correo: solo hay título; en tu área pasan, en las cercanas no)
  Nivel               junior/prácticas +1 · senior/lead −1 en tu área; en las cercanas, máximo 3
  Lenguajes           si la oferta SOLO pide lenguajes de exclude_languages (descripción o título), máximo 3;
                      si además pide otro (Python, C#…), no cuenta
  Topes               presencial/híbrido fuera de tus ciudades ≤ 2 (ciudad sin modalidad ≤ 4) · remoto para otro
                      país ≤ 2 · idioma que no hablas ≤ 3 · salario bajo tu mínimo ≤ 4 · señales de estafa = 0
  Empresas top        las de top_companies (nombre exacto), en tu área o cercanas y no senior, nunca bajan de
                      min_score, salvo en otro país, con un idioma que no hablas o con señales de estafa
"""
import re
from pathlib import Path

import yaml

from job_radar.config import ROOT
from job_radar.skills import alias_pattern

PROFILE_FILE = ROOT / "config" / "profile.yaml"
LOW_INFO_MAX = 8
PERIOD_TO_MONTH = {"year": 1 / 12, "month": 1, "week": 4.33, "day": 21, "hour": 160}

SENIOR = re.compile(r"(?<![a-z])(senior|sr|staff|principal|lead|head|manager|director|directora|architect|"
                    r"arquitect[oa]|vp|jefe|jefa|responsable|gerente|expert[oa]?)(?![a-z])", re.I)
JUNIOR = re.compile(r"(?<![a-z])(junior|jr|trainee|graduate|entry[- ]level|recién titulad[oa])(?![a-z])", re.I)
INTERNSHIP = re.compile(r"(?<![a-z])(intern|internship|prácticas|practicas|becari[oa]|beca|apprentice|"
                        r"convenio)(?![a-z])", re.I)
LANGUAGES = {"de": "alem[aá]n|german", "fr": "franc[eé]s|french", "it": "italiano|italian", "pt": "portugu[eé]s|portuguese",
             "nl": "neerland[eé]s|dutch", "pl": "polaco|polish", "sv": "sueco|swedish", "da": "dan[eé]s|danish"}
LANG_REQUIRED = r"(?:(?:{l})[- ](?:speaking|speaker|native|nativ[oa]|fluent|fluido|imprescindible|required|C1|C2|B2)" \
                r"|(?:fluent|fluency|native|proficien\w*|business[- ]level)\s+(?:in\s+)?(?:{l}))"
RED_FLAGS = re.compile(r"commission[- ]only|solo comisiones|unpaid|no remunerad|sin remuneraci|pyramid", re.I)
# Ciudades grandes de España: si la ubicación nombra una y no es tuya, la oferta probablemente es presencial allí
SPANISH_CITIES = ["madrid", "barcelona", "valencia", "sevilla", "seville", "malaga", "málaga", "bilbao", "zaragoza",
                  "alicante", "murcia", "palma", "valladolid", "salamanca", "granada", "a coruña", "coruña", "vigo",
                  "pamplona", "san sebastián", "donostia", "santander", "oviedo", "gijón", "cordoba", "córdoba",
                  "sant cugat", "tres cantos", "pozuelo", "alcobendas", "getafe", "leganés", "las rozas",
                  "boadilla", "torrejón", "sabadell", "terrassa", "hospitalet", "badalona", "cadiz", "cádiz",
                  "huelva", "jaen", "jaén", "almeria", "almería", "castellón", "tarragona", "girona", "lleida",
                  "logroño", "burgos", "león", "leon", "cáceres", "badajoz", "toledo", "albacete"]
FOREIGN = ["united states", "usa", "canada", "united kingdom", "uk", "india", "brazil", "brasil", "mexico", "méxico",
           "argentina", "colombia", "chile", "peru", "perú", "poland", "germany", "france", "portugal", "italy",
           "netherlands", "ireland", "romania", "philippines", "latam", "us only", "north america", "americas"]

TABLE = """CREATE OR REPLACE TABLE job_scores (
    id_hash VARCHAR PRIMARY KEY, score INTEGER NOT NULL, notes VARCHAR[] NOT NULL)"""


def load_profile(path: Path | None = None) -> dict | None:
    """El perfil, o None si no existe (sin perfil no se puntúa y el digest no filtra por nota)."""
    path = path or PROFILE_FILE
    if not path.exists():
        return None
    profile = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profile.setdefault("min_score", 5)
    return profile


def skills_from_cv(cv_text: str, extra: list[str] = (), exclude: list[str] = ()) -> list[str]:
    """Skills de tu CV con el MISMO extractor que se usa en las ofertas (así el match compara igual con igual),
    más las que el diccionario no reconoce en tu redacción (`extra`) y sin sus falsos positivos (`exclude`)."""
    from job_radar.skills import extract_skills, load_skills
    names = {s.name for s in load_skills()}
    unknown = [s for s in [*extra, *exclude] if s not in names]
    if unknown:
        raise ValueError(f"no están en config/skills.yaml: {', '.join(unknown)}")
    return sorted((extract_skills(cv_text) | set(extra)) - set(exclude))


def update_profile_skills(cv_path: Path, path: Path | None = None) -> tuple[list[str], list[str], list[str]]:
    """Reescribe solo la línea `skills:` de profile.yaml a partir del CV. Devuelve (skills, añadidas, quitadas).
    El resto del archivo (comentarios incluidos) no se toca."""
    path = path or PROFILE_FILE
    profile = load_profile(path) or {}
    old = set(profile.get("skills", []))
    skills = skills_from_cv(cv_path.read_text(encoding="utf-8"), profile.get("skills_extra", []),
                            profile.get("skills_exclude", []))
    line = "skills: [" + ", ".join(skills) + "]   # generado desde el CV: python -m job_radar profile --from-cv"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("skills:"))
    end = start + 1
    while end < len(lines) and lines[end].startswith((" ", "\t")) and not lines[end].strip().startswith("#"):
        end += 1                                       # la lista puede seguir en líneas sangradas
    lines[start:end] = [line]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skills, sorted(set(skills) - old), sorted(old - set(skills))


LEVELS = {"objetivo": "target_roles", "adyacente": "adjacent_roles"}


def set_role_level(family: str, level: str, path: Path | None = None) -> None:
    """Pone la familia como objetivo (+5), adyacente (+3) o fuera en profile.yaml. Solo reescribe esas dos
    líneas; el resto del archivo (comentarios incluidos) no se toca."""
    path = path or PROFILE_FILE
    if level not in (*LEVELS, "fuera"):
        raise ValueError("nivel: objetivo, adyacente o fuera")
    if not path.exists():
        raise ValueError("no hay config/profile.yaml (cópialo de profile.example.yaml)")
    profile, lines = load_profile(path), path.read_text(encoding="utf-8").splitlines()
    for name, key in LEVELS.items():
        values = [r for r in profile.get(key) or [] if r != family] + ([family] if name == level else [])
        line = f"{key}: [{', '.join(values)}]"
        i = next((i for i, l in enumerate(lines) if l.startswith(f"{key}:")), None)
        if i is None:
            lines.append(line)
            continue
        end = i + 1
        while end < len(lines) and lines[end].startswith((" ", "\t", "- ")):   # la lista puede seguir debajo
            end += 1
        lines[i:end] = [line]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _any(text: str, words: list[str]) -> list[str]:
    return [w for w in words if alias_pattern(w).search(text or "")]


def score(job: dict, role: str, skills: set[str], profile: dict,
          languages: set[str] = frozenset()) -> tuple[int, list[str]]:
    """Nota 0-10 y los motivos, en el orden en que se aplicaron. `languages`: lenguajes de programación que
    pide la oferta (en la descripción o en el título)."""
    notes: list[str] = []
    title, text, location = job["title"] or "", job["description"] or "", job["location"] or ""
    target, adjacent = role in profile.get("target_roles", []), role in profile.get("adjacent_roles", [])
    points = 5 if target else 3 if adjacent else 1
    if not (target or adjacent):
        notes.append("Fuera de tus familias de rol")

    # Match con tu CV
    if job["complete"]:
        mine = skills & set(profile.get("skills", []))
        missing = skills - mine
        points += min(4, len(mine))
        if mine:
            notes.append(f"Tienes: {', '.join(sorted(mine)[:6])}")
        if len(missing) >= 6:
            points -= 1
        if missing:
            notes.append(f"Pide además: {', '.join(sorted(missing)[:5])}")
        need = profile.get("adjacent_min_skills", 3)
        if adjacent and len(mine) < need:
            points = min(points, 4)
            notes.append(f"Rol cercano con solo {len(mine)} de tus skills (hacen falta {need})")
    else:
        points += 1
        notes.append("Sin descripción: revisa el anuncio")

    # Nivel
    internship = bool(INTERNSHIP.search(title))
    if SENIOR.search(title) and not internship:
        if target:
            points -= 1
            notes.append("Puesto senior")
        else:
            points = min(points, 3)
            notes.append("Puesto senior fuera de tu área")
    elif internship and profile.get("internships", True) and (target or adjacent):
        points += 1
        notes.append("🎓 Prácticas")
    elif JUNIOR.search(title) and (target or adjacent):
        points += 1

    # Modalidad y lugar
    mode, cities = job["work_mode"], profile.get("cities", [])
    in_my_city = bool(_any(location, cities))
    foreign = _any(location, FOREIGN)
    # `blocked`: ni siquiera una empresa top la salva
    blocked = bool(foreign) and not in_my_city and not (
        mode == "remote" and _any(location, ["spain", "españa", "europe", "emea", "eu", "worldwide", "anywhere"]))
    if mode == "remote":
        if not profile.get("remote", True):
            points = min(points, 3)
        if foreign and not _any(location, ["spain", "españa", "europe", "emea", "eu", "worldwide", "anywhere"]):
            points = min(points, 2)
            notes.append(f"Remoto solo para {foreign[0]}")
    elif mode in ("hybrid", "onsite"):
        if not in_my_city:
            points = min(points, 2)
            notes.append(f"{'Híbrido' if mode == 'hybrid' else 'Presencial'} fuera de tus ciudades")
    elif foreign and not in_my_city:
        points = min(points, 2)
        notes.append(f"En {foreign[0]}")
    elif _any(location, SPANISH_CITIES) and not in_my_city and not re.search(r"remot|teletrabajo", title, re.I):
        points = min(points, 4)
        notes.append("Ciudad fuera de las tuyas (modalidad sin confirmar)")

    # Jornada frente al permiso de trabajo: se avisa, no se esconde (se puede pactar)
    max_hours = profile.get("max_weekly_hours")
    hours = job["weekly_hours"]
    if max_hours and ((hours or 0) > max_hours or (hours is None and job["schedule"] == "full_time")) and not internship:
        notes.append(f"⚠️ Jornada de {hours or '~40'} h: excede tus {max_hours} h")

    # Lenguajes de programación que no quieres: solo cuentan si la oferta no pide también otro
    excluded = set(profile.get("exclude_languages", []))
    if languages and languages <= excluded:
        points = min(points, 3)
        notes.append(f"Solo pide lenguajes que excluiste: {', '.join(sorted(languages))}")

    # Idiomas
    mine_lang = {l.lower()[:2] for l in profile.get("languages", [])}
    for code, names in LANGUAGES.items():
        if code not in mine_lang and re.search(LANG_REQUIRED.format(l=names), f"{title}\n{text}", re.I):
            points = min(points, 3)
            notes.append(f"Pide idioma: {code}")
            blocked = True
            break

    # Salario (el mínimo es para tus horas máximas: si la oferta pide menos, se ajusta en proporción)
    floor = profile.get("min_monthly_salary")
    top = job["salary_max"] or job["salary_min"]
    if floor and top and not internship and (job["salary_currency"] or "").upper() == "EUR":
        if max_hours and hours and hours < max_hours:
            floor = floor * hours / max_hours
        monthly = float(top) * PERIOD_TO_MONTH.get(job["salary_period"], 1)
        if monthly < floor:
            points = min(points, 4)
            notes.append(f"Salario bajo tu mínimo (~{monthly:,.0f} €/mes)")

    if (job.get("company") or "").strip().lower() in {c.lower() for c in profile.get("top_companies") or []} \
            and (target or adjacent) and not blocked and (internship or not SENIOR.search(title)):
        points = max(points, profile.get("min_score", 5))
        notes.insert(0, "⭐ Empresa top")

    if RED_FLAGS.search(f"{title}\n{text}"):
        points = 0
        notes.append("🚩 Sin pago o solo comisiones")
    if not job["complete"]:
        points = min(points, LOW_INFO_MAX)
    return max(0, min(10, points)), notes


def build(conn, profile: dict | None = None) -> dict:
    """Recalcula job_scores desde cero. Requiere job_roles y job_skills (radar.build)."""
    profile = load_profile() if profile is None else profile
    if not profile:
        return {"scored": 0, "passing": 0}
    from job_radar.skills import extract_skills, load_skills
    skills: dict[str, set[str]] = {}
    languages: dict[str, set[str]] = {}
    for id_hash, skill, category in conn.execute("SELECT id_hash, skill, category FROM job_skills").fetchall():
        skills.setdefault(id_hash, set()).add(skill)
        if category == "language":
            languages.setdefault(id_hash, set()).add(skill)
    language_skills = [s for s in load_skills() if s.category == "language"]
    cursor = conn.execute("""
        SELECT j.id_hash, j.title, j.company, j.description, j.location, j.work_mode, j.schedule, j.weekly_hours, j.complete,
               j.salary_min, j.salary_max, j.salary_currency, j.salary_period, r.role
        FROM jobs j JOIN job_roles r USING (id_hash)""")
    columns = [c[0] for c in cursor.description]
    rows = []
    for values in cursor.fetchall():
        job = dict(zip(columns, values))
        # Lenguajes de la descripción y del título (las alertas de correo solo tienen título: "Java Developer")
        langs = languages.get(job["id_hash"], set()) | extract_skills(job["title"], language_skills)
        points, notes = score(job, job["role"], skills.get(job["id_hash"], set()), profile, langs)
        rows.append((job["id_hash"], points, notes))
    conn.begin()
    try:
        conn.execute(TABLE)
        if rows:
            conn.executemany("INSERT INTO job_scores VALUES (?, ?, ?)", rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"scored": len(rows), "passing": sum(p >= profile["min_score"] for _, p, _ in rows)}
