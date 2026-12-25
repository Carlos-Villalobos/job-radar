"""Digest: the radar's offers in a Telegram message with buttons (✅ applied · ❌ discarded).

  - Twice a day (09:30 and 20:30 Madrid): new offers since the last digest with score ≥ threshold (config/profile.yaml),
    best score first. Each offer is sent ONCE (digest_items table).
  - Instant alert: when an ingest ends, the new ones with score ≥ alert_score (8 by default).
  - /pending in the bot: those still in status "nueva" (new) with score ≥ threshold, sent or not.
Without config/profile.yaml there is no score filter. What else gets in is set in config/digest.yaml.
"""
import html
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from job_radar import radar, scoring, tracker
from job_radar.config import ROOT
from job_radar.roles import Role, load_roles
from job_radar.skills import alias_pattern

CONFIG_FILE = ROOT / "config" / "digest.yaml"
MADRID = ZoneInfo("Europe/Madrid")
MAX_CHARS = 4000            # Telegram cuts at 4096
DEFAULTS = {"max_items": 15, "max_age_days": 3, "follow_up_days": 7, "send_when_empty": True,
            "exclude_locations": [], "exclude_titles": [], "hide_full_time": False}
MODE = {"remote": "R", "hybrid": "H", "onsite": "OS"}      # NA: the offer does not say (searches only)
PERIOD = {"year": "year", "month": "month", "week": "week", "day": "day", "hour": "h"}
PAGE_SIZE = 10      # offers per page in /all
PENDING_PAGE = 5    # and in /pending

# LinkedIn alerts have no description and nobody says when they close: after 30 days they leave /pending (not /search).
# Never those you marked, annotated or completed.
OLD_ALERT = """(j.source = 'linkedin_email' AND NOT j.complete AND j.status_at IS NULL AND coalesce(j.notes, '') = ''
       AND NOT list_contains(j.sources, 'manual') AND j.ingested_at < now() - INTERVAL 30 DAY)"""

CANDIDATES = f"""
SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, j.complete, j.ingested_at, r.role, s.score, s.notes
FROM jobs j
JOIN job_roles r USING (id_hash)
LEFT JOIN job_scores s USING (id_hash)
LEFT JOIN digest_items d USING (id_hash)
WHERE (j.status = 'nueva' OR j.status_at >= to_timestamp(?))     -- ? = when the list was opened (pages of /pending)
  AND j.ingested_at BETWEEN to_timestamp(?) AND to_timestamp(?)
  AND (d.id_hash IS NULL OR ?)          -- ? = include those already sent (/pending)
  AND NOT {OLD_ALERT}
  AND (CAST(? AS INTEGER) IS NULL AND r.role <> 'other' OR s.score >= CAST(? AS INTEGER))   -- no profile: by family
ORDER BY s.score DESC NULLS LAST, j.complete DESC, j.ingested_at DESC, j.title
"""


def load_config(path: Path = CONFIG_FILE) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    return {**DEFAULTS, **(data or {})}


def select(conn, cfg: dict, roles: list[Role], days: int | None, include_sent: bool = False,
           min_score: int | None = None, at: float | None = None) -> list[dict]:
    """Candidate offers, already filtered. With `min_score`: those with that score or more, best first. Without it
    (no profile): those of the radar's families, sorted by family. `at` (epoch): the list as it was at that moment, so
    marking an offer or a new ingest does not move the others to another page. `days` None: since the beginning."""
    now = at or datetime.now(timezone.utc).timestamp()
    since = now - days * 86400 if days is not None else 0
    cursor = conn.execute(CANDIDATES, [at, since, now, include_sent, min_score, min_score])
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
        return jobs                                     # already sorted by score
    return sorted(jobs, key=lambda j: order[j["role"]])   # sorted is stable: newest first within each family


