"""job-radar's Telegram bot, with long polling (the server opens no inbound ports, so there is no webhook).

The logic (`handle_update`) knows nothing about HTTP: it takes a Telegram update and a client with send_message,
edit_keyboard, edit_message, send_document and answer_callback. That way it is tested with a fake client and could
move to a webhook untouched. It only answers TELEGRAM_CHAT_ID: any other chat is ignored.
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

COMMANDS = [   # only what the "/" menu shows; the rest still works if you type it
    ("pending", "Offers on the radar you have not reviewed"),
    ("show", "Details of an offer · /show 123"),
    ("similar", "Jobs similar to another one · /similar 123"),
    ("followup", "Applied 7+ days ago with no answer"),
    ("applied", "What you applied to and the skills they ask for"),
    ("form", "Apply through a contact form · /form URL"),
    ("cv", "Your current CV (send me a PDF to change it)"),
    ("update", "Look for new offers now (takes a few minutes)"),
    ("companies", "Your companies: list, delete · add: /company Name URL"),
    ("families", "Which kinds of job I look for and how to change them"),
    ("language", "Search in English, Spanish or both · /language both"),
    ("help", "What I can do"),
]
STATUS_COMMANDS = {"/apply": "postulada", "/preparing": "preparando", "/interview": "entrevista", "/offer": "oferta",
                   "/rejected": "rechazada", "/discard": "descartada", "/archive": "archivada", "/new": "nueva"}
ALIASES = {"/start": "/help",
           # the original Spanish commands keep working
           "/ayuda": "/help", "/actualizar": "/update", "/buscar": "/update", "/hoy": "/today",
           "/pendientes": "/pending", "/ofertas": "/pending", "/todas": "/all", "/ver": "/show", "/nota": "/note",
           "/vacante": "/search", "/parecidas": "/similar", "/seguimiento": "/followup", "/postuladas": "/applied",
           "/estado": "/status", "/resumen": "/status", "/formulario": "/form", "/empresas": "/companies",
           "/empresa": "/company", "/familias": "/families", "/familia": "/family", "/idioma": "/language",
           "/postule": "/apply", "/postulé": "/apply", "/preparando": "/preparing", "/entrevista": "/interview",
           "/oferta": "/offer", "/rechazada": "/rejected", "/descartar": "/discard", "/archivar": "/archive",
           "/nueva": "/new"}
SHORTCUTS = ("pending", "show", "applied", "form", "update")
HELP = ("🛰 <b>job-radar</b>\n"
        "At 09:30 and 20:30 I send you the new offers of your role families. Each offer has a fixed number "
        "(#123). On each one: ✅ = applied · ❌ = discarded (with undo).\n\n"
        "💬 <b>Ask me in plain language</b>, for example:\n"
        "· find qa automation jobs\n"
        "· what do I have pending with 7 or more?\n"
        "· find QA jobs at HP (checks their site live)\n"
        "· mark 945 as applied\n"
        "· 945 (I show you its details)\n\n"
        "⚡ Shortcuts: " + " · ".join(f"/{c}" for c in SHORTCUTS) + " (type / to see every command)"
        + "\n\n📄 Send me your CV as a PDF and I use it in /form. Also as .txt with the caption “es” or “en” so I can "
          "adapt it to an offer: “adapt my CV to 945”."
        + "\n\n📎 Saw an offer somewhere else? Send me its link (and, if you want, the title on the first line "
          "and the description below) and I save it.")
DB_WAIT = 60   # seconds to wait if the ingest has the database open
# Public websites only: a file:// URL would take screenshots of files on the server itself
FORM_URL = re.compile(r"https?://[^\s<>\"]+")
STATUS_LINE = re.compile(r"#?(\d+)\s+([a-záéíóúñ]+)", re.I)     # "2316 applied", one per line
PORTAL = re.compile(r"\b(yaml|sources|portal(es)?|fuentes?|empresas?|compan(y|ies))\b", re.I)
RUN_ASYNC = True   # /form opens a browser (tens of seconds): in a thread so the bot is not blocked
TOAST = {"postulada": "✅ Applied", "descartada": "❌ Discarded", "nueva": "↩️ Back to not reviewed"}


def _ours(message: dict, client, chat_id) -> bool:
    """Your chat and, in a group with topics, only the bot's topic (TELEGRAM_THREAD_ID): the others belong to other bots."""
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
    if text and not text.startswith("/") and forms.EDITING.exists():      # new message for a form
        return _background(_refill_form, forms.EDITING.read_text().strip(), text, client, chat_id)
    command, _, arg = text.partition(" ")
    command = command.split("@")[0].lower()
    if not command.startswith("/") and not arg and f"/{command}" in BARE_COMMANDS:   # "pending" = /pending
        command = f"/{command}"
    command = ALIASES.get(command, command)
    if command == "/help":
        client.send_message(chat_id, HELP)
        return
    # "add this portal to the yaml: <url>" (short message) → to the agent; a pasted link or offer → the offer is saved
    if not command.startswith("/") and manual.URL.search(text) and not (env("N8N_CHAT_URL") and len(text) < 300 and PORTAL.search(text)):
        return save_manual(text, client, chat_id, connect)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and all((m := STATUS_LINE.fullmatch(line)) and _is_status(m[2]) for line in lines):
        return _bulk_status(lines, client, chat_id, connect)
    if text and not command.startswith("/"):        # free text: to the n8n agent if there is one, otherwise search by name
        if env("N8N_CHAT_URL") and not re.fullmatch(r"#?\d+", text):
            return _background(_ask_n8n, text, client, chat_id, connect)
        command, arg = "/search", text
    if command == "/update":
        return start_search(client, chat_id)
    if command == "/form":
        url = FORM_URL.search(arg)
        if not url:
            client.send_message(chat_id, "Usage: /form https://company.com/work-with-us")
            return
        client.send_message(chat_id, "⏳ Opening the form and writing your message… (≈1 min, nothing is sent)")
        return _background(_prepare_form, url.group(0), client, chat_id)
    if command == "/cv":
        if forms.CV_PATH.exists():
            pdf = (f"📄 PDF ({forms.CV_PATH.stat().st_size // 1024} KB, from "
                   f"{datetime.fromtimestamp(forms.CV_PATH.stat().st_mtime):%d/%m}), for /form")
        else:
            pdf = "📄 PDF: I don't have it (send it to me for /form)"
        texts = [f"📝 {lang}: " + (f"from {datetime.fromtimestamp(p.stat().st_mtime):%d/%m}" if (p := forms.cv_text_path(lang)).exists()
                                   else "I don't have it") for lang in forms.CV_LANGS]
        client.send_message(chat_id, "\n".join([pdf, *texts, "To change one, send me the file (.txt with the caption "
                                                              "“es” or “en” for the text ones)."]))
        return
    handler = COMMAND_HANDLERS.get(command) or (_status_command if command in STATUS_COMMANDS else None)
    if handler is None:
        if not str(chat_id).startswith("-"):        # in a group it may be another bot's command
            client.send_message(chat_id, "I don't know that command. /help")
        return
    conn = connect(wait=DB_WAIT)
    try:
        handler(conn, client, chat_id, arg.strip(), command)
    finally:
        conn.close()


