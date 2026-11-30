"""ATS platform detection from a careers URL.

Given a URL (or a careers page URL), returns the source_name and a config dict
suitable for inserting into the scraper_config table.

Detection is URL-pattern-first; for ambiguous URLs a page fetch checks CSP
headers, script src tags, and page content for known ATS fingerprints. As a
last resort, custom-domain sites that proxy an ATS server-side (so nothing
ATS-specific ever reaches client-visible HTML/JS) are caught by a blind
probe: guess a company slug from the hostname, hit that ATS's public API
directly, and see if it responds with real data. See _probe_smartrecruiters,
_probe_greenhouse and _probe_workable.

Supported ATS platforms (i.e. platforms we already have scrapers for):

  greenhouse      boards.greenhouse.io / job-boards.greenhouse.io, or a
                  custom-domain site whose hostname-derived slug resolves
                  as a board token (blind probe)
  lever           jobs.lever.co / lever.co
  ashby           app.ashbyhq.com / jobs.ashbyhq.com
  workday         *.wd{N}.myworkdayjobs.com
  smartrecruiters jobs.smartrecruiters.com / smartrecruiters.com/…, or a
                  custom-domain site (blind probe)
  workable        apply.workable.com, or a custom-domain site (blind probe)
  teamtailor      *.teamtailor.com or pages with teamtailor-cdn.com assets
  dejobs          *.dejobs.org
  jobboardly      *.jobboardly.com or pages with assets.jobboardly.com
  recruitee       *.recruitee.com or pages with recruiteecdn.com assets
  fiftyskills     jobs.50skills.com/{slug}
  avature         *.avature.net/{portal path}, or a custom-domain portal
                  carrying <meta name="avature.portal.*"> tags

Returns None for unsupported or unrecognised platforms.
"""

import re
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

from src.job_scrapers.scraper_generator import _company_label_from_host

# Fingerprints found in page source that identify an ATS even when the URL
# doesn't make it obvious (e.g. a custom careers subdomain).
_PAGE_FINGERPRINTS: list = [
    # (source_name, pattern_in_page_source)
    ("greenhouse", "boards-api.greenhouse.io"),
    ("greenhouse", "greenhouse.io/embed/job_board"),
    ("lever", "jobs.lever.co"),
    ("lever", "api.lever.co"),
    ("ashby", "ashbyhq.com"),
    ("workday", "myworkdayjobs.com"),
    ("smartrecruiters", "smartrecruiters.com"),
    ("workable", "apply.workable.com"),
    ("teamtailor", "teamtailor-cdn.com"),
    ("dejobs", "dejobs.org"),
    ("dejobs", "jobsyn.org"),
    ("jobboardly", "assets.jobboardly.com"),
    ("recruitee", "recruiteecdn.com"),
    ("avature", 'name="avature.portal.id"'),
]

# Avature path segments that are pages *within* a portal, never its root:
# {base_url}/SearchJobs, {base_url}/FolderDetail/{slug}/{id}, ...
_AVATURE_PAGE_SEGMENTS = {"searchjobs", "folderdetail", "jobdetail"}


# Example/template words that show up as the slug in illustrative ATS URLs
# (form placeholders, help text) rather than a real company's board. Found
# live on app.nodi.global, a job aggregator whose "import a job by link" form
# placeholder is "https://jobs.lever.co/company/role" — that alone matched the
# Lever fingerprint and produced {"company": "company"}.
_PLACEHOLDER_SLUGS = {
    "company",
    "companyname",
    "company-name",
    "your-company",
    "yourcompany",
    "example",
    "slug",
}

# Input placeholder values, as an HTML attribute (placeholder="...") or a JSON
# key in an embedded i18n/props blob ("placeholder":"..." — possibly with
# escaped quotes inside a JS string). Their content is example text, never a
# real reference to the ATS the page runs on.
_PLACEHOLDER_VALUE_RE = re.compile(
    r"""placeholder\\?["']?\s*[:=]\s*\\?(["']).*?\\?\1""", re.I
)


def _strip_placeholders(text: str) -> str:
    return _PLACEHOLDER_VALUE_RE.sub('placeholder=""', text)


