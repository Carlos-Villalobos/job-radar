"""ATS readers with simulated answers: no test goes online."""
import pytest
import requests

from job_radar import store
from job_radar.normalize import build_job
from job_radar.sources import ats

FILTERS = {"locations": ["spain", "madrid", "remote"], "title_include": ["data", "qa", "test"]}

GREENHOUSE = {"jobs": [
    {"id": 1, "title": "QA Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1?gh_src=x",
     "location": {"name": "Madrid, Spain"}, "first_published": "2026-10-10T09:00:00Z",
     "content": "&lt;p&gt;Part-time, 20 hours per week. &lt;b&gt;Python&lt;/b&gt; &amp;amp; Selenium.&lt;/p&gt;"},
    {"id": 2, "title": "Account Executive", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/2",
     "location": {"name": "Madrid"}, "content": ""},                       # out: title
    {"id": 3, "title": "Data Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/3",
     "location": {"name": "Austin, TX"}, "content": "<p>Spark</p>"},        # out: place
]}
LEVER = [{"id": "abc", "text": "Data Analyst", "hostedUrl": "https://jobs.lever.co/acme/abc",
          "categories": {"location": "Barcelona", "commitment": "Full-time"}, "workplaceType": "remote",
          "descriptionPlain": "SQL and dbt", "createdAt": 1760000000000}]
ASHBY = {"jobs": [{"id": "z9", "title": "SDET / Test Automation", "jobUrl": "https://jobs.ashbyhq.com/acme/z9",
                   "location": "Spain", "workplaceType": "Hybrid", "employmentType": "PartTime",
                   "descriptionPlain": "Playwright", "publishedAt": "2026-10-12T10:00:00.000+00:00"}]}


class FakeResponse:
    def __init__(self, payload, status=200, text=""):
        self.payload, self.status_code, self.text = payload, status, text

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


@pytest.fixture
def fake_api(monkeypatch):
    routes = {}
    monkeypatch.setattr(ats.requests, "get", lambda url, **kw: routes.get(url, FakeResponse({}, 404)))
    monkeypatch.setattr(ats.requests, "post", lambda url, **kw: routes.get(("POST", url), FakeResponse({}, 404)))
    monkeypatch.setattr(ats.time, "sleep", lambda s: None)
    ats._robots.cache_clear()
    return routes


def test_greenhouse_filters_and_normalizes(fake_api):
    fake_api["https://boards-api.greenhouse.io/v1/boards/acme/jobs"] = FakeResponse(GREENHOUSE)
    jobs, errors = ats.fetch({"companies": [{"name": "Acme", "ats": "greenhouse", "id": "acme"}], "filters": FILTERS})
    assert errors == {} and [j.title for j in jobs] == ["QA Engineer"]
    job = jobs[0]
    assert job.description == "Part-time, 20 hours per week. Python & Selenium."
    assert (job.schedule, job.weekly_hours, job.complete) == ("part_time", 20, True)
    assert job.url == "https://job-boards.greenhouse.io/acme/jobs/1" and job.source == "greenhouse"
    assert job.posted_at.year == 2026 and job.source_id == "acme:1"


def test_lever_uses_structured_fields_and_eu_fallback(fake_api):
    fake_api["https://api.eu.lever.co/v0/postings/acme"] = FakeResponse(LEVER)  # the account lives in the EU
    jobs, _ = ats.fetch({"companies": [{"name": "Acme", "ats": "lever", "id": "acme"}], "filters": FILTERS})
    assert [(j.title, j.work_mode, j.schedule) for j in jobs] == [("Data Analyst", "remote", "full_time")]


def test_ashby_workplace_and_employment_type(fake_api):
    fake_api["https://api.ashbyhq.com/posting-api/job-board/acme"] = FakeResponse(ASHBY)
    jobs, _ = ats.fetch({"companies": [{"name": "Acme", "ats": "ashby", "id": "acme"}], "filters": FILTERS})
    assert [(j.work_mode, j.schedule) for j in jobs] == [("hybrid", "part_time")]


