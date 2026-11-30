"""Tests for the Avature career-portal scraper.

Parsing is tested against trimmed copies of real Bain pages in
tests/fixtures/avature/ (scripts/styles stripped, markup untouched), so a
markup quirk the hand-written snippets below leave out still gets exercised.
Fetch mechanics (pagination, dedup, deferral) use small synthetic pages.
"""

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import requests
from bs4 import BeautifulSoup

from src.job_scrapers.avature_scraper import (
    AvatureBoard,
    AvatureScraper,
    _requirements,
    parse_detail,
    parse_listing,
    parse_total,
    portal_key,
)
from src.job_scrapers.base_scraper import validate_job_batch, validate_parsed_job

FIXTURES = Path(__file__).parent / "fixtures" / "avature"
BASE = "https://careers.bain.com/jobs"
BOARD = AvatureBoard(company="Bain & Company", base_url=BASE)
KEY = "careers.bain.com/jobs"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _card(job_id: str, title: str, location: str = "Lisbon") -> str:
    # Mirrors the real card markup, including the share links that also
    # point at the job URL (the generated draft matched those instead).
    url = f"{BASE}/FolderDetail/{title.replace(' ', '-')}/{job_id}"
    return f"""
    <article class="article article--result">
      <div class="article__header">
        <div class="article__header__text">
          <h3 class="article__header__text__title article__header__text__title--4">
            <a href="{url}"> {title} </a>
          </h3>
          <div class="article__header__text__subtitle"><span> {location} </span></div>
        </div>
        <div class="article__header__actions">
          <a class="button button--secondary" href="{url}">Learn more</a>
          <a href="http://twitter.com/intent/tweet?url={url}">X</a>
        </div>
      </div>
    </article>"""


def _listing(cards: str, total: object = 12) -> str:
    return f"""<html><body>
      <div class="list-controls__text__legend"> 1-10
          of {total}  results </div>
      <div class="section__content">{cards}</div>
    </body></html>"""


DETAIL = """<html><body>
  <div class="article__content__view__field">
    <div class="article__content__view__field__label">Work Areas</div>
    <div class="article__content__view__field__value">Finance</div>
  </div>
  <div class="article__content__view__field">
    <div class="article__content__view__field__label">Location(s)</div>
    <div class="article__content__view__field__value">Kuala Lumpur, Warsaw</div>
  </div>
  <div class="article__content__view__field">
    <div class="article__content__view__field__value">
      <p><strong>WHAT YOU'LL DO</strong></p><ul><li>Close the books</li></ul>
      <p>About you</p><ul><li>3+ years of accounting</li><li></li></ul>
    </div>
  </div>
  <script type="application/ld+json">
    {"@context":"https://schema.org/","@type":"JobPosting",
     "title":"Accountant, KL","datePosted":"2026-07-27"}
  </script>
</body></html>"""


def _body(html: str):
    return BeautifulSoup(f"<div>{html}</div>", "html.parser").div


def _resp(text: str) -> MagicMock:
    resp = MagicMock()
    resp.text = text
    resp.raise_for_status = MagicMock()
    return resp


def _scraper(pages, details=None, existing=(), boards=None):
    """pages: {offset: html}; details: {url: html} (missing → HTTP error)."""
    details = details or {}

    def get(url, timeout=None):
        if "/SearchJobs/" in url:
            offset = int(url.rsplit("folderOffset=", 1)[1])
            return _resp(pages.get(offset, _listing("")))
        if url in details:
            return _resp(details[url])
        raise requests.ConnectionError("boom")

    scraper = AvatureScraper(MagicMock(), boards=boards or [BOARD])
    scraper._http = MagicMock()
    scraper._http.get.side_effect = get
    scraper._load_db_config = MagicMock(return_value=[])
    scraper._load_existing_ids = MagicMock(return_value=set(existing))
    return scraper


# ── parsing real Bain pages ───────────────────────────────────────────────────


def test_parse_listing_bain_fixture():
    html = _fixture("bain_search_page1.html")
    jobs = parse_listing(html, BASE)

    assert len(jobs) == 10
    assert len({j["job_id"] for j in jobs}) == 10
    assert jobs[0] == {
        "job_id": "107538",
        "title": "Accountant, General Accounting",
        "location": "Kuala Lumpur",
        "apply_url": f"{BASE}/FolderDetail/Accountant-General-Accounting-KL/107538",
    }
    assert all(j["apply_url"].endswith("/" + j["job_id"]) for j in jobs)
    assert parse_total(html) == 255


def test_parse_detail_bain_fixture():
    detail = parse_detail(_fixture("bain_detail_107538.html"))

    assert detail["department"] == "Finance"
    assert detail["location"] == "Kuala Lumpur"
    assert detail["posted_date"] == datetime(2026, 7, 27)
    assert detail["description"].startswith("COMPANY PROFILE Bain & Company")
    reqs = detail["requirements"]
    assert reqs[0] == "Strong accounting knowledge and conceptual clarity"
    # "KEY TASKS AND RESPONSIBILITIES" bullets are not requirements.
    assert "Lead reconciliations of client expenses across APAC region" not in reqs


