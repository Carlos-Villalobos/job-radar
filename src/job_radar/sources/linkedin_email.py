"""Alertas de empleo de LinkedIn leídas por IMAP en modo SOLO LECTURA (no marca, mueve ni borra correos).

LinkedIn prohíbe el scraping: esta es la única vía para sus ofertas. Cada correo trae, en texto plano, bloques
"título / empresa / ubicación / [adornos] / View job: <url>" separados por guiones. Solo hay título, empresa y
ubicación: las ofertas quedan con complete=False hasta que otra fuente aporte la descripción.
"""
import email
import html
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import parsedate_to_datetime

from job_radar.config import env
from job_radar.normalize import build_job
from job_radar.schema import Job

SOURCE = "linkedin_email"
SENDER = "linkedin.com"
JOB_LINK = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s]*-)?(\d+)", re.I)
SEPARATOR = re.compile(r"-{10,}")
NOISE = re.compile(
    r"^(view job|ver anuncio|ver empleo|easy apply|solicitud sencilla|solicitar|promoted|promocionad|"
    r"actively recruiting|contratando activamente|this company is actively hiring|esta empresa está contratando|"
    r"apply with resume|solicita con tu|be an early applicant|sé de los primeros|fast growing|top applicant|"
    r"\d[\d.,]* (school alums?|company alums?|company alumni|alumni|antiguos|connections?|contactos?|applicants?|"
    r"solicitudes|personas?|people)|"
    r"hace \d|\d+ (day|hour|week|month)s? ago|responds? |responde|your application was sent|se ha enviado|"
    r"applied on|solicitado el|see all jobs|ver todos)", re.I)


def _plain_text(msg: Message) -> str:
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def _strip_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def parse_message(msg: Message) -> list[Job]:
    """Ofertas de un correo de alerta. Ignora correos que no son alertas (no tienen enlaces /jobs/view/)."""
    try:
        posted = parsedate_to_datetime(msg.get("Date")) if msg.get("Date") else None
    except (TypeError, ValueError):
        posted = None
    jobs = []
    for block in SEPARATOR.split(_plain_text(msg)):
        link = JOB_LINK.search(block)
        if not link:
            continue
        lines = [_strip_tags(line) for line in block[:link.start()].splitlines()]
        # las 3 últimas líneas útiles antes de "View job" (antes puede haber encabezados del correo)
        info = [line for line in lines if line and not NOISE.search(line) and "http" not in line][-3:]
        if len(info) < 2:
            continue
        title, company, location = (info + [""])[:3] if len(info) == 3 else (info[0], info[1], "")
        jobs.append(build_job(
            title=title, company=company, location=location, description="", source=SOURCE,
            source_id=link.group(1), url=f"https://www.linkedin.com/jobs/view/{link.group(1)}",
            complete=False, posted_at=posted,
        ))
    return jobs


def fetch(days: int = 3) -> list[Job]:
    """Lee las alertas de los últimos `days` días. Requiere IMAP_USER e IMAP_PASSWORD (contraseña de aplicación)."""
    user, password = env("IMAP_USER"), env("IMAP_PASSWORD")
    if not user or not password:
        raise RuntimeError("Faltan IMAP_USER / IMAP_PASSWORD en .env")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    jobs: list[Job] = []
    with imaplib.IMAP4_SSL(env("IMAP_HOST", "imap.gmail.com")) as box:
        box.login(user, password)
        box.select(env("IMAP_FOLDER", "INBOX"), readonly=True)
        _, data = box.search(None, f'(FROM "{SENDER}" SINCE {since})')
        for num in data[0].split():
            _, msg_data = box.fetch(num, "(BODY.PEEK[])")  # PEEK: no marca como leído
            jobs.extend(parse_message(email.message_from_bytes(msg_data[0][1])))
    return jobs