def test_one_company_failing_does_not_stop_the_rest(fake_api):
    fake_api["https://api.ashbyhq.com/posting-api/job-board/acme"] = FakeResponse(ASHBY)
    config = {"companies": [{"name": "Down", "ats": "greenhouse", "id": "nope"},
                            {"name": "Rara", "ats": "workday", "id": "x"},
                            {"name": "Acme", "ats": "ashby", "id": "acme"}], "filters": FILTERS}
    jobs, errors = ats.fetch(config)
    assert len(jobs) == 1 and set(errors) == {"Down", "Rara"}


def test_real_config_is_valid():
    config = ats.load_config()
    assert config["companies"] and all(c["ats"] in ats.READERS or c["ats"] in ats.SPECIAL for c in config["companies"])
    assert config["filters"]["countries"]
    assert config["filters"]["locations"] and config["filters"]["title_include"]


FILTERS_ES = {**FILTERS, "countries": ["spain"], "locations": [*FILTERS["locations"], "barcelona"]}


def test_recruitee_and_pinpoint(fake_api):
    fake_api["https://acme.recruitee.com/api/offers/"] = FakeResponse({"offers": [
        {"id": 7, "title": "QA Analyst", "careers_url": "https://acme.recruitee.com/o/qa", "location": "Barcelona",
         "remote": False, "employment_type_code": "fulltime", "description": "<p>Cypress</p>", "requirements": ""}]})
    fake_api["https://acme.pinpointhq.com/postings.json"] = FakeResponse({"data": [
        {"id": 8, "title": "Data Analyst", "url": "https://acme.pinpointhq.com/postings/8",
         "location": {"name": "London"}, "workplace_type": "remote", "description": "<p>SQL</p>"}]})
    jobs, errors = ats.fetch({"companies": [{"name": "A", "ats": "recruitee", "id": "acme"},
                                            {"name": "B", "ats": "pinpoint", "id": "acme"}], "filters": FILTERS_ES})
    assert errors == {}
    assert [(j.title, j.schedule, j.work_mode) for j in jobs] == [("QA Analyst", "full_time", "unknown"),
                                                                  ("Data Analyst", "unknown", "remote")]


WD = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers"


def test_workday_filters_by_country_and_title(fake_api):
    facets = [{"facetParameter": "locationCountry", "values": [{"descriptor": "Spain", "id": "es-id"}]}]
    fake_api[("POST", f"{WD}/jobs")] = FakeResponse({"total": 2, "facets": facets, "jobPostings": [
        {"title": "QA Engineer", "externalPath": "/job/Madrid/QA-Engineer_R1", "locationsText": "Madrid"},
        {"title": "Branch Manager", "externalPath": "/job/Madrid/Branch_R2", "locationsText": "Madrid"}]})
    fake_api[f"{WD}/job/Madrid/QA-Engineer_R1"] = FakeResponse({"jobPostingInfo": {
        "jobReqId": "R1", "location": "Madrid", "jobDescription": "<p>Selenium</p>", "timeType": "Full time",
        "externalUrl": "https://acme.wd3.myworkdayjobs.com/Careers/job/Madrid/QA-Engineer_R1"}})
    jobs, errors = ats.fetch({"companies": [{"name": "Acme", "ats": "workday",
                                             "id": "https://acme.wd3.myworkdayjobs.com/Careers"}], "filters": FILTERS_ES})
    assert errors == {} and [(j.title, j.location, j.schedule) for j in jobs] == [
        ("QA Engineer", "Madrid, Spain", "full_time")]
    assert jobs[0].description == "Selenium" and jobs[0].source_id == "Acme:R1"


def test_workday_without_country_is_an_error(fake_api):
    fake_api[("POST", f"{WD}/jobs")] = FakeResponse({"total": 0, "facets": [], "jobPostings": []})
    _, errors = ats.fetch({"companies": [{"name": "Acme", "ats": "workday",
                                          "id": "https://acme.wd3.myworkdayjobs.com/Careers"}], "filters": FILTERS_ES})
    assert "country" in errors["Acme"]


