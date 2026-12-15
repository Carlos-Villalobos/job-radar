"""Bot de Telegram de job-radar, con long polling (el servidor no abre puertos de entrada, así que no hay webhook).

La lógica (`handle_update`) no sabe nada de HTTP: recibe un update de Telegram y un cliente con send_message,
edit_keyboard, edit_message, send_document y answer_callback. Así se prueba con un cliente falso y se podría
pasar a webhook sin tocarla. Solo responde a TELEGRAM_CHAT_ID: cualquier otro chat se ignora.
"""
import html
import re
import subprocess
import sys
import threading
import time

import requests
from datetime import datetime, timezone

from collections import Counter

from job_radar import digest, forms, radar, scoring, store, tracker
from job_radar.config import ROOT, env
from job_radar import roles
from job_radar.roles import load_roles
from job_radar.sources import ats, manual
from job_radar.telegram import TelegramError

COMMANDS = [   # solo lo que sale en el menú «/»; el resto sigue funcionando si lo escribes
    ("pendientes", "Ofertas del radar sin revisar"),
    ("ver", "Detalle de una oferta · /ver 123"),
    ("parecidas", "Vacantes parecidas a otra · /parecidas 123"),
    ("seguimiento", "Postuladas hace 7+ días sin respuesta"),
    ("postuladas", "A cuáles te postulaste y qué skills piden"),
    ("formulario", "Postular en un formulario de contacto · /formulario URL"),
    ("cv", "Tu CV actual (mándame un PDF para cambiarlo)"),
    ("actualizar", "Buscar ofertas nuevas ahora (tarda unos minutos)"),
    ("empresas", "Tus empresas: ver, borrar · añadir: /empresa Nombre URL"),
    ("familias", "Qué tipos de vacante busco y cómo cambiarlos"),
    ("ayuda", "Qué puedo hacer"),
]
STATUS_COMMANDS = {"/postule": "postulada", "/postulé": "postulada", "/preparando": "preparando",
                   "/entrevista": "entrevista", "/oferta": "oferta", "/rechazada": "rechazada",
                   "/descartar": "descartada", "/archivar": "archivada", "/nueva": "nueva"}
ALIASES = {"/actualizar": "/buscar", "/ofertas": "/pendientes", "/resumen": "/estado", "/help": "/ayuda", "/start": "/ayuda"}
SHORTCUTS = ("pendientes", "ver", "postuladas", "formulario", "actualizar")
HELP = ("🛰 <b>job-radar</b>\n"
        "A las 09:30 y a las 20:30 te mando las ofertas nuevas de tus familias de roles. Cada oferta tiene un número "
        "fijo (#123). En cada una: ✅ = postulada · ❌ = descartada (con deshacer).\n\n"
        "💬 <b>Pregúntame en lenguaje normal</b>, por ejemplo:\n"
        "· busca vacantes de qa automation\n"
        "· ¿qué tengo pendiente de 7 o más?\n"
        "· busca trabajos de QA en HP (consulta su web en vivo)\n"
        "· marca la 945 como postulada\n"
        "· 945 (te enseño su ficha)\n\n"
        "⚡ Atajos: " + " · ".join(f"/{c}" for c in SHORTCUTS) + " (todos los comandos al escribir /)"
        + "\n\n📄 Mándame tu CV en PDF y lo uso en /formulario. Y en .txt con el pie «es» o «en» para que te lo "
          "adapte a una oferta: «adapta mi CV a la 945»."
        + "\n\n📎 ¿Viste una oferta en otro sitio? Mándame su enlace (y si quieres, el título en la primera línea "
          "y la descripción debajo) y la guardo.")
DB_WAIT = 60   # segundos que espera si la ingesta tiene la base abierta
# Solo webs públicas: un file:// haría captura de archivos del propio servidor
FORM_URL = re.compile(r"https?://[^\s<>\"]+")
STATUS_LINE = re.compile(r"#?(\d+)\s+([a-záéíóúñ]+)", re.I)     # «2316 aplicada», una por línea
PORTAL = re.compile(r"\b(yaml|sources|portal(es)?|fuentes?|empresas?)\b", re.I)
RUN_ASYNC = True   # /formulario abre un navegador (decenas de segundos): en un hilo para no bloquear el bot
TOAST = {"postulada": "✅ Postulada", "descartada": "❌ Descartada", "nueva": "↩️ Vuelve a sin revisar"}


def _ours(message: dict, client, chat_id) -> bool:
    """Tu chat y, en un grupo con temas, solo el tema del bot (TELEGRAM_THREAD_ID): los demás son de otros bots."""
    thread = getattr(client, "thread_id", None)
    return (str(message.get("chat", {}).get("id")) == str(chat_id)
            and (not thread or str(message.get("message_thread_id")) == str(thread)))


