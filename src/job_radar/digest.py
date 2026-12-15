"""Digest: ofertas del radar en un mensaje de Telegram con botones (✅ postulada · ❌ descartada).

  - Dos veces al día (09:30 y 20:30 Madrid): las ofertas nuevas desde el último digest con nota ≥ umbral (config/profile.yaml),
    de mayor a menor nota. Cada oferta se envía UNA vez (tabla digest_items).
  - Aviso inmediato: al terminar cada ingesta, las nuevas con nota ≥ alert_score (8 por defecto).
  - /pendientes en el bot: las que siguen en estado "nueva" con nota ≥ umbral, enviadas o no.
Sin config/profile.yaml no se filtra por nota. Qué más entra se configura en config/digest.yaml.
"""
import html
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from job_radar import radar, scoring, tracker
from job_radar.config import ROOT
from job_radar.roles import Role, load_roles
from job_radar.skills import alias_pattern

CONFIG_FILE = ROOT / "config" / "digest.yaml"
MADRID = ZoneInfo("Europe/Madrid")
MAX_CHARS = 4000            # Telegram corta en 4096
DEFAULTS = {"max_items": 15, "max_age_days": 3, "pending_days": 7, "follow_up_days": 7, "send_when_empty": True,
            "exclude_locations": [], "exclude_titles": [], "hide_full_time": False}
MODE = {"remote": "remoto", "hybrid": "híbrido", "onsite": "presencial"}
PERIOD = {"year": "año", "month": "mes", "week": "semana", "day": "día", "hour": "h"}
PAGE_SIZE = 10      # ofertas por página en /todas

CANDIDATES = """
SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, r.role, s.score, s.notes
FROM jobs j
JOIN job_roles r USING (id_hash)
LEFT JOIN job_scores s USING (id_hash)
LEFT JOIN digest_items d USING (id_hash)
WHERE j.status = 'nueva' AND j.ingested_at >= to_timestamp(?)
  AND (d.id_hash IS NULL OR ?)          -- ? = incluir las ya enviadas (/pendientes)
  AND (CAST(? AS INTEGER) IS NULL AND r.role <> 'other' OR s.score >= CAST(? AS INTEGER))   -- sin perfil: por familia
ORDER BY s.score DESC NULLS LAST, j.ingested_at DESC, j.title
"""


def load_config(path: Path = CONFIG_FILE) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    return {**DEFAULTS, **(data or {})}