def test_sitemap_follows_index_filters_and_respects_robots(fake_api):
    site = "https://careers.acme.com"
    fake_api[f"{site}/robots.txt"] = FakeResponse({}, text="User-agent: *\nDisallow: /job/Madrid-Secret")
    fake_api[f"{site}/sitemap.xml"] = FakeResponse({}, text=(
        "<sitemapindex><sitemap><loc>https://careers.acme.com/sitemap-jobs.xml</loc></sitemap></sitemapindex>"))
    fake_api[f"{site}/sitemap-jobs.xml"] = FakeResponse({}, text="<urlset>" + "".join(
        f"<url><loc>{site}/job/{slug}/</loc></url>" for slug in
        ["Madrid-QA-Engineer-28001/111", "Madrid-Sales-Manager/222", "Austin-QA-Engineer/333",
         "Madrid-Secret-QA-Tester/444"]) + "<url><loc>https://careers.acme.com/about/</loc></url></urlset>")
    fake_api[f"{site}/job/Madrid-QA-Engineer-28001/111/"] = FakeResponse({}, text=(
        '<html><head><meta property="og:title" content="QA Engineer | Acme"></head>'
        "<body><nav>menu</nav><p>Playwright and Python</p></body></html>"))
    jobs, errors = ats.fetch({"companies": [{"name": "Acme", "ats": "sitemap", "id": site}], "filters": FILTERS_ES})
    assert errors == {} and [(j.title, j.location) for j in jobs] == [("QA Engineer", "Madrid")]
    assert "Playwright" in jobs[0].description and "menu" not in jobs[0].description


def test_slug_title():
    assert ats.slug_title("https://x.com/job/Madrid-QA-Engineer-28001/123/", "/job/") == "Madrid QA Engineer"
    assert ats.slug_title("https://career.globant.com/job/DataScientist/79173", "/job/") == "Data Scientist"
    assert ats.slug_title("https://x.com/job/Madrid-DevOps-Engineer/143/", "/job/") == "Madrid DevOps Engineer"


def test_sitemap_does_not_download_known_pages(fake_api):
    site = "https://careers.acme.com"
    fake_api[f"{site}/sitemap.xml"] = FakeResponse({}, text=f"<urlset><url><loc>{site}/job/Madrid-QA-Engineer/1/</loc></url></urlset>")
    known = frozenset({f"{site}/job/Madrid-QA-Engineer/1"})          # no simulated page: requesting it would fail
    jobs, errors = ats.fetch({"companies": [{"name": "Acme", "ats": "sitemap", "id": site}], "filters": FILTERS_ES},
                             known_urls=known)
    assert errors == {} and len(jobs) == 1 and not jobs[0].complete


def test_429_waits_and_retries(fake_api, monkeypatch):
    answers = [FakeResponse({}, 429), FakeResponse({"ok": 1})]
    waits = []
    monkeypatch.setattr(ats.requests, "get", lambda url, **kw: answers.pop(0))
    monkeypatch.setattr(ats.time, "sleep", waits.append)
    assert ats._get("https://x.test").json() == {"ok": 1}
    assert waits == [15]


def test_detect_portal_from_url(fake_api):
    assert ats.detect("https://job-boards.greenhouse.io/cabify/jobs/1") == {"ats": "greenhouse", "id": "cabify"}
    assert ats.detect("https://acme.recruitee.com/o/qa") == {"ats": "recruitee", "id": "acme"}
    assert ats.detect("https://hp.wd5.myworkdayjobs.com/en-US/ExternalCareerSite?q=qa") == {
        "ats": "workday", "id": "https://hp.wd5.myworkdayjobs.com/ExternalCareerSite"}
    site = "https://careers.acme.com"
    fake_api[f"{site}/robots.txt"] = FakeResponse({}, text="User-agent: *\nDisallow: /apply/")
    fake_api[f"{site}/sitemap.xml"] = FakeResponse({}, text=f"<urlset><url><loc>{site}/acme/job/Madrid-QA/1/</loc></url></urlset>")
    assert ats.detect(f"{site}/acme/search/?location=ES") == {"ats": "sitemap", "id": site, "pattern": "/acme/job/"}
    with pytest.raises(ValueError):
        ats.detect("https://nada.example.com/careers")          # no sitemap with jobs


