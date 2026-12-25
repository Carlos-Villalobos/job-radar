"""Offers from the careers portals of specific companies.

  - Greenhouse, Lever, Ashby, Recruitee and Pinpoint publish their jobs as JSON for any website to show: it is
    not scraping. Their structured fields (work mode, schedule, date) are used as hints.
  - Workday: the JSON API its own careers page uses, filtered by country.
  - Eightfold: the JSON API of its careers page (HP), filtered by country.
  - Oracle Recruiting: the JSON API of its careers page (Hexaware), filtered by country.
  - Sitemap: the index the site publishes for search engines (SuccessFactors, WordPress…); for each job that
    passes the filters its page is downloaded. robots.txt is always respected.
"""
import html
import json as jsonlib
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
import yaml
from scrapling.parser import Selector      # only the parser: downloads go through requests

from job_radar.config import ROOT
from job_radar.normalize import build_job, canonical_url
from job_radar.schema import Job

CONFIG = ROOT / "config" / "sources.yaml"
LOCAL = ROOT / "config" / "sources.local.yaml"      # your `filters` and `boards` (they override sources.yaml); not in git
COMPANIES_FILE = ROOT / "config" / "empresas.yaml"  # YOUR list of companies, editable from the bot (not in git)
UA = {"User-Agent": "job-radar/0.1 (personal job search; +https://github.com/Carlos-Villalobos/job-radar)"}
TIMEOUT = 30


def _get(url: str, method: str = "GET", json: dict | None = None, **params) -> requests.Response:
    """Request with retries: one on 5xx or network errors; on 429 (too many requests) it waits as long as the
    server asks (Retry-After, 60 s max.) and tries up to twice more."""
    for attempt in range(3):
        try:
            if method == "POST":
                r = requests.post(url, json=json, headers=UA, timeout=TIMEOUT)
            else:
                r = requests.get(url, params=params or None, headers=UA, timeout=TIMEOUT)
            if r.status_code == 429 and attempt < 2:
                wait = str(getattr(r, "headers", {}).get("Retry-After", ""))
                time.sleep(min(int(wait), 60) if wait.isdigit() else 15)
                continue
            if r.status_code < 500 or attempt == 2:
                r.raise_for_status()
                return r
        except requests.ConnectionError:
            if attempt == 2:
                raise
        time.sleep(2)
    r.raise_for_status()
    return r


def html_to_text(raw: str) -> str:
    text = html.unescape(raw or "")  # Greenhouse sends the HTML escaped
    text = re.sub(r"<(br|p|li|div|h\d)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n\s*\n+", "\n\n", html.unescape(text)).strip()


def _ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever: milliseconds
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _rfc822(value: str | None) -> datetime | None:
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite", "in-office": "onsite"}
COMMITMENT = {"fulltime": "full_time", "full-time": "full_time", "full time": "full_time",
              "parttime": "part_time", "part-time": "part_time", "part time": "part_time"}


def _norm(value: str | None, table: dict) -> str | None:
    return table.get(re.sub(r"[\s_]", "", (value or "").lower())) or table.get((value or "").lower())


# ---------------------------------------------------------------- one reader per ATS → uniform dicts

def greenhouse(slug: str) -> list[dict]:
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", content="true").json()
    return [{"id": j["id"], "title": j.get("title", ""), "url": j.get("absolute_url", ""),
             "location": (j.get("location") or {}).get("name", ""), "text": html_to_text(j.get("content", "")),
             "posted": _ts(j.get("first_published") or j.get("updated_at")), "mode": None, "schedule": None}
            for j in data.get("jobs", [])]


def lever(slug: str) -> list[dict]:
    r = None
    for host in ("api.lever.co", "api.eu.lever.co"):  # European accounts live in another instance
        try:
            r = _get(f"https://{host}/v0/postings/{slug}", mode="json")
            break
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 404:
                raise
    if r is None:
        raise requests.HTTPError(f"Lever: there is no account '{slug}'")
    return [{"id": j["id"], "title": j.get("text", ""), "url": j.get("hostedUrl", ""),
             "location": (j.get("categories") or {}).get("location") or "",
             "text": j.get("descriptionPlain") or html_to_text(j.get("description", "")),
             "posted": _ts(j.get("createdAt")), "mode": _norm(j.get("workplaceType"), WORKPLACE),
             "schedule": _norm((j.get("categories") or {}).get("commitment"), COMMITMENT)} for j in r.json()]