def pick(jobs: list[dict], limit: int) -> list[dict]:
    """With score: the best `limit`. Without score: a fair split between families (one of each per turn), so a
    family with many offers (QA) does not push the others out."""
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
    """City only: "Sant Cugat del Vallès, Spain" -> "Sant Cugat del Vallès"; country only -> "Spain"."""
    parts = [p.strip() for p in (location or "").split(",") if p.strip() and p.strip().lower() not in COUNTRY]
    return ", ".join(parts[:2]) or ("Spain" if location else "")


def _unconfirmed(job: dict) -> bool:
    """Without a description, the score and the city come only from the alert email: the ad may say something else."""
    return job.get("complete") is False


def _details(job: dict, status: bool = False) -> str:
    unsure = _unconfirmed(job)
    parts = [f"🏢 {job['company']}" if job["company"] else "",
             f"📍 {_place(job['location'])}{'?' if unsure else ''}" if job["location"] else ""]
    parts.append(f"🏠 {MODE.get(job['work_mode'], 'NA')}" if status or job["work_mode"] in MODE else "")
    if status and (s := job.get("status")):
        parts.append(f"{tracker.ICON[s]} {'pending' if s == 'nueva' else tracker.LABELS[s]}")
    if job["schedule"] == "part_time":
        parts.append(f"⏱ part-time ({job['weekly_hours']} h)" if job["weekly_hours"] else "⏱ part-time")
    elif job["schedule"] == "full_time":
        parts.append("⚠️ full-time")
    if job["salary_min"]:
        high = f"–{job['salary_max']:,.0f}" if job["salary_max"] and job["salary_max"] != job["salary_min"] else ""
        parts.append(f"💶 {job['salary_min']:,.0f}{high} {job['salary_currency'] or ''}/{PERIOD.get(job['salary_period'], job['salary_period'] or '')}")
    if unsure and job.get("ingested_at"):
        parts.append(f"📅 {job['ingested_at'].astimezone(MADRID):%d/%m}")
    return " · ".join(html.escape(p) for p in parts if p)


def buttons(n, id_hash: str) -> list[dict]:
    return [{"text": f"✅ #{n}", "callback_data": f"st:postulada:{id_hash}"},
            {"text": f"❌ #{n}", "callback_data": f"st:descartada:{id_hash}"}]


def status_row(n, id_hash: str, status: str) -> list[dict]:
    """Buttons of an offer by status: ✅ applied / ❌ discarded if it is new; otherwise, undo."""
    if status == "nueva":
        return buttons(n, id_hash)
    return [{"text": f"{tracker.ICON[status]} #{n} {tracker.LABELS[status]} · undo", "callback_data": f"st:nueva:{id_hash}"}]


def entry(job: dict, status: bool = False) -> str:
    """An offer in 2 lines, as in the digest (HTML): score, number and title · company and place.
    The API uses it too, so the n8n agent shows it the same way. Without `n` or score, they are left out.
    `status`: also the status and an unknown work mode (searches; in the digest almost everything is new).
    Without a description: `6*`, `Madrid?` and the day it arrived."""
    head = [f"<b><a href=\"{html.escape(job['url'], quote=True)}\">{html.escape(job['title'])}</a></b>"]
    if job.get("n"):
        head.insert(0, f"#{job['n']}")
    if (score := job.get("score")) is not None:
        head.insert(0, f"{'🟢' if score >= 8 else '🟡' if score >= 5 else '⚪'} <b>{score}</b>{'*' if _unconfirmed(job) else ''}")
    return "\n".join(line for line in (" ".join(head), _details(job, status)) if line)