def test_add_company_writes_companies_file_and_rejects_duplicates(fake_api):
    fake_api["https://boards-api.greenhouse.io/v1/boards/nueva/jobs"] = FakeResponse({"jobs": []})
    assert ats.add_company("Nueva", "https://job-boards.greenhouse.io/nueva") == {
        "name": "Nueva", "ats": "greenhouse", "id": "nueva"}
    assert ats.load_config()["companies"][-1]["name"] == "Nueva"             # the ingest already sees it
    with pytest.raises(ValueError, match="I already have it"):
        ats.add_company("nueva", "https://job-boards.greenhouse.io/otra")
    with pytest.raises(ValueError, match="I already have it"):
        ats.add_company("Fever 2", "https://job-boards.greenhouse.io/feverup")


DESCRIPTION = "Playwright y Python. " * 20


def test_page_keeps_only_the_marked_description(fake_api):
    noise = "<p>Otras ofertas: experto en Cobol</p>"
    fake_api["https://x.test/1"] = FakeResponse({}, text=(
        f'<title>QA</title>{noise}<span itemprop="description"><div><p>{DESCRIPTION}</p></div><ul><li>SQL</li></ul></span>{noise}'))
    ld = '{"@context": "https://schema.org", "@type": "JobPosting", "description": "&lt;p&gt;%s&lt;/p&gt;"}' % DESCRIPTION
    fake_api["https://x.test/2"] = FakeResponse({}, text=f'<title>QA</title>{noise}<script type="application/ld+json">{ld}</script>')
    fake_api["https://x.test/3"] = FakeResponse({}, text=f'<title>QA</title>{noise}<meta itemprop="description" content="resumen">')
    first, second, third = (ats._page(f"https://x.test/{i}")[1] for i in (1, 2, 3))
    assert "Playwright" in first and "SQL" in first and "Cobol" not in first
    assert "Playwright" in second and "Cobol" not in second and "<p>" not in second
    assert "Cobol" in third                                    # no marked description: the whole page, as before


WD_COMPANY = {"name": "Acme", "ats": "workday", "id": "https://acme.wd3.myworkdayjobs.com/Careers"}


def _workday_list(fake_api, *names):
    fake_api[("POST", f"{WD}/jobs")] = FakeResponse({
        "total": len(names), "facets": [{"facetParameter": "c", "values": [{"descriptor": "Spain", "id": "es"}]}],
        "jobPostings": [{"title": f"QA {n}", "externalPath": f"/job/Madrid/{n}", "locationsText": "Madrid"} for n in names]})


def _workday_detail(name):
    return FakeResponse({"jobPostingInfo": {"jobReqId": name, "location": "Madrid", "jobDescription": "<p>Selenium</p>"}})


def test_workday_does_not_download_known_jobs(fake_api):
    _workday_list(fake_api, "Vieja", "Nueva")
    fake_api[f"{WD}/job/Madrid/Nueva"] = _workday_detail("Nueva")            # "Vieja" is not simulated: requesting it would give 404
    known = frozenset({"https://acme.wd3.myworkdayjobs.com/Careers/job/Madrid/Vieja"})
    jobs, errors = ats.fetch({"companies": [WD_COMPANY], "filters": FILTERS_ES}, known_urls=known)
    assert errors == {} and [(j.title, j.complete) for j in jobs] == [("QA Vieja", False), ("QA Nueva", True)]


