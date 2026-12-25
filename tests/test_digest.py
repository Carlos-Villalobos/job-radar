"""Digest with a temporary database and a fake Telegram client (nothing is really sent)."""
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
        job("QA Engineer", location="New York, United States", n=2),   # excluded location
        job("Senior QA Engineer", n=3),                                # excluded title
        job("Treasury Analyst", n=4),                                  # other
        job("Junior Python Developer", n=5),
    ])
    titles = [j["title"] for j in digest.select(conn, CFG, load_roles(), days=3)]
    assert titles == ["QA Engineer", "Junior Python Developer"]           # in roles.yaml order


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
    assert "QA Engineer" in message["text"] and "&amp;b=2" in message["text"]       # URL escaped in HTML
    assert all(len(b["callback_data"].encode()) <= 64 for row in message["keyboard"] for b in row)
    second = digest.send_daily(conn, client, 42, cfg=CFG)                         # nothing new
    assert second["sent"] == 0 and "no new offers · 2 pending" in client.sent[1]["text"]   # sent, not reviewed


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
                                 "🏢 HP · 📍 Sant Cugat del Vallès · 🏠 H")
    assert digest.entry({**job, "status": "postulada"}, status=True).endswith("Vallès · 🏠 H · ✅ applied")
    assert digest.entry({**job, "status": "nueva", "work_mode": "unknown"}, status=True).endswith("🏠 NA · 🆕 pending")
    assert "NA" not in digest.entry({**job, "work_mode": "unknown"}) and "pending" not in digest.entry({**job, "status": "nueva"})
    assert digest.entry({**job, "status": None}, status=True).endswith("🏠 H")           # live offer, not saved yet
    assert digest._place("Spain") == "Spain"


def test_pending_pages_of_five_do_not_move_when_marking(tmp_path):
    conn = make_db(tmp_path, [job(f"QA Engineer {c}", n=i) for i, c in enumerate("ABCDEFGHIJKL")])
    client = FakeClient()
    digest.send_pending(conn, client, 42, CFG)
    first = client.sent[0]
    numbers = lambda keyboard: [row[0]["callback_data"].split(":")[-1] for row in keyboard if row[0]["callback_data"].startswith("st:")]
    assert "12 not reviewed" in first["text"] and "page 1/3" in first["text"]
    assert len(numbers(first["keyboard"])) == 5 and [b["text"] for b in first["keyboard"][-1]] == ["Next ▶️"]
    _, name, page, opened = first["keyboard"][-1][0]["callback_data"].split(":")
    assert (name, page) == ("pend", "2")
    tracker.set_status(conn, numbers(first["keyboard"])[0], "descartada")                  # marked on page 1…
    store.save(conn, [job("QA Engineer NEW", n=99)], "test")                               # …and a new one arrives
    radar.build(conn)
    pages = [digest.render_pending(conn, p, int(opened), CFG) for p in (1, 2, 3)]
    assert [len(numbers(k)) for _, k in pages] == [5, 5, 2]
    assert len({n for _, k in pages for n in numbers(k)}) == 12 and not any("NEW" in t for t, _ in pages)   # none skipped
    assert "undo" in str(pages[0][1]) and "11 not reviewed" in pages[0][0]
    assert [b["text"] for b in pages[2][1][-1]] == ["◀️ Previous"]
    assert all(len(b["callback_data"].encode()) <= 64 for _, k in pages for row in k for b in row)
    digest.send_pending(conn, client, 42, CFG)                                             # opened again: up to date
    assert "12 not reviewed" in client.sent[1]["text"] and "undo" not in str(client.sent[1]["keyboard"])


def test_pending_leaves_an_empty_line_between_offers(tmp_path):
    conn = make_db(tmp_path, [job("QA Engineer", n=1), job("QA Tester", n=2), job("Junior Python Developer", n=3)])
    radar.build(conn)
    offers = [{**j, "score": 7} for j in digest.select(conn, CFG, load_roles(), days=7)]
    spaced = digest.render(offers, load_roles(), "T", spaced=True)[0]
    assert spaced.split("\n\n") == ["T", *(digest.entry(j) for j in offers)]
    assert "\n\n\n" not in digest.render_pending(conn, cfg=CFG)[0]              # by family: no double gap
    assert digest.render(offers, load_roles(), "T")[0].count("\n\n") == 1       # the digest stays compact


def test_pending_keeps_old_offers_and_the_digest_counts_them(tmp_path):
    conn = make_db(tmp_path, [job("QA Engineer", n=1), job("QA Tester", n=2)])
    conn.execute("UPDATE jobs SET ingested_at = ingested_at - INTERVAL 60 DAY WHERE title = 'QA Tester'")
    assert "2 not reviewed" in digest.render_pending(conn, cfg=CFG)[0]
    message = digest.send_daily(conn, None, None, cfg=CFG, dry_run=True)["message"]
    assert "1 offer · 2 pending" in message and "QA Tester" not in message      # the digest itself: only recent ones


def test_offers_without_description_are_marked_last_and_leave_after_30_days(tmp_path):
    def alert(n):
        return build_job(title=f"QA Engineer {n}", company="Acme", location="Madrid", description="", source="linkedin_email",
                         source_id=str(n), url=f"https://www.linkedin.com/jobs/view/{n}", complete=False)
    conn = make_db(tmp_path, [job("QA Tester", n=1), alert(2), alert(3), alert(4)])
    conn.execute("UPDATE jobs SET ingested_at = ingested_at - INTERVAL 40 DAY WHERE title IN ('QA Engineer 3', 'QA Engineer 4')")
    tracker.add_note(conn, conn.execute("SELECT id_hash FROM jobs WHERE title = 'QA Engineer 4'").fetchone()[0], "call")
    jobs = digest.select(conn, CFG, load_roles(), None, include_sent=True)
    assert [j["title"] for j in jobs] == ["QA Tester", "QA Engineer 2", "QA Engineer 4"]
    assert "📍 Madrid? · 📅 " in digest.entry(jobs[1]) and "<b>7</b>*" in digest.entry({**jobs[1], "score": 7})
    assert "?" not in digest._details(jobs[0]) and "📅" not in digest._details(jobs[0])
    assert len(tracker.search(conn, "qa engineer")) == 4                 # the search still finds them
