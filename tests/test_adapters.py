"""Each adapter parses saved sample responses (real captures where noted, else the documented shape)."""
from applymate.adapters import FetchContext, get_adapter
from applymate.classify import classify
from applymate.discovery import detect_boards

from conftest import FakeHttp, load_fixture

CO = {"name": "TestCo", "key": "testco"}


def ctx(settings, routes, keywords=None):
    return FetchContext(http=FakeHttp(routes), settings=settings, keywords=keywords or [])


def test_greenhouse_real_sample(settings, fields):  # captured from boards-api.greenhouse.io (Lyft)
    a = get_adapter("greenhouse")
    jobs = list(a.fetch(ctx(settings, {"boards-api.greenhouse.io": load_fixture("greenhouse_lyft.json")}),
                        {"name": "Lyft", "key": "lyft"}, {"ats": "greenhouse", "token": "lyft"}))
    assert len(jobs) == 3
    j = jobs[0]
    assert j.title and j.url.startswith("http") and j.description_html and "<" in j.description_html
    assert j.board_key == "greenhouse:lyft:lyft"
    c = classify(j, fields)
    assert c.canada and c.primary.city == "Toronto"
    us = classify(jobs[2], fields)
    assert not us.canada


def test_lever_real_sample(settings, fields):  # captured from api.lever.co (Wattpad)
    a = get_adapter("lever")
    jobs = list(a.fetch(ctx(settings, {"api.lever.co": load_fixture("lever_wattpad.json")}),
                        CO, {"ats": "lever", "token": "wattpad"}))
    assert len(jobs) == 3
    assert jobs[0].locations[0] == "Toronto, Ontario" and jobs[0].country == "CA"
    assert classify(jobs[0], fields).canada
    assert not classify(jobs[1], fields).canada


def test_ashby_real_sample(settings, fields):  # captured from api.ashbyhq.com (Wealthsimple)
    a = get_adapter("ashby")
    jobs = list(a.fetch(ctx(settings, {"api.ashbyhq.com": load_fixture("ashby_wealthsimple.json")}),
                        CO, {"ats": "ashby", "token": "wealthsimple"}))
    assert len(jobs) == 3
    c = classify(jobs[0], fields)
    assert c.canada and c.work_mode == "remote" and c.job_type == "full-time"
    assert jobs[0].pay and jobs[0].pay["period"] == "year"
    bil = classify(jobs[2], fields)
    assert any(f["flag"] == "french_required" for f in bil.flags)


def test_workday_real_sample_with_canada_facet(settings, fields):  # captured from Ciena's Workday
    first = load_fixture("workday_ciena_list.json")
    canada = load_fixture("workday_ciena_list_canada.json")
    detail = load_fixture("workday_ciena_detail.json")

    def jobs_route(url, body):
        return canada if body and body.get("appliedFacets") else first
    c = ctx(settings, {"/jobs": jobs_route, "/job/": detail})
    a = get_adapter("workday")
    board = {"ats": "workday", "tenant": "ciena", "wd": 5, "site": "Careers"}
    everywhere = list(a.fetch(c, CO, board))
    c.countries, c.http.calls[:] = ["Canada"], []
    jobs = list(a.fetch(c, CO, board))
    assert jobs and all(j.country == "CA" for j in jobs)
    assert everywhere[:len(jobs)] == jobs and len(everywhere) > len(jobs)            # Canada in full, then the newest elsewhere
    posted = [b for u, b in c.http.calls if b]
    assert posted[-1]["appliedFacets"] == {"Location_Country": ["a30a87ed25634629aa6c3958aa2b91ea"]}
    full = a.fetch_detail(c, jobs[0])
    assert full.description_html and full.url.startswith("https://ciena.wd5.myworkdayjobs.com/")
    cl = classify(full, fields)
    assert cl.canada and cl.title == detail["jobPostingInfo"]["title"]