def test_parse_detail_bain_fixture_scopes_requirements():
    """110664 has responsibilities, required/preferred qualifications,
    certifications, and US compensation bullet lists — only the
    qualification and certification bullets are requirements."""
    detail = parse_detail(_fixture("bain_detail_110664.html"))
    reqs = detail["requirements"]

    assert len(reqs) == 18
    assert reqs[0].startswith("Experience: 3–5 years of hands-on experience")
    assert not any(r.startswith("Own and continuously improve") for r in reqs)
    assert not any("salary" in r.lower() or "bonus" in r.lower() for r in reqs)


def test_parse_detail_without_fields_is_all_none():
    detail = parse_detail("<html><body>Nothing here</body></html>")
    assert set(detail.values()) == {None}


# ── synthetic parsing edge cases ──────────────────────────────────────────────


def test_parse_listing_resolves_relative_links_and_jobdetail():
    html = _listing(
        '<div class="article__header__text">'
        '<h3 class="article__header__text__title">'
        '<a href="/careers/JobDetail/Data-Engineer/77">Data Engineer</a></h3></div>'
    )
    jobs = parse_listing(html, "https://acme.avature.net/careers")
    assert jobs[0]["job_id"] == "77"
    assert (
        jobs[0]["apply_url"]
        == "https://acme.avature.net/careers/JobDetail/Data-Engineer/77"
    )
    assert jobs[0]["location"] is None


def test_parse_listing_location_reads_the_span_only():
    html = _listing(
        '<div class="article__header__text">'
        '<h3 class="article__header__text__title">'
        f'<a href="{BASE}/FolderDetail/A/1">A</a></h3>'
        '<div class="article__header__text__subtitle">'
        "<span>Madrid</span> Posted 3 days ago</div></div>"
    )
    assert parse_listing(html, BASE)[0]["location"] == "Madrid"


def test_parse_total_with_thousands_separator():
    assert parse_total(_listing("", total="1,204")) == 1204
    assert parse_total("<html></html>") is None


def test_parse_detail_synthetic():
    detail = parse_detail(DETAIL)
    assert detail["department"] == "Finance"
    assert detail["location"] == "Kuala Lumpur, Warsaw"
    assert detail["description"] == (
        "WHAT YOU'LL DO Close the books About you 3+ years of accounting"
    )
    assert detail["requirements"] == ["3+ years of accounting"]
    assert detail["posted_date"] == datetime(2026, 7, 27)


def test_requirements_sub_headings_keep_the_section_open():
    body = _body(
        "<p>QUALIFICATIONS/CAPABILITIES</p>"
        "<p>Essential</p><ul><li>CPA</li></ul>"
        "<p>Desired but not essential</p><ul><li>SAP</li></ul>"
        "<p>Revenue Operations</p><ul><li>Excel</li></ul>"
        "<p>WORKING MODEL</p><ul><li>Hybrid, 3 days in office</li></ul>"
    )
    assert _requirements(body) == ["CPA", "SAP", "Excel"]


def test_requirements_essential_functions_are_responsibilities():
    body = _body(
        "<p>Essential functions</p><ul><li>Run payroll</li></ul>"
        "<p>Required:</p><ul><li>3 years payroll</li></ul>"
    )
    assert _requirements(body) == ["3 years payroll"]


def test_requirements_bullet_paragraphs_and_long_lines():
    body = _body(
        "<p>About you</p>"
        "<p>• Fluent English</p>"
        "<p>We expect strong skills in modelling and a structured approach to"
        " problem solving across every workstream you join</p>"
        "<p>· Strong Excel</p>"
        "<p>What you'll do</p><p>• Build models</p>"
    )
    assert _requirements(body) == ["Fluent English", "Strong Excel"]


def test_requirements_none_without_a_requirements_heading():
    body = _body("<p>WHAT YOU'LL DO</p><ul><li>Build things</li></ul>")
    assert _requirements(body) == []
    assert (
        parse_detail(
            f"""<div class="article__content__view__field">
        <div class="article__content__view__field__value">{body}</div></div>"""
        )["requirements"]
        is None
    )


def test_portal_key_ignores_scheme_case_and_trailing_slash():
    assert portal_key("https://careers.bain.com/jobs") == KEY
    assert portal_key("http://Careers.Bain.com/jobs/") == KEY
    assert portal_key("https://acme.avature.net/") == "acme.avature.net"


# ── fetch + parse ─────────────────────────────────────────────────────────────


def test_fetch_paginates_until_an_empty_page():
    pages = {
        0: _listing("".join(_card(str(i), f"Job {i}") for i in range(10))),
        10: _listing(_card("10", "Job 10") + _card("11", "Job 11")),
    }
    details = {f"{BASE}/FolderDetail/Job-{i}/{i}": DETAIL for i in range(12)}
    scraper = _scraper(pages, details)

    raw = scraper._fetch_jobs()

    assert [r["job_id"] for r in raw] == [str(i) for i in range(12)]
    listing_calls = [
        c.args[0] for c in scraper._http.get.call_args_list if "SearchJobs" in c.args[0]
    ]
    assert listing_calls == [
        f"{BASE}/SearchJobs/?folderOffset=0",
        f"{BASE}/SearchJobs/?folderOffset=10",
        f"{BASE}/SearchJobs/?folderOffset=20",
    ]