# ---------------------------------------------------------------- commands

def _today(conn, client, chat_id, arg, command):
    if digest.send_daily(conn, client, chat_id)["message"] is None:
        client.send_message(chat_id, "📭 No new offers on the radar.")


def _pending(conn, client, chat_id, arg, command):
    digest.send_pending(conn, client, chat_id)


def _all(conn, client, chat_id, arg, command):
    text, keyboard = digest.render_sent(conn, int(arg) if arg.isdigit() else 1)
    client.send_message(chat_id, text, keyboard)


def _radar(conn, client, chat_id, arg, command):
    client.send_message(chat_id, radar_text(conn, arg or None))


def _number(arg: str) -> tuple[int | None, str]:
    """"123 text" or "#123 text" -> (123, "text")."""
    first, _, rest = arg.partition(" ")
    first = first.lstrip("#")
    return (int(first), rest.strip()) if first.isdigit() else (None, arg)


def _job_or_reply(conn, client, chat_id, arg, command) -> tuple[dict | None, str]:
    n, rest = _number(arg)
    if n is None:
        client.send_message(chat_id, f"The offer number is missing. E.g. {command} 123")
        return None, rest
    job = tracker.find(conn, n)
    if job is None:
        client.send_message(chat_id, f"There is no offer #{n}.")
    return job, rest


def _link(job: dict) -> str:
    return f'<a href="{html.escape(job["url"], quote=True)}">{html.escape(job["title"])}</a>'


def _show(conn, client, chat_id, arg, command):
    job, _ = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    skills = [s for (s,) in conn.execute("SELECT skill FROM job_skills WHERE id_hash = ? ORDER BY skill",
                                         [job["id_hash"]]).fetchall()]
    scored = conn.execute("SELECT score, notes FROM job_scores WHERE id_hash = ?", [job["id_hash"]]).fetchone()
    lines = [f"<b>#{job['n']}</b> {tracker.ICON[job['status']]} {_link(job)}",
             digest._details(job) or "—"]
    if scored:
        lines.append(f"Score: <b>{scored[0]}/10</b> · {html.escape(' · '.join(scored[1]))}")
    lines += [f"Status: <b>{tracker.LABELS[job['status']]}</b>" + (f" (since {job['status_at']:%d/%m})" if job["status_at"] else ""),
              f"Family: {job.get('role') or '—'} · sources: {', '.join(job['sources'])} · "
              f"first seen on {job['ingested_at']:%d/%m}"]
    if skills:
        lines.append(f"Skills: {html.escape(', '.join(skills))}")
    if job["notes"]:
        lines.append(f"🗒 Notes:\n{html.escape(job['notes'])}")
    if not job["complete"]:
        lines.append("No description: send me the link with the text below it to complete it.")
    lines.append(f"\n🧩 /similar {job['n']}")
    client.send_message(chat_id, "\n".join(lines), [digest.status_row(job["n"], job["id_hash"], job["status"])])


def _status_command(conn, client, chat_id, arg, command):
    job, note = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    status = STATUS_COMMANDS[command]
    tracker.set_status(conn, job["id_hash"], status, note)
    client.send_message(chat_id, f"{tracker.ICON[status]} #{job['n']} → <b>{tracker.LABELS[status]}</b>: {_link(job)}"
                        + (f"\n🗒 {html.escape(note)}" if note else ""))


