"""Ofertas de los portales de empleo de empresas concretas.

  - Greenhouse, Lever, Ashby, Recruitee y Pinpoint publican sus vacantes en JSON para que cualquier web las
    muestre: no es scraping. Sus campos estructurados (modalidad, jornada, fecha) se usan como pista.
  - Workday: la API JSON que usa su propia página de empleo, filtrada por país.
  - Eightfold: la API JSON de su página de empleo (HP), filtrada por país.
  - Sitemap: el índice que el sitio publica para buscadores (SuccessFactors, WordPress…); de cada vacante que
    pasa los filtros se descarga su página. Siempre se respeta robots.txt.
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
from scrapling.parser import Selector      # solo el parser: se descarga con requests

from job_radar.config import ROOT
from job_radar.normalize import build_job, canonical_url
from job_radar.schema import Job

CONFIG = ROOT / "config" / "sources.yaml"
LOCAL = ROOT / "config" / "sources.local.yaml"      # tus `filters` y `boards` (mandan sobre los de sources.yaml); fuera de git
COMPANIES_FILE = ROOT / "config" / "empresas.yaml"  # TU lista de empresas, editable desde el bot (fuera de git)
UA = {"User-Agent": "job-radar/0.1 (personal job search; +https://github.com/Carlos-Villalobos/job-radar)"}
TIMEOUT = 30


def _get(url: str, method: str = "GET", json: dict | None = None, **params) -> requests.Response:
    """Petición con reintentos: ante 5xx o red, uno; ante 429 (demasiadas peticiones), espera lo que pida el
    servidor (Retry-After, máx. 60 s) y lo intenta hasta dos veces más."""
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
    text = html.unescape(raw or "")  # Greenhouse manda el HTML escapado
    text = re.sub(r"<(br|p|li|div|h\d)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n\s*\n+", "\n\n", html.unescape(text)).strip()


def _ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever: milisegundos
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


# ---------------------------------------------------------------- un lector por ATS → dicts homogéneos

def greenhouse(slug: str) -> list[dict]:
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", content="true").json()
    return [{"id": j["id"], "title": j.get("title", ""), "url": j.get("absolute_url", ""),
             "location": (j.get("location") or {}).get("name", ""), "text": html_to_text(j.get("content", "")),
             "posted": _ts(j.get("first_published") or j.get("updated_at")), "mode": None, "schedule": None}
            for j in data.get("jobs", [])]


def lever(slug: str) -> list[dict]:
    r = None
    for host in ("api.lever.co", "api.eu.lever.co"):  # las cuentas europeas viven en otra instancia
        try:
            r = _get(f"https://{host}/v0/postings/{slug}", mode="json")
            break
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 404:
                raise
    if r is None:
        raise requests.HTTPError(f"Lever: no existe la cuenta '{slug}'")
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
    """Reglas (permite, ruta) de robots.txt que me tocan: las de mi nombre o, si no hay, las de `*`."""
    try:
        r = requests.get(f"{origin}/robots.txt", headers=UA, timeout=TIMEOUT)
        lines = r.text.splitlines() if r.status_code == 200 else []
    except requests.RequestException:
        lines = []             # sin robots.txt accesible: se permite, como hacen los buscadores
    groups, agents, in_rules = {}, [], False
    for line in lines:
        field, _, value = (p.strip() for p in line.split("#")[0].partition(":"))
        if field.lower() == "user-agent":
            agents, in_rules = ([] if in_rules else agents) + [value.lower()], False
            groups.setdefault(value.lower(), [])
        elif field.lower() in ("allow", "disallow"):
            in_rules = True
            for agent in agents if value else []:          # «Disallow:» vacío = no prohíbe nada
                groups[agent].append((field.lower() == "allow", unquote(value)))
    return groups.get(UA["User-Agent"].split("/")[0], groups.get("*", []))


def allowed(url: str) -> bool:
    """RFC 9309: manda la regla más larga que coincide y, en empate, la que permite. (urllib.robotparser usa la
    primera: con «Disallow: /» seguido de «Allow: /careers», como HP, lo prohibiría todo.)"""
    parts = urlsplit(url)
    path = unquote((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
    matches = [(len(rule), allow) for allow, rule in _robots(f"{parts.scheme}://{parts.netloc}")
               if re.match(re.escape(rule).replace(r"\*", ".*").removesuffix(r"\$") + ("$" if rule.endswith("$") else ""), path)]
    return max(matches, default=(0, True))[1]


# ---------------------------------------------------------------- Workday y sitemap: filtran antes de descargar
# Publican cientos o miles de vacantes en todo el mundo. Primero se filtra con lo barato (país, título en la
# lista o en la URL) y solo de las que pasan se descarga la descripción.

WD_PAGE, WD_MAX = 20, 400
WD_DELAY = 1.0   # s entre peticiones: Workday corta las ráfagas con 429 (HP, BBVA y Santander comparten límite)
SITEMAP_MAX_PAGES = 60          # páginas de vacante NUEVAS descargadas por empresa y corrida
# Al buscar el lugar dentro de la página, estas palabras no sirven: salen en cualquier descripción
GENERIC_PLACES = {"remote", "remoto", "anywhere", "worldwide", "europe", "emea", "eu"}


def _workday_country(facets: list, names: set[str]) -> tuple[str, str] | None:
    """(parámetro, id) del país en los filtros de la página de Workday, que a veces vienen anidados."""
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
    """El portal falló a mitad: `jobs` es lo que sí se leyó."""
    def __init__(self, jobs: list[dict], cause: Exception):
        super().__init__(f"lectura incompleta ({cause})")
        self.jobs = jobs


def workday(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = URL del sitio de empleo, ej. https://bbva.wd3.myworkdayjobs.com/BBVA. De las ofertas `known` no se
    vuelve a pedir la descripción. Si algo falla a mitad, Incomplete: las que falten van sin descripción (título,
    lugar y enlace) y, como no son `known`, se les vuelve a pedir en la próxima ingesta."""
    parts = urlsplit(company["id"])
    host, tenant, site = parts.netloc, parts.netloc.split(".")[0], parts.path.strip("/").split("/")[-1]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"

    def call(url, **kw):              # a ritmo: una petición por segundo
        time.sleep(WD_DELAY)
        return _get(url, **kw)
    if not allowed(f"{api}/jobs"):
        raise requests.HTTPError(f"robots.txt no permite {api}/jobs")
    body = {"appliedFacets": {}, "limit": WD_PAGE, "offset": 0, "searchText": ""}
    first = call(f"{api}/jobs", method="POST", json=body).json()
    country = _workday_country(first.get("facets"), {c.lower() for c in filters.get("countries", [])})
    if not country:
        raise ValueError("Workday: no encuentro el filtro de país (countries en sources.yaml)")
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
        if canonical_url(url) in known:      # sin descripción ni lugar: solo actualiza last_seen_at (como en sitemap)
            jobs.append({"id": path, "title": j.get("title", ""), "url": url, "location": "", "posted": None,
                         "text": "", "mode": None, "schedule": None})
            continue
        # details: false (búsqueda en vivo del agente) = solo el listado: una petición por página, sin 429.
        # Con `failure` el portal pidió parar: no se le pide nada más en esta ingesta.
        info = {}
        if company.get("details", True) and not failure:
            try:
                info = call(f"{api}{path}").json().get("jobPostingInfo", {})
            except requests.RequestException as e:
                if getattr(e.response, "status_code", None) in (404, 410):      # solo esa oferta se cerró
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
    """`id` = raíz del sitio (https://apply.hp.com); `domain` = el dominio de la empresa que pide su API (hp.com).
    Como en Workday: de las `known` no se pide la descripción y, si algo falla a mitad, Incomplete."""
    root, countries = company["id"].rstrip("/"), filters.get("countries") or ["spain"]
    api = f"{root}/api/pcsx"
    if not allowed(f"{api}/search"):
        raise requests.HTTPError(f"robots.txt no permite {api}/search")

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
        # una vacante puede ofrecerse en varios países: se guarda el lugar de aquí
        place = next((p for p in j.get("locations") or [] if any(_has_word(p, c) for c in countries)), None)
        if not place or not _title_ok(j.get("name", ""), filters):
            continue
        url, text = f"{root}/careers/job/{j['id']}", ""
        is_known = canonical_url(url) in known
        if not is_known and not failure and company.get("details", True):
            try:
                text = html_to_text(call("position_details", position_id=j["id"]).get("jobDescription", ""))
            except requests.RequestException as e:
                if getattr(e.response, "status_code", None) in (404, 410):      # solo esa oferta se cerró
                    continue
                failure = e
        posted = j.get("postedTs")
        jobs.append({"id": j["id"], "title": j["name"], "url": url, "location": "" if is_known else place,
                     "posted": _ts(posted * 1000) if posted else None, "text": text,       # viene en segundos
                     "mode": _norm(j.get("workLocationOption"), WORKPLACE), "schedule": None})
    if failure:
        raise Incomplete(jobs, failure)
    return jobs


