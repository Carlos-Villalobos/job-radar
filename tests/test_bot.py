"""Lógica del bot con un cliente falso: sin red ni token."""
from functools import partial

import pytest

from job_radar import bot, digest, radar, store, tracker
from job_radar.normalize import build_job

CHAT = 42


class FakeClient:
    def __init__(self):
        self.sent, self.edits, self.answers, self.documents = [], [], [], []

    def send_message(self, chat_id, text, keyboard=None):
        self.sent.append({"chat_id": chat_id, "text": text, "keyboard": keyboard or []})
        return {"message_id": len(self.sent)}

    def edit_keyboard(self, chat_id, message_id, keyboard):
        self.edits.append(keyboard)

    def answer_callback(self, callback_id, text=""):
        self.answers.append(text)

    def send_document(self, chat_id, filename, data, caption=""):
        self.documents.append((filename, data))


def setup(tmp_path):
    path = tmp_path / "jobs.duckdb"
    conn = store.connect(path)
    store.save(conn, [build_job(title="QA Engineer", company="Acme", location="Madrid", description="Python",
                                source="greenhouse", source_id="1", url="https://example.com/1", complete=True)], "t")
    radar.build(conn)
    conn.close()
    return partial(store.connect, path), FakeClient()


def text(msg, chat=CHAT):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": msg}}