def _first_real_slug(pattern: str, text: str, flags: int = 0) -> Optional[str]:
    """First group-1 match of pattern whose slug isn't a placeholder word."""
    for m in re.finditer(pattern, text, flags):
        if m.group(1).lower() not in _PLACEHOLDER_SLUGS:
            return m.group(1)
    return None


def _teamtailor_company_from_host(host: str) -> str:
    """Derive a display company name from a Teamtailor host.

    For {company}.teamtailor.com the subdomain *is* the company slug. For a
    custom domain, use the shared label-before-public-suffix heuristic from
    scraper_generator.py (career.oneflow.com -> "Oneflow", and critically
    meet.zoi.tech -> "Zoi" rather than "Meet" — "meet" isn't a recognized
    generic careers-page prefix like "careers"/"jobs", so a naive
    first-label-after-stripping approach picks the wrong one here).
    """
    if host.endswith(".teamtailor.com"):
        slug = host.split(".")[0]
    else:
        slug = _company_label_from_host(host)
    return slug.replace("-", " ").replace("_", " ").title()


# Generic Teamtailor hosts that appear on essentially every Teamtailor-powered
# page (recruiter dashboard link, marketing site, CDN) — never a company's
# own career subdomain, so they must be excluded when hunting for one.
_TEAMTAILOR_GENERIC_SUBDOMAINS = {"app", "www", "assets", "scripts", "cdn", "web"}


def _find_teamtailor_subdomain(page_text: str) -> Optional[str]:
    """Find an explicit {company}.teamtailor.com reference in page source.

    Distinguishes a genuine custom-domain Teamtailor site — which serves
    /jobs.json on its own domain, and (per careers.theworkshop.com) only ever
    links to generic teamtailor.com hosts like app./www. — from a page that
    merely *embeds* a Teamtailor jobs widget while living on an unrelated
    domain that doesn't serve /jobs.json at all. Found live on
    multiversecomputing.com/join-us: it embeds a teamtailor-cdn.com widget
    script (data-teamtailor-api-key, etc.) and links to
    multiversecomputing.teamtailor.com, but multiversecomputing.com itself
    404s on /jobs.json — the widget's own subdomain is the real career site.
    """
    for match in re.finditer(r"\b([a-z0-9-]+)\.teamtailor\.com\b", page_text, re.I):
        slug = match.group(1).lower()
        if slug not in _TEAMTAILOR_GENERIC_SUBDOMAINS:
            return slug
    return None


def _recruitee_company_from_host(host: str) -> str:
    """Derive a display company name from a Recruitee host — see
    _teamtailor_company_from_host, same logic, different native suffix."""
    if host.endswith(".recruitee.com"):
        slug = host.split(".")[0]
    else:
        slug = _company_label_from_host(host)
    return slug.replace("-", " ").replace("_", " ").title()


def _avature_company_from_host(host: str) -> str:
    """{company}.avature.net → "Company"; a custom domain → its registrable
    label (careers.bain.com → "Bain"). Override with `scraper add --name`."""
    if host.endswith(".avature.net"):
        slug = host[: -len(".avature.net")].split(".")[-1]
    else:
        slug = _company_label_from_host(host)
    return slug.replace("-", " ").replace("_", " ").title()


def _avature_base_url(scheme: str, host: str, path_parts: list) -> Optional[str]:
    """Portal root from a URL inside it: the path segments before the first
    portal page segment (SearchJobs/FolderDetail/JobDetail). None when the
    URL contains no such segment, since the root can't be told from the path."""
    for i, part in enumerate(path_parts):
        if part.lower() in _AVATURE_PAGE_SEGMENTS:
            if i == 0:
                return None
            return f"{scheme}://{host}/" + "/".join(path_parts[:i])
    return None


