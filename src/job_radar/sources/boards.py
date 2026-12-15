"""Portales de empleo con API o feed público: remotos (Remotive, Jobicy, GetOnBoard, RemoteOK) y de Castilla y
León (bolsa de empleo y prácticas de la USAL, ofertas del ECYL por datos abiertos).

Cada portal se lee una vez por ingesta (5 al día): ninguno lo prohíbe y Remotive pide expresamente no abusar.
Se aplican los mismos filtros de título que a las empresas (config/sources.yaml) y solo ofertas recientes.
"""
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import certifi
import requests

from job_radar.config import DATA_DIR, ROOT
from job_radar.normalize import build_job
from job_radar.schema import Job
from job_radar.sources.ats import UA, _has_word, _rfc822, _title_ok, _ts, html_to_text, load_config

TIMEOUT = 30
MAX_AGE_DAYS = 14   # los portales devuelven ofertas viejas: solo las de las últimas 2 semanas


def _recent(posted: datetime | None) -> bool:
    if posted is None:
        return True
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    return posted >= datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)


def _remote_ok(location: str, settings: dict) -> bool:
    """¿La oferta remota acepta candidatos desde donde vives? (`remote_from` en sources.yaml)."""
    return not location or any(_has_word(location, w) for w in settings.get("remote_from", []))


def _get(url: str, **kwargs) -> requests.Response:
    r = requests.get(url, headers=UA, timeout=TIMEOUT, **kwargs)
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- un lector por portal → dicts homogéneos

def remotive(settings: dict) -> list[dict]:
    return [{"id": j["id"], "title": j.get("title", ""), "company": j.get("company_name", ""), "url": j.get("url", ""),
             "location": j.get("candidate_required_location") or "Remote", "mode": "remote",
             "posted": _ts(j.get("publication_date")), "text": html_to_text(j.get("description", "")),
             "schedule": j.get("job_type")}
            for j in _get("https://remotive.com/api/remote-jobs").json().get("jobs", [])
            if _remote_ok(j.get("candidate_required_location", ""), settings)]


def jobicy(settings: dict) -> list[dict]:
    params = {"count": 100, **({"geo": settings["jobicy_geo"]} if settings.get("jobicy_geo") else {})}
    return [{"id": j["id"], "title": j.get("jobTitle", ""), "company": j.get("companyName", ""), "url": j.get("url", ""),
             "location": j.get("jobGeo") or "Remote", "mode": "remote", "posted": _ts(j.get("pubDate")),
             "text": html_to_text(j.get("jobDescription") or j.get("jobExcerpt", "")),
             "schedule": ", ".join(j.get("jobType") or [])}
            for j in _get("https://jobicy.com/api/v2/remote-jobs", params=params).json().get("jobs", [])]


def getonboard(settings: dict) -> list[dict]:
    """Tech en LatAm y España. Solo 100 % remoto o en alguno de tus países. Una búsqueda por término."""
    countries = {c.lower() for c in settings.get("countries", [])}
    jobs, seen = [], set()
    for query in settings.get("queries", []):
        data = _get("https://www.getonbrd.com/api/v0/search/jobs",
                    params={"query": query, "per_page": 50, "expand": '["company"]'}).json()
        for j in data.get("data", []):
            a = j["attributes"]
            where = a.get("countries") or []
            if j["id"] in seen or (a.get("remote_modality") != "fully_remote"
                                   and not countries & {c.lower() for c in where}):
                continue
            seen.add(j["id"])
            company = ((a.get("company") or {}).get("data") or {}).get("attributes", {}).get("name", "")
            jobs.append({"id": j["id"], "title": a.get("title", ""), "company": company,
                         "url": (j.get("links") or {}).get("public_url") or f"https://www.getonbrd.com/jobs/{j['id']}",
                         "location": ", ".join(where) or "Remote",
                         "mode": "remote" if a.get("remote_modality") == "fully_remote" else None,
                         "posted": _ts((a.get("published_at") or 0) * 1000),
                         "text": html_to_text((a.get("description") or "") + "\n" + (a.get("functions") or "")),
                         "schedule": None})
    return jobs


def remoteok(settings: dict) -> list[dict]:
    data = _get("https://remoteok.com/api").json()[1:]      # el primer elemento es el aviso legal
    return [{"id": j["id"], "title": j.get("position", ""), "company": j.get("company", ""), "url": j.get("url", ""),
             "location": j.get("location") or "Remote", "mode": "remote",
             "posted": _ts(int(j.get("epoch") or 0) * 1000), "text": html_to_text(j.get("description", "")),
             "schedule": None}
            for j in data if _remote_ok(j.get("location", ""), settings)]