def test_workday_keyword_mode_for_huge_boards(settings):
    settings.raw["fetch"]["workday"]["max_full_board"] = 5
    page = {"total": 999, "facets": [], "jobPostings": [
        {"title": "Data Analyst", "externalPath": "/job/Toronto-ON/Data-Analyst_R1", "locationsText": "Toronto, ON"}]}
    c = ctx(settings, {"/jobs": page}, keywords=["Data Analyst", "Nurse"])
    jobs = list(get_adapter("workday").fetch(c, CO, {"ats": "workday", "tenant": "t", "wd": 3, "site": "S"}))
    searches = [b["searchText"] for _, b in c.http.calls if b]
    assert "Data Analyst" in searches and "Nurse" in searches
    assert len(jobs) == 1  # de-duplicated across keyword searches


def test_smartrecruiters_shape(settings):  # documented public API shape
    listing = {"totalFound": 1, "content": [{"id": "744", "name": "Store Associate", "refNumber": "R9",
               "releasedDate": "2026-11-20T10:00:00.000Z", "location": {"city": "Windsor", "region": "ON",
               "country": "ca", "remote": False}, "typeOfEmployment": {"label": "Part-time"},
               "experienceLevel": {"label": "Entry Level"}, "ref": "https://api.smartrecruiters.com/v1/companies/x/postings/744"}]}
    detail = {"applyUrl": "https://jobs.smartrecruiters.com/x/744/apply", "jobAd": {"sections": {
        "jobDescription": {"title": "Job", "text": "<p>Serve customers.</p>"}}}}
    c = ctx(settings, {"/postings/744": detail, "/postings": listing})
    a = get_adapter("smartrecruiters")
    jobs = list(a.fetch(c, CO, {"ats": "smartrecruiters", "token": "x"}))
    j = a.fetch_detail(c, jobs[0])
    assert j.employment_type == "Part-time" and "Serve customers" in j.description_html
    assert j.url.endswith("/apply")


def test_html_jsonld_adapter(settings, fields):
    listing = '<a href="/careers/job/101">RN</a><a href="/careers/job/102">RPN</a><a href="/about">x</a>'
    jp = ('<script type="application/ld+json">{"@type":"JobPosting","title":"Registered Nurse - ICU",'
          '"description":"<p>Current CNO registration as a Registered Nurse is required. BLS required.</p>",'
          '"datePosted":"2026-11-28","validThrough":"2026-12-20","employmentType":"PART_TIME",'
          '"jobLocation":{"address":{"addressLocality":"Windsor","addressRegion":"ON","addressCountry":"CA"}},'
          '"baseSalary":{"currency":"CAD","value":{"minValue":42.5,"maxValue":58.1,"unitText":"HOUR"}}}</script>')
    c = ctx(settings, {"/careers/job/": jp, "/careers": listing})
    a = get_adapter("html_jsonld")
    board = {"ats": "html_jsonld", "list_url": "https://hospital.example.ca/careers", "link_pattern": r"/careers/job/\d+"}
    stubs = list(a.fetch(c, CO, board))
    assert len(stubs) == 2 and all(s.needs_detail for s in stubs)
    full = a.fetch_detail(c, stubs[0])
    cl = classify(full, fields)
    assert cl.field == "healthcare-nursing" and cl.job_type == "part-time"
    assert cl.deadline == "2026-12-20" and cl.pay["period"] == "hour"
    assert {x["name"] for x in cl.credentials} >= {"RN", "BLS"}


def test_workable_and_bamboohr_shapes(settings):
    wk = {"jobs": [{"title": "Warehouse Associate", "shortcode": "AB12", "employment_type": "Full-time",
                    "telecommuting": False, "url": "https://apply.workable.com/x/j/AB12/",
                    "locations": [{"country": "Canada", "countryCode": "CA", "city": "Mississauga", "region": "Ontario"}],
                    "description": "<p>Forklift certification required.</p>", "published_on": "2026-11-30"}]}
    jobs = list(get_adapter("workable").fetch(ctx(settings, {"apply.workable.com": wk}), CO,
                                              {"ats": "workable", "token": "x"}))
    assert jobs[0].locations == ["Mississauga, Ontario, Canada"]
    bb = {"result": [{"id": "7", "jobOpeningName": "Bookkeeper", "employmentStatusLabel": "Part-Time",
                      "location": {"city": "London", "state": "Ontario"}, "isRemote": None}]}
    jobs = list(get_adapter("bamboohr").fetch(ctx(settings, {"bamboohr.com": bb}), CO, {"ats": "bamboohr", "token": "x"}))
    assert jobs[0].title == "Bookkeeper" and jobs[0].needs_detail