def handle_update(update: dict, client, chat_id, connect=store.connect) -> None:
    if "callback_query" in update:
        return _on_button(update["callback_query"], client, chat_id, connect)
    message = update.get("message") or {}
    if not _ours(message, client, chat_id):
        return
    if message.get("document"):
        return save_cv_document(message["document"], client, chat_id, (message.get("caption") or "").strip().lower())
    text = (message.get("text") or "").strip()
    if text and not text.startswith("/") and forms.EDITING.exists():      # nuevo mensaje para un formulario
        return _background(_refill_form, forms.EDITING.read_text().strip(), text, client, chat_id)
    command, _, arg = text.partition(" ")
    command = command.split("@")[0].lower()
    if not command.startswith("/") and not arg and f"/{command}" in BARE_COMMANDS:   # «pendientes» = /pendientes
        command = f"/{command}"
    command = ALIASES.get(command, command)
    if command == "/ayuda":
        client.send_message(chat_id, HELP)
        return
    # «añade este portal al yaml: <url>» (mensaje corto) → al agente; un enlace u oferta pegada → se guarda la oferta
    if not command.startswith("/") and manual.URL.search(text) and not (env("N8N_CHAT_URL") and len(text) < 300 and PORTAL.search(text)):
        return save_manual(text, client, chat_id, connect)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and all((m := STATUS_LINE.fullmatch(line)) and _is_status(m[2]) for line in lines):
        return _bulk_status(lines, client, chat_id, connect)
    if text and not command.startswith("/"):        # texto libre: al agente de n8n si está, si no buscar por nombre
        if env("N8N_CHAT_URL") and not re.fullmatch(r"#?\d+", text):
            return _background(_ask_n8n, text, client, chat_id, connect)
        command, arg = "/vacante", text
    if command == "/buscar":
        return start_search(client, chat_id)
    if command == "/formulario":
        url = FORM_URL.search(arg)
        if not url:
            client.send_message(chat_id, "Uso: /formulario https://empresa.com/trabaja-con-nosotros")
            return
        client.send_message(chat_id, "⏳ Abriendo el formulario y redactando tu mensaje… (≈1 min, no envío nada)")
        return _background(_prepare_form, url.group(0), client, chat_id)
    if command == "/cv":
        if forms.CV_PATH.exists():
            pdf = (f"📄 PDF ({forms.CV_PATH.stat().st_size // 1024} KB, del "
                   f"{datetime.fromtimestamp(forms.CV_PATH.stat().st_mtime):%d/%m}), para /formulario")
        else:
            pdf = "📄 PDF: no lo tengo (mándamelo para /formulario)"
        texts = [f"📝 {lang}: " + (f"del {datetime.fromtimestamp(p.stat().st_mtime):%d/%m}" if (p := forms.cv_text_path(lang)).exists()
                                   else "no lo tengo") for lang in forms.CV_LANGS]
        client.send_message(chat_id, "\n".join([pdf, *texts, "Para cambiar uno, mándame el archivo (.txt con el pie "
                                                              "«es» o «en» para los de texto)."]))
        return
    handler = COMMAND_HANDLERS.get(command) or (_status_command if command in STATUS_COMMANDS else None)
    if handler is None:
        client.send_message(chat_id, "No conozco ese comando. /ayuda")
        return
    conn = connect(wait=DB_WAIT)
    try:
        handler(conn, client, chat_id, arg.strip(), command)
    finally:
        conn.close()


# ---------------------------------------------------------------- comandos

def _hoy(conn, client, chat_id, arg, command):
    if digest.send_daily(conn, client, chat_id)["message"] is None:
        client.send_message(chat_id, "📭 Sin ofertas nuevas del radar.")


def _pendientes(conn, client, chat_id, arg, command):
    digest.send_pending(conn, client, chat_id)


def _todas(conn, client, chat_id, arg, command):
    text, keyboard = digest.render_sent(conn, int(arg) if arg.isdigit() else 1)
    client.send_message(chat_id, text, keyboard)


def _radar(conn, client, chat_id, arg, command):
    client.send_message(chat_id, radar_text(conn, arg or None))


def _number(arg: str) -> tuple[int | None, str]:
    """"123 texto" o "#123 texto" -> (123, "texto")."""
    first, _, rest = arg.partition(" ")
    first = first.lstrip("#")
    return (int(first), rest.strip()) if first.isdigit() else (None, arg)


def _job_or_reply(conn, client, chat_id, arg, command) -> tuple[dict | None, str]:
    n, rest = _number(arg)
    if n is None:
        client.send_message(chat_id, f"Falta el número de la oferta. Ej: {command} 123")
        return None, rest
    job = tracker.find(conn, n)
    if job is None:
        client.send_message(chat_id, f"No existe la oferta #{n}.")
    return job, rest


def _link(job: dict) -> str:
    return f'<a href="{html.escape(job["url"], quote=True)}">{html.escape(job["title"])}</a>'


def _ver(conn, client, chat_id, arg, command):
    job, _ = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    skills = [s for (s,) in conn.execute("SELECT skill FROM job_skills WHERE id_hash = ? ORDER BY skill",
                                         [job["id_hash"]]).fetchall()]
    scored = conn.execute("SELECT score, notes FROM job_scores WHERE id_hash = ?", [job["id_hash"]]).fetchone()
    lines = [f"<b>#{job['n']}</b> {tracker.ICON[job['status']]} {_link(job)}",
             digest._details(job) or "—"]
    if scored:
        lines.append(f"Nota: <b>{scored[0]}/10</b> · {html.escape(' · '.join(scored[1]))}")
    lines += [f"Estado: <b>{job['status']}</b>" + (f" (desde {job['status_at']:%d/%m})" if job["status_at"] else ""),
              f"Familia: {job.get('role') or '—'} · fuentes: {', '.join(job['sources'])} · "
              f"vista por primera vez el {job['ingested_at']:%d/%m}"]
    if skills:
        lines.append(f"Skills: {html.escape(', '.join(skills))}")
    if job["notes"]:
        lines.append(f"🗒 Notas:\n{html.escape(job['notes'])}")
    if not job["complete"]:
        lines.append("Sin descripción: mándame el enlace con el texto debajo para completarla.")
    lines.append(f"\n🧩 /parecidas {job['n']}")
    client.send_message(chat_id, "\n".join(lines), [digest.status_row(job["n"], job["id_hash"], job["status"])])


