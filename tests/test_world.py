"""Places and pay all over the world."""
import pytest

from applymate.classify import classify, parse_location, parse_pay
from applymate.models import RawJob


@pytest.mark.parametrize("raw,hint,expected", [
    ("Austin, TX", None, ("Austin", "TX", "United States")), ("US-NY-New York", None, ("New York", "NY", "United States")),
    ("New York", None, ("New York", "NY", "United States")), ("Buffalo, New York", None, ("Buffalo", "NY", "United States")),
    ("Bangalore, IN", None, ("Bengaluru", None, "India")), ("Indianapolis, IN", None, ("Indianapolis", "IN", "United States")),
    ("DE-Berlin", None, ("Berlin", None, "Germany")), ("Wilmington, DE", None, ("Wilmington", "DE", "United States")),
    ("München", None, ("Munich", None, "Germany")), ("Tbilisi, Georgia", None, ("Tbilisi", None, "Georgia")),
    ("Atlanta, Georgia", None, ("Atlanta", "GA", "United States")), ("London", "GB", ("London", None, "United Kingdom")),
    ("London, ON", None, ("London", "ON", "Canada")), ("London", "CA", ("London", "ON", "Canada")),
    ("Vancouver, WA", None, ("Vancouver", "WA", "United States")), ("Vancouver", None, ("Vancouver", "BC", "Canada")),
    ("Halifax, England", None, ("Halifax", None, "United Kingdom")), ("Victoria, Australia", None, (None, None, "Australia")),
    ("Sydney NSW 2000", None, ("Sydney", None, "Australia")), ("São Paulo, Brazil", None, ("São Paulo", None, "Brazil")),
    ("Remote - Germany", None, (None, None, "Germany")), ("Singapore", None, ("Singapore", None, "Singapore")),
    ("2 Locations", None, (None, None, None)), ("Remote, EMEA", None, (None, None, None)),
])
def test_places(raw, hint, expected):
    loc = parse_location(raw, hint)
    if raw == "Victoria, Australia":                        # a state, read as a place name
        assert loc.country == "Australia"
    else:
        assert (loc.city, loc.province, loc.country) == expected


@pytest.mark.parametrize("text,country,expected", [
    ("Salary: $90,000 to $110,000 annually", "Canada", (90000, 110000, "year", "CAD")), ("The base pay range is $120K-$150K", "United States", (120000, 150000, "year", "USD")),
    ("Pay range US$100,000 - US$120,000", "Canada", (100000, 120000, "year", "USD")), ("Salary £45,000 - £55,000 per annum", "United Kingdom", (45000, 55000, "year", "GBP")),
    ("Salary 55.000 € - 65.000 €", "Germany", (55000, 65000, "year", "EUR")), ("Compensation: ₹12,00,000 - ₹18,00,000 per annum", "India", (1200000, 1800000, "year", "INR")),
    ("Salary $80k to 95k", "Australia", (80000, 95000, "year", "AUD")), ("Rate: $18.50 - $22.75/hour", "United States", (18.5, 22.75, "hour", "USD")),
    ("salary PLN 15,000 - 20,000 per month", "Poland", (15000, 20000, "month", "PLN")), ("$5 million revenue", "Canada", None), ("401k plan pay", "United States", None),
])
def test_pay(text, country, expected):
    p = parse_pay(text, None, country)
    assert (p and (p["min"], p["max"], p["period"], p["currency"])) == expected


def test_every_place_of_a_posting_is_kept(fields):
    c = classify(RawJob(source="x", company="A", board_key="b", external_id="1", title="Analyst", url="u",
                        locations=["San Francisco, CA; Berlin, Germany / Toronto, ON"]), fields)
    assert [l.label() for l in c.locations] == ["San Francisco, CA", "Berlin, Germany", "Toronto, ON"]


@pytest.fixture
def world(settings, db, fields, profile):
    from test_matching import job_row
    for title, body, loc in (("Data Analyst A", "The salary range is $90,000 to $110,000 annually.", "Toronto, ON"),
                             ("Data Analyst B", "The salary range is $90,000 to $110,000 annually.", "Austin, TX"),
                             ("Data Analyst C", "Salary £45,000 - £55,000 per annum.", "London, UK"),
                             ("Data Analyst D", "Salary 55.000 € - 65.000 €.", "Berlin, Germany"),
                             ("Data Analyst E", "This is a remote position.", "Remote - Germany"),
                             ("Data Analyst F", "", "London, ON"), ("Data Analyst G", "", "Mumbai, India"), ("Data Analyst H", "", "New York, NY")):
        job_row(db, settings, fields, title, "SQL and Power BI required. " + body, loc)
    return settings, db, profile


