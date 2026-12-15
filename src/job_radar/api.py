"""Mini API JSON para el agente de n8n. Corre dentro del proceso del bot (mismo acceso a DuckDB, sin otro servicio).

Pide la cabecera X-Job-Radar-Token = N8N_CHAT_TOKEN. Escucha en el puerto 8765: el grupo de seguridad de la EC2 no
lo abre, así que solo llega n8n (Docker, vía host.docker.internal).

  Las listas traen en cada oferta `texto`: la oferta escrita como en el digest (HTML), para mostrarla tal cual.

  GET  /buscar?q=qa automation&min=6  tu base de datos, por nombre o empresa (min: nota mínima, opcional)
  GET  /oferta?n=945 (o /oferta/945)  ficha de una oferta: puntuación, notas, skills y descripción (si a una de
                                      Workday/Eightfold le falta, la pide en ese momento)
  GET  /cv?lang=es (o en)             tu CV en texto, en ese idioma (para adaptarlo a una oferta)
  GET  /top?min=5                     pendientes de revisar (nuevas) con nota >= min (por defecto, tu min_score)
  GET  /postuladas                    tus postulaciones
  GET  /empresas                      tus empresas (config/empresas.yaml, se editan con /empresas en el bot)
  GET  /empresa?nombre=HP&q=qa        EN VIVO en el portal de esa empresa (solo España/remoto y tus roles)
  GET  /empresa?nombre=HP&todo=1      igual, pero todos los roles (no solo los tuyos)
  POST /estado {"n": 945, "estado": "postulada", "nota": "..."}
  POST /oferta_nueva {"url": "https://...", "texto": "título y descripción (opcional)"}   guarda una vacante
  POST /empresa_nueva {"nombre": "EY", "url": "https://careers.ey.com/..."}   añade el portal a la búsqueda diaria
"""
import hmac
from dataclasses import asdict
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import requests

from job_radar import digest, forms, scoring, store, tracker
from job_radar.config import env
from job_radar.sources import ats

PORT = 8765
DB_WAIT = 60
FIELDS = ("n", "title", "company", "location", "work_mode", "score", "status", "url")


def _slim(job: dict) -> dict:
    return {k: job.get(k) for k in FIELDS}


def _with_db(fn):
    conn = store.connect(wait=DB_WAIT)
    try:
        return fn(conn)
    finally:
        conn.close()


TEXT_SQL = """
SELECT j.id_hash, j.n, j.title, j.company, j.location, j.work_mode, j.schedule, j.weekly_hours,
       j.salary_min, j.salary_max, j.salary_currency, j.salary_period, j.url, s.score, s.notes
FROM jobs j LEFT JOIN job_scores s USING (id_hash) WHERE j.n IN (SELECT unnest(?::BIGINT[]))"""


def _with_text(conn, jobs: list[dict]) -> list[dict]:
    """Añade `texto`: la oferta escrita igual que en el digest (HTML), para que el agente la copie tal cual."""
    cursor = conn.execute(TEXT_SQL, [[j["n"] for j in jobs]])
    columns = [c[0] for c in cursor.description]
    texts = {row[1]: digest.entry(dict(zip(columns, row))) for row in cursor.fetchall()}
    return [{**j, "texto": texts.get(j["n"], "")} for j in jobs]


def buscar(q: str, min_score: int | None = None) -> list[dict]:
    """`min_score`: solo las de nota >= min (las que no tienen nota no salen)."""
    def run(conn):
        jobs = tracker.search(conn, q, limit=15 if min_score is None else 100)
        return _with_text(conn, [_slim(j) for j in jobs if min_score is None or (j["score"] or 0) >= min_score][:15])
    return _with_db(run)


def oferta(n: int) -> dict | None:
    def run(conn):
        job = tracker.find(conn, n)
        if job is None:
            return None
        if not job.get("description") and (text := ats.describe(job["url"])):      # faltó en la ingesta
            conn.execute("UPDATE jobs SET description = ?, complete = true WHERE id_hash = ?", [text, job["id_hash"]])
            job["description"] = text
        score = conn.execute("SELECT score, notes FROM job_scores WHERE id_hash = ?", [job["id_hash"]]).fetchone()
        skills = [s for (s,) in conn.execute("SELECT skill FROM job_skills WHERE id_hash = ? ORDER BY skill",
                                             [job["id_hash"]]).fetchall()]
        return {**_slim(job), "score": score[0] if score else None, "por_que": score[1] if score else None,
                "skills": skills, "mis_notas": job.get("notes"), "descripcion": (job.get("description") or "")[:6000]}
    return _with_db(run)


def top(min_score: int) -> list[dict]:
    def run(conn):
        cursor = conn.execute("""
            SELECT j.n, j.title, j.company, j.location, j.work_mode, s.score, j.status, j.url
            FROM jobs j JOIN job_scores s USING (id_hash)
            WHERE j.status = 'nueva' AND s.score >= ? ORDER BY s.score DESC, j.n DESC LIMIT 15""", [min_score])
        return _with_text(conn, [dict(zip(FIELDS, row)) for row in cursor.fetchall()])
    return _with_db(run)


def postuladas() -> list[dict]:
    return _with_db(lambda conn: _with_text(conn, [{**_slim(j), "skills": j["skills"]} for j in tracker.applied(conn)]))


def empresas() -> list[str]:
    return [c["name"] for c in ats.load_config().get("companies", [])]