def describe(url: str) -> str:
    """Descripción de UNA oferta de Workday o Eightfold (la que faltó en la ingesta, p. ej. por un 429).
    Una sola petición a la misma API pública que usa la ingesta. "" si no es de esos portales o falla."""
    parts = urlsplit(url)
    try:
        if parts.netloc.endswith("myworkdayjobs.com"):
            site, _, path = parts.path.strip("/").partition("/")
            api = f"https://{parts.netloc}/wday/cxs/{parts.netloc.split('.')[0]}/{site}/{path}"
            if allowed(api):
                return html_to_text(_get(api).json().get("jobPostingInfo", {}).get("jobDescription", ""))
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
    if "<sitemapindex" in text and depth < 2:   # índice de sitemaps: se siguen los que pueden tener vacantes
        found = []
        for child in locs:
            if re.search(r"job|vacan|career|empleo|talent|oferta", child, re.I) or len(locs) <= 3:
                found += _sitemap_urls(child, pattern, depth + 1)
        return found
    return [loc for loc in locs if pattern in loc]


def slug_title(url: str, pattern: str) -> str:
    """Título aproximado desde la URL: .../job/Madrid-QA-Engineer-28001/123456/ -> "Madrid QA Engineer"."""
    slug = unquote(url.split(pattern, 1)[-1]).strip("/").split("/")[0]
    slug = re.sub(r"-jid-\d+$|-\d{5,}.*$", "", html.unescape(slug))
    if not re.search(r"[-_]", slug):                             # "DataScientist" -> "Data Scientist",
        slug = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", slug)          # pero "Madrid-DevOps-Engineer" no se toca
    return re.sub(r"[-_]+", " ", slug).strip()