def test_workday_429_keeps_what_was_read_and_stops_asking(fake_api, monkeypatch):
    _workday_list(fake_api, "A", "Cerrada", "B", "C", "Vieja")               # "Cerrada": 404, it does not stop the reading
    fake_api[f"{WD}/job/Madrid/A"] = _workday_detail("A")
    fake_api[f"{WD}/job/Madrid/B"] = FakeResponse({}, 429)
    asked, get = [], ats.requests.get
    monkeypatch.setattr(ats.requests, "get", lambda url, **kw: asked.append(url) or get(url, **kw))
    known = frozenset({"https://acme.wd3.myworkdayjobs.com/Careers/job/Madrid/Vieja"})
    jobs, errors = ats.fetch({"companies": [WD_COMPANY], "filters": FILTERS_ES}, known_urls=known)
    assert [j.title for j in jobs] == ["QA A", "QA B", "QA C", "QA Vieja"] and "429" in errors["Acme"]
    assert [j.complete for j in jobs] == [True, False, False, False]         # B and C get in with place and link
    assert jobs[2].location == "Madrid, Spain" and jobs[2].url.endswith("/job/Madrid/C")
    assert f"{WD}/job/Madrid/C" not in asked


def test_known_urls_skips_jobs_without_description(tmp_path):
    path, conn = tmp_path / "t.duckdb", store.connect(tmp_path / "t.duckdb")
    store.save(conn, [build_job(title=f"QA {n}", company="Acme", location="Madrid", description=d, source="ats", source_id=n,
                                url=f"https://acme.com/{n}", complete=bool(d)) for n, d in (("a", "Selenium"), ("b", ""))], "ats")
    conn.close()
    assert store.known_urls(path) == {"https://acme.com/a"}


def test_rss_filters_cuts_and_does_not_download_known(fake_api):
    feed = "https://acme.com/empleo/feed/"
    item = "<item><title>{0}</title><link>https://acme.com/{1}/</link><pubDate>Wed, 04 Nov 2026 12:16:27 +0000</pubDate></item>"
    fake_api[feed] = FakeResponse({})
    fake_api[feed].content = ("<rss><channel>" + item.format("QA &#124; Python", "qa") + item.format("QA Vieja", "vieja")
                              + item.format("Cocinero", "cocinero") + "</channel></rss>").encode()
    fake_api["https://acme.com/qa/"] = FakeResponse({}, text="<p>Pide Selenium</p><p>Comparte esta oferta</p><p>Java</p>")
    company = {"name": "Acme", "ats": "rss", "id": feed, "location": "León, Spain", "until": "Comparte esta oferta"}
    jobs, errors = ats.fetch({"companies": [company], "filters": FILTERS_ES}, known_urls=frozenset({"https://acme.com/vieja"}))
    assert errors == {} and [(j.title, j.description) for j in jobs] == [("QA | Python", "Pide Selenium"), ("QA Vieja", "")]
    assert jobs[0].location == "León, Spain" and jobs[0].posted_at.year == 2026
    fake_api[feed].content = b"<html>"
    assert "RSS" in ats.fetch({"companies": [company], "filters": FILTERS_ES})[1]["Acme"]


def test_robots_longest_rule_wins(fake_api):
    fake_api["https://a.com/robots.txt"] = FakeResponse({}, text=(
        "User-agent: otro\nDisallow: /careers\n\nUser-agent: *\nDisallow: /\nAllow: /$\nAllow: /careers\nDisallow: /careers/*/private"))
    assert [ats.allowed("https://a.com" + p) for p in ("/", "/careers/job/1", "/otra", "/careers/x/private")] == [True, True, False, False]
    fake_api["https://b.com/robots.txt"] = FakeResponse({}, text="User-agent: *\nDisallow:\n\nUser-agent: job-radar\nDisallow: /")
    assert not ats.allowed("https://b.com/job/1") and ats.allowed("https://sin-robots.com/job/1")


EF = {"name": "Acme", "ats": "eightfold", "id": "https://apply.acme.com", "domain": "acme.com"}