def ashby(slug: str) -> list[dict]:
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}").json()
    jobs = []
    for j in data.get("jobs", []):
        mode = _norm(j.get("workplaceType"), WORKPLACE) or ("remote" if j.get("isRemote") else None)
        jobs.append({"id": j["id"], "title": j.get("title", ""), "url": j.get("jobUrl", ""),
                     "location": j.get("location") or "", "posted": _ts(j.get("publishedAt")),
                     "text": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
                     "mode": mode, "schedule": _norm(j.get("employmentType"), COMMITMENT)})
    return jobs


def recruitee(slug: str) -> list[dict]:
    data = _get(f"https://{slug}.recruitee.com/api/offers/").json()
    return [{"id": j["id"], "title": j.get("title", ""), "url": j.get("careers_url", ""),
             "location": j.get("location") or "", "posted": _ts(j.get("published_at") or j.get("created_at")),
             "text": html_to_text((j.get("description") or "") + "\n" + (j.get("requirements") or "")),
             "mode": "remote" if j.get("remote") else None,
             "schedule": _norm(j.get("employment_type_code"), COMMITMENT)} for j in data.get("offers", [])]


def pinpoint(slug: str) -> list[dict]:
    data = _get(f"https://{slug}.pinpointhq.com/postings.json").json()
    jobs = []
    for j in data.get("data", []):
        loc = j.get("location") or {}
        jobs.append({"id": j["id"], "title": j.get("title", ""), "url": j.get("url", ""),
                     "location": loc.get("name", "") if isinstance(loc, dict) else str(loc),
                     "posted": _ts(j.get("published_at")), "text": html_to_text(j.get("description", "")),
                     "mode": _norm(j.get("workplace_type"), WORKPLACE),
                     "schedule": _norm(j.get("employment_type"), COMMITMENT)})
    return jobs


READERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "recruitee": recruitee, "pinpoint": pinpoint}


# ---------------------------------------------------------------- robots.txt

@lru_cache(maxsize=None)
def _robots(origin: str) -> list[tuple[bool, str]]:
    """robots.txt rules (allow, path) that apply to me: those for my name or, if there are none, those for `*`."""
    try:
        r = requests.get(f"{origin}/robots.txt", headers=UA, timeout=TIMEOUT)
        lines = r.text.splitlines() if r.status_code == 200 else []
    except requests.RequestException:
        lines = []             # no reachable robots.txt: allowed, as search engines do
    groups, agents, in_rules = {}, [], False
    for line in lines:
        field, _, value = (p.strip() for p in line.split("#")[0].partition(":"))
        if field.lower() == "user-agent":
            agents, in_rules = ([] if in_rules else agents) + [value.lower()], False
            groups.setdefault(value.lower(), [])
        elif field.lower() in ("allow", "disallow"):
            in_rules = True
            for agent in agents if value else []:          # empty "Disallow:" = forbids nothing
                groups[agent].append((field.lower() == "allow", unquote(value)))
    return groups.get(UA["User-Agent"].split("/")[0], groups.get("*", []))


