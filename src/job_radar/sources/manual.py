"""Offers you send to the bot.

Free format: the message must carry the offer's link. If it also has text, the first line is the title ("Title @
Company" or "Title - Company") and the rest is the description. An ad
copied from LinkedIn (title, "place · 2 weeks ago" line and text) also brings the place. With only the link, the page is read (respecting
robots.txt), except on portals that forbid scraping (LinkedIn, Indeed, InfoJobs…).
"""
import re
from urllib.parse import urlsplit

import requests

from job_radar.normalize import build_job, work_mode
from job_radar.schema import Job
from job_radar.sources.ats import _page, allowed

SOURCE = "manual"
URL = re.compile(r"https?://[^\s<>\"]+")
NO_FETCH = ("linkedin.com", "indeed.com", "infojobs.net", "glassdoor.", "tecnoempleo.com")
COMPANY_SPLIT = re.compile(r"\s+(?:@|-|–|—|\|)\s+")

# "Barcelona, Catalonia, Spain · 2 weeks ago · 76 people clicked apply": the line below the title in a LinkedIn ad
LINKEDIN_LINE = re.compile(r"(.+?)\s+·\s.*?(?:\d+\+?\s\w+\sago|hace\s\d+)\b", re.I)
LINKEDIN_BUTTONS = {"share", "compartir", "show more options", "mostrar más opciones"}


def _linkedin(lines: list[str]) -> dict | None:
    """title, company, location, description and mode of an ad copied from LinkedIn; None if it is not one."""
    for i, line in enumerate(lines[:12]):
        if i and (place := LINKEDIN_LINE.match(line)):
            above = [x for x in lines[:i] if x.lower() not in LINKEDIN_BUTTONS]
            if not above:
                return None
            chips = [work_mode(x) for x in lines[i + 1:i + 8] if len(x) < 25]           # Hybrid · Full-time · Apply…
            return {"title": above[-1], "company": above[-2] if len(above) > 1 else "", "location": place[1],
                    "description": "\n".join(lines[i + 1:]), "mode": next((m for m in chips if m != "unknown"), None)}
    return None


def parse(text: str, fetch_page=None) -> Job | None:
    """Job from the message, or None if it has no link."""
    match = URL.search(text or "")
    if not match:
        return None
    url = match.group(0).rstrip(".,;)")
    lines = [line.strip() for line in URL.sub("", text).splitlines() if line.strip()]
    if ad := _linkedin(lines):
        return build_job(title=ad["title"][:200], company=ad["company"][:120], location=ad["location"],
                         description=ad["description"], source=SOURCE, source_id=url, url=url,
                         complete=len(ad["description"]) >= 200, work_mode_hint=ad["mode"])
    if lines and len(lines[0]) > 120:          # a long paragraph is not a title: it is all description
        title, description = "", "\n".join(lines)
    else:
        title, description = (lines[0], "\n".join(lines[1:])) if lines else ("", "")
    host = urlsplit(url).netloc.lower()
    if not description and not any(h in host for h in NO_FETCH):
        try:
            page_title, page_text = (fetch_page or _fetch)(url)
            title, description = title or page_title, page_text
        except requests.RequestException:
            pass
    if not title:
        job_id = re.search(r"(\d{6,})", url)
        title = f"Offer from {host.removeprefix('www.')}" + (f" {job_id.group(1)}" if job_id else "")
    parts = COMPANY_SPLIT.split(title, maxsplit=1)
    title, company = (parts[0], parts[1]) if len(parts) == 2 else (title, "")
    return build_job(title=title[:200], company=company[:120], location="", description=description, source=SOURCE,
                     source_id=url, url=url, complete=len(description) >= 200)


def _fetch(url: str) -> tuple[str, str]:
    if not allowed(url):
        raise requests.RequestException("robots.txt does not allow it")
    title, text = _page(url)
    return re.split(r"\s[|–-]\s", title)[0].strip(), text
