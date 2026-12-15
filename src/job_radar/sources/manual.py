"""Offers you send to the bot.

Free format: the message must carry the offer's link. If it also has text, the first line is the title ("Title @
Company" or "Title - Company") and the rest is the description. With only the link, the page is read (respecting
robots.txt), except on portals that forbid scraping (LinkedIn, Indeed, InfoJobs…).
"""
import re
from urllib.parse import urlsplit

import requests

from job_radar.normalize import build_job
from job_radar.schema import Job
from job_radar.sources.ats import _page, allowed

SOURCE = "manual"
URL = re.compile(r"https?://[^\s<>\"]+")
NO_FETCH = ("linkedin.com", "indeed.com", "infojobs.net", "glassdoor.", "tecnoempleo.com")
COMPANY_SPLIT = re.compile(r"\s+(?:@|-|–|—|\|)\s+")


def parse(text: str, fetch_page=None) -> Job | None:
    """Job from the message, or None if it has no link."""
    match = URL.search(text or "")
    if not match:
        return None
    url = match.group(0).rstrip(".,;)")
    lines = [line.strip() for line in URL.sub("", text).splitlines() if line.strip()]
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