def select(conn, cfg: dict, roles: list[Role], days: int, include_sent: bool = False,
           min_score: int | None = None) -> list[dict]:
    """Ofertas candidatas ya filtradas. Con `min_score`: las de esa nota o más, de mayor a menor. Sin él (no hay
    perfil): las de las familias del radar, ordenadas por familia."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    cursor = conn.execute(CANDIDATES, [since, include_sent, min_score, min_score])
    columns = [c[0] for c in cursor.description]
    excluded = [alias_pattern(loc) for loc in cfg["exclude_locations"]]
    excluded_titles = [alias_pattern(t) for t in cfg["exclude_titles"]]
    order = {r.key: i for i, r in enumerate(roles)}
    jobs = []
    for row in cursor.fetchall():
        job = dict(zip(columns, row))
        if (min_score is None and job["role"] not in order) or any(p.search(job["location"] or "") for p in excluded):
            continue
        if any(p.search(job["title"]) for p in excluded_titles):
            continue
        if cfg["hide_full_time"] and job["schedule"] == "full_time":
            continue
        jobs.append(job)
    if min_score is not None:
        return jobs                                     # ya vienen de mayor a menor nota
    return sorted(jobs, key=lambda j: order[j["role"]])   # sorted es estable: dentro de cada familia, más nuevas


def pick(jobs: list[dict], limit: int) -> list[dict]:
    """Con nota: las `limit` mejores. Sin nota: reparto justo entre familias (una de cada familia por turno),
    para que una familia con muchas ofertas (QA) no deje sin hueco a las demás."""
    if jobs and jobs[0].get("score") is not None:
        return jobs[:limit]
    queues: dict[str, list] = {}
    for job in jobs:
        queues.setdefault(job["role"], []).append(job)
    chosen = []
    while len(chosen) < limit and any(queues.values()):
        for queue in queues.values():
            if queue and len(chosen) < limit:
                chosen.append(queue.pop(0))
    return [j for j in jobs if any(j is c for c in chosen)]


COUNTRY = {"spain", "españa", "es"}


def _place(location: str) -> str:
    """Solo la ciudad: «Sant Cugat del Vallès, Spain» -> «Sant Cugat del Vallès»; solo el país -> «España»."""
    parts = [p.strip() for p in (location or "").split(",") if p.strip() and p.strip().lower() not in COUNTRY]
    return ", ".join(parts[:2]) or ("España" if location else "")


def _details(job: dict) -> str:
    parts = [f"🏢 {job['company']}" if job["company"] else "", f"📍 {_place(job['location'])}" if job["location"] else ""]
    parts.append(f"🏠 {MODE[job['work_mode']]}" if job["work_mode"] in MODE else "")
    if job["schedule"] == "part_time":
        parts.append(f"⏱ media jornada ({job['weekly_hours']} h)" if job["weekly_hours"] else "⏱ media jornada")
    elif job["schedule"] == "full_time":
        parts.append("⚠️ jornada completa")
    if job["salary_min"]:
        high = f"–{job['salary_max']:,.0f}" if job["salary_max"] and job["salary_max"] != job["salary_min"] else ""
        parts.append(f"💶 {job['salary_min']:,.0f}{high} {job['salary_currency'] or ''}/{PERIOD.get(job['salary_period'], job['salary_period'] or '')}"
                     .replace(",", "."))
    return " · ".join(html.escape(p) for p in parts if p)


def buttons(n, id_hash: str) -> list[dict]:
    return [{"text": f"✅ #{n}", "callback_data": f"st:postulada:{id_hash}"},
            {"text": f"❌ #{n}", "callback_data": f"st:descartada:{id_hash}"}]


def status_row(n, id_hash: str, status: str) -> list[dict]:
    """Botones de una oferta según su estado: ✅ postulada / ❌ descartada si está nueva; si no, deshacer."""
    if status == "nueva":
        return buttons(n, id_hash)
    return [{"text": f"{tracker.ICON[status]} #{n} {status} · deshacer", "callback_data": f"st:nueva:{id_hash}"}]


def entry(job: dict) -> str:
    """Una oferta en 2 líneas, como sale en el digest (HTML): nota, número y título · empresa y lugar.
    La usa también la API, para que el agente de n8n la muestre igual. Sin `n` ni nota, se omiten."""
    head = [f"<b><a href=\"{html.escape(job['url'], quote=True)}\">{html.escape(job['title'])}</a></b>"]
    if job.get("n"):
        head.insert(0, f"#{job['n']}")
    if (score := job.get("score")) is not None:
        head.insert(0, f"{'🟢' if score >= 8 else '🟡' if score >= 5 else '⚪'} <b>{score}</b>")
    return "\n".join(line for line in (" ".join(head), _details(job)) if line)


def render(jobs: list[dict], roles: list[Role], title: str, footer: str = "") -> tuple[str, list, list[dict]]:
    """Texto HTML + teclado. Si no cabe en un mensaje, recorta ofertas del final. Devuelve también las incluidas.
    Con nota: de mayor a menor, con la nota y sus motivos. Sin nota: agrupadas por familia."""
    labels = {r.key: r.label for r in roles}
    scored = bool(jobs) and jobs[0].get("score") is not None
    while True:
        lines, keyboard, current = [title, ""] if scored else [title], [], None
        for job in jobs:
            n = job["n"]
            if scored:
                lines.append(entry(job))
            else:
                if job["role"] != current:
                    current = job["role"]
                    count = sum(j["role"] == current for j in jobs)
                    lines.append(f"\n<b>{html.escape(labels.get(current, current))}</b> ({count})")
                lines.append(entry(job))
            keyboard.append(buttons(n, job["id_hash"]))
        text = "\n".join(lines) + (f"\n\n{footer}" if footer else "")
        if len(text) <= MAX_CHARS or not jobs:
            return text, keyboard, jobs
        jobs = jobs[:-1]


def tracker_footer(conn, cfg: dict) -> str:
    """Lo que hacía el resumen diario del sistema anterior: cómo van tus postulaciones y qué toca seguir."""
    counts = tracker.counts(conn)
    active = [s for s in ("preparando", "postulada", "entrevista", "oferta") if counts.get(s)]
    lines = []
    if active:
        lines.append("📌 " + " · ".join(f"{tracker.ICON[s]} {s}: {counts[s]}" for s in active))
    due = tracker.follow_ups(conn, cfg["follow_up_days"])
    if due:
        lines.append(f"⏰ {len(due)} postulada{'s' if len(due) != 1 else ''} hace {cfg['follow_up_days']}+ días "
                     "sin respuesta: /seguimiento")
    return "\n".join(lines)


def send_daily(conn, client, chat_id, cfg: dict | None = None, dry_run: bool = False) -> dict:
    """Digest diario. Marca como enviadas solo las ofertas que de verdad salieron en el mensaje."""
    cfg = cfg or load_config()
    roles = load_roles()
    radar.refresh(conn, roles=roles)          # roles, skills y notas con los YAML actuales
    profile = scoring.load_profile()
    min_score = profile["min_score"] if profile else None
    candidates = select(conn, cfg, roles, cfg["max_age_days"], min_score=min_score)
    jobs = pick(candidates, cfg["max_items"])
    today = datetime.now(MADRID).strftime("%d/%m")
    if not jobs and not cfg["send_when_empty"]:
        return {"sent": 0, "waiting": 0, "message": None}
    bar = f" con nota ≥ {min_score}" if min_score is not None else ""
    title = (f"📬 <b>job-radar</b> · {today} · {len(candidates)} nueva{'s' if len(candidates) != 1 else ''}{bar}"
             if jobs else f"📭 <b>job-radar</b> · {today} · sin ofertas nuevas{bar}")
    footer = tracker_footer(conn, cfg)
    text, keyboard, jobs = render(jobs, roles, title, footer)
    waiting = len(candidates) - len(jobs)
    if waiting:
        text += f"\n\n…y {waiting} más: /pendientes"
    if dry_run:
        return {"sent": len(jobs), "waiting": waiting, "message": text}
    message = client.send_message(chat_id, text, keyboard)
    if jobs:
        now = datetime.now(timezone.utc)
        conn.executemany("INSERT OR IGNORE INTO digest_items VALUES (?, ?, ?)",
                         [(j["id_hash"], now, message.get("message_id")) for j in jobs])
    return {"sent": len(jobs), "waiting": waiting, "message": text}


def send_alerts(conn, client, chat_id, cfg: dict | None = None) -> int:
    """Aviso inmediato al terminar una ingesta: las nuevas de hoy con nota ≥ alert_score que aún no te envié.
    Como el sistema anterior, que avisaba en cada búsqueda. Devuelve cuántas avisó."""
    cfg = cfg or load_config()
    profile = scoring.load_profile()
    if not profile:
        return 0
    roles = load_roles()
    jobs = select(conn, cfg, roles, 1, min_score=profile.get("alert_score", 8))[:cfg["max_items"]]
    if not jobs:
        return 0
    title = f"🔥 <b>{len(jobs)} oferta{'s' if len(jobs) != 1 else ''} muy buena{'s' if len(jobs) != 1 else ''}</b>"
    text, keyboard, jobs = render(jobs, roles, title)
    message = client.send_message(chat_id, text, keyboard)
    now = datetime.now(timezone.utc)
    conn.executemany("INSERT OR IGNORE INTO digest_items VALUES (?, ?, ?)",
                     [(j["id_hash"], now, message.get("message_id")) for j in jobs])
    return len(jobs)


def send_pending(conn, client, chat_id, cfg: dict | None = None) -> int:
    """Ofertas del radar aún en estado "nueva" (enviadas o no) de los últimos `pending_days` días."""
    cfg = cfg or load_config()
    roles = load_roles()
    radar.refresh(conn, roles=roles)
    profile = scoring.load_profile()
    min_score = profile["min_score"] if profile else None
    candidates = select(conn, cfg, roles, cfg["pending_days"], include_sent=True, min_score=min_score)
    if not candidates:
        client.send_message(chat_id, "✨ No hay ofertas pendientes de revisar.")
        return 0
    bar = f" con nota ≥ {min_score}" if min_score is not None else ""
    title = f"🗂 <b>Pendientes</b> · {len(candidates)} sin revisar{bar} (últimos {cfg['pending_days']} días)"
    text, keyboard, jobs = render(pick(candidates, cfg["max_items"]), roles, title)
    client.send_message(chat_id, text, keyboard)
    return len(jobs)


SENT = """
SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, d.sent_at
FROM digest_items d JOIN jobs j USING (id_hash)
ORDER BY d.sent_at DESC, j.title
LIMIT ? OFFSET ?
"""


def render_sent(conn, page: int = 1) -> tuple[str, list]:
    """/todas: TODAS las ofertas enviadas alguna vez (cualquier estado), de la más reciente a la más antigua,
    por páginas con ◀️ ▶️. Así ninguna se pierde aunque no la leyeras el día que llegó."""
    total, pending = conn.execute("SELECT count(*), count(*) FILTER (WHERE j.status = 'nueva') "
                                  "FROM digest_items d JOIN jobs j USING (id_hash)").fetchone()
    if not total:
        return "Aún no te he enviado ninguna oferta. /hoy", []
    pages = -(-total // PAGE_SIZE)
    page = min(max(page, 1), pages)
    offset = (page - 1) * PAGE_SIZE
    cursor = conn.execute(SENT, [PAGE_SIZE, offset])
    columns = [c[0] for c in cursor.description]
    lines = [f"📚 <b>Todas las enviadas</b> · {total} ({pending} sin revisar) · página {page}/{pages}"]
    keyboard = []
    for row in cursor.fetchall():
        job = dict(zip(columns, row))
        n = job["n"]
        sent = job["sent_at"].astimezone(MADRID).strftime("%d/%m")
        lines.append(f"\n<b>#{n}</b> {tracker.ICON.get(job['status'], '')} <a href=\"{html.escape(job['url'], quote=True)}\">"
                     f"{html.escape(job['title'])}</a>\n    {_details(job)} · enviada {sent}")
        keyboard.append(status_row(n, job["id_hash"], job["status"]))
    nav = []
    if page > 1:
        nav.append({"text": "◀️ Anterior", "callback_data": f"pg:todas:{page - 1}"})
    if page < pages:
        nav.append({"text": "Siguiente ▶️", "callback_data": f"pg:todas:{page + 1}"})
    if nav:
        keyboard.append(nav)
    return "\n".join(lines)[:MAX_CHARS], keyboard
