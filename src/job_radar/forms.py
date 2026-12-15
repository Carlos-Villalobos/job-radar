"""Postular en formularios de "contacto" / "trabaja con nosotros" de empresas sin portal de empleo.

  /formulario URL  →  abre la página, localiza el formulario y sus campos, redacta con Gemini un mensaje
                      personalizado para esa empresa (solo con lo que dice tu CV), rellena nombre, correo,
                      teléfono, adjunta tu CV y te manda una CAPTURA del formulario relleno.
  ✅ Enviar        →  SOLO entonces vuelve a rellenarlo y pulsa enviar. Nunca envía sin tu aprobación.

No resuelve CAPTCHAs ni responde preguntas sensibles (visado, salario…): te las deja a ti. Las casillas de
privacidad/consentimiento se marcan solo al enviar, y te avisa de cuáles son antes.
"""
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from job_radar import gemini, scoring
from job_radar.config import DATA_DIR

CV_PATH = DATA_DIR / "cv" / "cv.pdf"
DRAFTS = DATA_DIR / "forms"
EDITING = DRAFTS / "editando"         # id del borrador cuyo mensaje estás cambiando

# Qué es cada campo, por su etiqueta / name / id / placeholder / autocomplete (el primero que coincide gana)
KINDS = [
    ("full_name", r"full.?name|nombre (y apellidos|completo)|name and surname|your name|tu nombre|nombre y apellido"),
    ("last_name", r"last.?name|surname|apellido|family.?name"),
    ("first_name", r"first.?name|given.?name|\bnombre\b|^name$|\bname\b"),
    ("email", r"e-?mail|correo"),
    ("phone", r"phone|tel[eé]fono|m[oó]vil|mobile|\btel\b"),
    ("linkedin", r"linkedin"),
    ("subject", r"subject|asunto"),
    ("message", r"message|mensaje|comment|comentario|carta|cover|motivaci|presentaci|cu[eé]ntanos"),
]
SENSITIVE = re.compile(r"salar|sueldo|visa|permiso de trabajo|work permit|nacionalidad|nationality|edad|age\b|"
                       r"g[eé]nero|gender|discapacidad|disability|dni|nie|pasaporte|passport|incorporaci", re.I)
CONSENT = re.compile(r"privacidad|privacy|acepto|accept|consent|t[eé]rminos|terms|rgpd|gdpr|protecci[oó]n de datos", re.I)
CAPTCHA = re.compile(r"recaptcha|hcaptcha|turnstile|challenges\.cloudflare|captcha", re.I)
SUCCESS = re.compile(r"gracias|thank|recibid|received|enviad|\bsent\b|success|[eé]xito|hemos recibido", re.I)
SUBMIT = re.compile(r"enviar|send|submit|postular|apply|inscrib|solicitar", re.I)

COLLECT = """() => {
  const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const labelOf = el => {
    let t = el.labels && el.labels.length ? [...el.labels].map(l => l.innerText).join(' ') : '';
    if (!t && el.closest('label')) t = el.closest('label').innerText;
    return (t || '').trim().slice(0, 120);
  };
  const forms = [...document.querySelectorAll('form')].filter(visible);
  const scope = forms.sort((a, b) => b.querySelectorAll('input,textarea,select').length -
                                     a.querySelectorAll('input,textarea,select').length)[0] || document.body;
  const out = [];
  scope.querySelectorAll('input, textarea, select').forEach((el, i) => {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset'].includes(type)) return;
    if (type !== 'file' && !visible(el)) return;
    el.setAttribute('data-jr-field', String(i));
    out.push({sel: `[data-jr-field="${i}"]`, tag: el.tagName.toLowerCase(), type, name: el.name || '',
              id: el.id || '', placeholder: el.placeholder || '', aria: el.getAttribute('aria-label') || '',
              auto: el.getAttribute('autocomplete') || '', label: labelOf(el), required: el.required,
              accept: el.getAttribute('accept') || ''});
  });
  const btns = [...scope.querySelectorAll('button, input[type=submit]')].filter(visible);
  btns.forEach((b, i) => b.setAttribute('data-jr-submit', String(i)));
  return {fields: out, buttons: btns.map((b, i) => ({sel: `[data-jr-submit="${i}"]`,
          text: (b.innerText || b.value || '').trim().slice(0, 40), type: (b.type || '').toLowerCase()})),
          lang: document.documentElement.lang || '', title: document.title,
          site: (document.querySelector('meta[property="og:site_name"]') || {}).content || '',
          description: (document.querySelector('meta[name="description"]') || {}).content || ''};
}"""