def test_oracle_shape(settings):
    data = {"items": [{"TotalJobsCount": 1, "requisitionList": [{"Id": "55", "Title": "Lineworker Apprentice",
            "PostedDate": "2026-11-25", "PrimaryLocation": "Toronto, ON, Canada", "PrimaryLocationCountry": "CA",
            "ShortDescriptionStr": "Apprenticeship", "secondaryLocations": []}]}]}
    jobs = list(get_adapter("oracle").fetch(ctx(settings, {"recruitingCEJobRequisitions": data}), CO,
                                            {"ats": "oracle", "host": "x.fa.ca2.oraclecloud.com", "site": "CX_1"}))
    assert jobs[0].url.endswith("/sites/CX_1/job/55") and jobs[0].country == "CA"


def test_aggregators_off_by_default_and_terms_gate(settings):
    from applymate.adapters.base import AdapterError
    for name in ("adzuna", "indeed", "linkedin"):
        try:
            list(get_adapter(name).fetch(ctx(settings, {}), {"name": name, "key": name}, {"ats": name}))
            assert False
        except AdapterError as e:
            assert "skipped" in str(e) or "disabled" in str(e)


def test_discovery_detects_boards():
    html = """
      <a href="https://rbc.wd3.myworkdayjobs.com/en-US/RBCGLOBAL1">Jobs</a>
      <a href="https://rbc.wd3.myworkdayjobs.com/Campus">Students</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>
      <a href="https://jobs.lever.co/acme-co/123">x</a>
      <a href="https://careers-acme.icims.com/jobs/search">icims</a>
      <a href="https://jobs.ashbyhq.com/acme">ashby</a>
      <a href="https://abcd.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/requisitions">o</a>
      <a href="https://recruiting.ultipro.com/ACM1001ACME/JobBoard/2d8d6a1e-1111-2222-3333-444455556666/">u</a>
    """
    boards = detect_boards(html, "https://acme.ca/careers")
    kinds = {(b["ats"], b.get("site") or b.get("token") or b.get("host")) for b in boards}
    assert ("workday", "RBCGLOBAL1") in kinds and ("workday", "Campus") in kinds
    assert ("greenhouse", "acme") in kinds and ("lever", "acme-co") in kinds and ("ashby", "acme") in kinds
    assert ("icims", "careers-acme.icims.com") in kinds
    assert any(b["ats"] == "oracle" and b["site"] == "CX_1" for b in boards)
    assert any(b["ats"] == "ultipro" for b in boards)
    campus = next(b for b in boards if b.get("site") == "Campus")
    assert campus["kind"] == "early-talent"


