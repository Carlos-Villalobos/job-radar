"""Seguimiento de tus postulaciones: estados, notas, recordatorios y exportación a CSV.

Estados (como en el sistema anterior):
  nueva → preparando → postulada → entrevista → oferta | rechazada
  descartada (no te interesa) · archivada (cerrada, para no verla más)
Cada oferta tiene un número fijo (#N) para usarlo en el bot: /ver 123, /nota 123 …, /postule 123.
"""
import csv
import io
import re
import unicodedata
from datetime import datetime, timedelta, timezone

STATUSES = ("nueva", "preparando", "postulada", "entrevista", "oferta", "rechazada", "descartada", "archivada")
ICON = {"nueva": "🆕", "preparando": "📝", "postulada": "✅", "entrevista": "🗣", "oferta": "🎉",
        "rechazada": "🚫", "descartada": "❌", "archivada": "🗄"}
ALIASES = {"aplicada": "postulada"}           # nombre de la fase 3: botones de mensajes antiguos


def normalize(status: str) -> str:
    status = ALIASES.get(status, status)
    if status not in STATUSES:
        raise ValueError(f"estado no válido: {status}")
    return status


def find(conn, n: int) -> dict | None:
    cursor = conn.execute("""
        SELECT j.*, r.role FROM jobs j LEFT JOIN job_roles r USING (id_hash) WHERE j.n = ?""", [n])
    row = cursor.fetchone()
    return dict(zip([c[0] for c in cursor.description], row)) if row else None


def set_status(conn, id_hash: str, status: str, note: str = "") -> dict | None:
    """Cambia el estado (y añade una nota opcional). Devuelve {n, title} o None si la oferta no existe."""
    status = normalize(status)
    row = conn.execute("UPDATE jobs SET status = ?, status_at = ? WHERE id_hash = ? RETURNING n, title",
                       [status, datetime.now(timezone.utc), id_hash]).fetchone()
    if row and note:
        add_note(conn, id_hash, f"[{status}] {note}")
    return {"n": row[0], "title": row[1]} if row else None


def add_note(conn, id_hash: str, text: str) -> bool:
    """Añade una línea con fecha a las notas (no borra las anteriores)."""
    line = f"{datetime.now(timezone.utc):%d/%m} {text.strip()}"
    row = conn.execute("""UPDATE jobs SET notes = CASE WHEN notes IS NULL OR notes = '' THEN ? ELSE notes || chr(10) || ? END
                          WHERE id_hash = ? RETURNING n""", [line, line, id_hash]).fetchone()
    return row is not None


def counts(conn) -> dict[str, int]:
    """Ofertas por estado, sin contar las nuevas que nunca te llegaron (solo las enviadas o ya tocadas)."""
    rows = conn.execute("""
        SELECT status, count(*) FROM jobs
        WHERE status <> 'nueva' OR id_hash IN (SELECT id_hash FROM digest_items)
        GROUP BY status""").fetchall()
    return dict(rows)


def follow_ups(conn, days: int = 7) -> list[dict]:
    """Postuladas hace `days` días o más sin cambio de estado: toca escribir o preguntar."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    cursor = conn.execute("""SELECT n, title, company, url, status_at FROM jobs
                             WHERE status = 'postulada' AND status_at <= ? ORDER BY status_at""", [since])
    return [dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()]


CSV_COLUMNS = ["n", "status", "title", "company", "location", "work_mode", "schedule", "salary_min", "salary_max",
               "salary_currency", "url", "role", "status_at", "ingested_at", "notes"]


def export_csv(conn) -> bytes:
    """Las ofertas que has tocado (cualquier estado distinto de nueva, o con notas), para abrir en Excel."""
    cursor = conn.execute(f"""
        SELECT {', '.join('r.role' if c == 'role' else f'j.{c}' for c in CSV_COLUMNS)}
        FROM jobs j LEFT JOIN job_roles r USING (id_hash)
        WHERE j.status <> 'nueva' OR coalesce(j.notes, '') <> ''
        ORDER BY j.status_at DESC NULLS LAST, j.n""")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in cursor.fetchall():
        writer.writerow(["" if v is None else (f"{v:%Y-%m-%d %H:%M}" if isinstance(v, datetime) else v) for v in row])
    return out.getvalue().encode("utf-8-sig")       # con BOM: Excel abre bien los acentos


# Palabras que no ayudan a encontrar una vacante (ni a decidir si dos se parecen)
STOPWORDS = {"de", "del", "la", "el", "los", "las", "y", "e", "en", "a", "para", "con", "por", "the", "and", "of", "in",
             "for", "to", "with", "at", "m", "f", "d", "h", "x", "mf", "fm", "hm", "100", "remote", "remoto",
             "hybrid", "híbrido", "hibrido", "senior", "junior", "sr", "jr", "ii", "iii", "i"}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return [w for w in re.findall(r"[a-z0-9#+.]+", folded) if len(w) > 1 and w not in STOPWORDS][:8]


SEARCH = """
SELECT * FROM (
    SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
           j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, s.score,
           len(list_filter(?::VARCHAR[], lambda w: contains(strip_accents(lower(j.title || ' ' || coalesce(j.company, ''))), w)))
               AS matched,
           jaro_winkler_similarity(strip_accents(lower(j.title)), ?) AS similarity
    FROM jobs j LEFT JOIN job_scores s USING (id_hash)
    WHERE j.id_hash <> ?)
WHERE matched >= ? OR similarity >= 0.9
ORDER BY matched DESC, {order}, n DESC
LIMIT ?
"""


def search(conn, query: str, limit: int = 10, exclude: str = "", min_matched: int = 1,
           order: str = "score DESC NULLS LAST, similarity DESC") -> list[dict]:
    """Vacantes por nombre o empresa: primero las que tienen más palabras de la búsqueda, luego las de mejor
    nota y, a igualdad, las de título más parecido (similitud Jaro-Winkler, por si está escrito distinto)."""
    words = _words(query)
    if not words:
        return []
    cursor = conn.execute(SEARCH.format(order=order), [words, " ".join(words), exclude, min_matched, limit])
    return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor.fetchall()]


def similar(conn, n: int, limit: int = 10) -> tuple[dict | None, list[dict]]:
    """Vacantes parecidas a la #n: comparten al menos la mitad de las palabras clave de su título."""
    job = find(conn, n)
    if job is None:
        return None, []
    words = _words(job["title"])
    return job, search(conn, job["title"], limit, exclude=job["id_hash"], min_matched=max(1, (len(words) + 1) // 2),
                       order="similarity DESC, score DESC NULLS LAST")      # aquí manda el parecido, no la nota


APPLIED = ("postulada", "entrevista", "oferta", "rechazada")   # te postulaste (y lo que pasó después)


def applied(conn) -> list[dict]:
    """Ofertas a las que te postulaste, de la más reciente a la más antigua, con las skills que piden."""
    cursor = conn.execute(f"""
        SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
               j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, j.status_at,
               j.complete, s.score,
               coalesce((SELECT list(k.skill ORDER BY k.skill) FROM job_skills k WHERE k.id_hash = j.id_hash), [])
                   AS skills
        FROM jobs j LEFT JOIN job_scores s USING (id_hash)
        WHERE j.status IN ({", ".join("?" * len(APPLIED))})
        ORDER BY j.status_at DESC NULLS LAST, j.n DESC""", list(APPLIED))
    return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor.fetchall()]