def test_fetch_stops_when_a_page_repeats():
    """A portal that ignores folderOffset would otherwise loop to max_jobs."""
    page = _listing(_card("1", "Analyst"))
    scraper = _scraper({0: page, 10: page}, {f"{BASE}/FolderDetail/Analyst/1": DETAIL})
    assert len(scraper._fetch_jobs()) == 1
    assert scraper._http.get.call_count == 3  # 2 listing pages + 1 detail


def test_fetch_skips_details_for_known_jobs():
    pages = {0: _listing(_card("1", "Analyst") + _card("2", "Manager"))}
    details = {f"{BASE}/FolderDetail/Manager/2": DETAIL}
    scraper = _scraper(pages, details, existing={f"{KEY}:1"})

    raw = scraper._fetch_jobs()

    fetched = [c.args[0] for c in scraper._http.get.call_args_list]
    assert f"{BASE}/FolderDetail/Analyst/1" not in fetched
    # The known job is still returned so scrape() refreshes its scraped_at.
    assert [r["job_id"] for r in raw] == ["1", "2"]
    assert "_detail" not in raw[0]


def test_new_job_with_failed_detail_is_deferred():
    """Stored rows are never re-parsed, so a new job is left for the next run
    rather than stored without a description."""
    pages = {0: _listing(_card("1", "Analyst") + _card("2", "Manager"))}
    details = {f"{BASE}/FolderDetail/Manager/2": DETAIL}  # Analyst → error
    scraper = _scraper(pages, details)

    assert [r["job_id"] for r in scraper._fetch_jobs()] == ["2"]


def test_db_config_boards_are_scraped():
    scraper = _scraper({})
    scraper._load_db_config = MagicMock(
        return_value=[
            {"base_url": "https://acme.avature.net/careers", "company": "Acme"},
            {"company": "No URL"},
        ]
    )
    scraper._fetch_jobs()
    urls = [c.args[0] for c in scraper._http.get.call_args_list]
    assert "https://acme.avature.net/careers/SearchJobs/?folderOffset=0" in urls


def test_db_row_for_a_default_portal_is_not_scraped_twice():
    """`scraper add` on Bain's URL stores company "Bain" for the portal that
    DEFAULT_BOARDS already has as "Bain & Company"."""
    pages = {0: _listing(_card("1", "Analyst"))}
    scraper = _scraper(pages, {f"{BASE}/FolderDetail/Analyst/1": DETAIL})
    scraper._load_db_config = MagicMock(
        return_value=[{"base_url": "https://careers.bain.com/jobs/", "company": "Bain"}]
    )

    raw = scraper._fetch_jobs()

    assert [r["_board"].company for r in raw] == ["Bain & Company"]


def test_source_job_id_does_not_depend_on_company_name():
    raw = {
        "job_id": "107538",
        "title": "Accountant",
        "location": None,
        "apply_url": f"{BASE}/FolderDetail/Accountant/107538",
    }
    renamed = AvatureBoard(company="Bain", base_url=BASE + "/")
    scraper = AvatureScraper(MagicMock(), boards=[BOARD])
    ids = {
        scraper._parse_job({**raw, "_board": board})["source_job_id"]
        for board in (BOARD, renamed)
    }
    assert ids == {f"{KEY}:107538"}


def test_parse_job_matches_contract():
    pages = {0: _listing(_card("107538", "Accountant", "Kuala Lumpur"))}
    details = {
        f"{BASE}/FolderDetail/Accountant/107538": _fixture("bain_detail_110664.html")
    }
    scraper = _scraper(pages, details)

    parsed = [scraper._parse_job(r) for r in scraper._fetch_jobs()]

    job = parsed[0]
    assert validate_parsed_job(job) == []
    assert validate_job_batch(parsed) == []
    assert job["source_job_id"] == f"{KEY}:107538"
    assert job["company"] == "Bain & Company"
    assert job["title"] == "Accountant"
    assert job["location"] == "Boston, Chicago, Dallas"  # detail beats card
    assert job["department"] == "Technology & Engineering"
    assert job["remote"] is None
    assert job["country"] is None
    assert job["source_type"] == "company_portal"
    assert isinstance(job["posted_date"], datetime)
    assert isinstance(job["requirements"], list)


def test_parse_job_without_detail_uses_card_location():
    raw = {
        "job_id": "9",
        "title": "Remote Analyst",
        "location": "Remote - Europe",
        "apply_url": f"{BASE}/FolderDetail/Remote-Analyst/9",
        "_board": BOARD,
    }
    job = AvatureScraper(MagicMock(), boards=[BOARD])._parse_job(raw)
    assert job["location"] == "Remote - Europe"
    assert job["remote"] == "remote"
    assert job["description"] is None
    assert validate_parsed_job(job) == []