def render(jobs: list[dict], roles: list[Role], title: str, footer: str = "",
           spaced: bool = False) -> tuple[str, list, list[dict]]:
    """HTML text + keyboard. If it does not fit in one message, offers are cut from the end. Also returns the included ones.
    With score: best first, with the score and its reasons. Without score: grouped by family.
    `spaced`: an empty line between offers (/pending)."""
    labels = {r.key: r.label for r in roles}
    scored = bool(jobs) and jobs[0].get("score") is not None
    while True:
        lines, keyboard, current = [title, ""] if scored else [title], [], None
        for job in jobs:
            n = job["n"]
            gap = "\n" if spaced and keyboard else ""
            if scored:
                lines.append(gap + entry(job))
            else:
                if job["role"] != current:
                    gap = ""                            # the family heading already brings its empty line
                    current = job["role"]
                    count = sum(j["role"] == current for j in jobs)
                    lines.append(f"\n<b>{html.escape(labels.get(current, current))}</b> ({count})")
                lines.append(gap + entry(job))
            keyboard.append(status_row(n, job["id_hash"], job.get("status", "nueva")))
        text = "\n".join(lines) + (f"\n\n{footer}" if footer else "")
        if len(text) <= MAX_CHARS or not jobs:
            return text, keyboard, jobs
        jobs = jobs[:-1]


def tracker_footer(conn) -> str:
    """How your applications are going. Those waiting for days are listed by /followup."""
    counts = tracker.counts(conn)
    active = [s for s in ("preparando", "postulada", "entrevista", "oferta") if counts.get(s)]
    return "📌 " + " · ".join(f"{tracker.ICON[s]} {tracker.LABELS[s]}: {counts[s]}" for s in active) if active else ""


def send_daily(conn, client, chat_id, cfg: dict | None = None, dry_run: bool = False) -> dict:
    """Daily digest. Marks as sent only the offers that really went out in the message."""
    cfg = cfg or load_config()
    roles = load_roles()
    radar.refresh(conn, roles=roles)          # roles, skills and scores with the current YAML files
    profile = scoring.load_profile()
    min_score = profile["min_score"] if profile else None
    candidates = select(conn, cfg, roles, cfg["max_age_days"], min_score=min_score)
    jobs = pick(candidates, cfg["max_items"])
    today = datetime.now(MADRID).strftime("%d/%m")
    if not jobs and not cfg["send_when_empty"]:
        return {"sent": 0, "waiting": 0, "message": None}
    left = len(select(conn, cfg, roles, None, include_sent=True, min_score=min_score))   # as in /pending
    bar = f" ≥ {min_score}" if min_score is not None else ""
    count = f"{len(candidates)} offer{'s' if len(candidates) != 1 else ''}{bar}" if jobs else "no new offers"
    title = f"{'📬' if jobs else '📭'} <b>job-radar</b> · {today} · {count} · {left} pending"
    footer = tracker_footer(conn)
    text, keyboard, jobs = render(jobs, roles, title, footer)
    waiting = len(candidates) - len(jobs)
    if waiting:
        text += f"\n\n…and {waiting} more: /pending"
    if dry_run:
        return {"sent": len(jobs), "waiting": waiting, "message": text}
    message = client.send_message(chat_id, text, keyboard)
    if jobs:
        now = datetime.now(timezone.utc)
        conn.executemany("INSERT OR IGNORE INTO digest_items VALUES (?, ?, ?)",
                         [(j["id_hash"], now, message.get("message_id")) for j in jobs])
    return {"sent": len(jobs), "waiting": waiting, "message": text}


def send_alerts(conn, client, chat_id, cfg: dict | None = None) -> int:
    """Instant alert after an ingest: today's new ones with score ≥ alert_score not sent yet.
    Returns how many were sent."""
    cfg = cfg or load_config()
    profile = scoring.load_profile()
    if not profile:
        return 0
    roles = load_roles()
    jobs = select(conn, cfg, roles, 1, min_score=profile.get("alert_score", 8))[:cfg["max_items"]]
    if not jobs:
        return 0
    title = f"🔥 <b>{len(jobs)} very good offer{'s' if len(jobs) != 1 else ''}</b>"
    text, keyboard, jobs = render(jobs, roles, title)
    message = client.send_message(chat_id, text, keyboard)
    now = datetime.now(timezone.utc)
    conn.executemany("INSERT OR IGNORE INTO digest_items VALUES (?, ?, ?)",
                     [(j["id_hash"], now, message.get("message_id")) for j in jobs])
    return len(jobs)


