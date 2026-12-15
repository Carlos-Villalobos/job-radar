"""Portales de empleo con respuestas simuladas: ninguna prueba sale a internet."""
from datetime import datetime, timedelta, timezone

import pytest

from job_radar.sources import boards

NOW = datetime.now(timezone.utc)
RECENT, OLD = NOW.isoformat(), (NOW - timedelta(days=40)).isoformat()
FILTERS = {"title_include": ["qa", "data", "prácticas"], "countries": ["spain"]}
SETTINGS = {"remote_from": ["worldwide", "europe", "spain"], "queries": ["qa"], "ecyl_provinces": ["Salamanca"]}


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self.payload, self.content = payload, content

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


@pytest.fixture
def routes(monkeypatch):
    table = {}
    monkeypatch.setattr(boards.requests, "get", lambda url, **kw: table[url])
    monkeypatch.setattr(boards, "_usal_ca_bundle", lambda: True)
    return table


def run(name):
    return boards.fetch({"boards": {**SETTINGS, "enabled": [name]}, "filters": FILTERS})


def test_remotive_filters_region_title_and_age(routes):
    routes["https://remotive.com/api/remote-jobs"] = FakeResponse({"jobs": [
        {"id": 1, "title": "QA Engineer", "company_name": "A", "url": "https://remotive.com/1",
         "candidate_required_location": "Europe", "publication_date": RECENT, "description": "<p>x</p>",
         "job_type": "full_time"},
        {"id": 2, "title": "QA Engineer", "company_name": "B", "url": "https://remotive.com/2",
         "candidate_required_location": "USA only", "publication_date": RECENT},              # región no válida
        {"id": 3, "title": "QA Engineer", "company_name": "C", "url": "https://remotive.com/3",
         "candidate_required_location": "Worldwide", "publication_date": OLD},                # vieja
        {"id": 4, "title": "Sales Rep", "company_name": "D", "url": "https://remotive.com/4",
         "candidate_required_location": "Worldwide", "publication_date": RECENT}]})           # título
    jobs, errors = run("remotive")
    assert errors == {} and [(j.company, j.work_mode, j.schedule, j.source) for j in jobs] == [
        ("A", "remote", "full_time", "remotive")]


def test_remoteok_skips_legal_notice(routes):
    routes["https://remoteok.com/api"] = FakeResponse([{"legal": "..."}, {
        "id": 9, "position": "Data Analyst", "company": "R", "url": "https://remoteok.com/9", "location": "",
        "epoch": int(NOW.timestamp()), "description": "SQL"}])
    jobs, _ = run("remoteok")
    assert [j.title for j in jobs] == ["Data Analyst"]


def test_getonboard_remote_or_my_country(routes):
    def job(i, modality, countries):
        return {"id": f"g{i}", "links": {"public_url": f"https://getonbrd.com/{i}"}, "attributes": {
            "title": "QA Analyst", "remote_modality": modality, "countries": countries,
            "published_at": int(NOW.timestamp()), "company": {"data": {"attributes": {"name": "Z"}}}}}
    routes["https://www.getonbrd.com/api/v0/search/jobs"] = FakeResponse({"data": [
        job(1, "fully_remote", ["Chile"]), job(2, "hybrid", ["Spain"]), job(3, "hybrid", ["Chile"])]})
    jobs, _ = run("getonboard")
    assert sorted(j.source_id for j in jobs) == ["g1", "g2"]


def test_usal_rss(routes):
    rss = ("<rss><channel><item><title>Prácticas Data Analytics</title>"
           "<link>https://empleo.usal.es/x?id=77</link><pubDate>{}</pubDate>"
           "<description>&lt;p&gt;Python y SQL&lt;/p&gt;</description></item></channel></rss>")
    from email.utils import format_datetime
    for url in boards.USAL_FEEDS.values():
        routes[url] = FakeResponse(content=rss.format(format_datetime(NOW)).encode())
    jobs, errors = run("usal")
    assert errors == {} and {j.url for j in jobs} == {
        "https://empleo.usal.es/trabajo/oferta?id=77", "https://empleo.usal.es/practicas/convocatorias-practicas?id=77"}
    assert all(j.location == "Salamanca" and j.description == "Python y SQL" for j in jobs)


def test_ecyl_format_change_is_an_error(routes):
    routes[boards.ECYL_API] = FakeResponse({"results": [{"otra_columna": 1}]})
    jobs, errors = run("ecyl")
    assert jobs == [] and "ECYL_FIELDS" in errors["ecyl"]


def test_unknown_board():
    _, errors = boards.fetch({"boards": {"enabled": ["monster"]}, "filters": FILTERS})
    assert "no soportado" in errors["monster"]