def _status_command(conn, client, chat_id, arg, command):
    job, note = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    status = STATUS_COMMANDS[command]
    tracker.set_status(conn, job["id_hash"], status, note)
    client.send_message(chat_id, f"{tracker.ICON[status]} #{job['n']} → <b>{status}</b>: {_link(job)}"
                        + (f"\n🗒 {html.escape(note)}" if note else ""))


def _nota(conn, client, chat_id, arg, command):
    job, text = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    if not text:
        client.send_message(chat_id, "Uso: /nota 123 texto de la nota")
        return
    tracker.add_note(conn, job["id_hash"], text)
    client.send_message(chat_id, f"🗒 Nota guardada en #{job['n']}: {_link(job)}")


def _seguimiento(conn, client, chat_id, arg, command):
    days = digest.load_config()["follow_up_days"]
    due = tracker.follow_ups(conn, days)
    if not due:
        client.send_message(chat_id, f"Nada pendiente: no hay postuladas hace {days}+ días sin respuesta.")
        return
    lines = [f"⏰ <b>Postuladas hace {days}+ días sin respuesta</b> ({len(due)})"]
    lines += [f"#{j['n']} {_link(j)} · {html.escape(j['company'] or '')} · desde {j['status_at']:%d/%m}" for j in due]
    lines.append("\nCuando sepas algo: /entrevista N, /rechazada N o /nota N texto")
    client.send_message(chat_id, "\n".join(lines)[:digest.MAX_CHARS])


def _estado(conn, client, chat_id, arg, command):
    counts = tracker.counts(conn)
    lines = ["📊 <b>Tu seguimiento</b>"]
    lines += [f"{tracker.ICON[s]} {s}: {counts.get(s, 0)}" for s in tracker.STATUSES]
    lines.append("\n/tracker para descargarlo en CSV")
    client.send_message(chat_id, "\n".join(lines))


def _tracker(conn, client, chat_id, arg, command):
    data = tracker.export_csv(conn)
    rows = data.count(b"\n") - 1
    if rows <= 0:
        client.send_message(chat_id, "Aún no has marcado ninguna oferta. Usa ✅/❌ o /postule N.")
        return
    client.send_document(chat_id, f"job-radar-tracker-{datetime.now():%Y-%m-%d}.csv", data,
                         f"Tu seguimiento: {rows} ofertas")


def _results(jobs: list[dict], title: str) -> tuple[str, list]:
    """Con el mismo formato de 2 líneas del digest, y sus botones."""
    text = title + "\n\n" + "\n".join(digest.entry(job) for job in jobs)
    return text[:digest.MAX_CHARS], [digest.status_row(job["n"], job["id_hash"], job["status"]) for job in jobs]


SEARCH_PAGE, SEARCH_MAX = 10, 50