def _note(conn, client, chat_id, arg, command):
    job, text = _job_or_reply(conn, client, chat_id, arg, command)
    if job is None:
        return
    if not text:
        client.send_message(chat_id, "Usage: /note 123 text of the note")
        return
    tracker.add_note(conn, job["id_hash"], text)
    client.send_message(chat_id, f"🗒 Note saved on #{job['n']}: {_link(job)}")


def _followup(conn, client, chat_id, arg, command):
    days = digest.load_config()["follow_up_days"]
    due = tracker.follow_ups(conn, days)
    if not due:
        client.send_message(chat_id, f"Nothing pending: no applications older than {days} days without an answer.")
        return
    lines = [f"⏰ <b>Applied {days}+ days ago with no answer</b> ({len(due)})"]
    lines += [f"#{j['n']} {_link(j)} · {html.escape(j['company'] or '')} · since {j['status_at']:%d/%m}" for j in due]
    lines.append("\nWhen you hear back: /interview N, /rejected N or /note N text")
    client.send_message(chat_id, "\n".join(lines)[:digest.MAX_CHARS])


def _status(conn, client, chat_id, arg, command):
    counts = tracker.counts(conn)
    lines = ["📊 <b>Your tracker</b>"]
    lines += [f"{tracker.ICON[s]} {tracker.LABELS[s]}: {counts.get(s, 0)}" for s in tracker.STATUSES]
    lines.append("\n/tracker to download it as CSV")
    client.send_message(chat_id, "\n".join(lines))


def _tracker(conn, client, chat_id, arg, command):
    data = tracker.export_csv(conn)
    rows = data.count(b"\n") - 1
    if rows <= 0:
        client.send_message(chat_id, "You have not marked any offer yet. Use ✅/❌ or /apply N.")
        return
    client.send_document(chat_id, f"job-radar-tracker-{datetime.now():%Y-%m-%d}.csv", data,
                         f"Your tracker: {rows} offers")


def _results(jobs: list[dict], title: str) -> tuple[str, list]:
    """Same 2-line format as the digest plus the status, with its buttons."""
    text = title + "\n\n" + "\n".join(digest.entry(job, status=True) for job in jobs)
    return text[:digest.MAX_CHARS], [digest.status_row(job["n"], job["id_hash"], job["status"]) for job in jobs]


SEARCH_PAGE, SEARCH_MAX = 10, 50


