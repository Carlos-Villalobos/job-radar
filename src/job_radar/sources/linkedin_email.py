"""LinkedIn job alerts read over IMAP in READ-ONLY mode (it never marks, moves or deletes emails).

LinkedIn forbids scraping: this is the only way to its offers. Each email carries, in plain text, blocks of
"title / company / location / [decorations] / View job: <url>" separated by dashes. There is only title, company and
location: the offers stay complete=False until another source provides the description.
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
SALARY_LINE = re.compile(r"(?=.*[€$£])[\d€$£.,k\s–-]+(?:(?:/|al|a la|por|per)\s*[^\W\d]+)?", re.I)   # "€35K-€53K / year"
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
    """Offers in an alert email. Ignores emails that are not alerts (they have no /jobs/view/ links)."""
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
        # the last 3 useful lines before "View job" (there may be email headers above)
        info = [line for line in lines if line and not NOISE.search(line) and "http" not in line]
        pay = next((line for line in info[-2:] if SALARY_LINE.fullmatch(line)), "")     # it comes below the place
        info = [line for line in info if line != pay][-3:]
        if len(info) < 2:
            continue
        title, company, location = (info + [""])[:3] if len(info) == 3 else (info[0], info[1], "")
        jobs.append(build_job(
            title=title, company=company, location=location, description="", source=SOURCE,
            source_id=link.group(1), url=f"https://www.linkedin.com/jobs/view/{link.group(1)}",
            complete=False, posted_at=posted, salary_text=pay,
        ))
    return jobs


def fetch(days: int = 3) -> list[Job]:
    """Reads the alerts of the last `days` days. Needs IMAP_USER and IMAP_PASSWORD (app password)."""
    user, password = env("IMAP_USER"), env("IMAP_PASSWORD")
    if not user or not password:
        raise RuntimeError("IMAP_USER / IMAP_PASSWORD are missing in .env")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    jobs: list[Job] = []
    with imaplib.IMAP4_SSL(env("IMAP_HOST", "imap.gmail.com")) as box:
        box.login(user, password)
        box.select(env("IMAP_FOLDER", "INBOX"), readonly=True)
        _, data = box.search(None, f'(FROM "{SENDER}" SINCE {since})')
        for num in data[0].split():
            _, msg_data = box.fetch(num, "(BODY.PEEK[])")  # PEEK: does not mark as read
            jobs.extend(parse_message(email.message_from_bytes(msg_data[0][1])))
    return jobs
