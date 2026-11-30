"""Avature careers-portal scraper.

Avature is an enterprise ATS/CRM; each customer runs one or more branded
career portals, either on their own domain (careers.bain.com/jobs) or on
{company}.avature.net/{path}. There is no public JSON API — listings and
job details are server-rendered HTML with a stable theme markup, so this
scraper reads that HTML.

Portal layout (base_url = scheme://host/{avature.portal.urlPath}):

  GET {base_url}/SearchJobs/?folderOffset={n}
      10 job cards per page, regardless of any page-size parameter.
      Card title:    .article__header__text__title a[href]
      Card location: .article__header__text__subtitle
      Legend:        "1-10 of 255 results"
  GET {base_url}/FolderDetail/{slug}/{id}   (some portals: JobDetail)
      Labelled fields (.article__content__view__field__label/__value):
      "Job ID", "Work Areas", "Employment Type", "Location(s)"; the
      description is the field with no label. A JSON-LD JobPosting carries
      only title + datePosted.

Pages carry <meta name="avature.portal.*"> tags — that is what
ats_detector.py fingerprints on. The portal has an RSS feed too
(SearchJobs/feed/), but it is capped at 20 items, so it isn't used.

Detail pages are fetched only for jobs not already stored: BaseScraper never
re-parses an existing row, so fetching details for known jobs every run would
be wasted requests. A new job whose detail fetch fails is left out of this
run (and picked up on the next one) rather than stored permanently without a
description.

To add a company: `job-agent scraper add <portal url>` (auto-detected), or add
an AvatureBoard to DEFAULT_BOARDS below.
"""

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag
from sqlalchemy.orm import Session

from src.job_scrapers.base_scraper import BaseScraper

logger = logging.getLogger("jobhunter.scrapers.avature")

# Job detail URLs: .../FolderDetail/{slug}/{id} or .../JobDetail/{slug}/{id}
_DETAIL_RE = re.compile(r"/(?:FolderDetail|JobDetail)/[^/?#]+/(\d+)/?(?:[?#]|$)")
_TOTAL_RE = re.compile(r"of\s+([\d,]+)\s+results?", re.I)

_PAGE_SIZE = 10  # Avature ignores page-size params on SearchJobs
_DEFAULT_MAX_JOBS = 1000
_DETAIL_WORKERS = 4
# Wall-clock budget for detail fetches per run (all boards). A first run on a
# big portal can exceed it; the remainder is fetched on later runs.
_DETAIL_BUDGET_S = 240.0
_MAX_DESCRIPTION_CHARS = 10000

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# Requirements are the bullets under requirement-type headings only. Avature
# descriptions are free-form, and a typical Bain posting has ~28 <li> items,
# about half of them responsibilities, benefits or compensation notes, which
# would otherwise all feed skill scoring. A heading matching _STOP_HEADING
# ends a requirements section; one matching _REQ_HEADING starts one; any
# other heading (e.g. a sub-heading like "Essential") leaves the state as is.
# _STOP_HEADING is checked first: "Essential functions" is US-HR wording for
# responsibilities. Tuned on all 256 Bain postings (Nov 2026): 250 get
# requirements (avg ~14 items); the rest have no requirements list at all.
_STOP_HEADING = re.compile(
    r"what you.?ll do|responsib|tasks|in this role,? you will|day[- ]to[- ]day"
    r"|about (us|the|bain|m&a)|company|mission|great place|benefit|we offer"
    r"|working model|who you.?ll work|who you will work|position summary"
    r"|role summary|overview|essential functions|travel|compensation|salary"
    r"|equal opportunit|how to apply|perks|why join|why bain|your role|the role",
    re.I,
)
_REQ_HEADING = re.compile(
    r"about you|requir|requri|qualif|looking for|you.?ll (also )?bring"
    r"|you bring|must[- ]?have|nice[- ]to[- ]have|good[- ]to[- ]have|preferred"
    r"|skills|experience|education|knowledge|capabilit|competenc|essential"
    r"|desired|ideal candidate|who you are|personal spec|your profile"
    r"|candidate profile",
    re.I,
)
_BULLET_RE = re.compile(r"^[•·▪◦‣]\s*")
_MAX_HEADING_CHARS = 80


@dataclass
class AvatureBoard:
    """One Avature career portal."""

    company: str  # display name, e.g. "Bain & Company"
    base_url: str  # portal root, e.g. "https://careers.bain.com/jobs"
    max_jobs: int = _DEFAULT_MAX_JOBS


DEFAULT_BOARDS: List[AvatureBoard] = [
    AvatureBoard(company="Bain & Company", base_url="https://careers.bain.com/jobs"),
]


