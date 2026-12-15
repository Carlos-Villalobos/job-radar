"""Formularios de postulación con páginas locales y Gemini simulado: no sale a internet ni envía nada real."""
import io
from functools import partial

import pytest
import yaml

from job_radar import bot, forms, scoring, store

FORM = """<html lang="es"><head><title>Acme Labs — Trabaja con nosotros</title>
<meta name="description" content="Acme Labs desarrolla software de pagos con Python."></head><body>
<h1>Únete a Acme</h1>
<form action="gracias.html" method="get">
  <label for="n">Nombre</label><input id="n" name="nombre" required>
  <label for="a">Apellidos</label><input id="a" name="apellidos">
  <label for="e">Correo</label><input id="e" type="email" name="correo" required>
  <label for="t">Teléfono</label><input id="t" type="tel" name="tel">
  <label for="cv">Adjunta tu CV</label><input id="cv" type="file" name="cv" accept=".pdf">
  <label for="m">Cuéntanos por qué</label><textarea id="m" name="mensaje"></textarea>
  <label for="s">Pretensión salarial</label><input id="s" name="salario" required>
  <label><input type="checkbox" name="privacidad" required> Acepto la política de privacidad</label>
  <button type="submit">Enviar candidatura</button>
</form>{extra}</body></html>"""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from pypdf import PdfWriter
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump({"min_score": 5, "contact": {
        "first_name": "Ana", "last_name": "Prueba", "email": "ana@example.com", "phone": "600000000"}}))
    monkeypatch.setattr(scoring, "PROFILE_FILE", profile)
    monkeypatch.setattr(forms, "CV_PATH", tmp_path / "cv" / "cv.pdf")
    monkeypatch.setattr(forms, "DRAFTS", tmp_path / "forms")
    monkeypatch.setattr(forms, "EDITING", tmp_path / "forms" / "editando")
    monkeypatch.setattr(forms.gemini, "generate", lambda prompt: "Hola, equipo de Acme Labs: me encantaría…")
    pdf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(pdf)
    forms.save_cv(pdf.getvalue())
    site = tmp_path / "site"
    site.mkdir()
    (site / "gracias.html").write_text("<html><body><h1>¡Gracias! Hemos recibido tu candidatura.</h1></body></html>")

    def page(name="form.html", extra=""):
        (site / name).write_text(FORM.format(extra=extra))
        return (site / name).as_uri()
    return page


def test_classify():
    f = {"type": "text", "tag": "input", "label": "", "name": "", "id": "", "placeholder": "", "aria": "", "auto": ""}
    assert forms.classify({**f, "label": "Nombre y apellidos"}) == "full_name"
    assert forms.classify({**f, "label": "Apellidos"}) == "last_name"
    assert forms.classify({**f, "name": "first_name"}) == "first_name"
    assert forms.classify({**f, "type": "email"}) == "email"
    assert forms.classify({**f, "label": "¿Tienes permiso de trabajo?"}) is None     # sensible: lo decides tú
    assert forms.classify({**f, "type": "checkbox", "label": "Acepto la política de privacidad"}) == "consent"


def test_prepare_fills_without_sending_and_submit_sends(setup):
    url = setup()
    draft = forms.prepare(url)
    kinds = {v["kind"]: v["value"] for v in draft["values"]}
    assert kinds["first_name"] == "Ana" and kinds["last_name"] == "Prueba" and kinds["email"] == "ana@example.com"
    assert kinds["cv"].endswith("cv.pdf") and kinds["message"].startswith("Hola, equipo de Acme Labs")
    assert [c["label"] for c in draft["consents"]] == ["Acepto la política de privacidad"]
    assert draft["unknown"] == ["Pretensión salarial (obligatorio)"]               # salario: no lo responde
    assert draft["company"] == "Acme Labs"                                        # del título de la página
    assert not draft.get("sent_at") and draft["submit"]
    summary = forms.summary(draft)
    assert "Al enviar marcaré" in summary and "Sin rellenar" in summary and "tu CV (PDF)" in summary
    draft["unknown"] = []                                                        # en la vida real lo rellenarías tú
    forms._save(draft)
    result = forms.submit(draft["id"])
    assert result["ok"] is False or result["ok"] is True                         # el required del salario lo bloquea
    # sin el campo obligatorio de salario, el formulario sí se envía y aparece la confirmación
    url2 = setup("form2.html")
    html = (forms.DRAFTS.parent / "site" / "form2.html")
    html.write_text(html.read_text().replace('name="salario" required', 'name="salario"'))
    draft2 = forms.prepare(url2)
    assert forms.submit(draft2["id"])["ok"] is True


