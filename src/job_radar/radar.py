"""Skills radar: what the offers of each role family ask for.

`job_roles` and `job_skills` are DERIVED tables: they are rebuilt from `jobs` + config/roles.yaml +
config/skills.yaml on every run. If you change a YAML file, the next run reclassifies everything; there is
nothing to migrate.

  job_roles  (id_hash, role)              one row per offer; role = key in roles.yaml or "other"
  job_skills (id_hash, skill, category)   one row per skill found; only radar offers with a description
"""
from datetime import datetime, timezone

from job_radar.roles import OTHER, Role, assign_role, load_roles
from job_radar.skills import Skill, extract_skills, load_skills

MIN_SAMPLE = 10   # with fewer offers with description, a role's % are flagged as not reliable

TABLES = """
CREATE OR REPLACE TABLE job_roles (id_hash VARCHAR PRIMARY KEY, role VARCHAR NOT NULL);
CREATE OR REPLACE TABLE job_skills (
    id_hash VARCHAR NOT NULL,
    skill VARCHAR NOT NULL,
    category VARCHAR NOT NULL,
    PRIMARY KEY (id_hash, skill)
);
"""


def build(conn, skills: list[Skill] | None = None, roles: list[Role] | None = None) -> dict:
    """Rebuilds job_roles and job_skills from scratch. Returns a summary."""
    skills = load_skills() if skills is None else skills
    roles = load_roles() if roles is None else roles
    category = {s.name: s.category for s in skills}
    job_roles, job_skills = [], []
    for id_hash, title, company, description, complete in conn.execute(
            "SELECT id_hash, title, company, description, complete FROM jobs").fetchall():
        role = assign_role(title, roles)
        job_roles.append((id_hash, role))
        # Skills are only extracted from radar offers with a description: the rest add nothing, and this keeps it fast
        if role != OTHER and complete:
            job_skills += [(id_hash, s, category[s]) for s in sorted(extract_skills(description, skills, company))]
    conn.begin()   # all or nothing: the radar is never left half written
    try:
        conn.execute(TABLES)
        if job_roles:
            conn.executemany("INSERT INTO job_roles VALUES (?, ?)", job_roles)
        if job_skills:
            conn.executemany("INSERT INTO job_skills VALUES (?, ?, ?)", job_skills)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"jobs": len(job_roles), "in_radar": sum(r != OTHER for _, r in job_roles),
            "with_skills": len({j for j, _, _ in job_skills}), "mentions": len(job_skills)}


def refresh(conn, roles: list[Role] | None = None) -> dict:
    """Everything derived at once: roles, skills and the score against your profile (scoring.py)."""
    from job_radar import scoring
    summary = build(conn, roles=roles)
    return {**summary, **scoring.build(conn)}


def report(conn, days: int = 30, top: int = 10, role: str | None = None,
           roles: list[Role] | None = None) -> list[dict]:
    """Per family (in roles.yaml order): offers seen in the last `days` days and their `top` skills.

    Each skill's % is computed over the offers WITH a description (email ones have no text to read).
    """
    roles = load_roles() if roles is None else roles
    since = datetime.now(timezone.utc).timestamp() - days * 86400
    recent = """
        SELECT j.id_hash, j.complete, r.role FROM jobs j JOIN job_roles r USING (id_hash)
        WHERE r.role <> 'other' AND j.last_seen_at >= to_timestamp(?)"""
    totals = {r: (n, d) for r, n, d in conn.execute(
        f"SELECT role, count(*), count(*) FILTER (WHERE complete) FROM ({recent}) GROUP BY role", [since]).fetchall()}
    by_role: dict[str, list] = {}
    for r, skill, cat, n in conn.execute(f"""
            SELECT t.role, s.skill, s.category, count(*) AS n
            FROM job_skills s JOIN ({recent}) t USING (id_hash)
            GROUP BY t.role, s.skill, s.category
            QUALIFY row_number() OVER (PARTITION BY t.role ORDER BY n DESC, s.skill) <= ?""",
            [since, top]).fetchall():
        by_role.setdefault(r, []).append((skill, cat, n))
    out = []
    for r in roles:
        if role and r.key != role:
            continue
        n_jobs, n_described = totals.get(r.key, (0, 0))
        out.append({
            "role": r.key, "label": r.label, "jobs": n_jobs, "described": n_described,
            "reliable": n_described >= MIN_SAMPLE,
            "skills": [{"skill": s, "category": c, "count": n, "pct": n / n_described}
                       for s, c, n in sorted(by_role.get(r.key, []), key=lambda x: (-x[2], x[0]))],
        })
    return out