class AvatureScraper(BaseScraper):
    """Scraper for Avature-hosted career portals (server-rendered HTML)."""

    def __init__(self, session: Session, boards: Optional[List[AvatureBoard]] = None):
        super().__init__(session)
        self.boards = boards or DEFAULT_BOARDS
        self._http = requests.Session()
        self._http.headers.update(
            {
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": USER_AGENT,
            }
        )

    def _get_source_name(self) -> str:
        return "avature"

    def _fetch_jobs(self, **kwargs: Any) -> List[Dict[str, Any]]:
        db_boards = [
            AvatureBoard(
                company=c.get("company") or c["base_url"],
                base_url=c["base_url"],
                max_jobs=int(c.get("max_jobs") or _DEFAULT_MAX_JOBS),
            )
            for c in self._load_db_config()
            if c.get("base_url")
        ]
        try:
            existing: Set[str] = set(self._load_existing_ids())
        except Exception as e:
            logger.warning("Avature: could not load existing ids: %s", e)
            existing = set()

        deadline = time.monotonic() + _DETAIL_BUDGET_S
        all_raw: List[Dict[str, Any]] = []
        portals: Set[str] = set()
        for board in self.boards + db_boards:
            # A DB row for a default portal (e.g. `scraper add` on Bain's
            # URL) would otherwise list every job twice.
            if portal_key(board.base_url) in portals:
                logger.info("Avature: skipping duplicate portal %s", board.base_url)
                continue
            portals.add(portal_key(board.base_url))
            listings = self._fetch_listings(board)
            new = [
                job
                for job in listings
                if _source_job_id(board, job["job_id"]) not in existing
            ]
            details = self._fetch_details([job["apply_url"] for job in new], deadline)
            deferred = 0
            for job in listings:
                job["_board"] = board
                if _source_job_id(board, job["job_id"]) in existing:
                    all_raw.append(job)
                    continue
                detail = details.get(job["apply_url"])
                if detail is None:
                    deferred += 1
                    continue
                job["_detail"] = detail
                all_raw.append(job)
            logger.info(
                "Avature %s: %d listed, %d new, %d deferred (no detail)",
                board.company,
                len(listings),
                len(new) - deferred,
                deferred,
            )
        return all_raw

    def _fetch_listings(self, board: AvatureBoard) -> List[Dict[str, Any]]:
        base = board.base_url.rstrip("/")
        seen: Set[str] = set()
        jobs: List[Dict[str, Any]] = []
        total: Optional[int] = None
        offset = 0
        while offset < board.max_jobs:
            url = f"{base}/SearchJobs/?folderOffset={offset}"
            try:
                resp = self._http.get(url, timeout=20)
                resp.raise_for_status()
            except requests.RequestException as e:
                logger.warning(
                    "Avature listing error [%s] %s: %s", board.company, url, e
                )
                break
            if total is None:
                total = parse_total(resp.text)
            page = [
                j for j in parse_listing(resp.text, base) if j["job_id"] not in seen
            ]
            if not page:
                break
            for job in page:
                seen.add(job["job_id"])
            jobs.extend(page)
            offset += _PAGE_SIZE
        if total is not None and len(jobs) < min(total, board.max_jobs):
            logger.warning(
                "Avature %s: portal reports %d jobs but %d were listed",
                board.company,
                total,
                len(jobs),
            )
        return jobs[: board.max_jobs]

    def _fetch_details(
        self, urls: List[str], deadline: float
    ) -> Dict[str, Optional[Dict[str, Any]]]:
        def fetch(url: str) -> Optional[Dict[str, Any]]:
            if time.monotonic() > deadline:
                return None
            try:
                resp = self._http.get(url, timeout=20)
                resp.raise_for_status()
            except requests.RequestException as e:
                logger.debug("Avature detail error %s: %s", url, e)
                return None
            return parse_detail(resp.text)

        if not urls:
            return {}
        with ThreadPoolExecutor(max_workers=_DETAIL_WORKERS) as pool:
            return dict(zip(urls, pool.map(fetch, urls)))

    def _parse_job(self, raw_job: Dict[str, Any]) -> Dict[str, Any]:
        board: AvatureBoard = raw_job["_board"]
        detail: Dict[str, Any] = raw_job.get("_detail") or {}
        location = detail.get("location") or raw_job.get("location")
        return {
            "source_job_id": _source_job_id(board, raw_job["job_id"]),
            "title": raw_job["title"],
            "company": board.company,
            "apply_url": raw_job["apply_url"],
            "department": detail.get("department"),
            "location": location,
            "remote": _parse_remote(location),
            "country": None,  # multi-city strings; let the base class infer
            "salary_min": None,
            "salary_max": None,
            "description": detail.get("description"),
            "requirements": detail.get("requirements"),
            "nice_to_haves": None,
            "posted_date": detail.get("posted_date"),
            "source_type": "company_portal",
        }


