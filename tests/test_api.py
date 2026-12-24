"""Small API for n8n: routes on a temporary database and the real server with its token."""
import json
import urllib.request

import pytest

from job_radar import api, radar, store
from job_radar.normalize import build_job


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "jobs.duckdb"
    conn = store.connect(path)
    store.save(conn, [build_job(title="QA Engineer", company="Acme", location="Madrid", description="Python",
                                source="greenhouse", source_id="1", url="https://example.com/1", complete=True)], "t")
    radar.build(conn)
    conn.close()
    original = store.connect
    monkeypatch.setattr(store, "connect", lambda wait=0: original(path))


def test_routes(db):
    assert api.route("GET", "/buscar", {"q": ["qa"]}, {})[1][0]["title"] == "QA Engineer"
    code, job = api.route("GET", "/oferta/1", {}, {})
    assert code == 200 and job["company"] == "Acme"
    assert api.route("GET", "/oferta", {"n": ["#1"]}, {})[1]["title"] == "QA Engineer"
    assert api.route("GET", "/oferta/999", {}, {})[0] == 404
    assert api.route("POST", "/estado", {}, {"n": 1, "estado": "postulada"})[1]["n"] == 1
    assert api.route("GET", "/postuladas", {}, {})[1][0]["status"] == "postulada"
    assert "error" in api.route("POST", "/estado", {}, {"n": 1, "estado": "inventado"})[1]


def test_empresa_live_marks_known(db, monkeypatch):
    config = {"companies": [{"name": "HP", "ats": "workday", "id": "x"}], "filters": {}}
    monkeypatch.setattr(api.ats, "load_config", lambda: config)
    found = [build_job(title="QA Engineer", company="HP", location="Madrid", description="", source="workday",
                       source_id="HP:1", url="https://example.com/1", complete=False),
             build_job(title="Data Analyst", company="HP", location="Madrid", description="", source="workday",
                       source_id="HP:2", url="https://example.com/2", complete=False)]
    monkeypatch.setattr(api.ats, "fetch", lambda cfg: (found, {}))
    result = api.empresa("hp", "qa")
    assert [o["ya_guardada_como"] for o in result["ofertas"]] == [1]
    assert result["ofertas"][0]["texto"] == ('#1 <b><a href="https://example.com/1">QA Engineer</a></b>\n'
                                             "🏢 HP · 📍 Madrid · 🏠 NA · 🆕 pending")
    assert api.empresa("hp", "data")["ofertas"][0]["texto"].endswith("🏠 NA")      # not saved yet: no status
    assert "error" in api.empresa("Nadie")


def test_server_requires_token(db, monkeypatch):
    monkeypatch.setenv("N8N_CHAT_TOKEN", "secreto")
    server = api.start(port=0)
    url = f"http://127.0.0.1:{server.server_address[1]}/buscar?q=qa"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url)
        assert e.value.code == 401
        req = urllib.request.Request(url, headers={"X-Job-Radar-Token": "secreto"})
        assert json.loads(urllib.request.urlopen(req).read())[0]["n"] == 1
    finally:
        server.shutdown()


def test_empresa_todo_drops_role_filter(db, monkeypatch):
    config = {"companies": [{"name": "HP", "ats": "workday", "id": "x"}],
              "filters": {"countries": ["spain"], "title_include": ["qa"]}}
    seen = []
    monkeypatch.setattr(api.ats, "load_config", lambda: config)
    monkeypatch.setattr(api.ats, "fetch", lambda cfg: seen.append(cfg["filters"]) or ([], {}))
    api.route("GET", "/empresa", {"nombre": ["hp"], "todo": ["1"]}, {})
    assert seen[0] == {"countries": ["spain"], "title_include": []}


def test_oferta_nueva_saves_and_detects_repeat(db):
    url = "https://www.linkedin.com/jobs/view/123"            # LinkedIn: the page is not downloaded
    code, saved = api.route("POST", "/oferta_nueva", {}, {"url": url, "texto": "QA Tester - Globex\nPlaywright y Python"})
    assert code == 200 and saved["resultado"] == "Saved" and saved["n"] == 2 and saved["title"] == "QA Tester"
    assert api.route("POST", "/oferta_nueva", {}, {"url": url})[1]["resultado"] == "I already had it"
    assert "error" in api.route("POST", "/oferta_nueva", {}, {"texto": "no link"})[1]


def test_buscar_min_score(db):
    assert api.route("GET", "/buscar", {"q": ["qa"], "min": ["11"]}, {})[1] == []     # nothing reaches 11
    assert len(api.route("GET", "/buscar", {"q": ["qa"], "min": ["abc"]}, {})[1]) == 1  # invalid min: no filter


def test_lists_carry_the_digest_text(db):
    from job_radar import digest
    found = api.route("GET", "/buscar", {"q": ["qa"]}, {})[1][0]
    assert 'QA Engineer</a>' in found["texto"] and "Acme" in found["texto"]
    full = store.connect()
    job = full.execute(api.TEXT_SQL, [[1]])
    row = dict(zip([c[0] for c in job.description], job.fetchone()))
    full.close()
    assert found["texto"] == digest.entry(row, status=True) and "🆕 pending" in found["texto"]


def test_describe_workday_url(monkeypatch):
    seen = []

    class R:
        def json(self):
            return {"jobPostingInfo": {"jobDescription": "<p>Python y <b>pytest</b></p>"}}
    monkeypatch.setattr(api.ats, "allowed", lambda url: True)
    monkeypatch.setattr(api.ats, "_get", lambda url, **kw: seen.append(url) or R())
    text = api.ats.describe("https://bbva.wd3.myworkdayjobs.com/BBVA/job/Madrid/QA-Engineer_R123")
    assert seen == ["https://bbva.wd3.myworkdayjobs.com/wday/cxs/bbva/BBVA/job/Madrid/QA-Engineer_R123"]
    assert "pytest" in text and "<" not in text
    assert api.ats.describe("https://example.com/job/1") == ""


def test_n8n_workflow_is_read_only_and_has_no_credentials():
    from pathlib import Path
    flow = json.loads((Path(__file__).parents[1] / "n8n/radar-agent.json").read_text())
    tools = [n for n in flow["nodes"] if n["type"].endswith("httpRequestTool")]
    assert len(tools) == 9 and all(n["parameters"].get("method", "GET") == "GET" for n in tools)
    assert not any("credentials" in n for n in flow["nodes"]) and not any("/cv" in n["parameters"]["url"] for n in tools)
    names = {n["name"] for n in flow["nodes"]}
    assert all(link["node"] in names for outs in flow["connections"].values() for kind in outs.values()
               for branch in kind for link in branch)
    for n in tools:
        path = n["parameters"]["url"].rsplit("/", 1)[1]
        assert ":8766/" in n["parameters"]["url"] or f"GET  /{path}" in api.__doc__
