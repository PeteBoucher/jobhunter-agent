"""Tests for the Avature career-portal scraper."""

from datetime import datetime
from unittest.mock import MagicMock

import requests

from src.job_scrapers.avature_scraper import (
    AvatureBoard,
    AvatureScraper,
    parse_detail,
    parse_listing,
    parse_total,
)
from src.job_scrapers.base_scraper import validate_job_batch, validate_parsed_job

BASE = "https://careers.bain.com/jobs"
BOARD = AvatureBoard(company="Bain & Company", base_url=BASE)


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
  <div class="article__content__view__field form__item--odd">
    <div class="article__content__view__field__label">Job ID</div>
    <div class="article__content__view__field__value">107538</div>
  </div>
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
      <p><strong>COMPANY PROFILE</strong></p><p>We help   clients.</p>
      <ul><li>3+ years of accounting</li><li> Fluent English </li><li></li></ul>
    </div>
  </div>
  <script type="application/ld+json">
    {"@context":"https://schema.org/","@type":"JobPosting",
     "title":"Accountant, KL","datePosted":"2026-07-27"}
  </script>
</body></html>"""


def _resp(text: str) -> MagicMock:
    resp = MagicMock()
    resp.text = text
    resp.raise_for_status = MagicMock()
    return resp


def _scraper(pages, details=None, existing=()):
    """pages: {offset: html}; details: {url: html} (missing → HTTP error)."""
    details = details or {}

    def get(url, timeout=None):
        if "/SearchJobs/" in url:
            offset = int(url.rsplit("folderOffset=", 1)[1])
            return _resp(pages.get(offset, _listing("")))
        if url in details:
            return _resp(details[url])
        raise requests.ConnectionError("boom")

    scraper = AvatureScraper(MagicMock(), boards=[BOARD])
    scraper._http = MagicMock()
    scraper._http.get.side_effect = get
    scraper._load_db_config = MagicMock(return_value=[])
    scraper._load_existing_ids = MagicMock(return_value=set(existing))
    return scraper


# ── parsing ───────────────────────────────────────────────────────────────────


def test_parse_listing_reads_each_card_once():
    jobs = parse_listing(
        _listing(_card("1", "Analyst") + _card("2", "Manager", "Boston, Chicago")),
        BASE,
    )
    assert [(j["job_id"], j["title"], j["location"]) for j in jobs] == [
        ("1", "Analyst", "Lisbon"),
        ("2", "Manager", "Boston, Chicago"),
    ]
    assert jobs[0]["apply_url"] == f"{BASE}/FolderDetail/Analyst/1"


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


def test_parse_total():
    assert parse_total(_listing("", total=255)) == 255
    assert parse_total(_listing("", total="1,204")) == 1204
    assert parse_total("<html></html>") is None


def test_parse_detail():
    detail = parse_detail(DETAIL)
    assert detail["department"] == "Finance"
    assert detail["location"] == "Kuala Lumpur, Warsaw"
    assert detail["description"] == (
        "COMPANY PROFILE We help clients. 3+ years of accounting Fluent English"
    )
    assert detail["requirements"] == ["3+ years of accounting", "Fluent English"]
    assert detail["posted_date"] == datetime(2026, 7, 27)


def test_parse_detail_without_fields_is_all_none():
    detail = parse_detail("<html><body>Nothing here</body></html>")
    assert set(detail.values()) == {None}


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
    scraper = _scraper(pages, details, existing={"bain-company:1"})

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


def test_parse_job_matches_contract():
    pages = {0: _listing(_card("107538", "Accountant", "Kuala Lumpur"))}
    details = {f"{BASE}/FolderDetail/Accountant/107538": DETAIL}
    scraper = _scraper(pages, details)

    parsed = [scraper._parse_job(r) for r in scraper._fetch_jobs()]

    job = parsed[0]
    assert validate_parsed_job(job) == []
    assert validate_job_batch(parsed) == []
    assert job["source_job_id"] == "bain-company:107538"
    assert job["company"] == "Bain & Company"
    assert job["title"] == "Accountant"
    assert job["location"] == "Kuala Lumpur, Warsaw"  # detail beats card
    assert job["department"] == "Finance"
    assert job["remote"] is None
    assert job["country"] is None
    assert job["source_type"] == "company_portal"
    assert isinstance(job["posted_date"], datetime)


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
