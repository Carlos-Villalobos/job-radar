"""Normalisation rules: free text from each source → schema fields. No models: rules tested with Pytest."""
import hashlib
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from job_radar.schema import Job

# ---------------------------------------------------------------- id_hash

# Decorations that change between sources for the same offer: "(m/f/d)", "(H/M)", "- Remoto", salary ranges…
TITLE_NOISE = re.compile(
    r"\((?:m/f/d|f/m/d|m/w/d|h/m|m/h|x/f/m|f/m/x|all genders|gn)\)|\b(?:m/f/d|h/m)\b|"
    r"[|·–-]\s*(?:remote|remoto|hybrid|híbrido|hibrido|on-?site|presencial)\b.*$|"
    r"[|·–-]?\s*[€$£]\s?\d[\d.,]*\s*k?(?:\s*[-–]\s*[€$£]?\s?\d[\d.,]*\s*k?)?.*$",
    re.I)
LEGAL_SUFFIX = re.compile(r"\b(?:s\.?l\.?u?|s\.?a\.?|gmbh|ltd|inc|llc|plc|s\.?l\.?l\.?)\.?$", re.I)


def _fold(text: str) -> str:
    """lowercase, no accents, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def clean_title(title: str) -> str:
    return re.sub(r"\s{2,}", " ", TITLE_NOISE.sub("", title or "")).strip(" -|·–")


def clean_company(company: str) -> str:
    return LEGAL_SUFFIX.sub("", (company or "").strip()).strip(" ,.")


def city(location: str) -> str:
    """'Madrid, Comunidad de Madrid, España (Híbrido)' → 'madrid'."""
    base = re.sub(r"\(.*?\)", "", location or "").split(",")[0]
    return _fold(base)


def make_id_hash(title: str, company: str, location: str) -> str:
    key = "|".join([_fold(clean_title(title)), _fold(clean_company(company)), city(location)])
    return hashlib.sha1(key.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- canonical URL

TRACKING = re.compile(r"^(?:utm_\w*|trk\w*|refid|trackingid|lipi|midtoken|midsig|eid|otptoken|gh_src|source|ref)$", re.I)


def canonical_url(url: str) -> str:
    url = (url or "").strip()
    li = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)", url)
    if li:
        return f"https://www.linkedin.com/jobs/view/{li.group(1)}"
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not TRACKING.match(k)])
    return urlunsplit((parts.scheme or "https", parts.netloc.lower(), parts.path.rstrip("/") or "/", query, ""))


# ---------------------------------------------------------------- work mode, schedule and salary

REMOTE = re.compile(r"\b(?:remote|remoto|teletrabajo|100\s?% (?:remote|remoto)|work from home|full remote)\b", re.I)
HYBRID = re.compile(r"\b(?:hybrid|h[ií]brid[oa]|semipresencial)\b", re.I)
ONSITE = re.compile(r"\b(?:on-?site|presencial|in-office|in office)\b", re.I)
PART = re.compile(r"\b(?:part[- ]time|media jornada|jornada parcial|tiempo parcial|working student|werkstudent)\b", re.I)
FULL = re.compile(r"\b(?:full[- ]time|jornada completa|tiempo completo)\b", re.I)
HOURS = re.compile(r"\b(\d{1,2})\s*(?:h|horas|hours|hrs)\b\.?\s*(?:/|a la|por|per|semanales|weekly|a week|/week)", re.I)


def work_mode(*texts: str) -> str:
    """Priority: title and location first (more reliable), then the description."""
    for text in texts:
        if HYBRID.search(text or ""):
            return "hybrid"
        if REMOTE.search(text or ""):
            return "remote"
        if ONSITE.search(text or ""):
            return "onsite"
    return "unknown"


def schedule(text: str) -> tuple[str, int | None]:
    hours = HOURS.search(text or "")
    weekly = int(hours.group(1)) if hours and 5 <= int(hours.group(1)) <= 60 else None
    if PART.search(text or "") or (weekly and weekly < 35):
        return "part_time", weekly
    if FULL.search(text or "") or (weekly and weekly >= 35):
        return "full_time", weekly
    return "unknown", weekly


CURRENCY = {"€": "EUR", "eur": "EUR", "$": "USD", "usd": "USD", "£": "GBP", "gbp": "GBP"}
SALARY = re.compile(
    r"(?P<c1>[€$£])?\s?(?P<a>\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?)\s?(?P<k1>k)?\s*(?P<c2>€|eur|usd|\$|£)?"
    r"(?:\s*[-–a]\s*(?P<c3>[€$£])?\s?(?P<b>\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?)\s?(?P<k2>k)?\s*(?P<c4>€|eur|usd|\$|£)?)?"
    r"\s*(?:/|al|a la|por|per|an?)?\s*(?P<p>año|year|yr|annual|anual|mes|month|hora|hour|hr|h\b)?",
    re.I)


def _amount(raw: str, k: bool) -> float:
    if re.search(r"[.,]\d{3}$", raw) or re.search(r"[.,]\d{3}[.,]", raw):
        raw = re.sub(r"[.,](?=\d{3}\b)", "", raw)
    value = float(raw.replace(",", "."))
    return value * 1000 if k else value


def salary(text: str) -> tuple[float | None, float | None, str | None, str | None]:
    """'€30.000 Al Año' → (30000, 30000, EUR, year) · '€40K - €42K' → (40000, 42000, EUR, None) · '$35/hr'."""
    for m in SALARY.finditer(text or ""):
        cur = next((m.group(g) for g in ("c1", "c2", "c3", "c4") if m.group(g)), None)
        if not cur:  # no currency means it is not a salary (avoids years, hours, etc.)
            continue
        low = _amount(m.group("a"), bool(m.group("k1") or m.group("k2")))
        high = _amount(m.group("b"), bool(m.group("k2"))) if m.group("b") else low
        period = (m.group("p") or "").lower()
        period = ("year" if period[:1] in ("a", "y") else "month" if period[:1] == "m"
                  else "hour" if period[:1] == "h" else None)
        if period is None:
            period = "hour" if high < 200 else "month" if high < 10000 else "year"
        return low, high, CURRENCY[cur.lower()], period
    return None, None, None, None


# ---------------------------------------------------------------- from a source to the schema

def build_job(*, title: str, company: str, location: str, description: str, source: str, source_id: str,
              url: str, complete: bool, posted_at=None, work_mode_hint: str | None = None,
              schedule_hint: str | None = None, salary_text: str = "") -> Job:
    """The *_hint values come from structured fields of the source (ATS) and take priority over the text."""
    text = " ".join([title, location, description])
    sched, hours = schedule(text)
    # Not in the description: it took company figures ("$6bn to businesses") for the salary
    smin, smax, cur, period = salary(f"{salary_text} {title}")
    mode = work_mode_hint if work_mode_hint in ("remote", "hybrid", "onsite") else \
        work_mode(title, location, description)
    return Job(
        id_hash=make_id_hash(title, company, location), title=clean_title(title) or title.strip(),
        company=clean_company(company), location=(location or "").strip(),
        work_mode=mode, schedule=schedule_hint if schedule_hint in ("part_time", "full_time") else sched,
        weekly_hours=hours,
        salary_min=smin, salary_max=smax, salary_currency=cur, salary_period=period,
        description=(description or "").strip(), source=source, source_id=str(source_id),
        url=canonical_url(url), complete=complete, posted_at=posted_at,
    )