def test_ignores_other_chats(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/radar", chat=999), client, CHAT, connect)
    assert client.sent == []


def test_help_and_unknown(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/start"), client, CHAT, connect)
    bot.handle_update(text("/hola"), client, CHAT, connect)
    assert "/pendientes" in client.sent[0]["text"] and "/ayuda" in client.sent[1]["text"]


def test_radar_command(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/radar qa_sdet"), client, CHAT, connect)
    bot.handle_update(text("/radar nada"), client, CHAT, connect)
    assert "QA / SDET" in client.sent[0]["text"] and "python" in client.sent[0]["text"]
    assert "No existe" in client.sent[1]["text"]


def test_buttons_change_status_and_undo(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/hoy"), client, CHAT, connect)
    keyboard = client.sent[0]["keyboard"]
    data = keyboard[0][0]["callback_data"]                       # ✅ de la oferta 1
    id_hash = data.split(":")[2]

    def press(data, keyboard):
        bot.handle_update({"update_id": 2, "callback_query": {
            "id": "cb", "data": data, "message": {"message_id": 1, "chat": {"id": CHAT},
                                                   "reply_markup": {"inline_keyboard": keyboard}}}},
            client, CHAT, connect)

    press(data, keyboard)
    conn = connect()
    assert conn.execute("SELECT status FROM jobs WHERE id_hash = ?", [id_hash]).fetchone()[0] == "postulada"
    conn.close()
    after = client.edits[-1]
    assert after[0][0]["text"] == "✅ #1 postulada · deshacer" and "Postulada: #1 QA Engineer" in client.answers[-1]

    press(after[0][0]["callback_data"], after)                   # deshacer
    conn = connect()
    assert conn.execute("SELECT status FROM jobs WHERE id_hash = ?", [id_hash]).fetchone()[0] == "nueva"
    conn.close()
    assert client.edits[-1] == [digest.buttons(1, id_hash)]


def test_invalid_button(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update({"update_id": 3, "callback_query": {"id": "cb", "data": "st:borrar:abc",
                                                           "message": {"message_id": 1, "chat": {"id": CHAT}}}},
                      client, CHAT, connect)
    assert client.answers == ["Botón no válido"]


class PagingClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.edited_texts = []

    def edit_message(self, chat_id, message_id, text, keyboard=None):
        self.edited_texts.append((text, keyboard))


def test_todas_empty_then_lists_sent(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/todas"), client, CHAT, connect)
    assert "Aún no te he enviado" in client.sent[0]["text"]
    bot.handle_update(text("/hoy"), client, CHAT, connect)
    bot.handle_update(text("/todas"), client, CHAT, connect)
    assert "Todas las enviadas" in client.sent[-1]["text"] and "QA Engineer" in client.sent[-1]["text"]
    assert "🆕" in client.sent[-1]["text"]


def test_todas_pages_and_keeps_status(tmp_path):
    path = tmp_path / "jobs.duckdb"
    conn = store.connect(path)
    jobs = [build_job(title=f"QA Engineer {i}", company="Acme", location="Madrid", description="Python",
                      source="greenhouse", source_id=str(i), url=f"https://example.com/{i}", complete=True)
            for i in range(25)]
    store.save(conn, jobs, "t")
    radar.build(conn)
    cfg = {**digest.load_config(), "max_items": 25, "exclude_titles": []}
    digest.send_daily(conn, FakeClient(), CHAT, cfg=cfg)
    first = conn.execute("SELECT id_hash FROM digest_items ORDER BY id_hash LIMIT 1").fetchone()[0]
    tracker.set_status(conn, first, "descartada")                 # sigue saliendo en /todas, marcada
    conn.close()
    connect, client = partial(store.connect, path), PagingClient()

    bot.handle_update(text("/todas"), client, CHAT, connect)
    page1 = client.sent[-1]
    assert "página 1/3" in page1["text"] and page1["keyboard"][-1] == [
        {"text": "Siguiente ▶️", "callback_data": "pg:todas:2"}]
    bot.handle_update({"update_id": 9, "callback_query": {"id": "cb", "data": "pg:todas:3", "message": {
        "message_id": 5, "chat": {"id": CHAT}}}}, client, CHAT, connect)
    text3, keyboard3 = client.edited_texts[-1]
    assert "página 3/3" in text3 and text3.count("<b>#") == 5     # 5 ofertas en la última página
    assert keyboard3[-1] == [{"text": "◀️ Anterior", "callback_data": "pg:todas:2"}]
    all_text = "".join(digest.render_sent(connect(), p)[0] for p in (1, 2, 3))
    assert all_text.count("❌") == 1 and all_text.count("🆕") == 24


def test_manual_offer_from_link_and_text(tmp_path):
    connect, client = setup(tmp_path)
    msg = "QA Automation Engineer @ Startup X\nhttps://startupx.com/careers/qa-123\n" + "Playwright y Python. " * 15
    bot.handle_update(text(msg), client, CHAT, connect)
    reply = client.sent[-1]
    assert "Guardada" in reply["text"] and "Startup X" in reply["text"] and "qa_sdet" in reply["text"]
    conn = connect()
    row = conn.execute("SELECT title, company, source, complete FROM jobs WHERE url = ?",
                       ["https://startupx.com/careers/qa-123"]).fetchone()
    in_todas = conn.execute("SELECT count(*) FROM digest_items").fetchone()[0]
    conn.close()
    assert row == ("QA Automation Engineer", "Startup X", "manual", True) and in_todas == 1
    bot.handle_update(text(msg), client, CHAT, connect)                    # la misma otra vez
    assert "Ya la tenía" in client.sent[-1]["text"]


def test_manual_linkedin_link_is_not_fetched(tmp_path, monkeypatch):
    from job_radar.sources import manual
    monkeypatch.setattr(manual, "_fetch", lambda url: (_ for _ in ()).throw(AssertionError("no debe leer LinkedIn")))
    job = manual.parse("https://www.linkedin.com/jobs/view/4479513255/")
    assert job.title == "Oferta de linkedin.com 4479513255" and not job.complete
    assert manual.parse("sin enlace") is None


def test_old_aplicada_button_still_works(tmp_path):
    connect, client = setup(tmp_path)
    conn = connect()
    id_hash = conn.execute("SELECT id_hash FROM jobs").fetchone()[0]
    conn.close()
    bot.handle_update({"update_id": 5, "callback_query": {"id": "cb", "data": f"st:aplicada:{id_hash}", "message": {
        "message_id": 1, "chat": {"id": CHAT}, "reply_markup": {"inline_keyboard": []}}}}, client, CHAT, connect)
    assert "Postulada" in client.answers[-1]


def test_tracker_commands(tmp_path):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/postule 1 enviado por la web"), client, CHAT, connect)
    assert "#1 → <b>postulada</b>" in client.sent[-1]["text"] and "enviado por la web" in client.sent[-1]["text"]
    bot.handle_update(text("/nota #1 me escribió Ana de RRHH"), client, CHAT, connect)
    bot.handle_update(text("/ver 1"), client, CHAT, connect)
    detail = client.sent[-1]["text"]
    assert "postulada" in detail and "[postulada] enviado por la web" in detail and "Ana de RRHH" in detail
    assert "python" in detail                                    # skills de la oferta
    bot.handle_update(text("/estado"), client, CHAT, connect)
    assert "✅ postulada: 1" in client.sent[-1]["text"]
    bot.handle_update(text("/tracker"), client, CHAT, connect)
    filename, data = client.documents[-1]
    assert filename.endswith(".csv") and b"QA Engineer" in data and data.startswith(b"\xef\xbb\xbf")
    bot.handle_update(text("/entrevista 999"), client, CHAT, connect)
    assert "No existe la oferta #999" in client.sent[-1]["text"]
    bot.handle_update(text("/descartar"), client, CHAT, connect)
    assert "Falta el número" in client.sent[-1]["text"]


def test_follow_ups(tmp_path):
    from datetime import datetime, timedelta, timezone
    connect, client = setup(tmp_path)
    bot.handle_update(text("/seguimiento"), client, CHAT, connect)
    assert "Nada pendiente" in client.sent[-1]["text"]
    conn = connect()
    conn.execute("UPDATE jobs SET status = 'postulada', status_at = ?", [datetime.now(timezone.utc) - timedelta(days=9)])
    conn.close()
    bot.handle_update(text("/seguimiento"), client, CHAT, connect)
    assert "#1" in client.sent[-1]["text"] and "QA Engineer" in client.sent[-1]["text"]


def test_manual_text_completes_existing_offer(tmp_path):
    connect, client = setup(tmp_path)
    conn = connect()
    store.save(conn, [build_job(title="Data Analyst", company="Beta", location="Madrid", description="",
                                source="linkedin_email", source_id="9", url="https://www.linkedin.com/jobs/view/123456789",
                                complete=False)], "linkedin_email")
    conn.close()
    bot.handle_update(text("https://www.linkedin.com/jobs/view/123456789/\n" + "SQL, Python y Tableau. " * 12),
                      client, CHAT, connect)
    assert "Completada con tu descripción" in client.sent[-1]["text"]
    conn = connect()
    assert conn.execute("SELECT complete FROM jobs WHERE url LIKE '%123456789'").fetchone()[0] is True
    conn.close()


def test_buscar_starts_background_ingest(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bot.subprocess, "Popen", lambda cmd, **kw: calls.append(cmd))
    connect, client = setup(tmp_path)
    bot.handle_update(text("/actualizar"), client, CHAT, connect)   # /buscar sigue valiendo (alias)
    assert calls and calls[0][-3:] == ["ingest", "--notify", "--alerts"] and "Buscando" in client.sent[-1]["text"]


def test_search_by_name_and_similar(tmp_path):
    connect, client = setup(tmp_path)
    conn = connect()
    jobs = [build_job(title=t, company=c, location="Madrid", description="", source="linkedin_email",
                      source_id=str(i), url=f"https://example.com/s{i}", complete=False)
            for i, (t, c) in enumerate([("QA Automation Engineer", "Deloitte"), ("Automatización de pruebas QA", "MTP"),
                                        ("Data Engineer", "Deloitte"), ("Sales Manager", "Acme")])]
    store.save(conn, jobs, "linkedin_email")
    n_qa = conn.execute("SELECT n FROM jobs WHERE title = 'QA Automation Engineer'").fetchone()[0]
    conn.close()
    bot.handle_update(text("qa automatizacion"), client, CHAT, connect)           # texto libre, sin acentos
    found = client.sent[-1]["text"]
    assert "Automatización de pruebas QA" in found and "QA Automation Engineer" in found and "Sales" not in found
    assert found.index("Automatización de pruebas") < found.index("QA Automation Engineer")   # 2 palabras antes que 1
    bot.handle_update(text("/vacante deloitte"), client, CHAT, connect)
    assert "Data Engineer" in client.sent[-1]["text"] and "QA Automation Engineer" in client.sent[-1]["text"]
    bot.handle_update(text("/vacante cobol mainframe"), client, CHAT, connect)
    assert "No encontré" in client.sent[-1]["text"]
    bot.handle_update(text(f"/parecidas {n_qa}"), client, CHAT, connect)
    similar = client.sent[-1]["text"]
    assert "Parecidas a" in similar and "QA Engineer" in similar and "Data Engineer" not in similar


def test_postuladas_with_skills(tmp_path, profile):
    connect, client = setup(tmp_path)
    bot.handle_update(text("/postuladas"), client, CHAT, connect)
    assert "Aún no has marcado" in client.sent[-1]["text"]
    conn = connect()
    store.save(conn, [build_job(title="Python Developer", company="Beta", location="Madrid",
                                description="We use Python, Spark and SQL every day. " * 8, source="greenhouse",
                                source_id="2", url="https://example.com/2", complete=True),
                      build_job(title="QA Tester", company="Gamma", location="Madrid", description="",
                                source="linkedin_email", source_id="3", url="https://example.com/3", complete=False)], "t")
    radar.refresh(conn)
    conn.close()
    for n in (1, 2, 3):
        bot.handle_update(text(f"/postule {n}"), client, CHAT, connect)
    bot.handle_update(text("/entrevista 2"), client, CHAT, connect)
    bot.handle_update(text("/postuladas"), client, CHAT, connect)
    out = client.sent[-1]["text"]
    assert "Tus postulaciones</b> · 3" in out and "🗣 entrevista: 1" in out
    assert "✅ python, sql ❌ spark" in out                       # skills de la oferta frente a tu perfil
    assert "Más pedidas:" in out and "❌ spark 1/2" in out and "Te faltan y se repiten: spark" in out
    assert "Sin descripción" in out                              # la alerta de correo no tiene skills
    assert len(client.sent[-1]["keyboard"]) == 3


def test_run_renews_connection_after_three_failures(monkeypatch, capsys):
    from job_radar.telegram import TelegramError

    class Flaky(FakeClient):
        calls = resets = 0

        def set_commands(self, commands, chat_id=None):
            pass

        def reset(self):
            self.resets += 1

        def get_updates(self, offset=None):
            self.calls += 1
            if self.calls <= 3:
                raise TelegramError("getUpdates: ConnectionError")
            if self.calls == 4:
                return [{"update_id": 1, "message": {"chat": {"id": CHAT}, "text": "/ayuda"}}]
            raise KeyboardInterrupt
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    client = Flaky()
    try:
        bot.run(client, CHAT)
    except KeyboardInterrupt:
        pass
    out = capsys.readouterr().out
    assert client.resets == 1 and "Conexión con Telegram renovada" in out and "✓ /ayuda atendido" in out


def test_free_text_number_shows_offer(monkeypatch):
    calls = []
    monkeypatch.setattr(bot, "_ver", lambda conn, client, chat_id, arg, command: calls.append(arg))
    for text in ("970", "#970"):
        bot._vacante(None, None, 1, text, "/vacante")
    assert calls == ["970", "#970"]


def test_group_topic_only_answers_its_thread(tmp_path):
    connect, client = setup(tmp_path)
    client.thread_id = "8"
    other = text("/ayuda")
    other["message"]["message_thread_id"] = 6           # tema de otro bot
    bot.handle_update(other, client, CHAT, connect)
    assert client.sent == []
    ours = text("/ayuda")
    ours["message"]["message_thread_id"] = 8
    bot.handle_update(ours, client, CHAT, connect)
    assert len(client.sent) == 1


def test_telegram_sends_to_topic():
    from job_radar.telegram import Telegram
    sent = {}
    client = Telegram("token", "8")
    client.call = lambda method, params, http_timeout=30: sent.update(params)
    client.send_message(CHAT, "hola")
    assert sent["message_thread_id"] == "8"


def test_free_text_goes_to_n8n_and_falls_back(tmp_path, monkeypatch):
    connect, client = setup(tmp_path)
    monkeypatch.setattr(bot, "RUN_ASYNC", False)
    monkeypatch.setenv("N8N_CHAT_URL", "http://n8n.test/webhook/job")

    class Reply:
        def raise_for_status(self): pass
        def json(self): return {"output": "Hay 3 ofertas <nuevas>"}
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: Reply())
    bot.handle_update(text("qué hay de qa hoy"), client, CHAT, connect)
    assert client.sent[-1]["text"] == "Hay 3 ofertas &lt;nuevas&gt;"

    def down(*a, **k):
        raise bot.requests.ConnectionError()
    monkeypatch.setattr(bot.requests, "post", down)
    bot.handle_update(text("QA Engineer"), client, CHAT, connect)   # n8n caído: búsqueda por nombre de siempre
    assert "QA Engineer" in client.sent[-1]["text"]


def test_markdown_to_html():
    assert bot._markdown_to_html("* **#1** · [Enlace](https://x.com/a?b=1&c=2) <x>") == \
        '• <b>#1</b> · <a href="https://x.com/a?b=1&amp;c=2">Enlace</a> &lt;x&gt;'


def test_portal_link_goes_to_n8n_but_plain_link_is_saved(tmp_path, monkeypatch):
    connect, client = setup(tmp_path)
    monkeypatch.setattr(bot, "RUN_ASYNC", False)
    monkeypatch.setenv("N8N_CHAT_URL", "http://n8n.test/webhook/job")
    asked = []

    class Reply:
        def raise_for_status(self): pass
        def json(self): return {"output": "Añadida"}
    monkeypatch.setattr(bot.requests, "post", lambda url, json, **k: asked.append(json["text"]) or Reply())
    bot.handle_update(text("Agrega al yaml este link de EY https://careers.ey.com/ey/search/?location=ES"),
                      client, CHAT, connect)
    assert asked and client.sent[-1]["text"] == "Añadida"
    bot.handle_update(text("https://careers.acme.com/job/Madrid-QA/1"), client, CHAT, connect)
    assert len(asked) == 1 and "Guardada" in client.sent[-1]["text"]


def test_status_list_changes_each_line_without_n8n(tmp_path, monkeypatch):
    connect, client = setup(tmp_path)
    monkeypatch.setenv("N8N_CHAT_URL", "http://n8n.test/webhook/job")
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: pytest.fail("no debe ir a n8n"))
    bot.handle_update(text("1 aplicada\n#99 descartada"), client, CHAT, connect)
    reply = client.sent[-1]["text"]
    assert "#1 → postulada" in reply and "#99: no existe" in reply
    conn = connect()
    assert conn.execute("SELECT status FROM jobs WHERE n = 1").fetchone()[0] == "postulada"
    conn.close()


def test_number_with_other_words_is_not_a_status_list(tmp_path, monkeypatch):
    connect, client = setup(tmp_path)
    monkeypatch.setattr(bot, "RUN_ASYNC", False)
    monkeypatch.setenv("N8N_CHAT_URL", "http://n8n.test/webhook/job")
    asked = []

    class Reply:
        def raise_for_status(self): pass
        def json(self): return {"output": "ok"}
    monkeypatch.setattr(bot.requests, "post", lambda url, json, **k: asked.append(json["text"]) or Reply())
    bot.handle_update(text("5 ofertas"), client, CHAT, connect)
    assert asked == ["5 ofertas"]


def test_respuesta_del_agente_deja_pasar_el_html_del_digest():
    from job_radar import bot
    texto = '🟢 <b>8</b> #3 <b><a href="https://x/1">Data &amp; AI Intern</a></b>\n🏢 HP'
    assert bot._markdown_to_html(texto) == texto
    assert bot._markdown_to_html("<script>x</script> **hola**") == "&lt;script&gt;x&lt;/script&gt; <b>hola</b>"


def test_bare_command_word_skips_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("N8N_CHAT_URL", "http://n8n.invalid/webhook")
    monkeypatch.setattr(bot, "_ask_n8n", lambda *a: pytest.fail("«pendientes» no debe ir al agente"))
    connect, client = setup(tmp_path)
    bot.handle_update(text("Pendientes"), client, CHAT, connect)
    assert client.sent and "pendientes" in client.sent[-1]["text"].lower()


def test_search_pages(tmp_path):
    path = tmp_path / "jobs.duckdb"
    conn = store.connect(path)
    store.save(conn, [build_job(title=f"QA Engineer {i}", company="Acme", location="Madrid", description="",
                                source="greenhouse", source_id=f"p{i}", url=f"https://example.com/p{i}", complete=False)
                      for i in range(14)], "t")
    conn.close()
    connect, client = partial(store.connect, path), PagingClient()
    bot.handle_update(text("/vacante qa engineer"), client, CHAT, connect)
    first = client.sent[-1]
    assert "14 vacantes" in first["text"] and "página 1/2" in first["text"]
    assert first["keyboard"][-1] == [{"text": "Siguiente ▶️", "callback_data": "pg:vac:2:qa engineer"}]
    bot.handle_update({"update_id": 9, "callback_query": {"id": "cb", "data": "pg:vac:2:qa engineer", "message": {
        "message_id": 5, "chat": {"id": CHAT}}}}, client, CHAT, connect)
    text2, keyboard2 = client.edited_texts[-1]
    assert "página 2/2" in text2 and text2.count("<a href") == 4
    assert keyboard2[-1] == [{"text": "◀️ Anterior", "callback_data": "pg:vac:1:qa engineer"}]


def _press(data):
    return {"update_id": 5, "callback_query": {"id": "cb", "data": data,
                                                "message": {"chat": {"id": CHAT}, "message_id": 7}}}


def test_companies_list_add_and_delete_from_bot(tmp_path, monkeypatch):
    from job_radar.sources import ats
    connect, client = setup(tmp_path)
    client = PagingClient()
    monkeypatch.setattr(ats, "detect", lambda url: {"ats": "lever", "id": "acme"})
    monkeypatch.setattr(ats, "READERS", {"lever": lambda slug: []})
    bot.handle_update(text("/empresa Acme https://jobs.lever.co/acme"), client, CHAT, connect)
    assert "Añadida Acme" in client.sent[-1]["text"]
    bot.handle_update(text("/empresas"), client, CHAT, connect)
    listing = client.sent[-1]
    assert "· Acme · lever · 1" in listing["text"]                      # 1 vacante guardada de Acme
    buttons = [b["callback_data"] for row in listing["keyboard"] for b in row]
    assert "em:d:lever:Acme" in buttons and len(ats.companies()) > 20   # las de sources.yaml + la nueva
    bot.handle_update(_press("em:d:lever:Acme"), client, CHAT, connect)   # primero pregunta
    assert "¿Borro" in client.edited_texts[-1][0] and any(c["name"] == "Acme" for c in ats.companies())
    bot.handle_update(_press("em:y:lever:Acme"), client, CHAT, connect)
    assert not any(c["name"] == "Acme" for c in ats.companies()) and client.answers[-1] == "🗑 Borrada Acme"
    assert ats.remove_company("Fever") and all(c["name"] != "Fever" for c in ats.load_config()["companies"])


def test_families_edit_from_bot(tmp_path, profile):
    from job_radar import roles, scoring
    connect, client = setup(tmp_path)
    bot.handle_update(text("/familia qa_sdet titulos + playwright engineer"), client, CHAT, connect)
    assert "playwright engineer" in roles.title_terms()
    assert roles.assign_role("Playwright Engineer") == "qa_sdet"
    bot.handle_update(text("/familia rpa titulos + pega"), client, CHAT, connect)    # crea la familia
    bot.handle_update(text("/familia rpa objetivo"), client, CHAT, connect)
    assert "rpa" in scoring.load_profile()["target_roles"] and roles.assign_role("Pega Specialist") == "rpa"
    bot.handle_update(text("/familia rpa borrar"), client, CHAT, connect)
    assert "rpa" not in scoring.load_profile()["target_roles"]
    bot.handle_update(text("/familia nada titulos - x"), client, CHAT, connect)
    assert "⚠️" in client.sent[-1]["text"]
    bot.handle_update(text("/familias"), client, CHAT, connect)
    assert "⭐ <b>qa_sdet</b>" in client.sent[-1]["text"]


def test_search_by_company_puts_best_score_first(tmp_path, profile):
    connect, client = setup(tmp_path)
    conn = connect()
    store.save(conn, [build_job(title=t, company="Amazon", location="Madrid", description="Python, Selenium y pytest",
                                source="amazon", source_id=str(i), url=f"https://example.com/a{i}", complete=True)
                      for i, t in enumerate(["QA Automation Engineer", "Amazon Account Representative Intern"])], "amazon")
    radar.refresh(conn)
    conn.close()
    bot.handle_update(text("amazon"), client, CHAT, connect)
    found = client.sent[-1]["text"]
    assert found.index("QA Automation Engineer") < found.index("Account Representative")


def test_search_summary_counts_the_new_ones_for_me(tmp_path, profile, monkeypatch):
    from job_radar.__main__ import _job_ids, search_summary
    connect, client = setup(tmp_path)
    conn = connect()
    before = _job_ids(conn)
    assert search_summary(conn, before) == "🔎 Búsqueda terminada: 0 ofertas nuevas."
    store.save(conn, [build_job(title=t, company="Amazon", location="Madrid", description="Python, Selenium y pytest",
                                source="amazon", source_id=str(i), url=f"https://example.com/n{i}", complete=True)
                      for i, t in enumerate(["QA Automation Engineer", "Account Representative Intern"])], "amazon")
    assert search_summary(conn, before) == ("🔎 Búsqueda terminada: 2 ofertas nuevas, 1 para ti. "
                                            "/pendientes para verlas.")
    monkeypatch.setattr(digest, "pending", lambda conn: 1 / 0)                  # sin el dato, el aviso sale igual
    assert search_summary(conn, before) == "🔎 Búsqueda terminada: 2 ofertas nuevas."
    conn.close()


def test_digest_footer_is_one_line(tmp_path):
    connect, client = setup(tmp_path)
    conn = connect()
    assert digest.tracker_footer(conn) == ""
    conn.execute("UPDATE jobs SET status = 'postulada', status_at = now() - INTERVAL 30 DAY")
    assert digest.tracker_footer(conn) == "📌 ✅ postulada: 1"
    conn.close()