# ---------------------------------------------------------------- CV

def save_cv(data: bytes) -> dict:
    """Guarda (o reemplaza) tu CV. Devuelve páginas y un trozo del texto para confirmarlo."""
    if not data.startswith(b"%PDF"):
        raise ValueError("no es un PDF")
    CV_PATH.parent.mkdir(parents=True, exist_ok=True)
    CV_PATH.write_bytes(data)
    CV_PATH.chmod(0o600)
    text = cv_text()
    from pypdf import PdfReader
    return {"pages": len(PdfReader(CV_PATH).pages), "chars": len(text), "start": " ".join(text.split()[:12])}


def cv_text() -> str:
    if not CV_PATH.exists():
        return ""
    from pypdf import PdfReader
    return "\n".join(page.extract_text() or "" for page in PdfReader(CV_PATH).pages).strip()


CV_LANGS = ("es", "en")


def cv_text_path(lang: str) -> Path:
    return CV_PATH.parent / f"cv_{lang}.txt"


def save_cv_text(data: bytes, lang: str) -> dict:
    """Tu CV en texto (lo que lee el agente para adaptarlo a una oferta), uno por idioma."""
    if lang not in CV_LANGS:
        raise ValueError("no sé el idioma: llámalo cv_es.txt / cv_en.txt o pon «es» o «en» en el pie")
    try:
        text = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError("no es texto UTF-8")
    if len(text) < 200:
        raise ValueError("tiene muy poco texto")
    path = cv_text_path(lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)
    return {"chars": len(text), "start": " ".join(text.split()[:12])}


def cv_text_lang(lang: str) -> str:
    path = cv_text_path(lang) if lang in CV_LANGS else None
    return path.read_text().strip() if path and path.exists() else ""


# ---------------------------------------------------------------- campos

def classify(field: dict) -> str | None:
    """Tipo de campo (full_name, email, cv…) o None si no se sabe qué poner."""
    t = field["type"]
    if t == "file":
        return "cv"
    if t == "checkbox":
        return "consent" if CONSENT.search(field["label"] + " " + field["name"]) else None
    if t in ("radio", "select"):
        return None
    if t == "email":
        return "email"
    if t == "tel":
        return "phone"
    text = " ".join(field[k] for k in ("label", "name", "id", "placeholder", "aria", "auto")).lower()
    if SENSITIVE.search(text):
        return None
    if field["tag"] == "textarea":
        return "message"
    for kind, pattern in KINDS:
        if re.search(pattern, text, re.I):
            return kind
    return None


def contact() -> dict:
    data = (scoring.load_profile() or {}).get("contact") or {}
    first, last = data.get("first_name", ""), data.get("last_name", "")
    return {"first_name": first, "last_name": last, "full_name": f"{first} {last}".strip(),
            "email": data.get("email", ""), "phone": data.get("phone", ""), "linkedin": data.get("linkedin", "")}


def plan(info: dict, message: str, company: str) -> dict:
    """Qué va en cada campo. Lo que no se sabe rellenar se lista para que lo hagas tú."""
    me = contact()
    values, consents, unknown = [], [], []
    for field in info["fields"]:
        kind = classify(field)
        label = field["label"] or field["placeholder"] or field["name"] or field["type"]
        if kind == "consent":
            consents.append({"sel": field["sel"], "label": label})
        elif kind == "cv":
            values.append({"sel": field["sel"], "kind": "cv", "label": label, "value": str(CV_PATH)})
        elif kind == "message":
            values.append({"sel": field["sel"], "kind": "message", "label": label, "value": message})
        elif kind == "subject":
            values.append({"sel": field["sel"], "kind": "subject", "label": label,
                           "value": f"Candidatura espontánea — {me['full_name']}"})
        elif kind and me.get(kind):
            values.append({"sel": field["sel"], "kind": kind, "label": label, "value": me[kind]})
        elif field["required"] or kind:
            unknown.append(label + (" (obligatorio)" if field["required"] else ""))
    buttons = info["buttons"]
    submit = next((b for b in buttons if b["type"] == "submit"), None) or \
        next((b for b in buttons if SUBMIT.search(b["text"])), None)
    return {"values": values, "consents": consents, "unknown": unknown, "submit": submit and submit["sel"]}