def empresa(nombre: str, q: str = "", todo: bool = False) -> dict:
    """Consulta en vivo el portal de la empresa (como la ingesta, con sus filtros) y marca las que ya tienes.
    `todo`: sin el filtro de familias de roles (sigue el de país/lugar): todo lo que la empresa publica."""
    config = ats.load_config()
    if todo:
        config = {**config, "filters": {**config.get("filters", {}), "title_include": []}}
    wanted = nombre.strip().lower()
    companies = [{**c, "details": False} for c in config.get("companies", []) if wanted and wanted in c["name"].lower()]
    if not companies:
        return {"error": f"No tengo «{nombre}» en tus empresas (/empresas)", "empresas": empresas()}
    jobs, errors = ats.fetch({**config, "companies": companies})
    words = q.lower().split()
    jobs = [j for j in jobs if all(w in j.title.lower() for w in words)][:20]
    known = dict(_with_db(lambda conn: conn.execute(
        "SELECT url, n FROM jobs WHERE url IN (SELECT unnest(?::VARCHAR[]))", [[j.url for j in jobs]]).fetchall()))
    return {"ofertas": [{"title": j.title, "company": j.company, "location": j.location, "url": j.url,
                         "ya_guardada_como": known.get(j.url),
                         "texto": digest.entry({**asdict(j), "n": known.get(j.url), "score": None})}
                        for j in jobs], "errores": errors}


def oferta_nueva(url: str, texto: str = "") -> dict:
    from job_radar import bot            # aquí: bot no importa api, pero así no se carga Telegram al importar api
    def run(conn):
        saved, prefix, existed = bot.store_manual(conn, f"{texto.strip()}\n{url.strip()}")
        return {**_slim(saved), "resultado": prefix.lstrip("📎 "), "con_descripcion": bool(saved.get("complete"))}
    try:
        return _with_db(run)
    except ValueError as e:
        return {"error": str(e)}


def estado(n: int, status: str, note: str = "") -> dict:
    def run(conn):
        job = tracker.find(conn, n)
        if job is None:
            return {"error": f"No existe la oferta #{n}"}
        return tracker.set_status(conn, job["id_hash"], status, note)
    try:
        return _with_db(run)
    except ValueError as e:     # estado no válido
        return {"error": str(e), "estados": list(tracker.STATUSES)}


def route(method: str, path: str, query: dict, body: dict) -> tuple[int, object]:
    one = lambda k, d="": (query.get(k) or [d])[0]
    parts = path.strip("/").split("/")
    if method == "GET" and parts[0] == "buscar":
        return 200, buscar(one("q"), int(one("min")) if one("min").isdigit() else None)
    if method == "GET" and parts[0] == "oferta":
        n = (parts[1] if len(parts) == 2 else one("n")).lstrip("#")      # /oferta/945 o /oferta?n=945 (n8n)
        job = oferta(int(n)) if n.isdigit() else None
        return (200, job) if job else (404, {"error": f"No existe la oferta #{n}"})
    if method == "GET" and parts[0] == "top":
        default = (scoring.load_profile() or {}).get("min_score", 5)   # el umbral del digest (5: alertas de LinkedIn)
        return 200, top(int(one("min")) if one("min").isdigit() else default)
    if method == "GET" and parts[0] == "postuladas":
        return 200, postuladas()
    if method == "GET" and parts[0] == "empresas":
        return 200, empresas()
    if method == "GET" and parts[0] == "empresa":
        return 200, empresa(one("nombre"), one("q"), one("todo").lower() in ("1", "true", "si", "sí"))
    if method == "POST" and parts[0] == "estado" and str(body.get("n", "")).lstrip("#").isdigit():
        return 200, estado(int(str(body["n"]).lstrip("#")), str(body.get("estado", "")), str(body.get("nota", "")))
    if method == "GET" and parts[0] == "cv":
        lang = one("lang") or "es"
        text = forms.cv_text_lang(lang)
        return (200, {"idioma": lang, "cv": text}) if text else (404, {"error": f"No tengo tu CV en «{lang}»: "
                                                                            "mándaselo al bot en .txt con el pie es o en"})
    if method == "POST" and parts[0] == "oferta_nueva":
        return 200, oferta_nueva(str(body.get("url", "")), str(body.get("texto", "")))
    if method == "POST" and parts[0] == "empresa_nueva":
        try:
            return 200, {"añadida": ats.add_company(str(body.get("nombre", "")), str(body.get("url", "")))}
        except (ValueError, requests.RequestException) as e:
            return 200, {"error": f"No la añadí: {e}"}
    return 404, {"error": "ruta desconocida", "rutas": __doc__}


class Handler(BaseHTTPRequestHandler):
    def _handle(self, method: str):
        token = env("N8N_CHAT_TOKEN", "")
        if not token or not hmac.compare_digest(self.headers.get("X-Job-Radar-Token", ""), token):
            return self._reply(401, {"error": "token"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            url = urlsplit(self.path)
            code, data = route(method, url.path, parse_qs(url.query), body if isinstance(body, dict) else {})
        except (ValueError, requests.RequestException) as e:
            code, data = 400, {"error": f"{type(e).__name__}: {e}"}
        self._reply(code, data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _reply(self, code: int, data) -> None:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):     # una línea por llamada en journalctl, sin cabeceras (llevan el token)
        print(f"API {self.command} {self.path.split('?')[0]} → {args[1] if len(args) > 1 else ''}", flush=True)


def start(port: int = PORT) -> ThreadingHTTPServer | None:
    """Arranca la API en un hilo si hay N8N_CHAT_TOKEN (sin token no hay forma segura de abrirla)."""
    if not env("N8N_CHAT_TOKEN"):
        return None
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"API para n8n en el puerto {port}", flush=True)
    return server