def test_adzuna_documented_shape_budget_and_keys(settings, monkeypatch):
    from applymate.adapters.base import AdapterError
    a = get_adapter("adzuna")
    board = {"ats": "adzuna"}
    co = {"name": "Adzuna", "key": "adzuna"}
    try:                                                      # off by default
        list(a.fetch(ctx(settings, {}), co, board)); assert False
    except AdapterError as e:
        assert "disabled" in str(e)
    settings.raw["aggregators"]["adzuna"] = {"enabled": True, "max_calls": 3, "pages_per_keyword": 2,
                                             "results_per_page": 2}
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    try:                                                      # no keys -> clear message
        list(a.fetch(ctx(settings, {}), co, board)); assert False
    except AdapterError as e:
        assert "ADZUNA_APP_ID" in str(e)
    monkeypatch.setenv("ADZUNA_APP_ID", "id1"); monkeypatch.setenv("ADZUNA_APP_KEY", "k1")
    page = {"results": [
        {"id": 111, "title": "<strong>Data</strong> Analyst", "description": "Use <b>SQL</b> daily.",
         "redirect_url": "https://www.adzuna.ca/land/ad/111", "created": "2026-12-05T10:00:00Z",
         "company": {"display_name": "Maple Co"}, "location": {"display_name": "Toronto, Ontario",
         "area": ["Canada", "Ontario", "Toronto"]}, "salary_min": 60000, "salary_max": 70000,
         "contract_time": "full_time", "category": {"label": "IT Jobs"}},
        {"id": 112, "title": "Barista", "description": "Coffee.", "redirect_url": "https://www.adzuna.ca/land/ad/112",
         "company": {"display_name": "Bean"}, "location": {"area": ["Canada", "Quebec"]}, "contract_time": "part_time"}]}
    c = ctx(settings, {"api.adzuna.com": page}, keywords=["data analyst", "barista"])
    jobs = list(a.fetch(c, co, board))
    assert len(c.http.calls) == 3                             # stopped at max_calls
    j = jobs[0]
    assert (j.title, j.company, j.locations, j.employment_type) == ("Data Analyst", "Maple Co", ["Toronto, Ontario"], "full-time")
    assert j.pay["period"] == "year" and j.posted_at == "2026-12-05" and not j.is_employer_ats
    assert jobs[1].locations == ["Quebec"] and jobs[1].employment_type == "part-time"
    assert all("k1" not in u for u, _ in c.http.calls)        # keys go in params, never the URL


def test_redact_hides_api_keys():
    from applymate.http import redact
    assert redact("GET /x?app_id=abc&app_key=SECRET&what=a") == "GET /x?app_id=***&app_key=***&what=a"


def test_sitemap_jsonld_reads_every_posting_from_the_employer_sitemap(settings):
    idx = ('<sitemapindex><sitemap><loc>https://jobs.x.com/ca/en/sitemap1.xml</loc></sitemap></sitemapindex>')
    sm = ('<urlset><url><loc>https://jobs.x.com/ca/en/job/R1EXT/Data-Analyst</loc></url>'
          '<url><loc>https://jobs.x.com/ca/en/job/R2EXT/Teller</loc></url>'
          '<url><loc>https://jobs.x.com/ca/en/about-us</loc></url></urlset>')
    page = ('<script type="application/ld+json">{"@type":"JobPosting","title":"Data Analyst",'
            '"datePosted":"2026-12-01","description":"<p>SQL</p>","jobLocation":{"@type":"Place","address":'
            '{"addressLocality":"Toronto","addressRegion":"ON","addressCountry":"CA"}}}</script>')
    c = ctx(settings, {"sitemap_index.xml": idx, "sitemap1.xml": sm, "/job/R1EXT": page})
    a = get_adapter("sitemap_jsonld")
    board = {"ats": "sitemap_jsonld", "sitemap_url": "https://jobs.x.com/ca/en/sitemap_index.xml", "link_pattern": "/job/"}
    jobs = list(a.fetch(c, CO, board))
    assert [j.external_id for j in jobs] == ["R1EXT", "R2EXT"] and all(j.needs_detail for j in jobs)
    j = a.fetch_detail(c, jobs[0])
    assert (j.title, j.external_id, j.posted_at) == ("Data Analyst", "R1EXT", "2026-12-01")
    assert j.url == "https://jobs.x.com/ca/en/job/R1EXT/Data-Analyst" and "Toronto" in j.locations[0]
    settings.raw.setdefault("fetch", {}).setdefault("html", {})["max_new_details"] = 1   # budget for new pages
    assert len(list(a.fetch(c, CO, board))) == 1


def test_amazon_jobs_shape(settings):  # documented public search.json shape (amazon.jobs)
    page = {"hits": 1, "jobs": [{"id_icims": "3001", "title": "Area Manager II", "city": "Bolton", "state": "ON",
            "country_code": "CAN", "posted_date": "December  7, 2026", "job_path": "/en/jobs/3001/area-manager-ii",
            "description": "<p>Lead a team.</p>", "basic_qualifications": "- Bachelor's degree",
            "job_schedule_type": "full-time", "is_intern": False, "job_category": "Operations"}]}
    c = ctx(settings, {"amazon.jobs": page})
    j = list(get_adapter("amazon").fetch(c, {"name": "Amazon", "key": "amazon"}, {"ats": "amazon", "country": "CAN"}))[0]
    assert (j.title, j.locations, j.posted_at, j.external_id) == ("Area Manager II", ["Bolton, ON"], "2026-12-07", "3001")
    assert j.url == "https://www.amazon.jobs/en/jobs/3001/area-manager-ii" and "Bachelor" in j.description_html