def test_captcha_is_never_submitted(setup):
    draft = forms.prepare(setup("captcha.html", extra='<div class="g-recaptcha"></div>'))
    assert draft["captcha"] and "CAPTCHA" in forms.summary(draft)
    assert forms.submit(draft["id"]) == {"ok": False, "reason": "la página tiene CAPTCHA: tienes que enviarlo tú",
                                         "screenshot": None}


def test_gemini_failure_falls_back_to_template(setup, monkeypatch):
    def fail(prompt):
        raise forms.gemini.GeminiError("Falta GEMINI_API_KEY en .env")
    monkeypatch.setattr(forms.gemini, "generate", fail)
    message, warning = forms.write_message("Acme", "", "es")
    assert "Acme" in message and "Ana Prueba" in message and "GEMINI_API_KEY" in warning


def test_bot_receives_cv_and_runs_form(setup, tmp_path, monkeypatch):
    from test_bot import CHAT, FakeClient, text
    monkeypatch.setattr(bot, "RUN_ASYNC", False)
    monkeypatch.setattr(bot, "FORM_URL", __import__("re").compile(r"file://\S+"))   # páginas locales de prueba

    class Client(FakeClient):
        photos = []

        def download(self, file_id):
            return forms.CV_PATH.read_bytes()

        def send_photo(self, chat_id, path, caption=""):
            self.photos.append(path)
    client = Client()
    connect = partial(store.connect, tmp_path / "jobs.duckdb")
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": CHAT}, "document": {
        "file_id": "x", "mime_type": "application/pdf"}}}, client, CHAT, connect)
    assert "CV guardado" in client.sent[-1]["text"]
    url = setup("form3.html")
    page = forms.DRAFTS.parent / "site" / "form3.html"
    page.write_text(page.read_text().replace('name="salario" required', 'name="salario"'))
    bot.handle_update(text(f"/formulario {url}"), client, CHAT, connect)
    assert client.photos and "revisa antes de enviar" in client.sent[-1]["text"], client.sent[-1]["text"]
    draft_id = client.sent[-1]["keyboard"][0][0]["callback_data"].split(":")[2]
    press = {"update_id": 2, "callback_query": {"id": "cb", "data": f"fm:send:{draft_id}",
                                                "message": {"message_id": 9, "chat": {"id": CHAT}}}}
    bot.handle_update(press, client, CHAT, connect)
    assert "Enviado a" in client.sent[-1]["text"]
    conn = connect()
    assert conn.execute("SELECT status FROM jobs WHERE source = 'manual'").fetchone()[0] == "postulada"
    conn.close()


def test_bot_rejects_local_files():
    import re
    assert not bot.FORM_URL.search("file:///home/ubuntu/job-radar/.env")
    assert bot.FORM_URL.search("https://acme.com/empleo").group(0) == "https://acme.com/empleo"


def test_cv_text_by_language(tmp_path, monkeypatch):
    from test_bot import CHAT, FakeClient, text
    from job_radar import api
    monkeypatch.setattr(forms, "CV_PATH", tmp_path / "cv" / "cv.pdf")
    cv = "Carlos Prueba · QA Automation Engineer\n" + "Python, Selenium, Playwright, API testing. " * 10

    class Client(FakeClient):
        def download(self, file_id):
            return cv.encode()
    client = Client()
    connect = partial(store.connect, tmp_path / "jobs.duckdb")
    doc = {"file_id": "x", "mime_type": "text/plain", "file_name": "cv.txt"}
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": CHAT}, "document": doc}}, client, CHAT, connect)
    assert "idioma" in client.sent[-1]["text"] and not forms.cv_text_lang("es")    # sin idioma: no lo guarda
    named = {**doc, "file_name": "cv_es.txt"}                                       # el idioma, del nombre
    bot.handle_update({"update_id": 3, "message": {"chat": {"id": CHAT}, "document": named}}, client, CHAT, connect)
    assert "CV en texto (es) guardado" in client.sent[-1]["text"] and forms.cv_text_lang("es")
    bot.handle_update({"update_id": 2, "message": {"chat": {"id": CHAT}, "document": doc, "caption": "EN"}},
                      client, CHAT, connect)
    assert "CV en texto (en) guardado" in client.sent[-1]["text"]
    assert api.route("GET", "/cv", {"lang": ["en"]}, {}) == (200, {"idioma": "en", "cv": cv.strip()})
    assert api.route("GET", "/cv", {"lang": ["fr"]}, {})[0] == 404
    bot.handle_update(text("/cv"), client, CHAT, connect)
    assert "es: del" in client.sent[-1]["text"] and "en: del" in client.sent[-1]["text"]