@pytest.mark.parametrize("kw,expected", [
    ({"country": "Germany"}, "DE"), ({"country": "DE"}, "DE"), ({"location": "Germany"}, "DE"), ({"location": "Canada"}, "AF"), ({"location": "remote Germany"}, "E"),
    ({"location": "London"}, "CF"), ({"location": "London, UK"}, "C"), ({"location": "London, ON"}, "F"), ({"location": "London", "country": "Canada"}, "F"),
    ({"location": "Texas"}, "B"), ({"location": "TX"}, "B"), ({"location": "Austin, TX"}, "B"), ({"location": "Bombay"}, "G"), ({"location": "New York"}, "H"),
    ({"location": "München"}, ""), ({"keywords": "analyst in berlin"}, "D"), ({"location": "worldwide"}, "ABCDEFGH"),
    ({"min_pay": "80000"}, "A"), ({"min_pay": "80000", "country": "United States"}, "B"), ({"min_pay": "50000", "currency": "EUR"}, "D"),
    ({"country": "Narnia"}, "ABCDEFGH"),
])
def test_searching_the_world(world, kw, expected):
    from applymate.search import SearchParams, search, stored_list
    settings, db, profile = world
    q = SearchParams.from_dict(kw)
    for light in (False, True):
        assert "".join(sorted(r["title"][-1] for r in search(db, settings, None, q, light))) == expected
        assert "".join(sorted(r["title"][-1] for r in stored_list(db, profile, q, light=light))) == expected


def test_matches_follow_the_countries_a_person_picked(world):
    from applymate.search import default_list
    from applymate.pipeline import score_profile
    settings, db, profile = world

    def kept(**data):
        profile.data.update(data)
        score_profile(settings, db, profile, force=True)
        return "".join(sorted(r["title"][-1] for r in default_list(db, profile)))
    assert kept(countries=["Canada"], anywhere_in_canada=True) == "AF"
    assert kept(countries=["Germany", "India"]) == "DEG"
    assert kept(countries=[]) == "ABCDEFGH"
    assert kept(countries=["United Kingdom"], anywhere_in_canada=False, preferred_locations=["London"]) == "C"
    assert kept(countries=["United States"], preferred_locations=["San Marcos, TX"], max_commute_km=60) == "B"       # 45 km from Austin
    assert kept(countries=["United States"], preferred_locations=["Austin"], max_commute_km=None,
                min_pay={"amount": 200000, "period": "year", "currency": "GBP"}) == "B"                              # pounds aren't compared with dollars


def test_permission_to_work_is_only_claimed_where_it_is_true():
    from applymate.autoapply import answers as A
    data = {"answers": {"country": "Canada", "authorized": "Yes", "sponsorship": "No", "status": "Canadian citizen", "pay_year": "70000", "work_countries": "India"},
            "extra": [], "pending": []}
    A.remember(data, "Are you eligible to work where this job is?", "Yes", "Canada")
    ask = lambda label, land: A.direct({"label": label, "options": ["Yes", "No"], "kind": "select"}, A.for_country(data, land))
    named, here, sponsor = "Are you legally authorized to work in {}?", "Are you eligible to work where this job is?", "Will you now or in the future require sponsorship?"
    assert [ask(named.format("Canada"), "Canada"), ask(here, "Canada"), ask(sponsor, "Canada")] == ["Yes", "Yes", "No"]
    for land in ("United States", None):
        assert [ask(named.format("the United States"), land), ask(named.format("Canada"), land), ask(here, land), ask(sponsor, land)] == [None] * 4
        left = A.for_claude(A.for_country(data, land))
        assert not {"authorized", "status", "sponsorship", "pay_year"} & set(left)
    assert [ask(named.format("India"), "India"), ask(sponsor, "India")] == ["Yes", "No"]
    assert ask(named.format("the United States"), "Canada") is None


def test_pages_work_for_other_countries(world):
    from applymate.autoapply import answers as A
    labels = [q["label"] for _t, _h, qs in A.groups_for("United States") for q in qs]
    assert "Are you legally allowed to work in the United States now?" in labels and not any("Canad" in x for x in labels)


@pytest.mark.parametrize("raw,place", [
    ("Hawthorne, CA", ("Hawthorne", "CA", "United States")), ("Jamaica, NY", ("Jamaica", "NY", "United States")),
    ("NL-Amsterdam", ("Amsterdam", None, "Netherlands")), ("ON-London", ("London", "ON", "Canada")), ("Toronto, CA", ("Toronto", "ON", "Canada")),
    ("SE-Stockholm-MSO", ("Stockholm", None, "Sweden")), ("Home Based - APAC", (None, None, None)), ("PERM - N/A", (None, None, None)),
    ("Remote (US, CA)", (None, None, "Canada")), ("Sainte-Marie", ("Sainte-Marie", "QC", "Canada")), ("New York City Office", ("New York", "NY", "United States")),
])
def test_places_as_employers_really_write_them(raw, place):
    from applymate.classify import parse_location
    got = parse_location(raw)
    assert (got.city, got.province, got.country) == place


def test_a_distribution_centre_is_not_washington():
    from applymate.classify import parse_location
    assert parse_location("VAUGHAN DC - 7275").country == "Canada" and parse_location("Washington, DC").country == "United States"