def _page(url: str) -> tuple[str, str]:
    r = _get(url)
    if getattr(r, "encoding", None) == "ISO-8859-1":     # lo que supone requests si la web no dice el charset: acentos rotos
        r.encoding = r.apparent_encoding
    raw = r.text
    title = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', raw) or \
        re.search(r"<title[^>]*>([^<]+)</title>", raw)
    text = _description(raw)
    if not text:         # la web no marca la descripción: la página entera sin menús
        text = html_to_text(re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I))
    return (html.unescape(title.group(1)).strip() if title else ""), re.sub(r"\s+", " ", text).strip()


MIN_DESCRIPTION = 200       # menos que esto es un resumen para buscadores, no la descripción


def _description(raw: str) -> str:
    """Solo la descripción de la vacante, si la web la marca con schema.org (itemprop o JSON-LD). "" si no."""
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
    """`id` = raíz del sitio (se usa /sitemap.xml) o URL del sitemap; `pattern` = trozo de la URL de cada
    vacante (por defecto /job/). `filter_location`: true (la ciudad va en la URL), false (empresa solo
    española, ej. MTP) o "page" (la URL no dice el lugar: se busca en la página de la vacante, ej. Globant)."""
    root = company["id"] if company["id"].endswith(".xml") else company["id"].rstrip("/") + "/sitemap.xml"
    pattern = company.get("pattern", "/job/")
    check_location = company.get("filter_location", True)
    jobs, downloaded = [], 0
    for url in _sitemap_urls(root, pattern):
        guess = slug_title(url, pattern)
        if not _title_ok(guess, filters) or (check_location is True and not _location_ok(guess, filters)):
            continue
        # De la URL solo se guardan los lugares reconocidos ("Madrid, Spain"), no el título entero
        places = [w.title() for w in filters.get("locations", []) if _has_word(guess, w)]
        location = ", ".join(places[:3]) if check_location is True else ", ".join(places[:2] + ["Spain"])
        if canonical_url(url) in known:
            # Ya está en la base: no se vuelve a descargar. Se devuelve sin descripción solo para que la ingesta
            # actualice last_seen_at (store.save la reconoce por la URL y no pisa la descripción guardada).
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
            title = guess                     # título genérico del sitio ("Join our team"): mejor el de la URL
        jobs.append({"id": urlsplit(url).path.strip("/")[-120:], "url": url, "title": title or guess,
                     "location": location,
                     "posted": None, "text": text, "mode": None, "schedule": None})
    return jobs


