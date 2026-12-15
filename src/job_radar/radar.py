"""Radar de skills: qué piden las ofertas de cada familia de roles.

`job_roles` y `job_skills` son tablas DERIVADAS: se recalculan enteras desde `jobs` + config/roles.yaml +
config/skills.yaml en cada corrida. Si cambias un YAML, la siguiente corrida reclasifica todo el histórico;
no hay que migrar nada.

  job_roles  (id_hash, role)              una fila por oferta; role = key de roles.yaml u "other"
  job_skills (id_hash, skill, category)   una fila por skill encontrada; solo ofertas del radar con descripción
"""
from datetime import datetime, timezone

from job_radar.roles import OTHER, Role, assign_role, load_roles
from job_radar.skills import Skill, extract_skills, load_skills

MIN_SAMPLE = 10   # con menos ofertas con descripción, los % de un rol se marcan como poco fiables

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
    """Recalcula job_roles y job_skills desde cero. Devuelve un resumen."""
    skills = load_skills() if skills is None else skills
    roles = load_roles() if roles is None else roles
    category = {s.name: s.category for s in skills}
    job_roles, job_skills = [], []
    for id_hash, title, company, description, complete in conn.execute(
            "SELECT id_hash, title, company, description, complete FROM jobs").fetchall():
        role = assign_role(title, roles)
        job_roles.append((id_hash, role))
        # Solo se extraen skills de las ofertas del radar con descripción: las demás no aportan y así es rápido
        if role != OTHER and complete:
            job_skills += [(id_hash, s, category[s]) for s in sorted(extract_skills(description, skills, company))]
    conn.begin()   # todo o nada: el radar nunca queda a medio escribir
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
    """Todo lo derivado de una vez: roles, skills y la puntuación frente a tu perfil (scoring.py)."""
    from job_radar import scoring
    summary = build(conn, roles=roles)
    return {**summary, **scoring.build(conn)}


def report(conn, days: int = 30, top: int = 10, role: str | None = None,
           roles: list[Role] | None = None) -> list[dict]:
    """Por familia (en el orden de roles.yaml): ofertas vistas en los últimos `days` días y sus `top` skills.

    El % de cada skill se calcula sobre las ofertas CON descripción (las de correo no tienen texto que leer).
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