def _eightfold(fake_api, *names):
    fake_api["https://apply.acme.com/api/pcsx/search"] = FakeResponse({"data": {"count": len(names), "positions": [
        {"id": i, "name": n, "locations": ["Reading, United Kingdom", "Madrid, Spain"], "postedTs": 1796947200,
         "workLocationOption": "onsite"} for i, n in enumerate(names)]}})
    fake_api["https://apply.acme.com/api/pcsx/position_details"] = FakeResponse({"data": {"jobDescription": "<p>Selenium</p>"}})


def test_eightfold_reads_country_jobs_and_skips_known(fake_api):
    _eightfold(fake_api, "QA Engineer", "QA Vieja", "Cocinero")
    jobs, errors = ats.fetch({"companies": [EF], "filters": FILTERS_ES},
                             known_urls=frozenset({"https://apply.acme.com/careers/job/1"}))
    assert errors == {} and [(j.title, j.location, j.complete) for j in jobs] == [
        ("QA Engineer", "Madrid, Spain", True), ("QA Vieja", "", False)]
    assert jobs[0].posted_at.year == 2026 and jobs[0].work_mode == "onsite"


def test_eightfold_failure_keeps_title_and_link(fake_api):
    _eightfold(fake_api, "QA A", "QA B")
    fake_api["https://apply.acme.com/api/pcsx/position_details"] = FakeResponse({}, 429)
    jobs, errors = ats.fetch({"companies": [EF], "filters": FILTERS_ES})
    assert [j.complete for j in jobs] == [False, False] and "429" in errors["Acme"]


def test_moving_from_workday_to_eightfold_updates_link_and_keeps_status(tmp_path):
    conn = store.connect(tmp_path / "t.duckdb")

    def job(source, url, text):
        return build_job(title="QA Engineer", company="HP", location="Madrid, Spain", description=text, source=source,
                         source_id=source, url=url, complete=bool(text))
    store.save(conn, [job("workday", "https://w.com/1", "Selenium")], "ats")
    conn.execute("UPDATE jobs SET status = 'postulada', notes = 'n'")
    store.save(conn, [job("eightfold", "https://e.com/1", "Otro")], "ats")
    assert conn.execute("SELECT url, source, status, notes, description FROM jobs").fetchall() == [
        ("https://e.com/1", "eightfold", "postulada", "n", "Selenium")]


def test_same_company_on_two_portals_keeps_both_errors(monkeypatch):
    def falla(company, filters, known):
        raise requests.HTTPError("429")
    monkeypatch.setitem(ats.SPECIAL, "workday", falla)
    monkeypatch.setitem(ats.SPECIAL, "eightfold", falla)
    config = {"companies": [{"name": "HP", "ats": "eightfold", "id": "x"}, {"name": "HP", "ats": "workday", "id": "y"}]}
    _, errors = ats.fetch(config)
    assert set(errors) == {"HP (eightfold)", "HP (workday)"}


def test_manfred_reads_company_city_remote_and_salary(monkeypatch):
    import json
    offer = {"title": "Data Engineer", "company": "Emerald Stay", "status": "ACTIVE", "remote": 50,
             "salaryMin": 40, "salaryMax": 48, "locationsSummary": {"trimmedCities": ["Barcelona"]},
             "jsonld": json.dumps({"description": "<p>Python y SQL</p>"})}
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": {"offer": offer}}})}</script>'
    url = "https://www.getmanfred.com/ofertas-empleo/8563/eterniti-data-engineer-dic26"
    monkeypatch.setattr(ats, "_sitemap_urls", lambda root, pattern: [url, "https://www.getmanfred.com/ofertas-empleo/1/x-chef-dic26"])
    monkeypatch.setattr(ats, "_get", lambda u, *a, **k: type("R", (), {"text": page})())
    monkeypatch.setattr(ats, "allowed", lambda u: True)
    config = {"companies": [{"name": "Manfred", "ats": "manfred", "id": "x"}],
              "filters": {"title_include": ["data engineer"]}}
    jobs, errors = ats.fetch(config)
    assert not errors and len(jobs) == 1
    j = jobs[0]
    assert (j.company, j.location, j.work_mode, j.salary_min) == ("Emerald Stay", "Barcelona, Spain", "hybrid", 40000)


