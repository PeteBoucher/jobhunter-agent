"""Tests for ATS URL detection utility."""

from unittest.mock import MagicMock, patch

import pytest

from src.job_scrapers.ats_detector import (
    _probe_greenhouse,
    _probe_smartrecruiters,
    _probe_workable,
    detect_ats,
)

# ── URL pattern tests ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url, expected_source, expected_config_key",
    [
        (
            "https://boards.greenhouse.io/stripe",
            "greenhouse",
            {"token": "stripe"},
        ),
        (
            "https://job-boards.greenhouse.io/cloudflare",
            "greenhouse",
            {"token": "cloudflare"},
        ),
        (
            "https://jobs.lever.co/spotify",
            "lever",
            {"company": "spotify"},
        ),
        (
            "https://app.ashbyhq.com/careers/openai",
            "ashby",
            {"subdomain": "openai"},
        ),
        (
            "https://accenture.wd3.myworkdayjobs.com/Accenture_Careers",
            "workday",
            {"slug": "accenture", "portal": "Accenture_Careers", "wd": "wd3"},
        ),
        (
            "https://apply.workable.com/360dialog-gmbh/",
            "workable",
            {"slug": "360dialog-gmbh"},
        ),
        (
            "https://nttdata.dejobs.org/jobs/",
            "dejobs",
            {"hostname": "nttdata.dejobs.org"},
        ),
        (
            "https://jobs.smartrecruiters.com/Stripe1",
            "smartrecruiters",
            {"company_id": "Stripe1"},
        ),
        (
            "https://acme.recruitee.com",
            "recruitee",
            {"career_url": "https://acme.recruitee.com", "company": "Acme"},
        ),
        (
            "https://jobs.50skills.com/carbfix/en",
            "fiftyskills",
            {"slug": "carbfix"},
        ),
        (
            "https://bloomberg.avature.net/careers/SearchJobs/?q=x",
            "avature",
            {
                "base_url": "https://bloomberg.avature.net/careers",
                "company": "Bloomberg",
            },
        ),
    ],
)
def test_detect_ats_url_patterns(url, expected_source, expected_config_key):
    """URL pattern matching detects ATS without fetching the page."""
    result = detect_ats(url, fetch_page=False)
    assert result is not None
    source_name, config = result
    assert source_name == expected_source
    for key, value in expected_config_key.items():
        assert config.get(key) == value


def test_detect_ats_unknown_url_no_fetch():
    """Unrecognised URL returns None when page fetching is disabled."""
    result = detect_ats("https://careers.someunknowncompany.com/jobs", fetch_page=False)
    assert result is None


def test_detect_ats_workday_various_wd_numbers():
    """Workday wd variant is extracted correctly for different WD numbers."""
    for wd in ("wd1", "wd5", "wd103"):
        url = f"https://salesforce.{wd}.myworkdayjobs.com/Salesforce"
        result = detect_ats(url, fetch_page=False)
        assert result is not None
        source_name, config = result
        assert source_name == "workday"
        assert config["wd"] == wd
        assert config["slug"] == "salesforce"
        assert config["portal"] == "Salesforce"