# ---------------------------------------------------------------- mensaje

def write_message(company: str, about: str, lang: str) -> tuple[str, str | None]:
    """(mensaje, aviso). Si Gemini falla, una plantilla sobria y el motivo."""
    me, cv = contact(), cv_text()
    language = "inglés" if lang.lower().startswith("en") else "español"
    prompt = f"""Redacta en {language} el mensaje de una candidatura espontánea para el formulario de contacto de
la empresa «{company}». Reglas estrictas:
- Usa SOLO hechos que aparecen en el CV de abajo. No inventes experiencia, cifras, títulos ni tecnologías.
- Conecta 1 o 2 cosas concretas de lo que hace la empresa (texto de su web, abajo) con la experiencia del CV.
- Entre 110 y 170 palabras, tono profesional y cercano, sin listas, sin asunto, sin marcadores [como este].
- Indica que adjunta su CV y que le encantaría conversar. Firma con: {me['full_name'] or 'el nombre del CV'}.
- No menciones visado, permisos, salario ni disponibilidad horaria.

TEXTO DE LA WEB DE LA EMPRESA:
{about[:3500]}

CV:
{cv[:6000]}"""
    try:
        return gemini.generate(prompt), None
    except gemini.GeminiError as e:
        template = (f"Hola, equipo de {company}:\n\nMe gustaría presentar mi candidatura espontánea. "
                    "Adjunto mi CV, donde encontraréis mi experiencia en QA y automatización de pruebas con Python, "
                    "SQL y CI/CD. Me encantaría conversar sobre cómo puedo aportar a vuestro equipo.\n\n"
                    f"Un saludo,\n{me['full_name']}")
        return template, f"Mensaje genérico: {e}"


# ---------------------------------------------------------------- navegador

def _browser(p):
    browser = p.chromium.launch(headless=True)
    return browser, browser.new_page(locale="es-ES", viewport={"width": 1280, "height": 1600})