def rss(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = URL del RSS de la categoría de empleo (WordPress: la página + feed/). `location` = lugar de todas
    sus ofertas; `until` = texto donde acaba la oferta en la página (después va «otras ofertas»)."""
    try:
        items = list(ET.fromstring(_get(company["id"]).content).iter("item"))
    except ET.ParseError as e:
        raise ValueError(f"el RSS no es válido ({e})") from e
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
    """Manfred (portal de empleo tech en España): `id` = su sitemap de ofertas. Cada oferta es de una empresa
    distinta; los datos salen del JSON que trae la propia página (__NEXT_DATA__)."""
    jobs, downloaded = [], 0
    for url in _sitemap_urls(company["id"], "/ofertas-empleo/"):
        job_id = urlsplit(url).path.split("/")[2]
        guess = slug_title(url, f"/ofertas-empleo/{job_id}/")     # «empresa-puesto-dic26»
        if not _title_ok(guess, filters):
            continue
        if canonical_url(url) in known:      # store.save la reconoce por la URL y no pisa lo guardado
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
        if offer.get("salaryMin"):            # Manfred da el salario en miles de euros al año
            text = f"Salario: {offer['salaryMin']}.000 - {offer.get('salaryMax') or offer['salaryMin']}.000 € al año\n{text}"
        jobs.append({"id": job_id, "url": url, "title": offer.get("title") or guess, "company": offer.get("company"),
                     "location": ", ".join([*cities[:3], "Spain"]), "posted": None, "text": text,
                     "mode": "remote" if remote >= 100 else "hybrid" if remote > 0 else "onsite", "schedule": None})
    return jobs


def amazon(company: dict, filters: dict, known: frozenset = frozenset()) -> list[dict]:
    """`id` = código de país ISO-3 de amazon.jobs (ESP). La búsqueda ya trae la descripción: una llamada por página."""
    api = "https://www.amazon.jobs/en/search.json"
    if not allowed(api):
        raise requests.HTTPError(f"robots.txt no permite {api}")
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
           "amazon": amazon}


# ---------------------------------------------------------------- filtros y conversión al esquema

def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word.lower())}(?!\w)", (text or "").lower()) is not None


def _title_ok(title: str, filters: dict) -> bool:
    words = filters.get("title_include")
    return not words or any(_has_word(title, w) for w in words)   # sin lista (búsqueda "todo"): cualquier rol


def _location_ok(location: str, filters: dict) -> bool:
    return any(_has_word(location, w) for w in filters.get("locations", []))


def keep(job: dict, filters: dict) -> bool:
    location_ok = job.get("mode") == "remote" or _location_ok(job["location"], filters)
    return location_ok and _title_ok(job["title"], filters)


def companies() -> list[dict]:
    """La lista de empresas que se buscan. La primera vez se crea con las de sources.yaml (+ las del antiguo
    sources.local.yaml); desde entonces solo cuenta este archivo, que se edita desde el bot (/empresas)."""
    if not COMPANIES_FILE.exists():
        seed = (yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}).get("companies") or []
        if LOCAL.exists():
            seed += (yaml.safe_load(LOCAL.read_text(encoding="utf-8")) or {}).get("companies") or []
        save_companies(seed)
    return yaml.safe_load(COMPANIES_FILE.read_text(encoding="utf-8")) or []


def save_companies(items: list[dict]) -> None:
    COMPANIES_FILE.write_text("# Tus empresas. Se editan desde el bot: /empresas, /empresa Nombre URL. No va a git.\n"
                              + yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")


def load_config(path: Path = CONFIG) -> dict:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    if path == CONFIG:
        config["companies"] = companies()
        local = yaml.safe_load(LOCAL.read_text(encoding="utf-8")) if LOCAL.exists() else None
        for key in ("filters", "boards"):           # cada ajuste que pongas allí sustituye al de sources.yaml
            config.setdefault(key, {}).update((local or {}).get(key) or {})
        from job_radar import roles     # el enfoque (qué títulos y qué búsquedas) sale de config/roles.yaml
        config.setdefault("filters", {}).setdefault("title_include", roles.title_terms())
        config.setdefault("boards", {}).setdefault("queries", roles.board_queries())
    return config


def detect(url: str) -> dict:
    """{ats, id[, pattern]} a partir de la URL de la página de empleo. ValueError si no sé leer ese portal."""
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
        site = [p for p in path if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)][:1]     # sin el idioma (/en-US/)
        if site:
            return {"ats": "workday", "id": f"https://{parts.netloc}/{site[0]}"}
    # Cualquier otro: su sitemap, si tiene páginas de vacante (/job/) y robots.txt lo permite
    root = f"https://{parts.netloc}"
    if not allowed(root + "/sitemap.xml"):
        raise ValueError("robots.txt no permite leer su sitemap")
    try:
        urls = _sitemap_urls(root + "/sitemap.xml", "/job")
    except requests.RequestException:
        urls = []
    for u in urls:
        m = re.search(r"^(.*?/jobs?/)", urlsplit(u).path)
        if m:
            return {"ats": "sitemap", "id": root, "pattern": m[1]}
    raise ValueError("no reconozco el portal (ni Greenhouse/Lever/Ashby/Workday… ni un sitemap con vacantes)")


def add_company(name: str, url: str) -> dict:
    """Detecta el portal, comprueba que responde y lo añade a tus empresas. Devuelve la entrada."""
    entry = {"name": name.strip(), **detect(url)}
    if not entry["name"]:
        raise ValueError("falta el nombre de la empresa")
    current = companies()
    for c in current:
        if c["name"].lower() == entry["name"].lower() or c["id"] == entry["id"]:
            raise ValueError(f"ya la tengo como «{c['name']}» ({c['ats']})")
    if entry["ats"] in READERS:                  # APIs: una llamada de prueba (los sitemaps ya se leyeron al detectar)
        READERS[entry["ats"]](entry["id"])
    elif entry["ats"] == "eightfold":            # una página basta para saber que la API responde
        _get(f"{entry['id']}/api/pcsx/search", domain=entry["domain"], query="", start=0)
    save_companies([*current, entry])
    return entry


def remove_company(name: str, ats: str | None = None) -> list[dict]:
    """Quita la empresa (o solo su portal `ats`, si tiene varios). Devuelve lo quitado; [] si no estaba."""
    current = companies()
    gone = [c for c in current if c["name"].lower() == name.strip().lower() and (not ats or c["ats"] == ats)]
    if gone:
        save_companies([c for c in current if c not in gone])
    return gone


def fetch(config: dict | None = None, known_urls: frozenset = frozenset()) -> tuple[list[Job], dict[str, str]]:
    """Devuelve (ofertas, errores por empresa). Una empresa caída no frena a las demás.
    `known_urls`: URLs guardadas con descripción; Workday, Eightfold, los sitemaps y los RSS no la vuelven a descargar."""
    config = config or load_config()
    filters = config.get("filters", {})
    jobs, errors = [], {}
    names = [c["name"] for c in config.get("companies", [])]
    for company in config.get("companies", []):
        name, ats, slug = company["name"], company["ats"].lower(), company["id"]
        if names.count(name) > 1:  # misma empresa en dos portales (HP): que un error no tape al otro
            name = f"{name} ({ats})"
        if ats not in READERS and ats not in SPECIAL:
            errors[name] = f"ATS no soportado: {ats} (usa {', '.join([*READERS, *SPECIAL])})"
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
                work_mode_hint=j["mode"], schedule_hint=j["schedule"],
            ))
    return jobs, errors