def test_taleo_legacy_list_reads_all_pages(settings):  # shape captured from hhsc.taleo.net (older Taleo)
    from urllib.parse import quote

    def rec(rid, title, num, loc, posted, closing):
        return [rid, title, rid, title] + [rid] * 5 + ["Part-time", num, loc, "false", "", "", "", "", "Juravinski Hospital",
                                                       "CUPE 7800", "SURG", posted, closing, "Apply"]

    def history(recs, total):
        parts = ["ftlx0", "jobsearch_processSearchInitialHistory", "listRequisition", "rlPager", "false"]
        for r in recs:
            parts += r
        parts += [f"Search Results ({total} jobs found)"]
        return "!|!".join(quote(p, safe=" ,()-") for p in parts)

    p1 = [rec("770940", "Clerk 1", "128184", "Ontario-Hamilton", "Dec 4, 2026", "Dec 10, 2026")]
    p2 = [rec("769711", "Portfolio Manager", "127856", "Ontario-Hamilton", "Dec 3, 2026", "Dec 17, 2026")]
    search = f'<html><input type="hidden" id="initialHistory" name="initialHistory" value="{history(p1, 2)}" /></html>'
    detail = ('<input type="hidden" id="initialHistory" value="a!|!' + quote("!*!<p>Unit summary\\: surgery</p>") +
              '!|!' + quote("!*!<p>Qualifications\\: RPN in good standing with CNO, two years experience.</p>") + '" />')

    class Http(FakeHttp):
        def post(self, url, **kw):
            from conftest import FakeResponse
            page = kw["data"]["rlPager.currentPage"]
            return FakeResponse(url, history(p1 if page == "1" else p2, 2))

    c = FetchContext(http=Http({"jobsearch.ftl": search, "jobdetail.ftl": detail}), settings=settings)
    a = get_adapter("taleo")
    jobs = list(a.fetch(c, {"name": "HHS", "key": "hhs"}, {"ats": "taleo", "host": "hhsc.taleo.net", "section": "1"}))
    assert [(j.external_id, j.title) for j in jobs] == [("128184", "Clerk 1"), ("127856", "Portfolio Manager")]
    j = jobs[0]
    assert j.locations == ["Hamilton, Ontario"] and (j.posted_at, j.deadline) == ("2026-12-04", "2026-12-10")
    assert j.url == "https://hhsc.taleo.net/careersection/1/jobdetail.ftl?job=128184&lang=en"
    d = a.fetch_detail(c, j)
    assert "Unit summary: surgery" in d.description_html and "\\:" not in d.description_html


def test_taleo_retired_section_is_reported(settings):
    from applymate.adapters.base import AdapterError
    c = ctx(settings, {"jobsearch.ftl": "<html><title>Career Section Unavailable</title>Career Section Unavailable</html>"})
    try:
        list(get_adapter("taleo").fetch(c, CO, {"ats": "taleo", "host": "x.taleo.net", "section": "a"})); assert False
    except AdapterError as e:
        assert "retired" in str(e)