def pending(conn, cfg: dict | None = None) -> list[dict]:
    """Offers on the radar still "nueva" (new), sent or not."""
    cfg = cfg or load_config()
    roles = load_roles()
    radar.refresh(conn, roles=roles)
    profile = scoring.load_profile()
    return select(conn, cfg, roles, None, include_sent=True,
                  min_score=profile["min_score"] if profile else None)


def send_pending(conn, client, chat_id, cfg: dict | None = None) -> None:
    radar.refresh(conn, roles=load_roles())
    client.send_message(chat_id, *render_pending(conn, cfg=cfg))


def render_pending(conn, page: int = 1, opened: int | None = None, cfg: dict | None = None) -> tuple[str, list]:
    """/pending, 5 per page with ◀️ ▶️. `opened` (epoch in ms) travels in the buttons: every page belongs to the list of
    that moment, and what you mark stays in its place with its undo button."""
    cfg = cfg or load_config()
    roles = load_roles()
    profile = scoring.load_profile()
    min_score = profile["min_score"] if profile else None
    opened = opened or int(datetime.now(timezone.utc).timestamp() * 1000) + 1
    jobs = select(conn, cfg, roles, None, include_sent=True, min_score=min_score, at=opened / 1000)
    if not jobs:
        return "✨ No offers left to review.", []
    pages = -(-len(jobs) // PENDING_PAGE)
    page = min(max(page, 1), pages)
    left = sum(job["status"] == "nueva" for job in jobs)
    title = (f"🗂 <b>Pending</b> · {left} not reviewed"
             + (f" · page {page}/{pages}" if pages > 1 else ""))
    text, keyboard, _ = render(jobs[(page - 1) * PENDING_PAGE: page * PENDING_PAGE], roles, title, spaced=True)
    nav = [{"text": label, "callback_data": f"pg:pend:{p}:{opened}"}
           for label, p in (("◀️ Previous", page - 1), ("Next ▶️", page + 1)) if 1 <= p <= pages]
    return text, keyboard + ([nav] if nav else [])


SENT = """
SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, j.status, j.complete, j.ingested_at, d.sent_at
FROM digest_items d JOIN jobs j USING (id_hash)
ORDER BY d.sent_at DESC, j.title
LIMIT ? OFFSET ?
"""


def render_sent(conn, page: int = 1) -> tuple[str, list]:
    """/all: EVERY offer ever sent (any status), newest first, paged with ◀️ ▶️. That way none is lost even if
    you did not read it the day it arrived."""
    total, pending = conn.execute("SELECT count(*), count(*) FILTER (WHERE j.status = 'nueva') "
                                  "FROM digest_items d JOIN jobs j USING (id_hash)").fetchone()
    if not total:
        return "I have not sent you any offer yet. /pending", []
    pages = -(-total // PAGE_SIZE)
    page = min(max(page, 1), pages)
    offset = (page - 1) * PAGE_SIZE
    cursor = conn.execute(SENT, [PAGE_SIZE, offset])
    columns = [c[0] for c in cursor.description]
    lines = [f"📚 <b>All sent offers</b> · {total} ({pending} not reviewed) · page {page}/{pages}"]
    keyboard = []
    for row in cursor.fetchall():
        job = dict(zip(columns, row))
        n = job["n"]
        sent = job["sent_at"].astimezone(MADRID).strftime("%d/%m")
        lines.append(f"\n<b>#{n}</b> {tracker.ICON.get(job['status'], '')} <a href=\"{html.escape(job['url'], quote=True)}\">"
                     f"{html.escape(job['title'])}</a>\n    {_details(job)} · sent {sent}")
        keyboard.append(status_row(n, job["id_hash"], job["status"]))
    nav = []
    if page > 1:
        nav.append({"text": "◀️ Previous", "callback_data": f"pg:todas:{page - 1}"})
    if page < pages:
        nav.append({"text": "Next ▶️", "callback_data": f"pg:todas:{page + 1}"})
    if nav:
        keyboard.append(nav)
    return "\n".join(lines)[:MAX_CHARS], keyboard
