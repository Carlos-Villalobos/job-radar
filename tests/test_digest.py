"""Digest con una base temporal y un cliente de Telegram falso (no se envía nada de verdad)."""
from job_radar import digest, radar, store, tracker
from job_radar.normalize import build_job
from job_radar.roles import load_roles

CFG = {**digest.DEFAULTS, "exclude_locations": ["united states"], "exclude_titles": ["senior"], "max_items": 15}


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, keyboard=None):
        self.sent.append({"chat_id": chat_id, "text": text, "keyboard": keyboard or []})
        return {"message_id": len(self.sent)}


def job(title, location="Madrid", n=1, description="Python and SQL"):
    return build_job(title=title, company="Acme", location=location, description=description, source="greenhouse",
                     source_id=str(n), url=f"https://example.com/jobs/{n}?a=1&b=2", complete=True)


def make_db(tmp_path, jobs):
    conn = store.connect(tmp_path / "jobs.duckdb")
    store.save(conn, jobs, "test")
    radar.build(conn)
    return conn


def test_select_filters(tmp_path):
    conn = make_db(tmp_path, [
        job("QA Engineer", n=1),
        job("QA Engineer", location="New York, United States", n=2),   # ubicación excluida
        job("Senior QA Engineer", n=3),                                # título excluido
        job("Treasury Analyst", n=4),                                  # other
        job("Junior Python Developer", n=5),
    ])
    titles = [j["title"] for j in digest.select(conn, CFG, load_roles(), days=3)]
    assert titles == ["QA Engineer", "Junior Python Developer"]           # en el orden de roles.yaml


def test_pick_is_fair_between_roles():
    jobs = [{"role": "qa_sdet", "n": i} for i in range(10)] + [{"role": "data_science", "n": 99}]
    chosen = digest.pick(jobs, 3)
    assert [j["role"] for j in chosen] == ["qa_sdet", "qa_sdet", "data_science"]


def test_daily_sends_once_and_marks(tmp_path):
    conn = make_db(tmp_path, [job("QA Engineer", n=1), job("Junior Python Developer", n=2)])
    client = FakeClient()
    first = digest.send_daily(conn, client, 42, cfg=CFG)
    assert first["sent"] == 2 and len(client.sent) == 1
    message = client.sent[0]
    assert "QA Engineer" in message["text"] and "&amp;b=2" in message["text"]       # URL escapada en HTML
    assert all(len(b["callback_data"].encode()) <= 64 for row in message["keyboard"] for b in row)
    second = digest.send_daily(conn, client, 42, cfg=CFG)                         # nada nuevo
    assert second["sent"] == 0 and "sin ofertas nuevas" in client.sent[1]["text"]


def test_dry_run_does_not_mark(tmp_path):
    conn = make_db(tmp_path, [job("QA Engineer", n=1)])
    assert digest.send_daily(conn, None, None, cfg=CFG, dry_run=True)["sent"] == 1
    assert digest.send_daily(conn, None, None, cfg=CFG, dry_run=True)["sent"] == 1


def test_html_is_escaped(tmp_path):
    conn = make_db(tmp_path, [job("QA <Tester> & Automation", n=1)])
    text = digest.send_daily(conn, None, None, cfg=CFG, dry_run=True)["message"]
    assert "QA &lt;Tester&gt; &amp; Automation" in text


def test_long_message_is_trimmed(tmp_path):
    jobs = [job(f"QA Engineer {'x' * 300} {i}", n=i) for i in range(40)]
    conn = make_db(tmp_path, jobs)
    result = digest.send_daily(conn, None, None, cfg={**CFG, "max_items": 40}, dry_run=True)
    assert len(result["message"]) <= digest.MAX_CHARS + 40 and result["waiting"] > 0


def test_status_change_hides_from_pending(tmp_path):
    conn = make_db(tmp_path, [job("QA Engineer", n=1), job("Junior Python Developer", n=2)])
    qa = digest.select(conn, CFG, load_roles(), days=7, include_sent=True)[0]
    assert tracker.set_status(conn, qa["id_hash"], "descartada")["title"] == "QA Engineer"
    left = digest.select(conn, CFG, load_roles(), days=7, include_sent=True)
    assert [j["title"] for j in left] == ["Junior Python Developer"]


def test_entry_formato_nuevo():
    from job_radar import digest
    job = {"n": 3, "url": "https://x/1", "title": "Data & AI Intern", "score": 8, "company": "HP",
           "location": "Sant Cugat del Vallès, Spain", "work_mode": "hybrid", "schedule": "unknown", "weekly_hours": None,
           "salary_min": None, "salary_max": None, "salary_currency": None, "salary_period": None,
           "source": "linkedin_email", "notes": ["Tienes: python"]}
    assert digest.entry(job) == ('🟢 <b>8</b> #3 <b><a href="https://x/1">Data &amp; AI Intern</a></b>\n'
                                 "🏢 HP · 📍 Sant Cugat del Vallès · 🏠 híbrido")
    assert digest._place("Spain") == "España"