def test_internlist_sitemap_jobs_and_canada_fix(settings, fields):  # page captured from intern-list.com
    from applymate.adapters.base import AdapterError
    a = get_adapter("internlist")
    co, board = {"name": "Internlist", "key": "internlist"}, {"ats": "internlist"}
    settings.raw["aggregators"]["internlist"] = {"enabled": False}
    try:
        list(a.fetch(ctx(settings, {}), co, board)); assert False
    except AdapterError as e:
        assert "disabled" in str(e)
    settings.raw["aggregators"]["internlist"] = {"enabled": True}
    base = "https://www.intern-list.com"
    sm = ("<urlset>"
          f"<url><loc>{base}/pm-intern-list/intern_strategy_winter_2027__at_bombardier_29046877</loc></url>"
          f"<url><loc>{base}/swe-intern-list/intern_strategy_winter_2027__at_bombardier_29046877</loc></url>"
          f"<url><loc>{base}/swe-intern-list/software_engineer_intern_at_acme_12345678</loc></url>"
          f"<url><loc>{base}/job-search-blog/internship-resume</loc></url>"
          f"<url><loc>{base}/salaries/software_engineer_intern_99999999</loc></url></urlset>")
    c = ctx(settings, {"sitemap.xml": sm, "_29046877": load_fixture("internlist_bombardier.html")})
    jobs = list(a.fetch(c, co, board))
    assert [j.external_id for j in jobs] == ["29046877", "12345678"]   # deduped, blog/salary skipped
    assert all(j.needs_detail and not j.is_employer_ats for j in jobs)
    j = a.fetch_detail(c, jobs[0])
    assert j.company == "Bombardier" and j.title.startswith("Intern, Aftermarket Product Strategy")
    assert j.locations == ["Dorval, QC, Canada"] and j.country == "Canada"   # site says "US"
    assert j.posted_at == "2026-10-31" and j.extra["aggregator_url"].endswith("_29046877")
    assert classify(j, fields).canada


def test_internlist_canadian_location():
    from applymate.adapters.internlist import canadian_location
    assert canadian_location({"addressLocality": "Toronto", "addressCountry": "US"}) == "Toronto, Canada"
    assert canadian_location({"addressLocality": "Vancouver", "addressRegion": "BC"}) == "Vancouver, BC, Canada"
    assert canadian_location({"addressLocality": "Andover", "addressRegion": "MA"}) is None
    assert canadian_location({"addressLocality": "Greater Manchester"}) is None


def test_taleo_future_dates_are_not_posting_dates(settings):  # some employers show another date column
    from datetime import date, timedelta
    from types import SimpleNamespace
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()
    def posted(*dates):
        data = {"requisitionList": [{"contestNo": str(i), "column": ["Miner", "Ontario", d]} for i, d in enumerate(dates)],
                "pagingData": {"totalCount": len(dates), "pageSize": 25}}
        c = SimpleNamespace(http=SimpleNamespace(post_json=lambda *a, **k: data))
        return [j.posted_at for j in get_adapter("taleo").fetch(
            c, CO, {"ats": "taleo", "host": "x.taleo.net", "section": "2", "portal": "1"})]
    assert posted(day(-3), day(30)) == [None, None]
    assert posted(day(-3), day(-1)) == [day(-3), day(-1)]


SF_JOB = """<html><head><title>Customer Service Agent Job Details | CityofOttawa</title></head><body>Cookies! Menu
<h1><span lang="en-GB" itemprop="title" class="x">Customer Service Agent </span></h1>
<span itemprop="jobLocation" itemscope><meta itemprop="addressLocality" content="Ottawa, ON"><meta itemprop="addressRegion" content="ON">
<meta itemprop="addressCountry" content="CA"></span><meta itemprop="datePosted" content="Sat Dec 12 02:00:00 UTC 2026">
<meta itemprop="validThrough" content="Fri Jan 01 05:00:00 UTC 2027">
<div><span class="jobdescription"><p>""" + "Answer residents' questions about city services. " * 8 + """</p></span></div></body></html>"""


def test_successfactors_reads_location_from_page_markup(settings, fields):
    from applymate.adapters.successfactors import location_from
    a = get_adapter("successfactors")
    c = ctx(settings, {"/search/": '<a href="/city-jobs/job/Ottawa-Agent/1291362047/">x</a>', "/job/": SF_JOB})
    j = a.fetch_detail(c, next(iter(a.fetch(c, CO, {"ats": "successfactors", "host": "jobs.x.ca"}))))
    assert (j.title, j.locations, j.posted_at, j.deadline) == ("Customer Service Agent", ["Ottawa, ON, Canada"], "2026-12-12", "2027-01-01")
    assert classify(j, fields).canada and "Cookies" not in j.description_html
    assert not classify(type(j)(**{**j.__dict__, "locations": [location_from({"addressLocality": "San Jose", "addressRegion": "CA", "addressCountry": "US"})], "country": "US"}), fields).canada