def test_amazon_reads_search_with_description(fake_api):
    fake_api["https://www.amazon.jobs/en/search.json"] = FakeResponse({"hits": 2, "jobs": [
        {"id_icims": "1", "title": "QA Engineer", "job_path": "/en/jobs/1/qa", "normalized_location": "Madrid, ESP",
         "posted_date": "December 15, 2026", "description": "<p>Selenium</p>", "basic_qualifications": "Python",
         "job_schedule_type": "full-time"},
        {"id_icims": "2", "title": "Cocinero", "job_path": "/en/jobs/2/c", "posted_date": "x"}]})
    jobs, errors = ats.fetch({"companies": [{"name": "Amazon", "ats": "amazon", "id": "ESP"}], "filters": FILTERS_ES})
    assert errors == {} and [(j.title, j.url, j.schedule) for j in jobs] == [
        ("QA Engineer", "https://www.amazon.jobs/en/jobs/1/qa", "full_time")]
    assert "Selenium" in jobs[0].description and jobs[0].posted_at.day == 15


def test_oracle_from_the_company_domain_with_its_country(fake_api, monkeypatch):
    host = "https://fa-x-saas.fa.ocs.oraclecloud.com"
    fake_api["https://jobs.acme.com"] = FakeResponse({}, text=f"const host = '{host}';")
    api = f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisition"
    listing = {"TotalJobsCount": 2, "locationsFacet": [{"Id": 7, "Name": "Mexico"}], "requisitionList": [
        {"Id": "1", "Title": "QA Engineer", "PrimaryLocation": "Mexico", "PostedDate": "2026-12-04", "WorkplaceType": ""},
        {"Id": "2", "Title": "Cocinero", "PrimaryLocation": "Mexico"}]}
    fake_api[f"{api}s"] = FakeResponse({"items": [listing]})
    fake_api[f"{api}Details"] = FakeResponse({"items": [
        {"ExternalDescriptionStr": "<p>Hybrid tester</p>", "skills": [{"Skill": "Selenium"}, {"Skill": "Python"}]}]})
    finders, get = [], ats.requests.get
    monkeypatch.setattr(ats.requests, "get", lambda url, **kw: finders.append((kw.get("params") or {}).get("finder", "")) or get(url, **kw))

    entry = ats.add_company("Acme", "https://jobs.acme.com/#en/sites/CX_1/jobs?selectedLocationsFacet=7")
    site = f"{host}/hcmUI/CandidateExperience/en/sites/CX_1"
    assert entry == {"name": "Acme", "ats": "oracle", "id": site, "country": "7"}
    jobs, errors = ats.fetch({"companies": [entry], "filters": FILTERS_ES})
    assert errors == {} and [(j.title, j.location, j.url) for j in jobs] == [("QA Engineer", "Mexico", f"{site}/job/1")]
    assert "Skills: Selenium, Python" in jobs[0].description and jobs[0].posted_at.day == 4
    assert all("selectedLocationsFacet=7" in f for f in finders if f.startswith("findReqs"))
    assert "Selenium" in ats.describe(jobs[0].url)

    finders.clear()                                                 # already saved: its description is not requested
    ats.fetch({"companies": [entry], "filters": FILTERS_ES}, frozenset([jobs[0].url]))
    assert not any(f.startswith("ById") for f in finders)
    with pytest.raises(ValueError, match="country"):                # no country in the URL and Spain is not there
        ats.oracle({"id": site}, {"countries": ["spain"]})


def test_local_file_overrides_boards_and_filters(tmp_path):
    ats.LOCAL.write_text("boards:\n  enabled: [usal]\nfilters:\n  countries: [portugal]\n")
    config = ats.load_config()
    assert config["boards"]["enabled"] == ["usal"] and config["filters"]["countries"] == ["portugal"]
    assert config["boards"]["jobicy_geo"] == "spain"              # what you leave out stays as in sources.yaml