# ── HTML parsing (module-level so tests and ats_detector can reuse them) ──────


def parse_listing(html: str, base_url: str) -> List[Dict[str, Any]]:
    """Job cards on a SearchJobs page → [{job_id, title, location, apply_url}]."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for link in soup.select(".article__header__text__title a[href]"):
        apply_url = urljoin(base_url.rstrip("/") + "/", str(link["href"]))
        match = _DETAIL_RE.search(apply_url)
        title = _clean(link.get_text(" ", strip=True))
        if not match or not title or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        header = link.find_parent(class_="article__header__text")
        subtitle = (
            header.select_one(".article__header__text__subtitle") if header else None
        )
        if subtitle is not None and subtitle.find("span") is not None:
            subtitle = subtitle.find("span")
        jobs.append(
            {
                "job_id": match.group(1),
                "title": title,
                "location": (
                    _clean(subtitle.get_text(" ", strip=True)) if subtitle else None
                ),
                "apply_url": apply_url,
            }
        )
    return jobs


def parse_total(html: str) -> Optional[int]:
    """The "1-10 of 255 results" legend → 255, or None if absent."""
    soup = BeautifulSoup(html, "html.parser")
    legend = soup.select_one(".list-controls__text__legend")
    match = _TOTAL_RE.search(legend.get_text(" ", strip=True)) if legend else None
    return int(match.group(1).replace(",", "")) if match else None


def parse_detail(html: str) -> Dict[str, Any]:
    """A job detail page → department/location/description/requirements/date."""
    soup = BeautifulSoup(html, "html.parser")
    labelled: Dict[str, str] = {}
    body_parts: List[str] = []
    requirements: List[str] = []
    for field in soup.select(".article__content__view__field"):
        label = field.select_one(".article__content__view__field__label")
        value = field.select_one(".article__content__view__field__value") or field
        if label is not None:
            labelled[_clean(label.get_text(" ", strip=True)).lower()] = _clean(
                value.get_text(" ", strip=True)
            )
            continue
        text = _clean(value.get_text(" ", strip=True))
        if text:
            body_parts.append(text)
        requirements.extend(_requirements(value))

    description = " ".join(body_parts)[:_MAX_DESCRIPTION_CHARS] or None
    return {
        "department": labelled.get("work areas") or None,
        "location": labelled.get("location(s)") or labelled.get("location") or None,
        "description": description,
        "requirements": requirements or None,
        "posted_date": _posted_date(soup),
    }


def _requirements(body: Tag) -> List[str]:
    """Bullet items under requirement-type headings (see _REQ_HEADING).

    Walks block elements in document order. Bullets are <li> items, or
    paragraphs starting with a bullet character (some postings are pasted
    from Word that way). A heading is a short paragraph not ending in
    sentence punctuation; bold isn't reliable — many Bain headings are plain.
    """
    items: List[str] = []
    in_section = False
    for el in body.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "li"]):
        if el.name == "li":
            if in_section and el.find_parent("li") is None:
                text = _clean(el.get_text(" ", strip=True))
                if text:
                    items.append(text)
            continue
        if el.find_parent("li") is not None:
            continue
        is_leaf = el.find(["p", "div", "ul", "ol", "li"]) is None
        if not is_leaf:
            continue
        text = _clean(el.get_text(" ", strip=True))
        if _BULLET_RE.match(text):
            if in_section:
                items.append(_BULLET_RE.sub("", text))
            continue
        is_heading = 0 < len(text) <= _MAX_HEADING_CHARS and not re.search(
            r"[.!?]$", text
        )
        if not is_heading:
            continue
        if _STOP_HEADING.search(text):
            in_section = False
        elif _REQ_HEADING.search(text):
            in_section = True
    return items


def _posted_date(soup: BeautifulSoup) -> Optional[datetime]:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and data.get("datePosted"):
            return _parse_date(str(data["datePosted"]))
    return None


def _parse_date(value: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_remote(location: Optional[str]) -> Optional[str]:
    """Avature portals have no workplace field; only an explicit "Remote"
    location is trusted. Anything else is unknown, not on-site."""
    if location and re.search(r"\bremote\b", location, re.I):
        return "remote"
    return None


def portal_key(base_url: str) -> str:
    """Stable identity of a portal: host + path, no scheme or trailing slash.

    Job IDs are keyed on this, not on the company display name, which
    differs between DEFAULT_BOARDS ("Bain & Company") and `scraper add`
    ("Bain") and can be edited in a DB row — either would re-key every job.
    """
    parsed = urlparse(base_url)
    return f"{(parsed.hostname or '').lower()}{parsed.path.rstrip('/')}"


def _source_job_id(board: AvatureBoard, job_id: str) -> str:
    return f"{portal_key(board.base_url)}:{job_id}"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