def test_successfactors_newer_layout(settings, fields):
    from applymate.adapters.successfactors import printed_locations
    span = '<span lang="en-US" class="rtltextaligneligible">%s<br/> </span>'
    assert printed_locations(span % "Dorval, QC, CAN, H4S 1Y9") == ["Dorval, QC, Canada"]
    assert printed_locations(span % "McCook, NE, USA, 69001") == ["McCook, NE, USA"]
    assert printed_locations(span % "We build planes, trains, and more") == []
    page = ('<title>Intern Job Details | B</title><body>Menu <div class="joblayouttoken x">' + span % "Dorval, QC, CAN, H4S 1Y9"
            + "Build aircraft. " * 20 + '</div><div id="footer">Cookies</div></body>')
    c = ctx(settings, {"/search/": '<a href="/job/Dorval-Intern/77/">x</a>', "/job/": page})
    a = get_adapter("successfactors")
    j = a.fetch_detail(c, next(iter(a.fetch(c, CO, {"ats": "successfactors", "host": "jobs.x.ca"}))))
    assert classify(j, fields).canada and "Build aircraft" in j.description_html
    assert "Menu" not in j.description_html and "Cookies" not in j.description_html


def test_successfactors_falls_back_to_the_sitemap(settings):
    a = get_adapter("successfactors")
    c = ctx(settings, {"/search/": "<html>list is drawn by a script</html>",
                       "/sitemap.xml": "<urlset><url><loc>https://jobs.x.ca/job/Dorval-Welder/123/</loc></url><url><loc>https://jobs.x.ca/about/</loc></url></urlset>"})
    jobs = list(a.fetch(c, CO, {"ats": "successfactors", "host": "jobs.x.ca"}))
    assert [(j.external_id, j.needs_detail) for j in jobs] == [("123", True)]


def test_dates_published_only_on_the_job_page(settings):
    from datetime import date, timedelta
    from types import SimpleNamespace
    from applymate.adapters.icims import placeholder_date
    from applymate.models import RawJob
    page = ('<script type="application/ld+json">{"@type":"JobPosting","title":"Nurse","datePosted":"2026-12-07",'
            '"description":"<p>Care for patients at home.</p>"}</script>')
    for name in ("taleo", "jobvite"):
        raw = RawJob(source=name, company="A", board_key=f"{name}:a:b", external_id="1", title="Nurse", url="https://x/job",
                     needs_detail=True)
        assert get_adapter(name).fetch_detail(ctx(settings, {"x/job": page}), raw).posted_at == "2026-12-07"
    data = {"requisitionList": [{"contestNo": "1", "column": ["Nurse", "Ontario", "Home Care"]}], "pagingData": {}}
    c = SimpleNamespace(http=SimpleNamespace(post_json=lambda *a, **k: data))
    assert next(iter(get_adapter("taleo").fetch(
        c, CO, {"ats": "taleo", "host": "x.taleo.net", "section": "2", "portal": "1"}))).posted_at is None
    assert placeholder_date((date.today() - timedelta(days=730)).isoformat())
    assert not placeholder_date((date.today() - timedelta(days=20)).isoformat()) and not placeholder_date(None)