def allowed(url: str) -> bool:
    """RFC 9309: the longest matching rule wins and, on a tie, the one that allows. (urllib.robotparser uses the
    first one: with "Disallow: /" followed by "Allow: /careers", like HP, it would forbid everything.)"""
    parts = urlsplit(url)
    path = unquote((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
    matches = [(len(rule), allow) for allow, rule in _robots(f"{parts.scheme}://{parts.netloc}")
               if re.match(re.escape(rule).replace(r"\*", ".*").removesuffix(r"\$") + ("$" if rule.endswith("$") else ""), path)]
    return max(matches, default=(0, True))[1]


# ---------------------------------------------------------------- Workday and sitemap: filter before downloading
# They publish hundreds or thousands of jobs worldwide. First comes the cheap filter (country, title in the
# list or in the URL) and only those that pass get their description downloaded.

WD_PAGE, WD_MAX = 20, 400
ORACLE_PAGE = 100
WD_DELAY = 1.0   # s between requests: Workday cuts bursts with 429 (HP, BBVA and Santander share the limit)
SITEMAP_MAX_PAGES = 60          # NEW job pages downloaded per company and run
# When looking for the place inside the page, these words are useless: they appear in any description
GENERIC_PLACES = {"remote", "remoto", "anywhere", "worldwide", "europe", "emea", "eu"}


def _workday_country(facets: list, names: set[str]) -> tuple[str, str] | None:
    """(parameter, id) of the country in the Workday page's filters, which are sometimes nested."""
    for facet in facets or []:
        param = facet.get("facetParameter")
        for value in facet.get("values") or []:
            if (value.get("descriptor") or "").lower() in names and value.get("id"):
                return param, value["id"]
            nested = _workday_country([value], names) if value.get("values") else None
            if nested:
                return nested
    return None


class Incomplete(Exception):
    """The portal failed halfway: `jobs` is what was read."""
    def __init__(self, jobs: list[dict], cause: Exception):
        super().__init__(f"incomplete read ({cause})")
        self.jobs = jobs


def workday(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = URL of the careers site, e.g. https://bbva.wd3.myworkdayjobs.com/BBVA. The description of `known`
    offers is not requested again. If something fails halfway, Incomplete: the missing ones go without description
    (title, place and link) and, as they are not `known`, it is requested again in the next ingest."""
    parts = urlsplit(company["id"])
    host, tenant, site = parts.netloc, parts.netloc.split(".")[0], parts.path.strip("/").split("/")[-1]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"

    def call(url, **kw):              # paced: one request per second
        time.sleep(WD_DELAY)
        return _get(url, **kw)
    if not allowed(f"{api}/jobs"):
        raise requests.HTTPError(f"robots.txt does not allow {api}/jobs")
    body = {"appliedFacets": {}, "limit": WD_PAGE, "offset": 0, "searchText": ""}
    first = call(f"{api}/jobs", method="POST", json=body).json()
    country = _workday_country(first.get("facets"), {c.lower() for c in filters.get("countries", [])})
    if not country:
        raise ValueError("Workday: I cannot find the country filter (countries in sources.yaml)")
    body["appliedFacets"] = {country[0]: [country[1]]}
    postings, total, failure = [], None, None
    while body["offset"] < min(total if total is not None else WD_MAX, WD_MAX):
        try:
            data = call(f"{api}/jobs", method="POST", json=body).json()
        except requests.RequestException as e:
            failure = e
            break
        total = data.get("total", 0) if total is None else total
        if not data.get("jobPostings"):
            break
        postings += data["jobPostings"]
        body["offset"] += WD_PAGE
    jobs = []
    for j in postings:
        if not _title_ok(j.get("title", ""), filters):
            continue
        path = j.get("externalPath", "")
        url = f"https://{host}/{site}{path}"
        if canonical_url(url) in known:      # no description or place: only updates last_seen_at (as in sitemap)
            jobs.append({"id": path, "title": j.get("title", ""), "url": url, "location": "", "posted": None,
                         "text": "", "mode": None, "schedule": None})
            continue
        # details: false (the agent's live search) = only the list: one request per page, no 429.
        # With `failure` the portal asked to stop: nothing else is requested from it in this ingest.
        info = {}
        if company.get("details", True) and not failure:
            try:
                info = call(f"{api}{path}").json().get("jobPostingInfo", {})
            except requests.RequestException as e:
                if getattr(e.response, "status_code", None) in (404, 410):      # only that offer was closed
                    continue
                failure = e
        jobs.append({"id": info.get("jobReqId") or path, "title": j.get("title", ""),
                     "url": info.get("externalUrl") or url,
                     "location": f"{info.get('location') or j.get('locationsText', '')}, Spain",
                     "posted": _ts(info.get("startDate")), "text": html_to_text(info.get("jobDescription", "")),
                     "mode": "remote" if "remot" in (info.get("remoteType") or "").lower() else None,
                     "schedule": _norm(info.get("timeType"), COMMITMENT)})
    if failure:
        raise Incomplete(jobs, failure)
    return jobs


def eightfold(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = site root (https://apply.hp.com); `domain` = the company domain its API asks for (hp.com).
    As in Workday: the description of `known` ones is not requested and, if something fails halfway, Incomplete."""
    root, countries = company["id"].rstrip("/"), filters.get("countries") or ["spain"]
    api = f"{root}/api/pcsx"
    if not allowed(f"{api}/search"):
        raise requests.HTTPError(f"robots.txt does not allow {api}/search")

    def call(path, **params):
        time.sleep(WD_DELAY)
        return _get(f"{api}/{path}", domain=company["domain"], **params).json().get("data") or {}
    postings, total, failure = [], 1, None
    while len(postings) < min(total, WD_MAX):
        try:
            data = call("search", query="", location=countries[0].title(), start=len(postings), sort_by="timestamp")
        except requests.RequestException as e:
            if not postings:
                raise
            failure = e
            break
        total = data.get("count", 0)
        if not data.get("positions"):
            break
        postings += data["positions"]
    jobs = []
    for j in postings:
        # a job may be offered in several countries: the local place is kept
        place = next((p for p in j.get("locations") or [] if any(_has_word(p, c) for c in countries)), None)
        if not place or not _title_ok(j.get("name", ""), filters):
            continue
        url, text = f"{root}/careers/job/{j['id']}", ""
        is_known = canonical_url(url) in known
        if not is_known and not failure and company.get("details", True):
            try:
                text = html_to_text(call("position_details", position_id=j["id"]).get("jobDescription", ""))
            except requests.RequestException as e:
                if getattr(e.response, "status_code", None) in (404, 410):      # only that offer was closed
                    continue
                failure = e
        posted = j.get("postedTs")
        jobs.append({"id": j["id"], "title": j["name"], "url": url, "location": "" if is_known else place,
                     "posted": _ts(posted * 1000) if posted else None, "text": text,       # it comes in seconds
                     "mode": _norm(j.get("workLocationOption"), WORKPLACE), "schedule": None})
    if failure:
        raise Incomplete(jobs, failure)
    return jobs


ORACLE_SITE = re.compile(r"/sites/([\w-]+)")
ORACLE_HOST = re.compile(r"https://[\w.-]+\.oraclecloud\.com")


def _oracle_api(url: str, resource: str) -> str:
    api = f"https://{urlsplit(url).netloc}/hcmRestApi/resources/latest/{resource}"
    if not allowed(api):
        raise requests.HTTPError(f"robots.txt does not allow {api}")
    return api


def _oracle_text(url: str, job_id: str) -> str:
    """Description of an offer plus its list of skills, which Oracle keeps apart."""
    items = _get(_oracle_api(url, "recruitingCEJobRequisitionDetails"), onlyData="true", expand="all",
                 finder=f'ById;Id="{job_id}",siteNumber={ORACLE_SITE.search(url)[1]}').json().get("items") or [{}]
    parts = [html_to_text(items[0].get(k) or "") for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                                                           "ExternalQualificationsStr")]
    skills = ", ".join(s["Skill"] for s in items[0].get("skills") or [] if s.get("Skill"))
    return "\n\n".join(p for p in (*parts, f"Skills: {skills}" if skills else "") if p.strip())


def oracle(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = https://<host>.oraclecloud.com/hcmUI/CandidateExperience/en/sites/<site>; `country` = id of the place in
    its filter (selectedLocationsFacet in the URL). Without it, the country in `countries`, as in Workday.
    The description of `known` ones is not requested and, if something fails halfway, Incomplete."""
    api, site = _oracle_api(company["id"], "recruitingCEJobRequisitions"), ORACLE_SITE.search(company["id"])[1]

    def search(country, offset=0):
        time.sleep(WD_DELAY)
        finder = f"findReqs;siteNumber={site},facetsList=LOCATIONS,limit={ORACLE_PAGE},offset={offset},sortBy=POSTING_DATES_DESC"
        items = _get(api, onlyData="true", expand="requisitionList.secondaryLocations",
                     finder=finder + (f",selectedLocationsFacet={country}" if country else "")).json().get("items")
        return (items or [{}])[0]
    country = company.get("country")
    if not country:
        names = {c.lower() for c in filters.get("countries", [])}
        country = next((f["Id"] for f in search(None).get("locationsFacet") or [] if f["Name"].lower() in names), None)
        if not country:
            raise ValueError("Oracle: your country is not in its filter; choose one on its page and use that URL")
    postings, total, failure = [], 1, None
    while len(postings) < min(total, WD_MAX):
        try:
            data = search(country, len(postings))
        except requests.RequestException as e:
            if not postings:
                raise
            failure = e
            break
        total = data.get("TotalJobsCount") or 0
        if not data.get("requisitionList"):
            break
        postings += data["requisitionList"]
    jobs = []
    for j in postings:
        if not _title_ok(j.get("Title", ""), filters):
            continue
        url, text = f"{company['id']}/job/{j['Id']}", ""
        is_known = canonical_url(url) in known
        if not is_known and not failure and company.get("details", True):
            try:
                time.sleep(WD_DELAY)
                text = _oracle_text(url, j["Id"])
            except requests.RequestException as e:
                if getattr(e.response, "status_code", None) in (404, 410):      # only that offer was closed
                    continue
                failure = e
        jobs.append({"id": j["Id"], "title": j["Title"], "url": url,
                     "location": "" if is_known else j.get("PrimaryLocation") or "",
                     "posted": _ts(j.get("PostedDate")), "text": text,
                     "mode": _norm(j.get("WorkplaceType"), WORKPLACE), "schedule": _norm(j.get("JobSchedule"), COMMITMENT)})
    if failure:
        raise Incomplete(jobs, failure)
    return jobs


def describe(url: str) -> str:
    """Description of ONE Workday, Eightfold or Oracle offer (missing from the ingest, e.g. because of a 429).
    A single request to the same public API the ingest uses. "" if it is not from those portals or it fails."""
    parts = urlsplit(url)
    try:
        if parts.netloc.endswith("myworkdayjobs.com"):
            site, _, path = parts.path.strip("/").partition("/")
            api = f"https://{parts.netloc}/wday/cxs/{parts.netloc.split('.')[0]}/{site}/{path}"
            if allowed(api):
                return html_to_text(_get(api).json().get("jobPostingInfo", {}).get("jobDescription", ""))
        if parts.netloc.endswith(".oraclecloud.com") and (m := re.search(r"/sites/[\w-]+/job/(\d+)", parts.path)):
            return _oracle_text(url, m[1])
        m = re.search(r"/careers/job/(\d+)", parts.path)
        company = next((c for c in load_config().get("companies", []) if c.get("ats") == "eightfold"
                        and urlsplit(c["id"]).netloc == parts.netloc), None)
        if m and company and allowed(f"{company['id'].rstrip('/')}/api/pcsx/position_details"):
            data = _get(f"{company['id'].rstrip('/')}/api/pcsx/position_details", domain=company["domain"],
                        position_id=m[1]).json().get("data") or {}
            return html_to_text(data.get("jobDescription", ""))
    except (requests.RequestException, ValueError):
        pass
    return ""


def _sitemap_urls(url: str, pattern: str, depth: int = 0) -> list[str]:
    text = _get(url).text
    locs = [html.unescape(loc) for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)]
    if "<sitemapindex" in text and depth < 2:   # sitemap index: those that may hold jobs are followed
        found = []
        for child in locs:
            if re.search(r"job|vacan|career|empleo|talent|oferta", child, re.I) or len(locs) <= 3:
                found += _sitemap_urls(child, pattern, depth + 1)
        return found
    return [loc for loc in locs if pattern in loc]


def slug_title(url: str, pattern: str) -> str:
    """Approximate title from the URL: .../job/Madrid-QA-Engineer-28001/123456/ -> "Madrid QA Engineer"."""
    slug = unquote(url.split(pattern, 1)[-1]).strip("/").split("/")[0]
    slug = re.sub(r"-jid-\d+$|-\d{5,}.*$", "", html.unescape(slug))
    if not re.search(r"[-_]", slug):                             # "DataScientist" -> "Data Scientist",
        slug = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", slug)          # but "Madrid-DevOps-Engineer" is left alone
    return re.sub(r"[-_]+", " ", slug).strip()


def _page(url: str) -> tuple[str, str]:
    r = _get(url)
    if getattr(r, "encoding", None) == "ISO-8859-1":     # what requests assumes when the site gives no charset: broken accents
        r.encoding = r.apparent_encoding
    raw = r.text
    title = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', raw) or \
        re.search(r"<title[^>]*>([^<]+)</title>", raw)
    text = _description(raw)
    if not text:         # the site does not mark the description: the whole page without menus
        text = html_to_text(re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I))
    return (html.unescape(title.group(1)).strip() if title else ""), re.sub(r"\s+", " ", text).strip()


MIN_DESCRIPTION = 200       # less than this is a summary for search engines, not the description


def _description(raw: str) -> str:
    """Only the job description, if the site marks it with schema.org (itemprop or JSON-LD). "" if not."""
    if "description" not in raw:
        return ""
    page = Selector(raw)
    found = [str(e.get_all_text(separator=" ", strip=True)) for e in page.css('[itemprop="description"]')]
    for script in page.css('script[type="application/ld+json"]::text').getall():
        try:
            data = jsonlib.loads(str(script), strict=False)
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        found += [html_to_text(str(i.get("description") or "")) for i in items
                  if isinstance(i, dict) and "JobPosting" in str(i.get("@type"))]
    return next((t for t in found if len(t) >= MIN_DESCRIPTION), "")


def sitemap(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = site root (/sitemap.xml is used) or the sitemap URL; `pattern` = piece of each job's URL
    (/job/ by default). `filter_location`: true (the city is in the URL), false (company only in Spain,
    e.g. MTP) or "page" (the URL does not say the place: it is looked up in the job page, e.g. Globant)."""
    root = company["id"] if company["id"].endswith(".xml") else company["id"].rstrip("/") + "/sitemap.xml"
    pattern = company.get("pattern", "/job/")
    check_location = company.get("filter_location", True)
    jobs, downloaded = [], 0
    for url in _sitemap_urls(root, pattern):
        guess = slug_title(url, pattern)
        if not _title_ok(guess, filters) or (check_location is True and not _location_ok(guess, filters)):
            continue
        # Only the recognised places are kept from the URL ("Madrid, Spain"), not the whole title
        places = [w.title() for w in filters.get("locations", []) if _has_word(guess, w)]
        location = ", ".join(places[:3]) if check_location is True else ", ".join(places[:2] + ["Spain"])
        if canonical_url(url) in known:
            # Already in the database: not downloaded again. Returned without description only so the ingest updates
            # last_seen_at (store.save recognises it by the URL and does not overwrite the saved description).
            jobs.append({"id": urlsplit(url).path.strip("/")[-120:], "url": url, "title": guess,
                         "location": "" if check_location == "page" else location, "posted": None, "text": "", "mode": None, "schedule": None})
            continue
        if downloaded >= SITEMAP_MAX_PAGES:
            continue
        downloaded += 1
        if not allowed(url):
            continue
        title, text = _page(url)
        if check_location == "page":
            places = [w for w in filters.get("locations", []) if w not in GENERIC_PLACES and _has_word(text, w)]
            if not places:
                continue
            location = ", ".join(places[:3])
        title = re.sub(r"\s+job in\s.*$", "", re.split(r"\s[|–-]\s", title)[0], flags=re.I).strip()
        if not any(w.lower() in title.lower() for w in guess.split() if len(w) > 3):
            title = guess                     # generic site title ("Join our team"): the one in the URL is better
        jobs.append({"id": urlsplit(url).path.strip("/")[-120:], "url": url, "title": title or guess,
                     "location": location,
                     "posted": None, "text": text, "mode": None, "schedule": None})
    return jobs


def rss(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = RSS URL of the jobs category (WordPress: the page + feed/). `location` = place of all its offers;
    `until` = text where the offer ends on the page ("other offers" come after it)."""
    try:
        items = list(ET.fromstring(_get(company["id"]).content).iter("item"))
    except ET.ParseError as e:
        raise ValueError(f"the RSS is not valid ({e})") from e
    jobs = []
    for item in items:
        title, url = html_to_text(item.findtext("title", "")), item.findtext("link", "").strip()
        if not url or not _title_ok(title, filters) or not allowed(url):
            continue
        text = "" if canonical_url(url) in known else _page(url)[1]
        if company.get("until"):
            text = text.split(company["until"])[0].strip()
        jobs.append({"id": urlsplit(url).path.strip("/")[-120:], "title": title, "url": url,
                     "location": company.get("location", ""), "posted": _rfc822(item.findtext("pubDate")),
                     "text": text, "mode": None, "schedule": None})
    return jobs


def manfred(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """Manfred (tech job portal in Spain): `id` = its offers sitemap. Each offer belongs to a different company;
    the data comes from the JSON in the page itself (__NEXT_DATA__)."""
    jobs, downloaded = [], 0
    for url in _sitemap_urls(company["id"], "/ofertas-empleo/"):
        job_id = urlsplit(url).path.split("/")[2]
        guess = slug_title(url, f"/ofertas-empleo/{job_id}/")     # "company-position-dic26"
        if not _title_ok(guess, filters):
            continue
        if canonical_url(url) in known:      # store.save recognises it by the URL and does not overwrite what is saved
            jobs.append({"id": job_id, "url": url, "title": guess, "location": "", "posted": None, "text": "",
                         "mode": None, "schedule": None})
            continue
        if downloaded >= SITEMAP_MAX_PAGES or not allowed(url):
            continue
        downloaded += 1
        m = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', _get(url).text, re.S)
        offer = jsonlib.loads(m.group(1))["props"]["pageProps"].get("offer") if m else None
        if not offer or offer.get("status") != "ACTIVE":
            continue
        cities = (offer.get("locationsSummary") or {}).get("trimmedCities") or []
        remote = offer.get("remote") or 0
        text = html_to_text(jsonlib.loads(offer.get("jsonld") or "{}").get("description", ""))
        pay = ""
        if offer.get("salaryMin"):            # Manfred gives the salary in thousands of euros a year
            pay = f"Salario: {offer['salaryMin']}.000 - {offer.get('salaryMax') or offer['salaryMin']}.000 € al año"
            text = f"{pay}\n{text}"
        jobs.append({"id": job_id, "url": url, "title": offer.get("title") or guess, "company": offer.get("company"),
                     "location": ", ".join([*cities[:3], "Spain"]), "posted": None, "text": text,
                     "mode": "remote" if remote >= 100 else "hybrid" if remote > 0 else "onsite", "schedule": None, "pay": pay})
    return jobs


def amazon(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = ISO-3 country code of amazon.jobs (ESP). The search already brings the description: one call per page."""
    api = "https://www.amazon.jobs/en/search.json"
    if not allowed(api):
        raise requests.HTTPError(f"robots.txt does not allow {api}")
    postings, total = [], 1
    while len(postings) < min(total, WD_MAX):
        data = _get(api, country=company["id"], result_limit=100, offset=len(postings), sort="recent").json()
        total = data.get("hits", 0)
        if not data.get("jobs"):
            break
        postings += data["jobs"]
    jobs = []
    for j in postings:
        if not _title_ok(j.get("title", ""), filters):
            continue
        text = "\n\n".join(html_to_text(j.get(k) or "") for k in ("description", "basic_qualifications",
                                                                   "preferred_qualifications"))
        try:
            posted = datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            posted = None
        jobs.append({"id": j["id_icims"], "title": j["title"], "url": f"https://www.amazon.jobs{j['job_path']}",
                     "location": j.get("normalized_location") or j.get("location", ""), "posted": posted,
                     "text": text.strip(), "mode": None, "schedule": _norm(j.get("job_schedule_type"), COMMITMENT)})
    return jobs


SPECIAL = {"workday": workday, "sitemap": sitemap, "rss": rss, "eightfold": eightfold, "manfred": manfred,
           "amazon": amazon, "oracle": oracle}


# ---------------------------------------------------------------- filters and conversion to the schema

def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word.lower())}(?!\w)", (text or "").lower()) is not None


def _title_ok(title: str, filters: dict) -> bool:
    words = filters.get("title_include")
    return not words or any(_has_word(title, w) for w in words)   # no list (the "todo" search): any role


def _location_ok(location: str, filters: dict) -> bool:
    return any(_has_word(location, w) for w in filters.get("locations", []))


def keep(job: dict, filters: dict) -> bool:
    location_ok = job.get("mode") == "remote" or _location_ok(job["location"], filters)
    return location_ok and _title_ok(job["title"], filters)


def companies() -> list[dict]:
    """The list of companies to search. The first time it is created from sources.yaml (+ an old
    sources.local.yaml); from then on only this file counts, and it is edited from the bot (/companies)."""
    if not COMPANIES_FILE.exists():
        seed = (yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}).get("companies") or []
        if LOCAL.exists():
            seed += (yaml.safe_load(LOCAL.read_text(encoding="utf-8")) or {}).get("companies") or []
        save_companies(seed)
    return yaml.safe_load(COMPANIES_FILE.read_text(encoding="utf-8")) or []


def save_companies(items: list[dict]) -> None:
    COMPANIES_FILE.write_text("# Your companies. Edited from the bot: /companies, /company Name URL. Not in git.\n"
                              + yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")


def load_config(path: Path = CONFIG) -> dict:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    if path == CONFIG:
        config["companies"] = companies()
        local = yaml.safe_load(LOCAL.read_text(encoding="utf-8")) if LOCAL.exists() else None
        for key in ("filters", "boards"):           # each setting you put there replaces the one in sources.yaml
            config.setdefault(key, {}).update((local or {}).get(key) or {})
        from job_radar import roles     # the focus (which titles and searches) comes from config/roles.yaml
        config.setdefault("filters", {}).setdefault("title_include", roles.title_terms())
        config.setdefault("boards", {}).setdefault("queries", roles.board_queries())
    return config


def detect(url: str) -> dict:
    """{ats, id[, pattern]} from the careers page URL. ValueError if I cannot read that portal."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    host, path = parts.netloc.lower(), [p for p in parts.path.split("/") if p]
    first = path[0] if path else ""
    if host.endswith("greenhouse.io") and first:
        return {"ats": "greenhouse", "id": first}
    if host.endswith("lever.co") and first:
        return {"ats": "lever", "id": first}
    if host == "jobs.ashbyhq.com" and first:
        return {"ats": "ashby", "id": first}
    if host.endswith(".recruitee.com"):
        return {"ats": "recruitee", "id": host.split(".")[0]}
    if host.endswith(".pinpointhq.com"):
        return {"ats": "pinpoint", "id": host.split(".")[0]}
    if host.endswith("amazon.jobs"):
        return {"ats": "amazon", "id": "ESP"}
    if host.startswith("apply."):                # Eightfold: apply.hp.com, apply.careers.microsoft.com
        return {"ats": "eightfold", "id": f"https://{parts.netloc}", "domain": ".".join(host.split(".")[-2:])}
    if host.endswith(".myworkdayjobs.com"):
        site = [p for p in path if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)][:1]     # without the language (/en-US/)
        if site:
            return {"ats": "workday", "id": f"https://{parts.netloc}/{site[0]}"}
    if site := ORACLE_SITE.search(url):          # Oracle Recruiting, also behind the company's own domain (/#en/sites/CX_1)
        root = f"https://{parts.netloc}"
        found = ORACLE_HOST.match(root) or (ORACLE_HOST.search(_get(root).text) if allowed(root) else None)
        if found:
            place = re.search(r"selectedLocationsFacet=(\d+)", url)
            return {"ats": "oracle", "id": f"{found[0]}/hcmUI/CandidateExperience/en/sites/{site[1]}",
                    **({"country": place[1]} if place else {})}
    # Anything else: its sitemap, if it has job pages (/job/) and robots.txt allows it
    root = f"https://{parts.netloc}"
    if not allowed(root + "/sitemap.xml"):
        raise ValueError("robots.txt does not allow reading its sitemap")
    try:
        urls = _sitemap_urls(root + "/sitemap.xml", "/job")
    except requests.RequestException:
        urls = []
    for u in urls:
        m = re.search(r"^(.*?/jobs?/)", urlsplit(u).path)
        if m:
            return {"ats": "sitemap", "id": root, "pattern": m[1]}
    raise ValueError("I don't recognise the portal (not Greenhouse/Lever/Ashby/Workday… nor a sitemap with jobs)")


def add_company(name: str, url: str) -> dict:
    """Detects the portal, checks that it answers and adds it to your companies. Returns the entry."""
    entry = {"name": name.strip(), **detect(url)}
    if not entry["name"]:
        raise ValueError("the company name is missing")
    current = companies()
    for c in current:
        if c["name"].lower() == entry["name"].lower() or c["id"] == entry["id"]:
            raise ValueError(f"I already have it as “{c['name']}” ({c['ats']})")
    if entry["ats"] in READERS:                  # APIs: one test call (sitemaps were already read when detecting)
        READERS[entry["ats"]](entry["id"])
    elif entry["ats"] == "eightfold":            # one page is enough to know the API answers
        _get(f"{entry['id']}/api/pcsx/search", domain=entry["domain"], query="", start=0)
    elif entry["ats"] == "oracle":               # also checks that the country is in its filter
        oracle({**entry, "details": False}, load_config().get("filters", {}))
    save_companies([*current, entry])
    return entry


def remove_company(name: str, ats: str | None = None) -> list[dict]:
    """Removes the company (or only its `ats` portal, if it has several). Returns what was removed; [] if absent."""
    current = companies()
    gone = [c for c in current if c["name"].lower() == name.strip().lower() and (not ats or c["ats"] == ats)]
    if gone:
        save_companies([c for c in current if c not in gone])
    return gone


def fetch(config: dict | None = None, known_urls: frozenset = frozenset()) -> tuple[list[Job], dict[str, str]]:
    """Returns (offers, errors per company). A company that is down does not stop the others.
    `known_urls`: URLs saved with a description; Workday, Eightfold, Oracle, sitemaps and RSS do not download it again."""
    config = config or load_config()
    filters = config.get("filters", {})
    jobs, errors = [], {}
    names = [c["name"] for c in config.get("companies", [])]
    for company in config.get("companies", []):
        name, ats, slug = company["name"], company["ats"].lower(), company["id"]
        if names.count(name) > 1:  # same company on two portals (HP): one error must not hide the other
            name = f"{name} ({ats})"
        if ats not in READERS and ats not in SPECIAL:
            errors[name] = f"Unsupported ATS: {ats} (usa {', '.join([*READERS, *SPECIAL])})"
            continue
        try:
            raw = SPECIAL[ats](company, filters, known_urls) if ats in SPECIAL else READERS[ats](slug)
        except Incomplete as e:
            errors[name], raw = str(e), e.jobs
        except (requests.RequestException, ValueError) as e:
            errors[name] = f"{type(e).__name__}: {e}"
            continue
        for j in raw:
            if not j["url"] or not (_title_ok(j["title"], filters) if ats in SPECIAL else keep(j, filters)):
                continue
            jobs.append(build_job(
                title=j["title"], company=j.get("company") or company["name"], location=j["location"], description=j["text"], source=ats,
                source_id=f"{company['name']}:{j['id']}" if ats in SPECIAL else f"{slug}:{j['id']}", url=j["url"], complete=bool(j["text"]), posted_at=j["posted"],
                work_mode_hint=j["mode"], schedule_hint=j["schedule"], salary_text=j.get("pay", ""),
            ))
    return jobs, errors