def render_search(conn, q: str, page: int = 1) -> tuple[str, list] | None:
    """Búsqueda por nombre o empresa, 10 por página con ◀️ ▶️ (hasta 50). None si no hay nada."""
    jobs = tracker.search(conn, q, limit=SEARCH_MAX)
    if not jobs:
        return None
    pages = -(-len(jobs) // SEARCH_PAGE)
    page = min(max(page, 1), pages)
    total = f"{len(jobs)}{'+' if len(jobs) == SEARCH_MAX else ''}"
    title = (f"🔎 <b>{total} vacante{'s' if len(jobs) != 1 else ''}</b> para «{html.escape(q)}»"
             + (f" · página {page}/{pages}" if pages > 1 else ""))
    text, keyboard = _results(jobs[(page - 1) * SEARCH_PAGE: page * SEARCH_PAGE], title)
    if pages > 1:
        # Telegram: callback_data de 64 bytes como mucho; una búsqueda muy larga se recorta al paginar
        key = q.encode()[:64 - len(f"pg:vac:{pages}:")].decode(errors="ignore")
        nav = [b for b in ({"text": "◀️ Anterior", "callback_data": f"pg:vac:{page - 1}:{key}"} if page > 1 else None,
                           {"text": "Siguiente ▶️", "callback_data": f"pg:vac:{page + 1}:{key}"} if page < pages else None)
               if b]
        keyboard.append(nav)
    return text, keyboard


def _vacante(conn, client, chat_id, arg, command):
    if not arg:
        client.send_message(chat_id, "Uso: /vacante qa automation (o escríbeme el texto directamente)")
        return
    if re.fullmatch(r"#?\d+", arg):                 # "970" o "#970": es el número fijo, no un nombre
        return _ver(conn, client, chat_id, arg, "/ver")
    found = render_search(conn, arg)
    if found is None:
        client.send_message(chat_id, f"No encontré vacantes con «{html.escape(arg)}».")
        return
    client.send_message(chat_id, *found)


def _parecidas(conn, client, chat_id, arg, command):
    n, _ = _number(arg)
    if n is None:
        client.send_message(chat_id, "Falta el número de la oferta. Ej: /parecidas 123")
        return
    job, jobs = tracker.similar(conn, n)
    if job is None:
        client.send_message(chat_id, f"No existe la oferta #{n}.")
        return
    if not jobs:
        client.send_message(chat_id, f"No encontré vacantes parecidas a #{n} {_link(job)}.")
        return
    text, keyboard = _results(jobs, f"🧩 <b>Parecidas a #{n}</b> {_link(job)}")
    client.send_message(chat_id, text, keyboard)


APPLIED_PAGE = 8      # ofertas por página en /postuladas


def render_applied(conn, page: int = 1) -> tuple[str, list]:
    """/postuladas: a qué te postulaste, cada una con sus skills (✅ las tienes en tu CV · ❌ no) y, arriba, las
    skills que más se repiten en tus postulaciones. Por páginas con ◀️ ▶️, como /todas."""
    jobs = tracker.applied(conn)
    if not jobs:
        return "Aún no has marcado ninguna postulación. Usa ✅ en una oferta o /postule 123.", []
    profile = scoring.load_profile() or {}
    mine = set(profile.get("skills", []))
    described = [j for j in jobs if j["skills"]]
    lines = [f"📮 <b>Tus postulaciones</b> · {len(jobs)}"
             + " · ".join([""] + [f"{tracker.ICON[s]} {s}: {c}" for s, c in Counter(j["status"] for j in jobs).items()])]
    if described:
        top = Counter(s for j in described for s in j["skills"]).most_common(8)
        lines.append("Más pedidas: " + ", ".join(f"{'✅' if s in mine else '❌'} {html.escape(s)} {c}/{len(described)}"
                                                 for s, c in top))
        gaps = [s for s, _ in top if s not in mine]
        if gaps:
            lines.append(f"💡 Te faltan y se repiten: {html.escape(', '.join(gaps[:4]))}")
    pages = -(-len(jobs) // APPLIED_PAGE)
    page = min(max(page, 1), pages)
    keyboard = []
    for job in jobs[(page - 1) * APPLIED_PAGE: page * APPLIED_PAGE]:
        score = f" · {job['score']}/10" if job["score"] is not None else ""
        when = f" · desde {job['status_at']:%d/%m}" if job["status_at"] else ""
        lines.append(f"\n<b>#{job['n']}</b> {tracker.ICON[job['status']]} {_link(job)}{score}\n"
                     f"    {html.escape(job['company'] or '')}{when}")
        if job["skills"]:
            have = [s for s in job["skills"] if s in mine]
            lack = [s for s in job["skills"] if s not in mine]
            lines.append("    " + " ".join([f"✅ {html.escape(', '.join(have))}" if have else "",
                                            f"❌ {html.escape(', '.join(lack))}" if lack else ""]).strip())
        else:
            lines.append("    Sin descripción: mándame el enlace con el texto para ver sus skills")
        keyboard.append(digest.status_row(job["n"], job["id_hash"], job["status"]))
    if pages > 1:
        lines.append(f"\nPágina {page}/{pages}")
        nav = [b for b in ({"text": "◀️ Anterior", "callback_data": f"pg:postuladas:{page - 1}"} if page > 1 else None,
                           {"text": "Siguiente ▶️", "callback_data": f"pg:postuladas:{page + 1}"} if page < pages else None)
               if b]
        keyboard.append(nav)
    return "\n".join(lines)[:digest.MAX_CHARS], keyboard


def _postuladas(conn, client, chat_id, arg, command):
    text, keyboard = render_applied(conn, int(arg) if arg.isdigit() else 1)
    client.send_message(chat_id, text, keyboard)


# ---------------------------------------------------------------- empresas y familias (sin tocar YAML)

def render_companies(conn) -> tuple[str, list]:
    items = ats.companies()
    counts = dict(conn.execute("SELECT lower(company), count(*) FROM jobs GROUP BY 1").fetchall())
    lines = [f"🏢 <b>{len(items)} empresas</b> (vacantes guardadas de cada una):"]
    keyboard, seen = [], Counter(c["name"] for c in items)
    for c in items:
        label = c["name"] + (f" ({c['ats']})" if seen[c["name"]] > 1 else "")
        lines.append(f"· {html.escape(label)} · {c['ats']} · {counts.get(c['name'].lower(), 0)}")
        data = f"em:d:{c['ats']}:{c['name']}"
        if len(data.encode()) <= 64:
            keyboard.append({"text": f"🗑 {label}", "callback_data": data})
    lines.append("\nPara añadir: /empresa Nombre https://url-de-su-portal-de-empleo")
    return "\n".join(lines), [keyboard[i:i + 3] for i in range(0, len(keyboard), 3)]


def _empresas(conn, client, chat_id, arg, command):
    client.send_message(chat_id, *render_companies(conn))


def _empresa(conn, client, chat_id, arg, command):
    url = FORM_URL.search(arg)
    name = FORM_URL.sub("", arg).strip()
    if not url or not name:
        client.send_message(chat_id, "Uso: /empresa Nombre https://url-de-su-portal-de-empleo")
        return
    try:
        entry = ats.add_company(name, url.group(0))
    except (ValueError, requests.RequestException) as e:
        client.send_message(chat_id, f"⚠️ No la añadí: {html.escape(str(e))}")
        return
    client.send_message(chat_id, f"✅ Añadida {html.escape(entry['name'])} ({entry['ats']}). Entra en la próxima búsqueda.")


def _on_company_button(query: dict, rest: str, client, chat_id, connect) -> None:
    """em:d = pregunta, em:y = borra, em:n = vuelve a la lista."""
    action, _, target = rest.partition(":")
    kind, _, name = target.partition(":")
    message_id = query["message"]["message_id"]
    if action == "d":
        client.answer_callback(query["id"])
        client.edit_message(chat_id, message_id, f"¿Borro <b>{html.escape(name)}</b> ({kind}) de tus empresas? "
                            "Las vacantes que ya tienes de ella se quedan.",
                            [[{"text": "🗑 Sí, borrar", "callback_data": f"em:y:{target}"},
                              {"text": "↩️ No", "callback_data": "em:n"}]])
        return
    toast = None
    if action == "y":
        toast = f"🗑 Borrada {name}" if ats.remove_company(name, kind) else "Ya no estaba"
    conn = connect(wait=DB_WAIT)
    try:
        text, keyboard = render_companies(conn)
    finally:
        conn.close()
    client.answer_callback(query["id"], toast or "")
    client.edit_message(chat_id, message_id, text, keyboard)


FAMILY_USAGE = ("Para cambiarlas:\n"
                "· /familia qa_sdet titulos + playwright, cypress\n"
                "· /familia qa_sdet titulos - tester\n"
                "· (campos: titulos, excluir, busquedas; «general» = títulos y búsquedas de ninguna familia)\n"
                "· /familia rpa titulos + rpa, uipath  → crea la familia (va la última: si otra ya tiene ese título, gana la otra)\n"
                "· /familia rpa objetivo | adyacente | fuera  → cuánto puntúa\n"
                "· /familia rpa borrar\n"
                "· /familias qa_sdet → todo de una familia")


def _familias(conn, client, chat_id, arg, command):
    data, profile = roles._read(None), scoring.load_profile() or {}
    families = data.get("roles") or {}
    level = lambda k: ("⭐" if k in profile.get("target_roles", []) else
                       "➕" if k in profile.get("adjacent_roles", []) else "·")
    key = arg.strip().lower()
    if key:
        spec = families.get(key) if key != "general" else {"include": data.get("keep_titles"), "queries": data.get("queries")}
        if spec is None:
            client.send_message(chat_id, f"No hay familia «{html.escape(key)}». /familias")
            return
        parts = [f"<b>{html.escape(key)}</b>"] + [f"<b>{name}</b>: {html.escape(', '.join(spec.get(field) or []) or '—')}"
                                                  for name, field in roles.FIELDS.items()]
        client.send_message(chat_id, "\n".join(parts))
        return
    lines = ["🎯 <b>Familias</b> (⭐ objetivo +5 · ➕ adyacente +3 · · fuera; la primera que encaja gana):"]
    for k, spec in families.items():
        lines.append(f"{level(k)} <b>{html.escape(k)}</b> — {html.escape(str(spec.get('label', k)))}\n"
                     f"   títulos: {html.escape(', '.join((spec.get('include') or [])[:8]))}"
                     f"{'…' if len(spec.get('include') or []) > 8 else ''}\n"
                     f"   búsquedas: {html.escape(', '.join(spec.get('queries') or []) or '—')}")
    lines += ["", FAMILY_USAGE]
    client.send_message(chat_id, "\n".join(lines))


def _familia(conn, client, chat_id, arg, command):
    words = arg.split(maxsplit=2)
    if len(words) < 2:
        client.send_message(chat_id, FAMILY_USAGE)
        return
    family, action = words[0].lower(), words[1].lower()
    try:
        if action == "borrar":
            ok = roles.remove_family(family)
            scoring.set_role_level(family, "fuera") if ok and scoring.PROFILE_FILE.exists() else None
            reply = f"🗑 Familia {family} borrada." if ok else f"No hay familia «{family}»."
        elif action in (*scoring.LEVELS, "fuera"):
            if family not in (roles._read(None).get("roles") or {}):
                raise ValueError(f"no hay familia «{family}»")
            scoring.set_role_level(family, action)
            reply = f"✅ {family}: {action}."
        else:
            rest = words[2] if len(words) > 2 else ""
            sign, terms = rest[:1], [t.strip() for t in rest[1:].split(",") if t.strip()]
            if sign not in "+-" or not sign or not terms:
                raise ValueError("escribe + o - y los términos separados por comas")
            current = roles.edit(family, action, terms if sign == "+" else [], terms if sign == "-" else [])
            reply = f"✅ {family} · {action}: {', '.join(current) or '—'}"
    except ValueError as e:
        client.send_message(chat_id, f"⚠️ {html.escape(str(e))}\n\n{FAMILY_USAGE}")
        return
    client.send_message(chat_id, html.escape(reply) + "\nSe aplica en la próxima búsqueda y en el próximo resumen.")


COMMAND_HANDLERS = {"/postuladas": _postuladas, "/vacante": _vacante, "/parecidas": _parecidas, "/hoy": _hoy, "/pendientes": _pendientes, "/todas": _todas, "/radar": _radar, "/ver": _ver,
                    "/nota": _nota, "/seguimiento": _seguimiento, "/estado": _estado, "/tracker": _tracker,
                    "/empresas": _empresas, "/empresa": _empresa, "/familias": _familias, "/familia": _familia}


def _markdown_to_html(text: str) -> str:
    """El agente escribe Markdown; Telegram recibe HTML: enlaces, negritas y viñetas. El resto, escapado."""
    text = html.escape(text, quote=False)
    # El campo `texto` de la API ya viene en HTML (formato del digest): se dejan pasar solo <b> y <a href>
    text = re.sub(r"&amp;(amp|lt|gt|quot|#\d+);", r"&\1;", text)
    text = re.sub(r"&lt;(/?b|/a)&gt;", r"<\1>", text)
    text = re.sub(r'&lt;a href="(https?://[^"<>\s]+)"&gt;', r'<a href="\1">', text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", lambda m: f'<a href="{m[2]}">{m[1]}</a>', text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"(?m)^\s*[*-] ", "• ", text)


# Una palabra sola que es un comando (sin la barra): lo hace el bot, con sus botones, no el agente
BARE_COMMANDS = {f"/{c}" for c, _ in COMMANDS} | set(COMMAND_HANDLERS) | {"/hoy", "/estado"}


def _ask_n8n(text: str, client, chat_id, connect) -> None:
    """Pregunta en lenguaje natural al agente de n8n (webhook con cabecera secreta). Si falla: búsqueda por nombre."""
    try:
        r = requests.post(env("N8N_CHAT_URL"), json={"text": text}, timeout=120,
                          headers={"X-Job-Radar-Token": env("N8N_CHAT_TOKEN", "")})
        r.raise_for_status()
        data = r.json()
        reply = (data[0] if isinstance(data, list) and data else data).get("output", "").strip()
    except (requests.RequestException, ValueError, AttributeError) as e:
        status = getattr(getattr(e, "response", None), "status_code", "")
        print(f"n8n no respondió: {type(e).__name__} {status}".strip(), flush=True)
        reply = ""
    if reply:
        client.send_message(chat_id, _markdown_to_html(reply)[:4000])
        return
    conn = connect(wait=DB_WAIT)
    try:
        _vacante(conn, client, chat_id, text, "/vacante")
    finally:
        conn.close()


def _background(fn, *args) -> None:
    if RUN_ASYNC:
        threading.Thread(target=fn, args=args, daemon=True).start()
    else:
        fn(*args)


def save_cv_document(document: dict, client, chat_id, caption: str = "") -> None:
    name = (document.get("file_name") or "").lower()
    if document.get("mime_type", "").startswith("text/") or name.endswith((".txt", ".md")):
        if caption not in forms.CV_LANGS:           # sin pie: el idioma del nombre (cv_en.txt, CV-es.md…)
            caption = next((l for l in forms.CV_LANGS if re.search(rf"(^|[^a-z]){l}\.(txt|md)$", name)), caption)
        try:
            info = forms.save_cv_text(client.download(document["file_id"]), caption)
        except (ValueError, TelegramError) as e:
            client.send_message(chat_id, f"No pude guardar el CV en texto: {html.escape(str(e))}")
            return
        client.send_message(chat_id, f"📝 CV en texto ({caption}) guardado, {info['chars']} caracteres. Empieza: "
                                     f"«{html.escape(info['start'])}…»\nPídeme «adapta mi CV a la 945».")
        return
    if document.get("mime_type") != "application/pdf":
        client.send_message(chat_id, "Mándame el CV en PDF (para /formulario) o en .txt (cv_es.txt / cv_en.txt, o con el pie «es» o «en»).")
        return
    try:
        info = forms.save_cv(client.download(document["file_id"]))
    except (ValueError, TelegramError) as e:
        client.send_message(chat_id, f"No pude guardar el CV: {html.escape(str(e))}")
        return
    note = "" if info["chars"] > 200 else "\n⚠️ Casi no tiene texto (¿es una imagen escaneada?): el mensaje será genérico."
    client.send_message(chat_id, f"📄 CV guardado ({info['pages']} pág.). Empieza: «{html.escape(info['start'])}…»"
                                 f"\nLo usaré en /formulario.{note}")


def _form_keyboard(draft_id: str) -> list:
    return [[{"text": "✅ Enviar", "callback_data": f"fm:send:{draft_id}"},
             {"text": "✏️ Cambiar mensaje", "callback_data": f"fm:edit:{draft_id}"},
             {"text": "❌ Cancelar", "callback_data": f"fm:cancel:{draft_id}"}]]


def _show_draft(draft: dict, client, chat_id) -> None:
    client.send_photo(chat_id, draft["screenshot"], f"Así quedaría el formulario de {draft['company']} (sin enviar)")
    client.send_message(chat_id, forms.summary(draft), _form_keyboard(draft["id"]))


def _prepare_form(url: str, client, chat_id) -> None:
    if not forms.CV_PATH.exists():
        client.send_message(chat_id, "⚠️ Aún no tengo tu CV: mándamelo en PDF y vuelve a probar.")
        return
    if not forms.contact()["email"]:
        client.send_message(chat_id, "⚠️ Faltan tus datos de contacto en config/profile.yaml (sección contact).")
        return
    try:
        _show_draft(forms.prepare(url), client, chat_id)
    except Exception as e:  # noqa: BLE001 - la web puede fallar de mil maneras
        client.send_message(chat_id, f"No pude preparar el formulario: {html.escape(str(e).splitlines()[0][:200])}")


def _refill_form(draft_id: str, message: str, client, chat_id) -> None:
    forms.EDITING.unlink(missing_ok=True)
    try:
        _show_draft(forms.refill(draft_id, message), client, chat_id)
    except Exception as e:  # noqa: BLE001
        client.send_message(chat_id, f"No pude actualizar el formulario: {html.escape(str(e).splitlines()[0][:200])}")


def _submit_form(draft_id: str, client, chat_id, connect) -> None:
    try:
        draft = forms.load(draft_id)
        result = forms.submit(draft_id)
    except Exception as e:  # noqa: BLE001
        client.send_message(chat_id, f"No pude enviarlo: {html.escape(str(e).splitlines()[0][:200])}")
        return
    if result["screenshot"]:
        client.send_photo(chat_id, result["screenshot"], "Después de pulsar enviar")
    if not result["ok"]:
        client.send_message(chat_id, f"⚠️ {html.escape(result['reason'])}. Ábrelo tú: {html.escape(draft['url'])}")
        return
    from job_radar.normalize import build_job
    job = build_job(title=f"Candidatura espontánea — {draft['company']}", company=draft["company"], location="",
                    description=draft["message"], source=manual.SOURCE, source_id=draft["url"], url=draft["url"],
                    complete=False)
    conn = connect(wait=DB_WAIT)
    try:
        store.save(conn, [job], manual.SOURCE)
        saved = conn.execute("SELECT id_hash, n FROM jobs WHERE url = ?", [job.url]).fetchone()
        tracker.set_status(conn, saved[0], "postulada", "formulario enviado desde el bot")
    finally:
        conn.close()
    client.send_message(chat_id, f"✅ Enviado a {html.escape(draft['company'])}. Queda como <b>#{saved[1]}</b> postulada "
                                 "(/postuladas, /seguimiento).")


def start_search(client, chat_id) -> None:
    """/buscar: lanza la ingesta en segundo plano (tarda minutos) y avisa al terminar. El bot sigue respondiendo."""
    subprocess.Popen([sys.executable, "-m", "job_radar", "ingest", "--notify", "--alerts"], cwd=ROOT,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    client.send_message(chat_id, "🔎 Buscando ofertas en todas las fuentes… te aviso al terminar (unos minutos).")


def _is_status(word: str) -> bool:
    try:
        return bool(tracker.normalize(word.lower()))
    except ValueError:
        return False


def _bulk_status(lines: list[str], client, chat_id, connect=store.connect) -> None:
    """Varias líneas «número estado»: cambia cada una y responde con el resumen (sin pasar por n8n)."""
    out = []
    conn = connect(wait=DB_WAIT)
    try:
        for line in lines:
            n, status = STATUS_LINE.fullmatch(line).groups()
            job = tracker.find(conn, int(n))
            if job is None:
                out.append(f"❌ #{n}: no existe")
                continue
            status = tracker.normalize(status.lower())
            tracker.set_status(conn, job["id_hash"], status)
            out.append(f"{tracker.ICON[status]} #{n} → {status} · {_link(job)}")
    finally:
        conn.close()
    client.send_message(chat_id, "\n".join(out))


def store_manual(conn, text: str) -> tuple[dict, str, bool]:
    """Guarda la oferta del mensaje (enlace y, si viene, su descripción). (oferta, aviso, ya existía).
    También la usa la API de n8n."""
    job = manual.parse(text)
    if job is None:
        raise ValueError("falta el enlace de la oferta")
    existing = conn.execute("SELECT complete FROM jobs WHERE url = ?", [job.url]).fetchone()
    # Siempre se guarda: si ya existía sin descripción y le pegaste el texto, la upsert la completa
    store.save(conn, [job], manual.SOURCE)
    radar.refresh(conn)
    if not existing:
        prefix = "📎 Guardada"
    elif job.complete and not existing[0]:
        prefix = "📎 Completada con tu descripción"
    else:
        prefix = "Ya la tenía guardada"
    saved = tracker.find(conn, conn.execute("SELECT n FROM jobs WHERE url = ?", [job.url]).fetchone()[0])
    conn.execute("INSERT OR IGNORE INTO digest_items VALUES (?, ?, NULL)", [saved["id_hash"], datetime.now(timezone.utc)])
    return saved, prefix, bool(existing)


def save_manual(text: str, client, chat_id, connect=store.connect) -> None:
    """Guarda una oferta enviada al bot. Queda en /todas con sus botones y no se repite en el digest."""
    conn = connect(wait=DB_WAIT)
    try:
        saved, prefix, existing = store_manual(conn, text)
    finally:
        conn.close()
    reply = f"{prefix}: <b>#{saved['n']}</b> {_link(saved)}" + (f" · {html.escape(saved['company'])}"
                                                               if saved["company"] else "")
    if not existing:
        details = "con descripción" if saved["complete"] else "sin descripción (pega el texto debajo del enlace)"
        reply += f"\nFamilia: {saved.get('role') or '—'} · {details}"
    client.send_message(chat_id, reply + "\nLa verás en /todas.",
                        [digest.status_row(saved["n"], saved["id_hash"], saved["status"])])


def radar_text(conn, role: str | None) -> str:
    radar.refresh(conn)
    rows = radar.report(conn, days=30, top=10, role=role)
    if not rows:
        return (f"No existe la familia «{html.escape(role or '')}». Prueba: "
                + ", ".join(r.key for r in load_roles()))
    lines = ["📊 <b>Radar de skills</b> · últimos 30 días"]
    for r in rows:
        warn = "" if r["reliable"] else " ⚠️ poco fiable"
        lines.append(f"\n<b>{html.escape(r['label'])}</b> — {r['jobs']} ofertas · {r['described']} con descripción{warn}")
        lines += [f"  {html.escape(s['skill'])} {s['pct']:.0%} ({s['count']})" for s in r["skills"]]
    return "\n".join(lines)[:digest.MAX_CHARS]


# ---------------------------------------------------------------- botones

def _on_button(query: dict, client, chat_id, connect) -> None:
    message = query.get("message") or {}
    if not _ours(message, client, chat_id):
        client.answer_callback(query["id"])
        return
    kind, _, rest = (query.get("data") or "").partition(":")
    if kind == "pg":
        return _on_page(query, rest, client, chat_id, connect)
    if kind == "fm":
        return _on_form_button(query, rest, client, chat_id, connect)
    if kind == "em":
        return _on_company_button(query, rest, client, chat_id, connect)
    status, _, id_hash = rest.partition(":")
    try:
        status = tracker.normalize(status)
    except ValueError:
        status = None
    if kind != "st" or status is None:
        client.answer_callback(query["id"], "Botón no válido")
        return
    conn = connect(wait=DB_WAIT)
    try:
        job = tracker.set_status(conn, id_hash, status)
    finally:
        conn.close()
    if job is None:
        client.answer_callback(query["id"], "Esa oferta ya no está en la base")
        return
    toast = TOAST.get(status, f"{tracker.ICON[status]} {status}")
    client.answer_callback(query["id"], f"{toast}: #{job['n']} {job['title']}"[:180])   # Telegram: máx. 200
    keyboard = _new_keyboard(message.get("reply_markup", {}).get("inline_keyboard", []), id_hash, status, job["n"])
    client.edit_keyboard(chat_id, message["message_id"], keyboard)


def _on_form_button(query: dict, rest: str, client, chat_id, connect) -> None:
    action, _, draft_id = rest.partition(":")
    message_id = (query.get("message") or {}).get("message_id")
    if action == "send":
        client.answer_callback(query["id"], "Enviando…")
        client.edit_keyboard(chat_id, message_id, [])            # sin doble envío por pulsar dos veces
        client.send_message(chat_id, "📨 Enviando el formulario…")
        return _background(_submit_form, draft_id, client, chat_id, connect)
    if action == "edit":
        forms.EDITING.parent.mkdir(parents=True, exist_ok=True)
        forms.EDITING.write_text(draft_id)
        client.answer_callback(query["id"])
        client.send_message(chat_id, "✏️ Envíame el mensaje nuevo completo (texto normal, sin /). Rehago la captura.")
        return
    if action == "cancel":
        forms.EDITING.unlink(missing_ok=True)
        client.answer_callback(query["id"], "Cancelado")
        client.edit_keyboard(chat_id, message_id, [])
        client.send_message(chat_id, "❌ Cancelado: no se envió nada.")
        return
    client.answer_callback(query["id"], "Botón no válido")


def _on_page(query: dict, rest: str, client, chat_id, connect) -> None:
    """◀️ ▶️ de /todas, /postuladas y las búsquedas: reescribe el mismo mensaje con la otra página."""
    name, _, page = rest.partition(":")
    page, _, q = page.partition(":")                # pg:vac:2:hp → la búsqueda va detrás de la página
    renderers = {"todas": digest.render_sent, "postuladas": render_applied,
                 "vac": lambda conn, p: render_search(conn, q, p) or ("No encontré vacantes.", [])}
    if name not in renderers or not page.isdigit():
        client.answer_callback(query["id"], "Botón no válido")
        return
    conn = connect(wait=DB_WAIT)
    try:
        text, keyboard = renderers[name](conn, int(page))
    finally:
        conn.close()
    client.answer_callback(query["id"])
    client.edit_message(chat_id, query["message"]["message_id"], text, keyboard)


def _new_keyboard(keyboard: list, id_hash: str, status: str, n: int) -> list:
    """Sustituye la fila de esa oferta: tras ✅/❌ queda una tecla para deshacer; al deshacer, vuelven las dos."""
    return [digest.status_row(n, id_hash, status)
            if any(b.get("callback_data", "").endswith(f":{id_hash}") for b in row) else row
            for row in keyboard]


def run(client, chat_id) -> None:
    """Bucle de long polling. Un error en un update se registra y no tumba el bot."""
    client.set_commands(COMMANDS, chat_id)
    print("Bot en marcha (long polling). Ctrl+C para parar.", flush=True)
    offset, backoff, failures = None, 5, 0
    while True:
        try:
            updates = client.get_updates(offset)
            backoff, failures = 5, 0
        except TelegramError as e:
            failures += 1
            if failures % 3 == 0 and hasattr(client, "reset"):   # 3 cortes seguidos: conexión nueva
                client.reset()
                print("🔄 Conexión con Telegram renovada", flush=True)
            print(f"⚠️ {e}; reintento en {backoff} s", flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            chat = (update.get("message") or update.get("callback_query", {}).get("message") or {}).get("chat", {})
            if str(chat.get("id")) != str(chat_id):
                print(f"Ignorado: mensaje de otro chat ({chat.get('id')})", flush=True)
            started = time.monotonic()
            try:
                handle_update(update, client, chat_id)
                what = ((update.get("message") or {}).get("text") or "").split(" ")[0][:30] \
                    or ("botón " + (update.get("callback_query", {}).get("data") or "").split(":")[0])
                print(f"✓ {what} atendido en {time.monotonic() - started:.1f} s", flush=True)
            except Exception as e:   # noqa: BLE001 — el bot sigue vivo; el error queda en journalctl
                print(f"⚠️ update {update['update_id']}: {type(e).__name__}: {e}", flush=True)