def render_search(conn, q: str, page: int = 1) -> tuple[str, list] | None:
    """Search by name, company or description, 10 per page with ◀️ ▶️ (up to 50). None if there is nothing."""
    jobs = tracker.search(conn, q, limit=SEARCH_MAX)
    if not jobs:
        return None
    pages = -(-len(jobs) // SEARCH_PAGE)
    page = min(max(page, 1), pages)
    total = f"{len(jobs)}{'+' if len(jobs) == SEARCH_MAX else ''}"
    title = (f"🔎 <b>{total} job{'s' if len(jobs) != 1 else ''}</b> for “{html.escape(q)}”"
             + (f" · page {page}/{pages}" if pages > 1 else ""))
    text, keyboard = _results(jobs[(page - 1) * SEARCH_PAGE: page * SEARCH_PAGE], title)
    if pages > 1:
        # Telegram: callback_data of 64 bytes at most; a very long search is cut when paging
        key = q.encode()[:64 - len(f"pg:vac:{pages}:")].decode(errors="ignore")
        nav = [b for b in ({"text": "◀️ Previous", "callback_data": f"pg:vac:{page - 1}:{key}"} if page > 1 else None,
                           {"text": "Next ▶️", "callback_data": f"pg:vac:{page + 1}:{key}"} if page < pages else None)
               if b]
        keyboard.append(nav)
    return text, keyboard


def _search(conn, client, chat_id, arg, command):
    if not arg:
        client.send_message(chat_id, "Usage: /search qa automation (or just type the text)")
        return
    if re.fullmatch(r"#?\d+", arg):                 # "970" or "#970": that is the fixed number, not a name
        return _show(conn, client, chat_id, arg, "/show")
    found = render_search(conn, arg)
    if found is None:
        client.send_message(chat_id, f"I found no jobs for “{html.escape(arg)}”.")
        return
    client.send_message(chat_id, *found)


def _similar(conn, client, chat_id, arg, command):
    n, _ = _number(arg)
    if n is None:
        client.send_message(chat_id, "The offer number is missing. E.g. /similar 123")
        return
    job, jobs = tracker.similar(conn, n)
    if job is None:
        client.send_message(chat_id, f"There is no offer #{n}.")
        return
    if not jobs:
        client.send_message(chat_id, f"I found no jobs similar to #{n} {_link(job)}.")
        return
    text, keyboard = _results(jobs, f"🧩 <b>Similar to #{n}</b> {_link(job)}")
    client.send_message(chat_id, text, keyboard)


APPLIED_PAGE = 8      # offers per page in /applied


def render_applied(conn, page: int = 1) -> tuple[str, list]:
    """/applied: what you applied to, each one with its skills (✅ in your CV · ❌ not) and, on top, the skills
    that show up most in your applications. Paged with ◀️ ▶️, like /all."""
    jobs = tracker.applied(conn)
    if not jobs:
        return "You have not marked any application yet. Use ✅ on an offer or /apply 123.", []
    profile = scoring.load_profile() or {}
    mine = set(profile.get("skills", []))
    described = [j for j in jobs if j["skills"]]
    lines = [f"📮 <b>Your applications</b> · {len(jobs)}"
             + " · ".join([""] + [f"{tracker.ICON[s]} {tracker.LABELS[s]}: {c}" for s, c in Counter(j["status"] for j in jobs).items()])]
    if described:
        top = Counter(s for j in described for s in j["skills"]).most_common(8)
        lines.append("Most requested: " + ", ".join(f"{'✅' if s in mine else '❌'} {html.escape(s)} {c}/{len(described)}"
                                                 for s, c in top))
        gaps = [s for s, _ in top if s not in mine]
        if gaps:
            lines.append(f"💡 Missing and frequent: {html.escape(', '.join(gaps[:4]))}")
    pages = -(-len(jobs) // APPLIED_PAGE)
    page = min(max(page, 1), pages)
    keyboard = []
    for job in jobs[(page - 1) * APPLIED_PAGE: page * APPLIED_PAGE]:
        score = f" · {job['score']}/10" if job["score"] is not None else ""
        when = f" · since {job['status_at']:%d/%m}" if job["status_at"] else ""
        lines.append(f"\n<b>#{job['n']}</b> {tracker.ICON[job['status']]} {_link(job)}{score}\n"
                     f"    {html.escape(job['company'] or '')}{when}")
        if job["skills"]:
            have = [s for s in job["skills"] if s in mine]
            lack = [s for s in job["skills"] if s not in mine]
            lines.append("    " + " ".join([f"✅ {html.escape(', '.join(have))}" if have else "",
                                            f"❌ {html.escape(', '.join(lack))}" if lack else ""]).strip())
        else:
            lines.append("    No description: send me the link with the text to see its skills")
        keyboard.append(digest.status_row(job["n"], job["id_hash"], job["status"]))
    if pages > 1:
        lines.append(f"\nPage {page}/{pages}")
        nav = [b for b in ({"text": "◀️ Previous", "callback_data": f"pg:postuladas:{page - 1}"} if page > 1 else None,
                           {"text": "Next ▶️", "callback_data": f"pg:postuladas:{page + 1}"} if page < pages else None)
               if b]
        keyboard.append(nav)
    return "\n".join(lines)[:digest.MAX_CHARS], keyboard


def _applied(conn, client, chat_id, arg, command):
    text, keyboard = render_applied(conn, int(arg) if arg.isdigit() else 1)
    client.send_message(chat_id, text, keyboard)


# ---------------------------------------------------------------- companies and families (no YAML editing)

def render_companies(conn) -> tuple[str, list]:
    items = ats.companies()
    counts = dict(conn.execute("SELECT lower(company), count(*) FROM jobs GROUP BY 1").fetchall())
    lines = [f"🏢 <b>{len(items)} companies</b> (saved jobs of each one):"]
    keyboard, seen = [], Counter(c["name"] for c in items)
    for c in items:
        label = c["name"] + (f" ({c['ats']})" if seen[c["name"]] > 1 else "")
        lines.append(f"· {html.escape(label)} · {c['ats']} · {counts.get(c['name'].lower(), 0)}")
        data = f"em:d:{c['ats']}:{c['name']}"
        if len(data.encode()) <= 64:
            keyboard.append({"text": f"🗑 {label}", "callback_data": data})
    lines.append("\nTo add one: /company Name https://url-of-its-careers-page")
    return "\n".join(lines), [keyboard[i:i + 3] for i in range(0, len(keyboard), 3)]


def _companies(conn, client, chat_id, arg, command):
    client.send_message(chat_id, *render_companies(conn))


def _company(conn, client, chat_id, arg, command):
    url = FORM_URL.search(arg)
    name = FORM_URL.sub("", arg).strip()
    if not url or not name:
        client.send_message(chat_id, "Usage: /company Name https://url-of-its-careers-page")
        return
    try:
        entry = ats.add_company(name, url.group(0))
    except (ValueError, requests.RequestException) as e:
        client.send_message(chat_id, f"⚠️ Not added: {html.escape(str(e))}")
        return
    client.send_message(chat_id, f"✅ Added {html.escape(entry['name'])} ({entry['ats']}). It is included from the next search on.")


def _on_company_button(query: dict, rest: str, client, chat_id, connect) -> None:
    """em:d = ask, em:y = delete, em:n = back to the list."""
    action, _, target = rest.partition(":")
    kind, _, name = target.partition(":")
    message_id = query["message"]["message_id"]
    if action == "d":
        client.answer_callback(query["id"])
        client.edit_message(chat_id, message_id, f"Delete <b>{html.escape(name)}</b> ({kind}) from your companies? "
                            "The jobs you already have from it stay.",
                            [[{"text": "🗑 Yes, delete", "callback_data": f"em:y:{target}"},
                              {"text": "↩️ No", "callback_data": "em:n"}]])
        return
    toast = None
    if action == "y":
        toast = f"🗑 Deleted {name}" if ats.remove_company(name, kind) else "It was already gone"
    conn = connect(wait=DB_WAIT)
    try:
        text, keyboard = render_companies(conn)
    finally:
        conn.close()
    client.answer_callback(query["id"], toast or "")
    client.edit_message(chat_id, message_id, text, keyboard)


# the original Spanish words of /familia keep working
SPANISH_WORDS = {"titulos": "titles", "títulos": "titles", "excluir": "exclude", "busquedas": "searches",
                 "búsquedas": "searches", "objetivo": "target", "adyacente": "adjacent", "fuera": "out", "borrar": "delete"}
FAMILY_USAGE = ("To change them:\n"
                "· /family qa_sdet titles + playwright, cypress\n"
                "· /family qa_sdet titles - tester\n"
                "· (fields: titles, exclude, searches; “general” = titles and searches of no family)\n"
                "· /family rpa titles + rpa, uipath  → creates the family (it goes last: if another one has that title, the other wins)\n"
                "· /family rpa target | adjacent | out  → how much it scores\n"
                "· /family rpa delete\n"
                "· /families qa_sdet → everything in one family")


def _families(conn, client, chat_id, arg, command):
    data, profile = roles._read(None), scoring.load_profile() or {}
    families = data.get("roles") or {}
    level = lambda k: ("⭐" if k in profile.get("target_roles", []) else
                       "➕" if k in profile.get("adjacent_roles", []) else "·")
    key = arg.strip().lower()
    if key:
        spec = families.get(key) if key != "general" else {"include": data.get("keep_titles"), "queries": data.get("queries")}
        if spec is None:
            client.send_message(chat_id, f"There is no family “{html.escape(key)}”. /families")
            return
        parts = [f"<b>{html.escape(key)}</b>"] + [f"<b>{name}</b>: {html.escape(', '.join(spec.get(field) or []) or '—')}"
                                                  for name, field in roles.FIELDS.items()]
        client.send_message(chat_id, "\n".join(parts))
        return
    lines = ["🎯 <b>Families</b> (⭐ target +5 · ➕ adjacent +3 · · out; the first match wins):"]
    for k, spec in families.items():
        lines.append(f"{level(k)} <b>{html.escape(k)}</b> — {html.escape(str(spec.get('label', k)))}\n"
                     f"   titles: {html.escape(', '.join((spec.get('include') or [])[:8]))}"
                     f"{'…' if len(spec.get('include') or []) > 8 else ''}\n"
                     f"   searches: {html.escape(', '.join(spec.get('queries') or []) or '—')}")
    lines += ["", FAMILY_USAGE]
    client.send_message(chat_id, "\n".join(lines))


def _family(conn, client, chat_id, arg, command):
    words = arg.split(maxsplit=2)
    if len(words) < 2:
        client.send_message(chat_id, FAMILY_USAGE)
        return
    family, action = words[0].lower(), words[1].lower()
    try:
        action = SPANISH_WORDS.get(action, action)
        if action == "delete":
            ok = roles.remove_family(family)
            scoring.set_role_level(family, "out") if ok and scoring.PROFILE_FILE.exists() else None
            reply = f"🗑 Family {family} deleted." if ok else f"There is no family “{family}”."
        elif action in (*scoring.LEVELS, "out"):
            if family not in (roles._read(None).get("roles") or {}):
                raise ValueError(f"there is no family “{family}”")
            scoring.set_role_level(family, action)
            reply = f"✅ {family}: {action}."
        else:
            rest = words[2] if len(words) > 2 else ""
            sign, terms = rest[:1], [t.strip() for t in rest[1:].split(",") if t.strip()]
            if sign not in "+-" or not sign or not terms:
                raise ValueError("write + or - and the terms separated by commas")
            current = roles.edit(family, action, terms if sign == "+" else [], terms if sign == "-" else [])
            reply = f"✅ {family} · {action}: {', '.join(current) or '—'}"
    except ValueError as e:
        client.send_message(chat_id, f"⚠️ {html.escape(str(e))}\n\n{FAMILY_USAGE}")
        return
    client.send_message(chat_id, html.escape(reply) + "\nApplied in the next search and the next digest.")


def _language(conn, client, chat_id, arg, command):
    choice = arg.strip().lower()
    if choice:
        if choice not in (*roles.LANGUAGES, "both"):
            client.send_message(chat_id, "Usage: /language en | es | both")
            return
        roles.set_search_languages(list(roles.LANGUAGES) if choice == "both" else [choice])
    names = " + ".join(roles.LANGUAGES[code] for code in roles.search_languages())
    client.send_message(chat_id, f"🌐 Searching with <b>{names}</b> words. Terms used in both languages (qa, python…) always count."
                                 "\nTo change it: /language en | es | both"
                        + ("\nApplied from the next search on." if choice else ""))


COMMAND_HANDLERS = {"/applied": _applied, "/search": _search, "/similar": _similar, "/today": _today, "/pending": _pending,
                    "/all": _all, "/radar": _radar, "/show": _show, "/note": _note, "/followup": _followup,
                    "/status": _status, "/tracker": _tracker, "/companies": _companies, "/company": _company,
                    "/families": _families, "/family": _family, "/language": _language}


def _markdown_to_html(text: str) -> str:
    """The agent writes Markdown; Telegram gets HTML: links, bold and bullets. Everything else, escaped."""
    text = html.escape(text, quote=False)
    # The API's `texto` field is already HTML (digest format): only <b> and <a href> are let through
    text = re.sub(r"&amp;(amp|lt|gt|quot|#\d+);", r"&\1;", text)
    text = re.sub(r"&lt;(/?b|/a)&gt;", r"<\1>", text)
    text = re.sub(r'&lt;a href="(https?://[^"<>\s]+)"&gt;', r'<a href="\1">', text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", lambda m: f'<a href="{m[2]}">{m[1]}</a>', text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"(?m)^\s*[*-] ", "• ", text)


# A single word that is a command (without the slash): the bot handles it, with its buttons, not the agent
BARE_COMMANDS = {f"/{c}" for c, _ in COMMANDS} | set(COMMAND_HANDLERS)
BARE_COMMANDS |= {alias for alias, command in ALIASES.items() if command in BARE_COMMANDS}


def _ask_n8n(text: str, client, chat_id, connect) -> None:
    """Plain-language question to the n8n agent (webhook with a secret header). If it fails: search by name."""
    try:
        r = requests.post(env("N8N_CHAT_URL"), json={"text": text}, timeout=120,
                          headers={"X-Job-Radar-Token": env("N8N_CHAT_TOKEN", "")})
        r.raise_for_status()
        data = r.json()
        reply = (data[0] if isinstance(data, list) and data else data).get("output", "").strip()
    except (requests.RequestException, ValueError, AttributeError) as e:
        status = getattr(getattr(e, "response", None), "status_code", "")
        print(f"n8n did not answer: {type(e).__name__} {status}".strip(), flush=True)
        reply = ""
    if reply:
        client.send_message(chat_id, _markdown_to_html(reply)[:4000])
        return
    conn = connect(wait=DB_WAIT)
    try:
        _search(conn, client, chat_id, text, "/search")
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
        if caption not in forms.CV_LANGS:           # no caption: the language in the name (cv_en.txt, CV-es.md…)
            caption = next((l for l in forms.CV_LANGS if re.search(rf"(^|[^a-z]){l}\.(txt|md)$", name)), caption)
        try:
            info = forms.save_cv_text(client.download(document["file_id"]), caption)
        except (ValueError, TelegramError) as e:
            client.send_message(chat_id, f"I could not save the CV as text: {html.escape(str(e))}")
            return
        client.send_message(chat_id, f"📝 Text CV ({caption}) saved, {info['chars']} characters. It starts: "
                                     f"“{html.escape(info['start'])}…”\nAsk me “adapt my CV to 945”.")
        return
    if document.get("mime_type") != "application/pdf":
        client.send_message(chat_id, "Send me the CV as a PDF (for /form) or as .txt (cv_es.txt / cv_en.txt, or with the caption “es” or “en”).")
        return
    try:
        info = forms.save_cv(client.download(document["file_id"]))
    except (ValueError, TelegramError) as e:
        client.send_message(chat_id, f"I could not save the CV: {html.escape(str(e))}")
        return
    note = "" if info["chars"] > 200 else "\n⚠️ It has almost no text (a scanned image?): the message will be generic."
    client.send_message(chat_id, f"📄 CV saved ({info['pages']} pages). It starts: “{html.escape(info['start'])}…”"
                                 f"\nI will use it in /form.{note}")


def _form_keyboard(draft_id: str) -> list:
    return [[{"text": "✅ Send", "callback_data": f"fm:send:{draft_id}"},
             {"text": "✏️ Change message", "callback_data": f"fm:edit:{draft_id}"},
             {"text": "❌ Cancel", "callback_data": f"fm:cancel:{draft_id}"}]]


def _show_draft(draft: dict, client, chat_id) -> None:
    client.send_photo(chat_id, draft["screenshot"], f"This is how the form of {draft['company']} would look (not sent)")
    client.send_message(chat_id, forms.summary(draft), _form_keyboard(draft["id"]))


def _prepare_form(url: str, client, chat_id) -> None:
    if not forms.CV_PATH.exists():
        client.send_message(chat_id, "⚠️ I don't have your CV yet: send it to me as a PDF and try again.")
        return
    if not forms.contact()["email"]:
        client.send_message(chat_id, "⚠️ Your contact details are missing in config/profile.yaml (contact section).")
        return
    try:
        _show_draft(forms.prepare(url), client, chat_id)
    except Exception as e:  # noqa: BLE001 - a website can fail in a thousand ways
        client.send_message(chat_id, f"I could not prepare the form: {html.escape(str(e).splitlines()[0][:200])}")


def _refill_form(draft_id: str, message: str, client, chat_id) -> None:
    forms.EDITING.unlink(missing_ok=True)
    try:
        _show_draft(forms.refill(draft_id, message), client, chat_id)
    except Exception as e:  # noqa: BLE001
        client.send_message(chat_id, f"I could not update the form: {html.escape(str(e).splitlines()[0][:200])}")


def _submit_form(draft_id: str, client, chat_id, connect) -> None:
    try:
        draft = forms.load(draft_id)
        result = forms.submit(draft_id)
    except Exception as e:  # noqa: BLE001
        client.send_message(chat_id, f"I could not send it: {html.escape(str(e).splitlines()[0][:200])}")
        return
    if result["screenshot"]:
        client.send_photo(chat_id, result["screenshot"], "After pressing send")
    if not result["ok"]:
        client.send_message(chat_id, f"⚠️ {html.escape(result['reason'])}. Open it yourself: {html.escape(draft['url'])}")
        return
    from job_radar.normalize import build_job
    job = build_job(title=f"Spontaneous application — {draft['company']}", company=draft["company"], location="",
                    description=draft["message"], source=manual.SOURCE, source_id=draft["url"], url=draft["url"],
                    complete=False)
    conn = connect(wait=DB_WAIT)
    try:
        store.save(conn, [job], manual.SOURCE)
        saved = conn.execute("SELECT id_hash, n FROM jobs WHERE url = ?", [job.url]).fetchone()
        tracker.set_status(conn, saved[0], "postulada", "form sent from the bot")
    finally:
        conn.close()
    client.send_message(chat_id, f"✅ Sent to {html.escape(draft['company'])}. Saved as <b>#{saved[1]}</b>, applied "
                                 "(/applied, /followup).")


def start_search(client, chat_id) -> None:
    """/update: starts the ingest in the background (takes minutes) and tells you when it ends. The bot keeps answering."""
    subprocess.Popen([sys.executable, "-m", "job_radar", "ingest", "--notify", "--alerts"], cwd=ROOT,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    client.send_message(chat_id, "🔎 Looking for offers in every source… I'll tell you when it is done (a few minutes).")


def _is_status(word: str) -> bool:
    try:
        return bool(tracker.normalize(word.lower()))
    except ValueError:
        return False


def _bulk_status(lines: list[str], client, chat_id, connect=store.connect) -> None:
    """Several "number status" lines: changes each one and answers with the summary (without going through n8n)."""
    out = []
    conn = connect(wait=DB_WAIT)
    try:
        for line in lines:
            n, status = STATUS_LINE.fullmatch(line).groups()
            job = tracker.find(conn, int(n))
            if job is None:
                out.append(f"❌ #{n}: does not exist")
                continue
            status = tracker.normalize(status.lower())
            tracker.set_status(conn, job["id_hash"], status)
            out.append(f"{tracker.ICON[status]} #{n} → {tracker.LABELS[status]} · {_link(job)}")
    finally:
        conn.close()
    client.send_message(chat_id, "\n".join(out))


def store_manual(conn, text: str) -> tuple[dict, str, bool]:
    """Saves the offer in the message (link and, if present, its description). (offer, notice, already existed).
    The n8n API uses it too."""
    job = manual.parse(text)
    if job is None:
        raise ValueError("the offer link is missing")
    existing = conn.execute("SELECT complete FROM jobs WHERE url = ?", [job.url]).fetchone()
    # Always saved: if it existed without a description and you pasted the text, the upsert completes it
    store.save(conn, [job], manual.SOURCE)
    if existing and job.location:       # the ad as it is today: LinkedIn lets companies change the title and the place
        conn.execute("""UPDATE jobs SET title = $title, location = $location,
                               description = CASE WHEN $complete THEN $description ELSE description END,
                               work_mode = CASE WHEN $mode = 'unknown' THEN work_mode ELSE $mode END,
                               schedule = CASE WHEN $schedule = 'unknown' THEN schedule ELSE $schedule END
                        WHERE url = $url""",
                     {"title": job.title, "location": job.location, "complete": job.complete, "url": job.url,
                      "description": job.description, "mode": job.work_mode, "schedule": job.schedule})
    radar.refresh(conn)
    if not existing:
        prefix = "📎 Saved"
    elif job.location:
        prefix = f"📎 Updated ({html.escape(job.location)})"
    elif job.complete and not existing[0]:
        prefix = "📎 Completed with your description"
    else:
        prefix = "I already had it"
    saved = tracker.find(conn, conn.execute("SELECT n FROM jobs WHERE url = ?", [job.url]).fetchone()[0])
    conn.execute("INSERT OR IGNORE INTO digest_items VALUES (?, ?, NULL)", [saved["id_hash"], datetime.now(timezone.utc)])
    return saved, prefix, bool(existing)


def save_manual(text: str, client, chat_id, connect=store.connect) -> None:
    """Saves an offer sent to the bot. It stays in /all with its buttons and is not repeated in the digest."""
    conn = connect(wait=DB_WAIT)
    try:
        saved, prefix, existing = store_manual(conn, text)
    finally:
        conn.close()
    reply = f"{prefix}: <b>#{saved['n']}</b> {_link(saved)}" + (f" · {html.escape(saved['company'])}"
                                                               if saved["company"] else "")
    if not existing:
        details = "with description" if saved["complete"] else "no description (paste the text below the link)"
        reply += f"\nFamily: {saved.get('role') or '—'} · {details}"
    client.send_message(chat_id, reply + "\nYou will find it in /all.",
                        [digest.status_row(saved["n"], saved["id_hash"], saved["status"])])


def radar_text(conn, role: str | None) -> str:
    radar.refresh(conn)
    rows = radar.report(conn, days=30, top=10, role=role)
    if not rows:
        return (f"There is no family “{html.escape(role or '')}”. Try: "
                + ", ".join(r.key for r in load_roles()))
    lines = ["📊 <b>Skills radar</b> · last 30 days"]
    for r in rows:
        warn = "" if r["reliable"] else " ⚠️ not reliable"
        lines.append(f"\n<b>{html.escape(r['label'])}</b> — {r['jobs']} offers · {r['described']} with description{warn}")
        lines += [f"  {html.escape(s['skill'])} {s['pct']:.0%} ({s['count']})" for s in r["skills"]]
    return "\n".join(lines)[:digest.MAX_CHARS]


# ---------------------------------------------------------------- buttons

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
        client.answer_callback(query["id"], "Invalid button")
        return
    conn = connect(wait=DB_WAIT)
    try:
        job = tracker.set_status(conn, id_hash, status)
    finally:
        conn.close()
    if job is None:
        client.answer_callback(query["id"], "That offer is no longer in the database")
        return
    toast = TOAST.get(status, f"{tracker.ICON[status]} {tracker.LABELS[status]}")
    client.answer_callback(query["id"], f"{toast}: #{job['n']} {job['title']}"[:180])   # Telegram: 200 max.
    keyboard = _new_keyboard(message.get("reply_markup", {}).get("inline_keyboard", []), id_hash, status, job["n"])
    client.edit_keyboard(chat_id, message["message_id"], keyboard)


def _on_form_button(query: dict, rest: str, client, chat_id, connect) -> None:
    action, _, draft_id = rest.partition(":")
    message_id = (query.get("message") or {}).get("message_id")
    if action == "send":
        client.answer_callback(query["id"], "Sending…")
        client.edit_keyboard(chat_id, message_id, [])            # no double submission when pressed twice
        client.send_message(chat_id, "📨 Sending the form…")
        return _background(_submit_form, draft_id, client, chat_id, connect)
    if action == "edit":
        forms.EDITING.parent.mkdir(parents=True, exist_ok=True)
        forms.EDITING.write_text(draft_id)
        client.answer_callback(query["id"])
        client.send_message(chat_id, "✏️ Send me the whole new message (plain text, no /). I will redo the screenshot.")
        return
    if action == "cancel":
        forms.EDITING.unlink(missing_ok=True)
        client.answer_callback(query["id"], "Cancelled")
        client.edit_keyboard(chat_id, message_id, [])
        client.send_message(chat_id, "❌ Cancelled: nothing was sent.")
        return
    client.answer_callback(query["id"], "Invalid button")


def _on_page(query: dict, rest: str, client, chat_id, connect) -> None:
    """◀️ ▶️ of /all, /applied, /pending and the searches: rewrites the same message with the other page."""
    name, _, page = rest.partition(":")
    page, _, q = page.partition(":")                # pg:vac:2:hp → the search goes after the page (/pending: when it was opened)
    renderers = {"todas": digest.render_sent, "postuladas": render_applied,
                 "pend": lambda conn, p: digest.render_pending(conn, p, int(q) if q.isdigit() else None),
                 "vac": lambda conn, p: render_search(conn, q, p) or ("I found no jobs.", [])}
    if name not in renderers or not page.isdigit():
        client.answer_callback(query["id"], "Invalid button")
        return
    conn = connect(wait=DB_WAIT)
    try:
        text, keyboard = renderers[name](conn, int(page))
    finally:
        conn.close()
    client.answer_callback(query["id"])
    client.edit_message(chat_id, query["message"]["message_id"], text, keyboard)


def _new_keyboard(keyboard: list, id_hash: str, status: str, n: int) -> list:
    """Replaces that offer's row: after ✅/❌ there is one key to undo; after undoing, both come back."""
    return [digest.status_row(n, id_hash, status)
            if any(b.get("callback_data", "").endswith(f":{id_hash}") for b in row) else row
            for row in keyboard]


def run(client, chat_id) -> None:
    """Long polling loop. An error in one update is logged and does not bring the bot down."""
    client.set_commands(COMMANDS, chat_id)
    print("Bot running (long polling). Ctrl+C to stop.", flush=True)
    offset, backoff, failures = None, 5, 0
    while True:
        try:
            updates = client.get_updates(offset)
            backoff, failures = 5, 0
        except TelegramError as e:
            failures += 1
            if failures % 3 == 0 and hasattr(client, "reset"):   # 3 failures in a row: new connection
                client.reset()
                print("🔄 Telegram connection renewed", flush=True)
            print(f"⚠️ {e}; retrying in {backoff} s", flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            chat = (update.get("message") or update.get("callback_query", {}).get("message") or {}).get("chat", {})
            if str(chat.get("id")) != str(chat_id):
                print(f"Ignored: message from another chat ({chat.get('id')})", flush=True)
            started = time.monotonic()
            try:
                handle_update(update, client, chat_id)
                what = ((update.get("message") or {}).get("text") or "").split(" ")[0][:30] \
                    or ("button " + (update.get("callback_query", {}).get("data") or "").split(":")[0])
                print(f"✓ {what} handled in {time.monotonic() - started:.1f} s", flush=True)
            except Exception as e:   # noqa: BLE001 — the bot stays alive; the error is in journalctl
                print(f"⚠️ update {update['update_id']}: {type(e).__name__}: {e}", flush=True)
