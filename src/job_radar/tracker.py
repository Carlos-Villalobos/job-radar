"""Application tracker: statuses, notes, reminders and CSV export.

Statuses are stored in Spanish (and so is the API); LABELS is what the bot shows:
  nueva → preparando → postulada → entrevista → oferta | rechazada
  (new → preparing → applied → interview → offer | rejected)
  descartada (discarded: not interested) · archivada (archived: closed, out of sight)
Each offer has a fixed number (#N) to use in the bot: /show 123, /note 123 …, /apply 123.
"""
import csv
import io
import re
import unicodedata
from datetime import datetime, timedelta, timezone

STATUSES = ("nueva", "preparando", "postulada", "entrevista", "oferta", "rechazada", "descartada", "archivada")
ICON = {"nueva": "🆕", "preparando": "📝", "postulada": "✅", "entrevista": "🗣", "oferta": "🎉",
        "rechazada": "🚫", "descartada": "❌", "archivada": "🗄"}
LABELS = {"nueva": "new", "preparando": "preparing", "postulada": "applied", "entrevista": "interview", "oferta": "offer",
          "rechazada": "rejected", "descartada": "discarded", "archivada": "archived"}      # what the bot shows
ALIASES = {"aplicada": "postulada", **{label: status for status, label in LABELS.items()}}   # "aplicada": old buttons


def normalize(status: str) -> str:
    status = ALIASES.get(status, status)
    if status not in STATUSES:
        raise ValueError(f"invalid status: {status}")
    return status


def find(conn, n: int) -> dict | None:
    cursor = conn.execute("""
        SELECT j.*, r.role FROM jobs j LEFT JOIN job_roles r USING (id_hash) WHERE j.n = ?""", [n])
    row = cursor.fetchone()
    return dict(zip([c[0] for c in cursor.description], row)) if row else None


def set_status(conn, id_hash: str, status: str, note: str = "") -> dict | None:
    """Changes the status (and adds an optional note). Returns {n, title}, or None if the offer does not exist."""
    status = normalize(status)
    row = conn.execute("UPDATE jobs SET status = ?, status_at = ? WHERE id_hash = ? RETURNING n, title",
                       [status, datetime.now(timezone.utc), id_hash]).fetchone()
    if row and note:
        add_note(conn, id_hash, f"[{LABELS[status]}] {note}")
    return {"n": row[0], "title": row[1]} if row else None


def add_note(conn, id_hash: str, text: str) -> bool:
    """Adds a dated line to the notes (earlier ones are kept)."""
    line = f"{datetime.now(timezone.utc):%d/%m} {text.strip()}"
    row = conn.execute("""UPDATE jobs SET notes = CASE WHEN notes IS NULL OR notes = '' THEN ? ELSE notes || chr(10) || ? END
                          WHERE id_hash = ? RETURNING n""", [line, line, id_hash]).fetchone()
    return row is not None


def counts(conn) -> dict[str, int]:
    """Offers by status, leaving out the new ones you never received (only those sent or already touched)."""
    rows = conn.execute("""
        SELECT status, count(*) FROM jobs
        WHERE status <> 'nueva' OR id_hash IN (SELECT id_hash FROM digest_items)
        GROUP BY status""").fetchall()
    return dict(rows)