def detect_ats(
    url: str,
    fetch_page: bool = True,
    timeout: int = 10,
) -> Optional[Tuple[str, Dict]]:
    """Detect the ATS platform from a careers URL.

    Args:
        url: A careers page URL or ATS-specific board URL.
        fetch_page: If True and URL pattern is ambiguous, fetch the page to
            look for ATS fingerprints in HTML/headers.
        timeout: HTTP request timeout in seconds.

    Returns:
        (source_name, config_dict) or None if unrecognised.
        config_dict is ready to insert as scraper_config.config.
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    path = parsed.path.strip("/")
    path_parts = [p for p in path.split("/") if p]

    # --- URL pattern rules (fast, no HTTP needed) ---

    # Greenhouse: boards.greenhouse.io/{token} or job-boards.greenhouse.io/{token}
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if path_parts:
            return "greenhouse", {"token": path_parts[0]}

    # Lever: jobs.lever.co/{company} or lever.co/{company}
    if host in ("jobs.lever.co", "lever.co") and path_parts:
        return "lever", {"company": path_parts[0]}

    # Ashby: app.ashbyhq.com/careers/{subdomain} or jobs.ashbyhq.com/{subdomain}
    if host == "jobs.ashbyhq.com" and path_parts:
        return "ashby", {"subdomain": path_parts[0]}
    if (
        host == "app.ashbyhq.com"
        and len(path_parts) >= 2
        and path_parts[0] == "careers"
    ):
        return "ashby", {"subdomain": path_parts[1]}

    # Workday: {slug}.wd{N}.myworkdayjobs.com/{portal}
    workday_match = re.match(r"^([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$", host)
    if workday_match:
        slug = workday_match.group(1)
        wd = workday_match.group(2)
        portal = path_parts[0] if path_parts else ""
        if portal:
            return "workday", {
                "slug": slug,
                "wd": wd,
                "portal": portal,
                "max_jobs": 100,
            }

    # SmartRecruiters: jobs.smartrecruiters.com/{company_id}
    if host == "jobs.smartrecruiters.com" and path_parts:
        return "smartrecruiters", {
            "company_id": path_parts[0],
            "display_name": path_parts[0],
        }

    # Workable: apply.workable.com/{slug}
    if host == "apply.workable.com" and path_parts:
        return "workable", {"slug": path_parts[0], "name": path_parts[0]}

    # Teamtailor: {company}.teamtailor.com
    if host.endswith(".teamtailor.com"):
        return "teamtailor", {
            "career_url": f"{parsed.scheme}://{host}",
            "company": _teamtailor_company_from_host(host),
        }

    # Recruitee: {company}.recruitee.com
    if host.endswith(".recruitee.com"):
        return "recruitee", {
            "career_url": f"{parsed.scheme}://{host}",
            "company": _recruitee_company_from_host(host),
        }

    # DeJobs: {company}.dejobs.org
    if host.endswith(".dejobs.org"):
        return "dejobs", {"hostname": host, "name": host.split(".")[0], "max_jobs": 500}

    # Jobboardly: {subdomain}.jobboardly.com
    if host.endswith(".jobboardly.com"):
        subdomain = host[: -len(".jobboardly.com")]
        return "jobboardly", {"subdomain": subdomain}

    # 50skills: jobs.50skills.com/{slug}[/{lang}] — a bare React SPA with no
    # server-rendered content and no ATS fingerprint anywhere in the shell
    # HTML, so this URL-pattern rule is the only reliable detection path;
    # there is no page-fingerprint fallback for it below.
    if host == "jobs.50skills.com" and path_parts:
        slug = path_parts[0]
        return "fiftyskills", {"slug": slug, "company": slug.replace("-", " ").title()}

    # Avature: {company}.avature.net/{portal}/SearchJobs. A bare portal root
    # (no page segment) is resolved from the page's avature.portal.urlPath
    # meta tag in the fingerprint fallback below.
    if host.endswith(".avature.net"):
        base_url = _avature_base_url(parsed.scheme, host, path_parts)
        if base_url:
            return "avature", {
                "base_url": base_url,
                "company": _avature_company_from_host(host),
            }

    # --- Page fingerprint fallback (requires HTTP fetch) ---
    if not fetch_page:
        return None

    try:
        resp = requests.get(
            url,
            timeout=timeout,
            allow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            },
        )
        # Placeholder/example text ("https://jobs.lever.co/company/role" in an
        # aggregator's import form) mentions an ATS the page doesn't run on.
        page_text = _strip_placeholders(resp.text)
        # Also check CSP header — often reveals backend CDN/API URLs
        csp = resp.headers.get("content-security-policy", "")
        combined = page_text + csp
    except requests.RequestException:
        return None

    for source_name, fingerprint in _PAGE_FINGERPRINTS:
        if fingerprint in combined:
            config = _extract_config_from_page(source_name, url, page_text)
            if config is not None:
                return source_name, config

    # SmartRecruiters blind probe — handles custom-domain sites that call SR
    # internally without exposing it in HTML/JS (e.g. sixt.jobs → slug "sixt").
    # SR's public API accepts case-insensitive company slugs.
    sr_id = _probe_smartrecruiters(host, timeout=timeout)
    if sr_id:
        return "smartrecruiters", {
            "company_id": sr_id,
            "display_name": sr_id.capitalize(),
        }

    # Greenhouse blind probe — handles custom front-ends (often Next.js)
    # that fetch from Greenhouse server-side during SSR, leaving no board
    # token anywhere client-visible (e.g. careers.nebius.com → "nebius").
    gh_token = _probe_greenhouse(host, timeout=timeout)
    if gh_token:
        return "greenhouse", {"token": gh_token}

    # Workable blind probe — also the only route when the careers page itself
    # is behind a bot challenge we can't (and shouldn't) get past, e.g.
    # raspberrypi.com/jobs (Cloudflare 403) → Workable account "raspberrypi".
    workable = _probe_workable(host, timeout=timeout)
    if workable:
        slug, name = workable
        return "workable", {"slug": slug, "name": name}

    return None


def _slug_from_hostname(hostname: str) -> str:
    """Derive a plausible ATS company slug from a careers-page hostname —
    strip generic careers-page subdomain prefixes and the TLD, e.g.
    "careers.nebius.com" -> "nebius", "www.sixt.jobs" -> "sixt".
    """
    slug = re.sub(r"^(www|jobs|careers|work|talent|apply)\.", "", hostname)
    slug = re.sub(r"\.(com|io|org|net|co|uk|jobs|careers|app|us)$", "", slug)
    if "." in slug:
        slug = slug.split(".")[-1]
    return slug.lower()


def _probe_smartrecruiters(hostname: str, timeout: int = 8) -> Optional[str]:
    """Try the SmartRecruiters public API with slugs derived from the hostname.

    Returns the working company_id (lowercase slug) or None.
    Handles custom-domain careers sites that proxy SR without exposing it in HTML.
    """
    slug = _slug_from_hostname(hostname)
    if not slug:
        return None

    for candidate in [slug, slug.capitalize()]:
        try:
            resp = requests.get(
                f"https://api.smartrecruiters.com/v1/companies/{candidate}/postings",
                params={"limit": 1},
                timeout=timeout,
            )
            if resp.status_code == 200 and resp.json().get("content"):
                return candidate
        except Exception:
            pass
    return None


def _probe_greenhouse(hostname: str, timeout: int = 8) -> Optional[str]:
    """Try the Greenhouse public Job Board API with a slug derived from the
    hostname. Returns the working board token or None.

    Handles custom-domain careers sites (often Next.js/React front-ends)
    that fetch from Greenhouse server-side during SSR and never expose
    boards-api.greenhouse.io, boards.greenhouse.io, or a board token
    anywhere in client-visible HTML/JS — found live on careers.nebius.com,
    where the only client-visible Greenhouse signal at all is
    greenhouse.io/ai_opt_out_request links, which carry a job ID, not the
    board token. Same blind-guess idea as _probe_smartrecruiters: most
    companies use their own name as their board token.
    """
    slug = _slug_from_hostname(hostname)
    if not slug:
        return None

    for candidate in [slug, slug.replace("-", "")]:
        try:
            resp = requests.get(
                f"https://boards-api.greenhouse.io/v1/boards/{candidate}/jobs",
                timeout=timeout,
            )
            if resp.status_code == 200 and resp.json().get("jobs"):
                return candidate
        except Exception:
            pass
    return None


def _probe_workable(hostname: str, timeout: int = 8) -> Optional[Tuple[str, str]]:
    """Try Workable's public widget API with a slug derived from the hostname.

    Returns (account_slug, display_name) or None. The widget response carries
    the company's real name ("Raspberry Pi"), which the URL-pattern rule can't
    know, so the probe uses it instead of the slug.
    """
    slug = _slug_from_hostname(hostname)
    if not slug:
        return None

    for candidate in [slug, slug.replace("-", "")]:
        try:
            resp = requests.get(
                f"https://apply.workable.com/api/v1/widget/accounts/{candidate}",
                timeout=timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("jobs"):
                    return candidate, data.get("name") or candidate
        except Exception:
            pass
    return None


def _extract_config_from_page(
    source_name: str, url: str, page_text: str
) -> Optional[Dict]:
    """Try to extract a config dict from page source after fingerprint match."""
    parsed = urlparse(url)
    host = parsed.hostname or ""

    if source_name == "greenhouse":
        # Look for board token in page source
        token = _first_real_slug(
            r"greenhouse\.io/embed/job_board\?for=([a-z0-9_-]+)", page_text, re.I
        ) or _first_real_slug(r"boards\.greenhouse\.io/([a-z0-9_-]+)", page_text, re.I)
        if token:
            return {"token": token}

    if source_name == "lever":
        company = _first_real_slug(r"jobs\.lever\.co/([a-z0-9_-]+)", page_text, re.I)
        if company:
            return {"company": company}

    if source_name == "ashby":
        # Ashby lets a company use its full domain (incl. TLD) as its job
        # board slug, e.g. jobs.ashbyhq.com/happyrobot.ai — the character
        # class must include "." or the slug silently truncates at the dot
        # (captures "happyrobot" instead of "happyrobot.ai", a 404).
        subdomain = _first_real_slug(r"ashbyhq\.com/([a-z0-9_.-]+)", page_text, re.I)
        if subdomain:
            return {"subdomain": subdomain}

    if source_name == "workday":
        # Job-detail links look like {slug}.{wd}.myworkdayjobs.com/{portal}/job/...
        # (some tenants add a locale segment first: .../en-US/{portal}/job/...).
        # The portal is whatever segment sits directly before the literal
        # "/job/" — capturing the segment right after the domain instead
        # (as an earlier version of this regex did) grabs the locale or the
        # literal "job" itself when there's no locale, e.g. UPS's
        # hcmportal.wd5.myworkdayjobs.com/Search/job/... previously produced
        # portal="job" (a 404) instead of the real portal, "Search".
        m = re.search(
            r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/"
            r'(?:[a-z]{2}-[A-Z]{2}/)?([^/"]+)/job/',
            page_text,
            re.I,
        )
        if m:
            return {
                "slug": m.group(1),
                "wd": m.group(2),
                "portal": m.group(3),
                "max_jobs": 100,
            }

    if source_name == "smartrecruiters":
        cid = _first_real_slug(r"smartrecruiters\.com/([A-Za-z0-9_-]+)", page_text)
        if cid:
            return {"company_id": cid, "display_name": cid}

    if source_name == "workable":
        slug = _first_real_slug(r"apply\.workable\.com/([a-z0-9_-]+)", page_text, re.I)
        if slug:
            return {"slug": slug, "name": slug}

    if source_name == "teamtailor":
        # career_url is the site origin — except when this page only embeds
        # a Teamtailor widget rather than being the Teamtailor-hosted site
        # itself (see _find_teamtailor_subdomain); in that case the widget's
        # own {company}.teamtailor.com subdomain is the real career_url.
        embedded_slug = _find_teamtailor_subdomain(page_text)
        if embedded_slug:
            embedded_host = f"{embedded_slug}.teamtailor.com"
            return {
                "career_url": f"https://{embedded_host}",
                "company": _teamtailor_company_from_host(embedded_host),
            }
        return {
            "career_url": f"{parsed.scheme}://{host}",
            "company": _teamtailor_company_from_host(host),
        }

    if source_name == "recruitee":
        return {
            "career_url": f"{parsed.scheme}://{host}",
            "company": _recruitee_company_from_host(host),
        }

    if source_name == "dejobs":
        if host.endswith(".dejobs.org"):
            return {"hostname": host, "name": host.split(".")[0], "max_jobs": 500}

    if source_name == "jobboardly":
        if host.endswith(".jobboardly.com"):
            subdomain = host[: -len(".jobboardly.com")]
            return {"subdomain": subdomain}

    if source_name == "avature":
        # The portal declares its own root path (careers.bain.com/jobs →
        # urlPath "jobs"), which is more reliable than guessing from the URL.
        m = re.search(
            r'<meta[^>]+name="avature\.portal\.urlPath"[^>]+content="([^"]*)"',
            page_text,
        )
        url_path = m.group(1).strip("/") if m else ""
        base_url = f"{parsed.scheme}://{host}" + (f"/{url_path}" if url_path else "")
        return {"base_url": base_url, "company": _avature_company_from_host(host)}

    return None


def validate_config(source_name: str, config: Dict, timeout: int = 10) -> bool:
    """Make a test API call to confirm the config is live and returns data.

    Returns True if the endpoint responds with at least one job, False otherwise.
    """
    try:
        if source_name == "greenhouse":
            token = config.get("token", "")
            url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200 and bool(r.json().get("jobs"))

        if source_name == "lever":
            company = config.get("company", "")
            url = f"https://api.lever.co/v0/postings/{company}?mode=json&limit=1"
            r = requests.get(url, timeout=timeout)
            return (
                r.status_code == 200
                and isinstance(r.json(), list)
                and len(r.json()) > 0
            )

        if source_name == "ashby":
            subdomain = config.get("subdomain", "")
            url = f"https://api.ashbyhq.com/posting-api/job-board/{subdomain}"
            r = requests.get(url, timeout=timeout)
            data = r.json()
            # API returns {"jobs": [...], "apiVersion": "..."} — not "jobPostings"
            return r.status_code == 200 and bool(
                data.get("jobs") or data.get("jobPostings")
            )

        if source_name == "workday":
            slug = config.get("slug", "")
            wd = config.get("wd", "wd3")
            portal = config.get("portal", "")
            url = (
                f"https://{slug}.{wd}.myworkdayjobs.com"
                f"/wday/cxs/{slug}/{portal}/jobs"
            )
            r = requests.post(
                url,
                json={"limit": 1, "offset": 0, "searchText": "", "appliedFacets": {}},
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
            return r.status_code == 200 and bool(r.json().get("jobPostings"))

        if source_name == "smartrecruiters":
            cid = config.get("company_id", "")
            url = f"https://api.smartrecruiters.com/v1/companies/{cid}/postings?limit=1"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200

        if source_name == "workable":
            slug = config.get("slug", "")
            url = f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"
            r = requests.post(
                url,
                json={
                    "query": "",
                    "location": [],
                    "department": [],
                    "worktype": [],
                    "remote": [],
                },
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
            return r.status_code == 200

        if source_name == "teamtailor":
            career_url = config.get("career_url", "")
            url = f"{career_url.rstrip('/')}/jobs.json"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200

        if source_name == "recruitee":
            career_url = config.get("career_url", "")
            url = f"{career_url.rstrip('/')}/api/offers/"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200 and bool(r.json().get("offers"))

        if source_name == "dejobs":
            hostname = config.get("hostname", "")
            url = "https://prod-search-api.jobsyn.org/api/v1/solr/search?q=&page=1"
            r = requests.get(url, headers={"x-origin": hostname}, timeout=timeout)
            return r.status_code == 200 and bool(r.json().get("jobs"))

        if source_name == "jobboardly":
            subdomain = config.get("subdomain", "")
            url = f"https://{subdomain}.jobboardly.com/jobs.json"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200 and isinstance(r.json(), list)

        if source_name == "fiftyskills":
            slug = config.get("slug", "")
            url = f"https://static-jobs-api.50skills.app/public/{slug}/jobs.json"
            r = requests.get(url, timeout=timeout)
            return r.status_code == 200 and isinstance(r.json(), list)

        if source_name == "avature":
            from src.job_scrapers.avature_scraper import parse_listing

            base_url = config.get("base_url", "").rstrip("/")
            r = requests.get(
                f"{base_url}/SearchJobs/",
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh) Chrome/120.0"},
            )
            return r.status_code == 200 and bool(parse_listing(r.text, base_url))

    except Exception:
        pass
    return False
