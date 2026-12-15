"""0-10 score of each offer against your profile (config/profile.yaml), with explainable rules.

No model involved: it is free, always gives the same result and every point has its reason. The `job_scores` table
is DERIVED, like the radar: it is rebuilt on every run, so changing the profile or the YAML files rescores everything.

  Role family         your area +5 · adjacent +3 · other +1
  Match with your CV  +1 per skill of the offer you have (max. +4) · −1 if it asks for 6+ you lack
                      Adjacent ones need adjacent_min_skills (3) of yours to pass; otherwise, 4 at most
  No description      +1 and 8 at most (email alerts only have a title; in your area they pass, in adjacent ones not)
  Level               junior/internship +1 · senior/lead −1 in your area; in adjacent ones, 3 at most
  Languages           if the offer ONLY asks for languages in exclude_languages (description or title), 3 at most;
                      if it also asks for another one (Python, C#…), it does not count
  Caps                on-site/hybrid outside your cities ≤ 2 (city with unknown mode ≤ 4) · remote for another
                      country ≤ 2 · a language you don't speak ≤ 3 · salary below your minimum ≤ 4 · scam signs = 0
  Top companies       those in top_companies (exact name), in your area or adjacent and not senior, never go below
                      min_score, unless in another country, with a language you don't speak or with scam signs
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
# Big Spanish cities: if the location names one and it is not yours, the offer is probably on-site there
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
    """The profile, or None if it does not exist (without a profile there is no score and the digest does not filter by it)."""
    path = path or PROFILE_FILE
    if not path.exists():
        return None
    profile = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profile.setdefault("min_score", 5)
    return profile


def skills_from_cv(cv_text: str, extra: list[str] = (), exclude: list[str] = ()) -> list[str]:
    """Your CV's skills with the SAME extractor used on the offers (so like is compared with like), plus those the
    dictionary misses in your wording (`extra`) and without its false positives (`exclude`)."""
    from job_radar.skills import extract_skills, load_skills
    names = {s.name for s in load_skills()}
    unknown = [s for s in [*extra, *exclude] if s not in names]
    if unknown:
        raise ValueError(f"not in config/skills.yaml: {', '.join(unknown)}")
    return sorted((extract_skills(cv_text) | set(extra)) - set(exclude))


def update_profile_skills(cv_path: Path, path: Path | None = None) -> tuple[list[str], list[str], list[str]]:
    """Rewrites only the `skills:` line of profile.yaml from the CV. Returns (skills, added, removed).
    The rest of the file (comments included) is left alone."""
    path = path or PROFILE_FILE
    profile = load_profile(path) or {}
    old = set(profile.get("skills", []))
    skills = skills_from_cv(cv_path.read_text(encoding="utf-8"), profile.get("skills_extra", []),
                            profile.get("skills_exclude", []))
    line = "skills: [" + ", ".join(skills) + "]   # generated from the CV: python -m job_radar profile --from-cv"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("skills:"))
    end = start + 1
    while end < len(lines) and lines[end].startswith((" ", "\t")) and not lines[end].strip().startswith("#"):
        end += 1                                       # the list may continue on indented lines
    lines[start:end] = [line]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skills, sorted(set(skills) - old), sorted(old - set(skills))


LEVELS = {"target": "target_roles", "adjacent": "adjacent_roles"}


def set_role_level(family: str, level: str, path: Path | None = None) -> None:
    """Sets the family as target (+5), adjacent (+3) or out in profile.yaml. Only rewrites those two lines;
    the rest of the file (comments included) is left alone."""
    path = path or PROFILE_FILE
    if level not in (*LEVELS, "out"):
        raise ValueError("level: target, adjacent or out")
    if not path.exists():
        raise ValueError("config/profile.yaml is missing (copy it from profile.example.yaml)")
    profile, lines = load_profile(path), path.read_text(encoding="utf-8").splitlines()
    for name, key in LEVELS.items():
        values = [r for r in profile.get(key) or [] if r != family] + ([family] if name == level else [])
        line = f"{key}: [{', '.join(values)}]"
        i = next((i for i, l in enumerate(lines) if l.startswith(f"{key}:")), None)
        if i is None:
            lines.append(line)
            continue
        end = i + 1
        while end < len(lines) and lines[end].startswith((" ", "\t", "- ")):   # the list may continue below
            end += 1
        lines[i:end] = [line]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _any(text: str, words: list[str]) -> list[str]:
    return [w for w in words if alias_pattern(w).search(text or "")]


def score(job: dict, role: str, skills: set[str], profile: dict,
          languages: set[str] = frozenset()) -> tuple[int, list[str]]:
    """Score 0-10 and the reasons, in the order they were applied. `languages`: programming languages the offer
    asks for (in the description or the title)."""
    notes: list[str] = []
    title, text, location = job["title"] or "", job["description"] or "", job["location"] or ""
    target, adjacent = role in profile.get("target_roles", []), role in profile.get("adjacent_roles", [])
    points = 5 if target else 3 if adjacent else 1
    if not (target or adjacent):
        notes.append("Outside your role families")

    # Match with your CV
    if job["complete"]:
        mine = skills & set(profile.get("skills", []))
        missing = skills - mine
        points += min(4, len(mine))
        if mine:
            notes.append(f"Tienes: {', '.join(sorted(mine)[:6])}")
        if len(missing) >= 6:
            points -= 1
        if missing:
            notes.append(f"Also asks for: {', '.join(sorted(missing)[:5])}")
        need = profile.get("adjacent_min_skills", 3)
        if adjacent and len(mine) < need:
            points = min(points, 4)
            notes.append(f"Adjacent role with only {len(mine)} of your skills (needs {need})")
    else:
        points += 1
        notes.append("No description: check the ad")

    # Level
    internship = bool(INTERNSHIP.search(title))
    if SENIOR.search(title) and not internship:
        if target:
            points -= 1
            notes.append("Senior position")
        else:
            points = min(points, 3)
            notes.append("Senior position outside your area")
    elif internship and profile.get("internships", True) and (target or adjacent):
        points += 1
        notes.append("🎓 Internship")
    elif JUNIOR.search(title) and (target or adjacent):
        points += 1

    # Work mode and place
    mode, cities = job["work_mode"], profile.get("cities", [])
    in_my_city = bool(_any(location, cities))
    foreign = _any(location, FOREIGN)
    # `blocked`: not even a top company saves it
    blocked = bool(foreign) and not in_my_city and not (
        mode == "remote" and _any(location, ["spain", "españa", "europe", "emea", "eu", "worldwide", "anywhere"]))
    if mode == "remote":
        if not profile.get("remote", True):
            points = min(points, 3)
        if foreign and not _any(location, ["spain", "españa", "europe", "emea", "eu", "worldwide", "anywhere"]):
            points = min(points, 2)
            notes.append(f"Remote only for {foreign[0]}")
    elif mode in ("hybrid", "onsite"):
        if not in_my_city:
            points = min(points, 2)
            notes.append(f"{'Hybrid' if mode == 'hybrid' else 'On-site'} outside your cities")
    elif foreign and not in_my_city:
        points = min(points, 2)
        notes.append(f"In {foreign[0]}")
    elif _any(location, SPANISH_CITIES) and not in_my_city and not re.search(r"remot|teletrabajo", title, re.I):
        points = min(points, 4)
        notes.append("City outside yours (work mode not confirmed)")

    # Hours vs. the work permit: flagged, not hidden (it can be negotiated)
    max_hours = profile.get("max_weekly_hours")
    hours = job["weekly_hours"]
    if max_hours and ((hours or 0) > max_hours or (hours is None and job["schedule"] == "full_time")) and not internship:
        notes.append(f"⚠️ {hours or '~40'} h/week: over your {max_hours} h")

    # Programming languages you don't want: they only count if the offer asks for no other
    excluded = set(profile.get("exclude_languages", []))
    if languages and languages <= excluded:
        points = min(points, 3)
        notes.append(f"Only asks for languages you excluded: {', '.join(sorted(languages))}")

    # Languages
    mine_lang = {l.lower()[:2] for l in profile.get("languages", [])}
    for code, names in LANGUAGES.items():
        if code not in mine_lang and re.search(LANG_REQUIRED.format(l=names), f"{title}\n{text}", re.I):
            points = min(points, 3)
            notes.append(f"Requires language: {code}")
            blocked = True
            break

    # Salary (the minimum is for your maximum hours: if the offer asks for fewer, it is adjusted in proportion)
    floor = profile.get("min_monthly_salary")
    top = job["salary_max"] or job["salary_min"]
    if floor and top and not internship and (job["salary_currency"] or "").upper() == "EUR":
        if max_hours and hours and hours < max_hours:
            floor = floor * hours / max_hours
        monthly = float(top) * PERIOD_TO_MONTH.get(job["salary_period"], 1)
        if monthly < floor:
            points = min(points, 4)
            notes.append(f"Salary below your minimum (~{monthly:,.0f} €/month)")

    if (job.get("company") or "").strip().lower() in {c.lower() for c in profile.get("top_companies") or []} \
            and (target or adjacent) and not blocked and (internship or not SENIOR.search(title)):
        points = max(points, profile.get("min_score", 5))
        notes.insert(0, "⭐ Top company")

    if RED_FLAGS.search(f"{title}\n{text}"):
        points = 0
        notes.append("🚩 Unpaid or commission only")
    if not job["complete"]:
        points = min(points, LOW_INFO_MAX)
    return max(0, min(10, points)), notes


def build(conn, profile: dict | None = None) -> dict:
    """Rebuilds job_scores from scratch. Needs job_roles and job_skills (radar.build)."""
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
        # Languages from the description and the title (email alerts only have a title: "Java Developer")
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