def follow_ups(conn, days: int = 7) -> list[dict]:
    """Applied `days` days ago or more with no status change: time to write or ask."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    cursor = conn.execute("""SELECT n, title, company, url, status_at FROM jobs
                             WHERE status = 'postulada' AND status_at <= ? ORDER BY status_at""", [since])
    return [dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()]


CSV_COLUMNS = ["n", "status", "title", "company", "location", "work_mode", "schedule", "salary_min", "salary_max",
               "salary_currency", "url", "role", "status_at", "ingested_at", "notes"]


def export_csv(conn) -> bytes:
    """The offers you touched (any status other than new, or with notes), to open in Excel."""
    cursor = conn.execute(f"""
        SELECT {', '.join('r.role' if c == 'role' else f'j.{c}' for c in CSV_COLUMNS)}
        FROM jobs j LEFT JOIN job_roles r USING (id_hash)
        WHERE (j.status <> 'nueva' AND NOT (j.status = 'archivada' AND j.status_at IS NULL))    -- not store.archive_closed's
           OR coalesce(j.notes, '') <> ''
        ORDER BY j.status_at DESC NULLS LAST, j.n""")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in cursor.fetchall():
        writer.writerow(["" if v is None else (f"{v:%Y-%m-%d %H:%M}" if isinstance(v, datetime) else v) for v in row])
    return out.getvalue().encode("utf-8-sig")       # with BOM: Excel shows accents correctly


# Words that do not help to find a job (or to decide whether two are alike)
STOPWORDS = {"de", "del", "la", "el", "los", "las", "y", "e", "en", "a", "para", "con", "por", "the", "and", "of", "in",
             "for", "to", "with", "at", "m", "f", "d", "h", "x", "mf", "fm", "hm", "100", "remote", "remoto",
             "hybrid", "híbrido", "hibrido", "senior", "junior", "sr", "jr", "ii", "iii", "i"}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return [w for w in re.findall(r"[a-z0-9#+.]+", folded) if len(w) > 1 and w not in STOPWORDS][:8]


# in_name: words in the title or company · matched: words there or, as whole words, in the description
SEARCH = """
SELECT * FROM (
    SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
           j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, j.complete, j.ingested_at,
           s.score,
           len(list_filter($words::VARCHAR[], lambda w: contains(j.name, w))) AS in_name,
           len(list_filter(range(1, len($words::VARCHAR[]) + 1), lambda i: contains(j.name, ($words::VARCHAR[])[i])
               OR regexp_matches(j.body, ($patterns::VARCHAR[])[i]))) AS matched,
           jaro_winkler_similarity(strip_accents(lower(j.title)), $text) AS similarity
    FROM (SELECT *, strip_accents(lower(title || ' ' || coalesce(company, ''))) AS name,
                 strip_accents(lower(coalesce(description, ''))) AS body FROM jobs) j
    LEFT JOIN job_scores s USING (id_hash)
    WHERE j.id_hash <> $exclude)
WHERE in_name >= $min_matched OR matched = len($words::VARCHAR[]) OR similarity >= 0.9
ORDER BY matched DESC, in_name DESC, {order}, n DESC
LIMIT $limit
"""


def search(conn, query: str, limit: int = 10, exclude: str = "", min_matched: int = 1,
           order: str = "score DESC NULLS LAST, similarity DESC", descriptions: bool = True) -> list[dict]:
    """Jobs by name, company or description: first those matching more words of the search, then those with them in
    the name, then the best scores and, when tied, the most similar titles (Jaro-Winkler similarity, in case it is
    spelled differently). The description only brings in a job when every word of the search is found."""
    words = _words(query)
    if not words:
        return []
    patterns = [rf"(^|[^a-z0-9]){re.escape(w)}($|[^a-z0-9])" for w in words] if descriptions else []
    cursor = conn.execute(SEARCH.format(order=order), {"words": words, "patterns": patterns, "text": " ".join(words),
                                                       "exclude": exclude, "min_matched": min_matched, "limit": limit})
    return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor.fetchall()]


def similar(conn, n: int, limit: int = 10) -> tuple[dict | None, list[dict]]:
    """Jobs similar to #n: they share at least half of the keywords in its title."""
    job = find(conn, n)
    if job is None:
        return None, []
    words = _words(job["title"])
    return job, search(conn, job["title"], limit, exclude=job["id_hash"], min_matched=max(1, (len(words) + 1) // 2),
                       order="similarity DESC, score DESC NULLS LAST", descriptions=False)      # similarity rules here


APPLIED = ("postulada", "entrevista", "oferta", "rechazada")   # you applied (and what came after)


def applied(conn) -> list[dict]:
    """Offers you applied to, newest first, with the skills they ask for."""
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