def test_detect_ats_greenhouse_strips_trailing_slash():
    """Trailing slash on Greenhouse URL is handled gracefully."""
    result = detect_ats("https://boards.greenhouse.io/stripe/", fetch_page=False)
    assert result is not None
    _, config = result
    assert config["token"] == "stripe"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_teamtailor(mock_get):
    """Page-fetch fingerprinting detects Teamtailor via CDN URL in HTML."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><head>"
        '<script src="https://assets.teamtailor-cdn.com/assets/app.js"></script>'
        "</head><body>Careers</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://careers.somecompany.com"
    mock_get.return_value = mock_resp

    result = detect_ats("https://careers.somecompany.com", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "teamtailor"
    assert "career_url" in config
    # "careers" is a generic prefix, not the company — derive from the domain
    assert config["company"] == "Somecompany"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_teamtailor_widget_embed(mock_get):
    """A marketing page that only *embeds* a Teamtailor jobs widget (rather
    than being the Teamtailor-hosted site itself) must resolve career_url to
    the widget's own {company}.teamtailor.com subdomain, not the page's own
    host — found live on multiversecomputing.com/join-us, which embeds a
    teamtailor-cdn.com widget pointing at multiversecomputing.teamtailor.com
    while multiversecomputing.com itself has no /jobs.json at all."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><head>"
        '<script src="https://scripts.teamtailor-cdn.com/widgets/production/jobs.js">'
        "</script></head><body>"
        '<div class="teamtailor-jobs-widget" data-teamtailor-api-key="abc123">'
        "</div>"
        '<a href="https://multiversecomputing.teamtailor.com/connect">Join us</a>'
        "</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://multiversecomputing.com/join-us"
    mock_get.return_value = mock_resp

    result = detect_ats("https://multiversecomputing.com/join-us", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "teamtailor"
    assert config["career_url"] == "https://multiversecomputing.teamtailor.com"
    assert config["company"] == "Multiversecomputing"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_recruitee(mock_get):
    """Page-fetch fingerprinting detects Recruitee via its CDN asset host —
    discovered via meet.zoi.tech, a custom domain with no *.recruitee.com
    in the URL at all."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><head>"
        '<meta content="https://careers.recruiteecdn.com/image/upload/x.png" '
        'property="og:image"/>'
        "</head><body>Careers</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://meet.zoi.tech/"
    mock_get.return_value = mock_resp

    result = detect_ats("https://meet.zoi.tech/", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "recruitee"
    assert config["career_url"] == "https://meet.zoi.tech"
    # Regression: "meet" isn't a recognized generic careers-page prefix
    # (unlike "careers"/"jobs"), so a naive first-label heuristic picked
    # "Meet" instead of the actual company "Zoi".
    assert config["company"] == "Zoi"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_ashby_dotted_slug(mock_get):
    """Page-fetch fingerprinting for Ashby must not truncate a job-board slug
    at a dot — Ashby lets a company use its full domain (incl. TLD) as its
    slug, e.g. jobs.ashbyhq.com/happyrobot.ai. A character class missing "."
    silently captured "happyrobot" instead, which 404s against Ashby's API."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><body>"
        '<a href="https://jobs.ashbyhq.com/happyrobot.ai/abc123">View role</a>'
        "</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://www.happyrobot.ai/careers"
    mock_get.return_value = mock_resp

    result = detect_ats("https://www.happyrobot.ai/careers", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "ashby"
    assert config["subdomain"] == "happyrobot.ai"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_workday_portal_before_job_segment(mock_get):
    """Page-fetch fingerprinting for Workday must capture the portal segment
    that sits directly before the "/job/" literal, not the first segment
    after the domain — a custom-domain site with no locale prefix in its
    links (e.g. UPS's jobs-ups.com -> hcmportal.wd5.myworkdayjobs.com)
    previously captured the literal "job" itself as the portal, a 404."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><body>"
        '<a href="https://hcmportal.wd5.myworkdayjobs.com/Search/job/'
        'ES---POLINYA---BOMI-ESTRA/Healthcare-QA-Specialist_R26033142/apply">'
        "Apply</a>"
        "</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://www.jobs-ups.com/global/en/search-results"
    mock_get.return_value = mock_resp

    result = detect_ats(
        "https://www.jobs-ups.com/global/en/search-results", fetch_page=True
    )
    assert result is not None
    source_name, config = result
    assert source_name == "workday"
    assert config["slug"] == "hcmportal"
    assert config["wd"] == "wd5"
    assert config["portal"] == "Search"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_workday_portal_with_locale_prefix(mock_get):
    """Same as above, but for a tenant whose links include a locale segment
    before the portal (e.g. .../en-US/{portal}/job/...) — the locale must be
    skipped, not captured as the portal."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><body>"
        '<a href="https://example.wd3.myworkdayjobs.com/en-US/ExampleCareers/'
        'job/Remote/Software-Engineer_R123">Apply</a>'
        "</body></html>"
    )
    mock_resp.headers = {}
    mock_resp.url = "https://careers.example.com"
    mock_get.return_value = mock_resp

    result = detect_ats("https://careers.example.com", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "workday"
    assert config["slug"] == "example"
    assert config["wd"] == "wd3"
    assert config["portal"] == "ExampleCareers"


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_smartrecruiters_blind_probe(mock_get):
    """Custom-domain SR site detected via blind API probe; no SR fingerprint in HTML."""
    # First call: page fetch — returns HTML with no SR fingerprints
    page_resp = MagicMock()
    page_resp.text = "<html><body>Careers at Sixt</body></html>"
    page_resp.headers = {}

    # Second call: SR probe with lowercase slug → returns jobs
    sr_resp = MagicMock()
    sr_resp.status_code = 200
    sr_resp.json.return_value = {"content": [{"name": "Some Job"}], "totalFound": 546}

    mock_get.side_effect = [page_resp, sr_resp]

    result = detect_ats("https://www.sixt.jobs/us", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "smartrecruiters"
    assert config["company_id"] == "sixt"


@pytest.mark.parametrize(
    "hostname, expected_slug",
    [
        ("www.sixt.jobs", "sixt"),
        ("jobs.acme.com", "acme"),
        ("careers.revolut.com", "revolut"),
        ("work.stripe.io", "stripe"),
    ],
)
def test_probe_smartrecruiters_slug_derivation(hostname, expected_slug):
    """_probe_smartrecruiters derives the correct slug from the hostname."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"content": [{"name": "Job"}]}
        mock_get.return_value = mock_resp

        result = _probe_smartrecruiters(hostname)
        assert result == expected_slug
        # The first probe candidate should be the lowercase slug
        first_url = mock_get.call_args_list[0][0][0]
        assert expected_slug in first_url


def test_probe_smartrecruiters_returns_none_on_empty_response():
    """_probe_smartrecruiters returns None when the API returns no content."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"content": [], "totalFound": 0}
        mock_get.return_value = mock_resp

        assert _probe_smartrecruiters("www.unknown-site.com") is None


def test_probe_smartrecruiters_returns_none_on_404():
    """_probe_smartrecruiters returns None when the API returns 404."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.json.return_value = {}
        mock_get.return_value = mock_resp

        assert _probe_smartrecruiters("www.unknown-site.com") is None


@patch("src.job_scrapers.ats_detector.requests.get")
@patch("src.job_scrapers.ats_detector._probe_smartrecruiters", return_value=None)
def test_detect_ats_greenhouse_blind_probe(mock_sr_probe, mock_get):
    """Custom-domain site (Next.js SSR proxy) detected via blind Greenhouse
    probe; no board token anywhere in client-visible HTML — the exact shape
    of careers.nebius.com, whose only client-visible Greenhouse signal is
    ai_opt_out_request links that carry a job ID, not the board token.
    SmartRecruiters probing (tried first) is stubbed out here so the mocked
    requests.get calls are only about the Greenhouse path being tested."""
    page_resp = MagicMock()
    page_resp.text = (
        "<html><body>Careers at Nebius"
        '<a href="https://greenhouse.io/ai_opt_out_request/job_post/123/ai_opt_out">'
        "opt out</a></body></html>"
    )
    page_resp.headers = {}

    gh_resp = MagicMock()
    gh_resp.status_code = 200
    gh_resp.json.return_value = {"jobs": [{"title": "Some Job"}]}

    mock_get.side_effect = [page_resp, gh_resp]

    result = detect_ats("https://careers.nebius.com/", fetch_page=True)
    assert result is not None
    source_name, config = result
    assert source_name == "greenhouse"
    assert config["token"] == "nebius"


@pytest.mark.parametrize(
    "hostname, expected_slug",
    [
        ("careers.nebius.com", "nebius"),
        ("jobs.acme.com", "acme"),
        ("careers.revolut.com", "revolut"),
    ],
)
def test_probe_greenhouse_slug_derivation(hostname, expected_slug):
    """_probe_greenhouse derives the correct slug from the hostname."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"jobs": [{"title": "Job"}]}
        mock_get.return_value = mock_resp

        result = _probe_greenhouse(hostname)
        assert result == expected_slug
        first_url = mock_get.call_args_list[0][0][0]
        assert expected_slug in first_url


def test_probe_greenhouse_returns_none_on_empty_response():
    """_probe_greenhouse returns None when the API returns no jobs."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"jobs": []}
        mock_get.return_value = mock_resp

        assert _probe_greenhouse("www.unknown-site.com") is None


def test_probe_greenhouse_returns_none_on_404():
    """_probe_greenhouse returns None when the API returns 404."""
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.json.return_value = {}
        mock_get.return_value = mock_resp

        assert _probe_greenhouse("www.unknown-site.com") is None


@patch("src.job_scrapers.ats_detector.requests.get")
@patch("src.job_scrapers.ats_detector._probe_greenhouse", return_value=None)
@patch("src.job_scrapers.ats_detector._probe_smartrecruiters", return_value=None)
def test_detect_ats_workable_blind_probe_on_blocked_page(_sr, _gh, mock_get):
    """A careers page behind a bot challenge (raspberrypi.com/jobs returns a
    Cloudflare 403) has no fingerprint to read, but the hostname-derived slug
    still resolves on Workable — and the config takes Workable's real company
    name, not the slug."""
    blocked = MagicMock()
    blocked.status_code = 403
    blocked.text = "<html><title>Just a moment...</title></html>"
    blocked.headers = {"cf-mitigated": "challenge"}

    wk_resp = MagicMock()
    wk_resp.status_code = 200
    wk_resp.json.return_value = {"name": "Raspberry Pi", "jobs": [{"title": "DFT"}]}

    mock_get.side_effect = [blocked, wk_resp]

    assert detect_ats("https://www.raspberrypi.com/jobs/", fetch_page=True) == (
        "workable",
        {"slug": "raspberrypi", "name": "Raspberry Pi"},
    )


def test_probe_workable_slug_derivation():
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"name": "Acme Ltd", "jobs": [{"title": "Job"}]}
        mock_get.return_value = mock_resp

        assert _probe_workable("careers.acme.com") == ("acme", "Acme Ltd")
        assert "/accounts/acme" in mock_get.call_args_list[0][0][0]


def test_probe_workable_falls_back_to_slug_when_name_missing():
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"jobs": [{"title": "Job"}]}
        mock_get.return_value = mock_resp

        assert _probe_workable("jobs.acme.com") == ("acme", "acme")


def test_probe_workable_returns_none_on_empty_jobs():
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"name": "Acme", "jobs": []}
        mock_get.return_value = mock_resp

        assert _probe_workable("www.unknown-site.com") is None


def test_probe_workable_returns_none_on_404():
    with patch("src.job_scrapers.ats_detector.requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_get.return_value = mock_resp

        assert _probe_workable("www.unknown-site.com") is None


def _page_resp(text):
    resp = MagicMock()
    resp.status_code = 200
    resp.text = text
    resp.headers = {}
    return resp


@patch("src.job_scrapers.ats_detector._probe_workable", return_value=None)
@patch("src.job_scrapers.ats_detector._probe_greenhouse", return_value=None)
@patch("src.job_scrapers.ats_detector._probe_smartrecruiters", return_value=None)
@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_ignores_json_placeholder_example_url(mock_get, _sr, _gh, _wk):
    """An aggregator's "import a job by link" form placeholder must not be
    read as the page's own ATS. Found live on app.nodi.global: an escaped
    i18n JSON blob held "placeholder":"https://jobs.lever.co/company/role",
    which matched the Lever fingerprint and produced {"company": "company"}."""
    mock_get.return_value = _page_resp(
        '<script>self.__next_f.push([1,"{\\"title\\":\\"Import an offer\\",'
        '\\"placeholder\\":\\"https://jobs.lever.co/company/role\\",'
        '\\"submit\\":\\"Import\\"}"])</script>'
    )
    assert detect_ats("https://app.nodi.global/company/Acme", fetch_page=True) is None


@patch("src.job_scrapers.ats_detector._probe_workable", return_value=None)
@patch("src.job_scrapers.ats_detector._probe_greenhouse", return_value=None)
@patch("src.job_scrapers.ats_detector._probe_smartrecruiters", return_value=None)
@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_ignores_html_placeholder_attribute(mock_get, _sr, _gh, _wk):
    mock_get.return_value = _page_resp(
        '<input type="url" placeholder="https://boards.greenhouse.io/yourcompany">'
    )
    assert detect_ats("https://example-aggregator.com/import", fetch_page=True) is None


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_skips_placeholder_slug_but_finds_real_one(mock_get):
    """A placeholder slug in help text doesn't hide a real board link."""
    mock_get.return_value = _page_resp(
        "<p>e.g. https://jobs.lever.co/company/123</p>"
        '<a href="https://jobs.lever.co/spotify/abc">Open role</a>'
    )
    assert detect_ats("https://careers.spotify.com", fetch_page=True) == (
        "lever",
        {"company": "spotify"},
    )


@patch("src.job_scrapers.ats_detector.requests.get")
def test_detect_ats_page_fallback_avature_custom_domain(mock_get):
    """careers.bain.com is an Avature portal on a custom domain: no Avature
    host in the URL, only <meta name="avature.portal.*"> tags. The portal
    root comes from avature.portal.urlPath, not from the URL's path."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = (
        "<html><head>"
        '<meta name="avature.portal.id" content="24"/>'
        '<meta name="avature.portal.urlPath" content="jobs"/>'
        '<meta name="avature.portal.page" content="FolderDetail"/>'
        "</head><body>Careers</body></html>"
    )
    mock_resp.headers = {}
    mock_get.return_value = mock_resp

    result = detect_ats(
        "https://careers.bain.com/jobs/FolderDetail/Accountant/107538",
        fetch_page=True,
    )
    assert result == (
        "avature",
        {"base_url": "https://careers.bain.com/jobs", "company": "Bain"},
    )


def test_detect_ats_avature_net_root_needs_page_fetch():
    """A bare *.avature.net host has no page segment to locate the portal
    root, so the URL rule declines and leaves it to the page fallback."""
    assert detect_ats("https://acme.avature.net/", fetch_page=False) is None