def _open(page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded", timeout=45_000)
    try:
        page.wait_for_load_state("networkidle", timeout=10_000)
    except Exception:  # noqa: BLE001 - hay webs que nunca quedan "quietas"
        pass
    info = page.evaluate(COLLECT)
    info["captcha"] = bool(CAPTCHA.search(page.content()))
    info["text"] = page.inner_text("body")[:6000]
    return info


def _fill(page, draft: dict) -> None:
    for v in draft["values"]:
        if v["kind"] == "cv":
            if Path(v["value"]).exists():
                page.set_input_files(v["sel"], v["value"])
        else:
            page.fill(v["sel"], v["value"])


def _company(url: str, info: dict) -> str:
    if info.get("site"):
        return info["site"].strip()
    head = re.split(r"\s[|—–-]\s", info.get("title") or "")[0].strip()   # "Acme Labs — Trabaja con nosotros"
    if 2 <= len(head) <= 40:
        return head
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    return host.split(".")[0].replace("-", " ").title() or "la empresa"


def prepare(url: str) -> dict:
    """Abre el formulario, redacta el mensaje, lo rellena SIN enviar y guarda el borrador con su captura."""
    from playwright.sync_api import sync_playwright
    draft_id = secrets.token_hex(4)
    DRAFTS.mkdir(parents=True, exist_ok=True)
    shot = DRAFTS / f"{draft_id}.png"
    with sync_playwright() as p:
        browser, page = _browser(p)
        try:
            info = _open(page, url)
            if not info["fields"]:
                raise ValueError("no encontré ningún formulario en esa página")
            company = _company(url, info)
            about = "\n".join(x for x in (info["title"], info["description"], info["text"]) if x)
            message, warning = write_message(company, about, info["lang"])
            draft = {"id": draft_id, "url": url, "company": company, "message": message, "warning": warning,
                     "captcha": info["captcha"], "created": datetime.now(timezone.utc).isoformat(),
                     **plan(info, message, company)}
            _fill(page, draft)
            page.screenshot(path=str(shot), full_page=True)
        finally:
            browser.close()
    draft["screenshot"] = str(shot)
    _save(draft)
    return draft


def refill(draft_id: str, message: str) -> dict:
    """Cambia el mensaje y rehace la captura (sigue sin enviar)."""
    from playwright.sync_api import sync_playwright
    draft = load(draft_id)
    draft["message"] = message
    for v in draft["values"]:
        if v["kind"] == "message":
            v["value"] = message
    with sync_playwright() as p:
        browser, page = _browser(p)
        try:
            _open(page, draft["url"])
            _fill(page, draft)
            page.screenshot(path=draft["screenshot"], full_page=True)
        finally:
            browser.close()
    _save(draft)
    return draft


def submit(draft_id: str) -> dict:
    """Con tu ✅: rellena de nuevo, marca las casillas de consentimiento y pulsa enviar. Devuelve el resultado."""
    from playwright.sync_api import sync_playwright
    draft = load(draft_id)
    if draft["captcha"]:
        return {"ok": False, "reason": "la página tiene CAPTCHA: tienes que enviarlo tú", "screenshot": None}
    if not draft["submit"]:
        return {"ok": False, "reason": "no encontré el botón de enviar", "screenshot": None}
    shot = DRAFTS / f"{draft_id}-enviado.png"
    with sync_playwright() as p:
        browser, page = _browser(p)
        try:
            _open(page, draft["url"])
            _fill(page, draft)
            for c in draft["consents"]:
                page.check(c["sel"])
            before = page.url
            page.click(draft["submit"])
            try:
                page.wait_for_load_state("networkidle", timeout=15_000)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
            text = page.inner_text("body")
            page.screenshot(path=str(shot), full_page=True)
            ok = bool(SUCCESS.search(text)) or page.url != before
        finally:
            browser.close()
    draft["sent_at"] = datetime.now(timezone.utc).isoformat() if ok else None
    _save(draft)
    return {"ok": ok, "reason": None if ok else "no veo confirmación: revisa la captura", "screenshot": str(shot)}


def summary(draft: dict) -> str:
    """Resumen para Telegram (HTML) de lo que se enviará."""
    import html
    lines = [f"📝 <b>Formulario de {html.escape(draft['company'])}</b> — revisa antes de enviar"]
    for v in draft["values"]:
        if v["kind"] == "message":
            continue
        value = "tu CV (PDF)" if v["kind"] == "cv" else v["value"]
        lines.append(f"• {html.escape(v['label'][:40])}: {html.escape(value)}")
    if not any(v["kind"] == "cv" for v in draft["values"]):
        lines.append("• (el formulario no pide CV)")
    if draft["consents"]:
        lines.append("☑️ Al enviar marcaré: " + "; ".join(html.escape(c["label"][:60]) for c in draft["consents"]))
    if draft["unknown"]:
        lines.append("⚠️ Sin rellenar (tendrás que hacerlo tú): " + "; ".join(html.escape(u[:50]) for u in draft["unknown"]))
    if draft["captcha"]:
        lines.append("🤖 Tiene CAPTCHA: no puedo enviarlo yo, ábrelo y envíalo tú.")
    if draft.get("warning"):
        lines.append(f"ℹ️ {html.escape(draft['warning'])}")
    lines.append(f"\n<b>Mensaje:</b>\n{html.escape(draft['message'])}")
    return "\n".join(lines)[:4000]


def _save(draft: dict) -> None:
    DRAFTS.mkdir(parents=True, exist_ok=True)
    (DRAFTS / f"{draft['id']}.json").write_text(json.dumps(draft, ensure_ascii=False, indent=1))


def load(draft_id: str) -> dict:
    path = DRAFTS / f"{re.sub(r'[^0-9a-f]', '', draft_id)}.json"
    if not path.exists():
        raise ValueError("ese borrador ya no existe")
    return json.loads(path.read_text())