def test_successfactors_job_feed(settings):
    """Newer sites list nothing on the search page; their sitemap.xml is a feed with every job in it."""
    feed = ('<?xml version="1.0"?><rss xmlns:g="http://base.google.com/ns/1.0"><channel><item>'
            '<title>Analyst Intern (Summer 2027) &amp; Data (Calgary, AB, CA, T2P 1A1)</title>'
            '<description><![CDATA[&lt;p&gt;Use SQL &amp;amp; Python.&lt;/p&gt;]]></description>'
            '<link>https://jobs.acme.test/job/Calgary-Analyst-Intern-AB/123/</link><g:id>123</g:id>'
            '<g:expiration_date>2027-01-31</g:expiration_date><g:location>Calgary, AB, CA, T2P 1A1</g:location></item></channel></rss>')
    c = ctx(settings, {"sitemap.xml": feed, "/search/": "<html>jobResultsCardFields = []</html>"})
    jobs = list(get_adapter("successfactors").fetch(c, {"name": "Acme", "key": "acme"}, {"ats": "successfactors", "host": "jobs.acme.test"}))
    assert [(j.external_id, j.title, j.locations, j.needs_detail) for j in jobs] == \
        [("123", "Analyst Intern (Summer 2027) & Data", ["Calgary, AB, Canada"], False)]
    assert jobs[0].description_html == "<p>Use SQL &amp; Python.</p>" and jobs[0].deadline is None


def test_workday_asks_for_the_countries_people_picked():
    from applymate.adapters.workday import find_country_facet
    cities = [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "values": [
        {"descriptor": d, "id": d[:3]} for d in ("Toronto, ON", "McLean, VA", "Bangalore, India", "Calgary, AB")]}]}]
    assert find_country_facet(cities, ["Canada"]) == ("locations", ["Tor", "Cal"])              # a site that only filters by city
    assert find_country_facet(cities, ["India"]) == ("locations", ["Ban"])
    assert find_country_facet(cities, ["Germany"]) is None
    lands = [{"facetParameter": "Location_Country", "values": [{"descriptor": d, "id": d} for d in ("Canada", "India", "Peru")]}]
    assert find_country_facet(lands, ["Canada", "India"]) == ("Location_Country", ["Canada", "India"])


def test_job_bank(settings):
    a = get_adapter("jobbank")
    card = """<article id="article-5{n}" class="action-buttons"><a href="/jobsearch/jobposting/5{n};jsessionid=X" class="resultJobItem"><h3 class="title">
      <span class="noctitle"> software developer </span></h3><ul><li class="date">December 31, 2026 </li><li class="business">Maple &amp; Co</li>
      <li class="location"><span class="fas fa-map"></span> <span class="wb-inv">Location</span> Toronto (ON) </li></ul></a></article>"""
    page = """<span class="orig-title-label">Title posted on ZipRecruiter -
      </span>Backend Developer Co-op</span><h2 class="subtitle">Job details</h2><span class="hidden" property="description">&lt;p&gt;Build APIs in Python&lt;/p&gt;</span>
      <div class="job-posting-detail-apply">Sign in</div>"""

    class Web:
        min_interval, asked = 1.0, []

        def get(self, url, **kw):
            self.asked.append(url)
            return type("R", (), {"text": page if "/jobposting/" in url else card.format(n=1) + card.format(n=2)})
    c = ctx(settings, {})
    c.http, c.keywords, c.countries = Web(), ["Software Developer Intern"], ["Canada"]
    jobs = list(a.fetch(c, {"name": "Jobbank", "key": "jobbank"}, {"ats": "jobbank"}))
    j = jobs[0]
    assert c.http.min_interval == 5.0 and "searchstring=software+developer&" in c.http.asked[0]
    assert (j.company, j.locations, j.posted_at, j.external_id, j.is_employer_ats) == ("Maple & Co", ["Toronto, ON"], "2026-12-31", "51", False)
    a.fetch_detail(c, j)
    assert j.title == "Backend Developer Co-op" and "Build APIs in Python" in j.description_html and "Sign in" not in j.description_html
    from applymate.http import FetchError
    real = c.http.get

    def get(url, **kw):
        if "developer" in url:
            raise FetchError("timed out")
        return real(url, **kw)
    c.http.get, c.keywords = get, ["Software Developer", "Cook"]
    assert len(list(a.fetch(c, {"name": "Jobbank", "key": "jobbank"}, {"ats": "jobbank"}))) >= 2       # one slow search doesn't end the scan
    c.countries = ["India"]
    assert list(a.fetch(c, {"name": "Jobbank", "key": "jobbank"}, {"ats": "jobbank"})) == []