# empleo.usal.es no envía el certificado intermedio (GEANT TLS RSA 1): se añade al almacén de certifi solo para él
USAL_FEEDS = {"empleo": "https://empleo.usal.es/trabajo/sipoerss", "practicas": "https://empleo.usal.es/practicas/sipcprss"}
USAL_PAGE = {"empleo": "trabajo/oferta", "practicas": "practicas/convocatorias-practicas"}  # el RSS de prácticas trae el link roto
USAL_ID = re.compile(r"[?&]id=(\d+)")


@lru_cache(maxsize=1)
def _usal_ca_bundle() -> str:
    path = DATA_DIR / "ca-bundle-usal.pem"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(Path(certifi.where()).read_text() + (ROOT / "certs" / "geant-tls-rsa-1.pem").read_text())
    return str(path)


def usal(settings: dict) -> list[dict]:
    """Bolsa de empleo y prácticas del servicio de empleo de la USAL (SIPPE). Se postula en e-SIPPE."""
    jobs = []
    for kind, url in USAL_FEEDS.items():
        for item in ET.fromstring(_get(url, verify=_usal_ca_bundle()).content).iter("item"):
            match = USAL_ID.search(item.findtext("link", ""))
            if not match:
                continue
            jobs.append({"id": f"{kind}-{match.group(1)}", "title": html_to_text(item.findtext("title", ""))[:200],
                         "company": "Universidad de Salamanca (SIPPE)" if kind == "empleo" else "USAL · prácticas",
                         "url": f"https://empleo.usal.es/{USAL_PAGE[kind]}?id={match.group(1)}",
                         "location": "Salamanca", "mode": None, "posted": _rfc822(item.findtext("pubDate")),
                         "text": html_to_text(html.unescape(item.findtext("description", ""))), "schedule": None})
    return jobs


# Dataset de ofertas del ECYL en datos abiertos de la Junta (se actualiza a diario). Si cambian las columnas,
# la fuente falla con un error claro en vez de inventar datos.
ECYL_API = "https://analisis.datosabiertos.jcyl.es/api/explore/v2.1/catalog/datasets/ofertas-de-empleo/records"
ECYL_FIELDS = {"title": "titulo", "province": "provincia", "town": "localidad_asset0", "date": "fecha_publicacion",
               "description": "descripcion", "id": "identificador", "url": "enlace_al_contenido"}


def ecyl(settings: dict) -> list[dict]:
    f = ECYL_FIELDS
    since = (datetime.now() - timedelta(days=MAX_AGE_DAYS)).strftime("%Y-%m-%d")
    jobs = []
    for province in settings.get("ecyl_provinces", []):
        for offset in range(0, 1000, 100):
            rows = _get(ECYL_API, params={"where": f'{f["province"]}="{province}" and {f["date"]} >= date\'{since}\'',
                                          "limit": 100, "offset": offset}).json().get("results", [])
            if rows and not set(f.values()) <= set(rows[0]):
                raise ValueError("cambió el formato del dataset del ECYL: revisar ECYL_FIELDS")
            for row in rows:
                town = row[f["town"]] or row[f["province"]]
                jobs.append({"id": row[f["id"]], "title": str(row[f["title"]] or "").capitalize(), "company": "",
                             "url": row[f["url"]] or "", "location": f"{town}, {row[f['province']]}", "mode": None,
                             "posted": _ts(row[f["date"]]), "text": html_to_text(row[f["description"]] or ""),
                             "schedule": None})
            if len(rows) < 100:
                break
    return jobs


READERS = {"remotive": remotive, "jobicy": jobicy, "getonboard": getonboard, "remoteok": remoteok,
           "usal": usal, "ecyl": ecyl}
COMMITMENT = {"full_time": "full_time", "full-time": "full_time", "fulltime": "full_time",
              "part_time": "part_time", "part-time": "part_time", "parttime": "part_time"}


def fetch(config: dict | None = None) -> tuple[list[Job], dict[str, str]]:
    """Devuelve (ofertas, errores por portal). Un portal caído no frena a los demás."""
    config = config or load_config()
    settings, filters = config.get("boards") or {}, config.get("filters", {})
    jobs, errors = [], {}
    for name in settings.get("enabled", []):
        if name not in READERS:
            errors[name] = f"portal no soportado (usa {', '.join(READERS)})"
            continue
        try:
            raw = READERS[name]({**settings, "countries": filters.get("countries", [])})
        except (requests.RequestException, ValueError, ET.ParseError) as e:
            errors[name] = f"{type(e).__name__}: {e}"
            continue
        for j in raw:
            if not j["url"] or not j["title"] or not _recent(j["posted"]) or not _title_ok(j["title"], filters):
                continue
            schedule = COMMITMENT.get(re.sub(r"\s", "_", (j.get("schedule") or "").lower()))
            jobs.append(build_job(
                title=j["title"], company=j["company"], location=j["location"], description=j["text"], source=name,
                source_id=str(j["id"]), url=j["url"], complete=len(j["text"]) >= 200, posted_at=j["posted"],
                work_mode_hint=j["mode"], schedule_hint=schedule))
    return jobs, errors
