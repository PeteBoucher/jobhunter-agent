# Jobhunter Agent - Claude Context

## Project Vision

An automated job search and application tracking agent that eliminates the manual grind of job hunting. The system continuously discovers relevant opportunities across multiple platforms, scores them against the user's CV and preferences, and tracks the full lifecycle from discovery through to offer.

**Goal**: Automate the entire job search workflow — from scraping and matching to application tracking and interview prep.

**Roadmap** (see `PROJECT_PLAN.md` for full detail):

1. **Done** — Core CLI, CV parsing, job scrapers (Greenhouse, Lever, Adzuna, The Muse, LinkedIn, Ashby, Workday, Thoughtworks, SmartRecruiters, Teamtailor, Recruitee, Workable, BambooHR, DeJobs, and others), matching engine, application tracker, AWS Lambda deployment, SNS notifications, web dashboard (Next.js + FastAPI), multi-user support, stale job expiry, open sign-up (no approval gate), AI content generation (cover letter / tailored CV / recruiter message via `jobhunter-ai`), GitHub Actions CI/CD pipeline, DB-driven scraper config (`scraper_config` table), `job-agent scraper` CLI (add/list/disable/remove/generate), ATS auto-detection, AI scraper draft generator
2. **Next** — Improve match quality further
3. **Future** — Auto-apply workflow, interview prep, email digest

**Matching formula** (score 0–100):
```
score = (skill_match × 0.35) + (title_match × 0.25) + (experience_match × 0.15)
      + (location_or_remote_match × 0.15) + (salary_match × 0.10)
      - rejection_penalty
```
Location and remote have an OR relationship — a job qualifies if either the location matches *or* it's remote. Score maxima are served from the API (`*_score_max` fields on `MatchScoreOut`) so the frontend never duplicates the weights — do not hardcode them in UI components. `rejection_penalty` is a capped post-sum adjustment (not a sixth weighted dimension, no `*_max` field) — see "Job rejections" below.

---

## Development Workflow

Every change should follow this cycle:

```
Problem → Plan → Approve → Execute → Test → Document → Commit → PR → Merge (deploys)
```

### Steps

1. **Problem** — Clearly state what needs to change and why. Check the prod DB or logs if investigating a data/runtime issue.

2. **Plan** — Explore the codebase, identify affected files, and outline the approach before writing any code. For non-trivial changes, present the plan to the user for approval before proceeding.

3. **Approve** — User confirms the plan. Don't start coding until approved.

4. **Execute** — Implement the change. One concern at a time; don't refactor unrelated code.

5. **Test** — Always run the full test suite after changes:
   ```bash
   .venv/bin/python -m pytest
   ```
   Fix any failures before proceeding. Add or update tests for new behaviour.

6. **Document** — Update `CLAUDE.md` if new patterns, gotchas, or architectural decisions were introduced. Update `README.md` if user-facing behaviour changed.

7. **Commit** — Work on a feature branch (`git switch -c <type>/<slug>`), never on master. Stage only the relevant files and commit with a clear message. Pre-commit hooks run black, isort, flake8, mypy — re-stage if black reformats files.

8. **PR** — Push the branch and open a PR with `gh pr create`. `master` is protected (admins included): changes land only through a PR, the `Test & lint` CI job must pass, no approvals are required (solo repo), and force-push/deletion are blocked. Merged branches are auto-deleted.

9. **Merge = deploy** — Merging to master triggers CI's deploy jobs: Render (API), Vercel (frontend) and Lambda (`sam build` + `sam deploy --config-env prod` in `deploy-lambda`). Check the Actions run after merging. A manual Lambda deploy is still possible if CI's is broken:
   ```bash
   DOCKER_HOST=unix:///Users/pete/.docker/run/docker.sock sam build
   sam deploy --config-env prod --no-confirm-changeset
   ```
   Config-only changes (SSM values, samconfig.toml) do not require a rebuild.

---

## Python / CLI

Always use the project virtualenv, not system Python. Local `.venv`, CI and the Lambda image (`Dockerfile.lambda`) all run **Python 3.11** — keep them in step (`.python-version`, `ci.yml`, `mypy.ini`). A version gap has hidden real behaviour differences: `datetime.fromisoformat()` only accepts a `Z` suffix from 3.11, so on 3.10 scrapers that don't `.replace("Z", "+00:00")` first silently fell back to "now" for `posted_date`.

```bash
.venv/bin/job-agent <command>
.venv/bin/python -m pytest
.venv/bin/python -m src.cli <command>
```

`src/cli.py` loads `.env` (via `python-dotenv`, `override=False`) as a fallback for any variable not already set in the shell — real shell env vars always win, `.env` only fills gaps. This is CLI-only; `lambda_handler.py` never imports `cli.py`, so Lambda is unaffected and still relies solely on its SAM-configured environment.

Run tests:

```bash
.venv/bin/python -m pytest
```

## Database

The CLI uses a local SQLite file, controlled by `DATABASE_URL`:

```bash
# Default (local dev)
DATABASE_URL="sqlite:///./data/jobs.db"

# Point at a downloaded prod DB
DATABASE_URL="sqlite:////tmp/jobs-prod.db" .venv/bin/job-agent <command>
```

To work against the prod database:

```bash
aws s3 cp s3://jobhunter-data-prod/jobhunter/jobs.db /tmp/jobs-prod.db --region eu-west-1
DATABASE_URL="sqlite:////tmp/jobs-prod.db" .venv/bin/job-agent <command>
aws s3 cp /tmp/jobs-prod.db s3://jobhunter-data-prod/jobhunter/jobs.db --region eu-west-1
```

## AWS / SAM Deployment

### Build

Docker Desktop must be running. Use the Docker Desktop socket:

```bash
DOCKER_HOST=unix:///Users/pete/.docker/run/docker.sock sam build
```

### Deploy

```bash
# Dev (schedule disabled)
sam deploy --config-env default --no-confirm-changeset

# Prod (schedule enabled, runs every 6h)
sam deploy --config-env prod --no-confirm-changeset
```

### Stacks

| Stack | Region | S3 Bucket | Schedule |
|---|---|---|---|
| `jobhunter-dev` | eu-west-1 | `jobhunter-data-dev` | Disabled |
| `jobhunter-prod` | eu-west-1 | `jobhunter-data-prod` | Every 6h |

ECR: `624372908505.dkr.ecr.eu-west-1.amazonaws.com/jobhunter`

## Service Regions

All services are intentionally co-located in Europe to minimise latency:

| Service | Region | Notes |
|---|---|---|
| Neon (PostgreSQL) | `aws-eu-west-2` (London) | Primary database |
| AWS Lambda | `eu-west-1` (Ireland) | ~10ms from Neon |
| Render (FastAPI) | `eu-central` (Frankfurt) | ~20ms from Neon |
| Vercel Functions | `lhr1` (London) | Pinned in `web/frontend/vercel.json` |

Vercel defaults to `east-us-1` (Virginia) — the `regions` override in `vercel.json` is intentional. Do not remove it.

**`jobhunter-api` (Render) is on the free instance plan** — it spins down after ~15 min with no traffic and cold-starts (10–30s) on the next request. There is no `render.yaml` in this repo; the service (`srv-d6n97714tr6s738tafvg`) is configured directly in the Render dashboard. Symptom: the production frontend intermittently "shows no feed" after a period of low traffic — the Vercel page calls `NEXT_PUBLIC_API_URL` (the Render URL), the API is asleep, and the request hangs or fails before the cold start finishes rather than erroring cleanly. Diagnose by checking `jobhunter-api` app logs for a `Shutting down` / next `Running 'uvicorn main:app...'` gap right before the report — that gap (not a code regression) is almost always the cause; a plain GET to `/health` will wake it back up immediately, and Neon job counts/`scraped_at` are the fastest way to confirm the scrape/match pipeline itself is unaffected. Fix is an infra decision (upgrade to Starter, or add a keep-alive ping), not a code change — flag it rather than silently re-diagnosing it each time it recurs.

**The free instance has 512MB, and concurrent `GET /jobs` requests have OOM-killed it** (13 & 25 Nov 2026, Render event `server_failed` / `oomKilled`). The 25 Nov case: the feed's search box sent one request per keystroke ("t", "te", "tes", "test"). Each was a 13–15s `ILIKE '%…%'` scan over descriptions, and `JobSearcher.search()` eager-loaded *every user's* `job_matches` + `applications` for each of the 150 over-fetched jobs, so the joined SQL result repeated the full job row, description included, ~70×. Memory went from 59MB to over 300MB in a minute. Fixes: the search input is debounced (`lib/useDebouncedValue.ts`); the API calls `search(load_relations=False, load_description=False)`; list endpoints (`GET /jobs`, `GET /jobs/rejected`) return `JobSummaryOut` (no `description`), and only `GET /jobs/{id}` returns the full `JobOut`. Don't reintroduce eager loading of all-user relations or descriptions on list paths. The keyword search is still a sequential `ILIKE` scan; a full-text index is the remaining fix if it recurs.

**A cold `jobhunter-api` at sign-in time silently strands the user with a tokenless session, not just a slow request.** `web/frontend/lib/auth.ts`'s `jwt()` callback exchanges the Google `id_token` for our API JWT via `POST ${API_URL}/auth/google` — but only once, at the moment of sign-in (`account?.id_token` is only present then). If that call fails or times out (e.g. it raced the Render cold start above), the `catch` block swallows it with no retry and no error surfaced; `token.apiToken` is simply never set. Because sessions use JWT strategy, that tokenless session gets cached in the browser cookie and persists for the full session lifetime (NextAuth default 30 days) — it is not re-attempted on later page loads. Symptom: the feed page renders *nothing at all* (no spinner, no error banner, no "No jobs found" text) because `feed/page.tsx`'s SWR fetch key is `token ? [...] : null` and every render branch is gated on `token`/`jobs` being truthy — so a missing token skips all of them silently. This is distinguishable from the Render-asleep case (above) by checking the DB first: if `job_matches` for the user is populated and recent, the data/matching pipeline is fine and this is the actual cause. The only user-facing fix today is sign out → sign back in (retries the exchange against a now-warm API); there is no code path that heals an already-broken session. Not yet fixed in code — would need the `jwt` callback to surface the failure (e.g. an error token value the client checks and redirects to a retry/error page) instead of silently caching a tokenless session.

### Invoke Lambda manually

The Lambda runs in two phases. Trigger them independently:

```bash
# Scrape only (also auto-invokes match on completion)
aws lambda invoke --function-name jobhunter-prod --region eu-west-1 \
  --invocation-type Event \
  --payload "$(echo '{}' | base64)" /dev/null

# Match only (score unmatched jobs for all profiled users)
aws lambda invoke --function-name jobhunter-prod --region eu-west-1 \
  --invocation-type Event \
  --payload "$(echo '{"action":"match"}' | base64)" /dev/null

# Watch logs
aws logs tail /aws/lambda/jobhunter-prod --region eu-west-1 --follow
```

## SSM Parameters

Adzuna API credentials are stored in SSM (eu-west-1), not in code or config:

- `/jobhunter/adzuna-app-id` — String
- `/jobhunter/adzuna-app-key` — String

Referenced in `template.yaml` via `{{resolve:ssm:/jobhunter/adzuna-app-id}}`.
Do **not** use `{{resolve:ssm-secure:...}}` — Lambda environment variables don't support SecureString.

## Pre-commit Hooks

black, isort, flake8, and mypy all run on commit. If black reformats a file, re-stage and commit again.

## Observability

### Grafana Cloud

Lambda logs → Grafana via CloudWatch data source. Dashboard at `grafana/lambda-dashboard.json` — import manually via Grafana UI when updated.

FastAPI (Render) logs → Grafana via Loki push. Env vars required on the Render service:
- `LOKI_URL` = `https://logs-prod-012.grafana.net`
- `LOKI_USER` = `1518410`
- `LOKI_TOKEN` = Grafana Cloud API token with `logs:write` scope

Loki data source in Grafana: `grafanacloud-jobhunter-logs`.

### SNS alerts

Lambda sends SNS alerts on match threshold (≥85% in prod). Topic: `jobhunter-notifications-prod` (eu-west-1). The topic has one subscriber (`NotificationEmail`), so the match email only lists matches for the user whose `User.email` equals `NOTIFY_USER_EMAIL` (wired from the same `NotificationEmail` parameter in `template.yaml`); other users are scored but not reported. Unset means no match email at all. Previously every user's high scores went into the one email with no indication whose they were — a per-user email digest is future work (possibly a paid feature).

The `jobhunter-errors-prod` CloudWatch alarm uses a **Logs Metric Filter** on `[ERROR]` log lines — not the `AWS/Lambda Errors` metric. This means Lambda timeouts do not trigger it (timeouts at full scraping budget are expected). `TreatMissingData: notBreaching` prevents INSUFFICIENT_DATA oscillation between invocations.

---

## Key Architecture Notes

- **Scrapers**: `BaseScraper` ABC in `src/job_scrapers/`. Registry in `src/job_scrapers/registry.py`. Default sources: ashby, bamboohr, bcg, greenhouse, lever, adzuna, themuse, workday, thoughtworks, smartrecruiters, coderland, dejobs, teamtailor, workable, indragroup, jobboardly, innovairv, tkhsecurity, experis, recruitee, fiftyskills, ripplehire, gibwork, avature. `recruitee` is multi-company (`DEFAULT_BOARDS` in `recruitee_scraper.py`) — bunq is one of its boards (`bunq.recruitee.com`), not a separate registry source; its public site (`careers.bunq.com`) is a custom Framer front-end with zero Recruitee branding, sitting on the same Recruitee backend. `fiftyskills` (`jobs.50skills.com/{slug}`) is the same multi-company shape (`DEFAULT_BOARDS` in `fiftyskills_scraper.py`) — a bare client-rendered SPA with zero server-rendered content and no ATS fingerprint in the HTML, so `ats_detector.py` detects it purely by URL host (`jobs.50skills.com`), no page-fingerprint fallback exists for it. The real API (`static-jobs-api.50skills.app`) was found by downloading the SPA's JS bundle and grepping for API host literals — the AI generator's headless capture found nothing on this site. `avature` (`avature_scraper.py`, `DEFAULT_BOARDS`, Bain first) is multi-company too but has **no JSON API** — it parses the server-rendered portal HTML: `{base_url}/SearchJobs/?folderOffset=N` (fixed 10 per page; page-size params and the 20-item RSS feed are useless) and per-job `FolderDetail`/`JobDetail` pages (labelled fields + a description field with no label; JSON-LD has only `datePosted`). Detail pages are fetched only for job IDs not already stored (4 threads, 240s budget per run), and a new job whose detail fetch fails is *deferred* to the next run, not stored — stored rows are never re-parsed, so storing it would leave it description-less forever. `source_job_id` is `{portal_key(base_url)}:{id}` (e.g. `careers.bain.com/jobs:107538`), deliberately *not* the company name: `scraper add` names Bain "Bain" while `DEFAULT_BOARDS` says "Bain & Company", so a name-keyed ID would store every job twice; a DB row whose portal matches an earlier board is skipped for the same reason. `requirements` are only the bullets under requirement-type headings (`_REQ_HEADING`/`_STOP_HEADING` in `avature_scraper.py`) — a Bain posting has ~28 `<li>` items, about half responsibilities/benefits/compensation; headings are often plain short paragraphs, not bold. Tuned on all 256 Bain postings: 250 get requirements, the rest have no requirements list and get the matcher's neutral skill score. Parser tests run on trimmed real pages in `tests/fixtures/avature/`. `ats_detector.py` fingerprints `<meta name="avature.portal.id">` and takes the portal root from `avature.portal.urlPath` (`careers.bain.com` → `/jobs`). The AI generator's draft for Bain fetched 1 of 255 jobs yet passed live validation — its fuzzy class regex matched one wrapper div — so a clean validation report says nothing about coverage; compare against the portal's own job count.
- **`_parse_job()` output schema**: full contract is documented at the abstract method in `base_scraper.py` — read it before writing or reviewing a scraper. `_create_job_object()` reads the returned dict with `.get(key)`, so a wrong key name fails silently as `None` on that column, never as an error. Required: `source_job_id`, `title`, `company`, `apply_url` (not `url`). The two fields that most commonly drift: `country` must be lowercase ISO2 — `JobSearcher`'s country filter is a case-sensitive `IN` against lowercase codes, so an uppercase `"ES"` (Indra Group and Innova-IRV did this) silently drops the job out of remote searches for users with `preferred_countries` set; `_create_job_object()` now lowercases it as a backstop; `remote` must be the string `"remote"`/`"hybrid"`/`"onsite"`/`None` — not a bool, since `job_matcher.py`/`job_searcher.py` compare it against those literal strings; `posted_date` must be a `datetime` object, not an ISO string. There is no `employment_type` column on `Job` — returning one is silently discarded. `requirements` may be a plain string *or* a `List[str]` — `job_matcher.py`'s `_score_skills()`/`_requirement_items()` normalize either shape now; previously the docstring claimed "always a string" while greenhouse/lever always returned a list, and `_score_skills()` assumed list, so every string-typed job (Recruitee/SmartRecruiters/Workable) got its `requirements` iterated character-by-character and silently scored skill_score ≈ 0. The opposite failure followed that fix: a `requirements` value that doesn't split — Workable's `<li>` items flattened to one unpunctuated string, or older Lever rows holding a one-item list of raw `<li>` markup — counted as a single requirement, so any one skill-word overlap was 1/1 coverage = 35/35. `_requirement_items()` now splits on block-level HTML tags and, for chunks still over 300 chars, on lowercase→Capitalised word boundaries; `_score_skills()` also caps the score when there are fewer than `_MIN_CONFIDENT_REQS` (4) items (1 item → at most 55% of max). `JobMatch` rows are not recomputed after a *matcher code* change, so scores written before one stay stale until rescored (profile and rejection changes do trigger a rescore — see below).
- **GibWork Ashby enrichment**: `gibwork` (Gibraltar aggregator) has no description/remote/posted_date in its feed. For jobs linking to `jobs.ashbyhq.com/{slug}/{id}`, `GibWorkScraper._fetch_jobs()` fetches each Ashby board once and attaches the posting as `_ashby`; `_parse_job()` fills those three fields via `parse_ashby_details()` in `ashby_scraper.py` (shared with `AshbyScraper`, so both read `workplaceType` etc. identically). Company, `country="gi"`, `source_type` and `source_job_id` stay GibWork's. There's no cross-source dedup, so GibWork *skips* any Ashby/SmartRecruiters job whose board is already covered by that scraper's defaults or active `scraper_config` rows (`_covered_boards()`/`is_covered()`) — e.g. Playtech, a SmartRecruiters default, was stored twice before this, the GibWork copy empty. Adding a board to the Ashby/SmartRecruiters scraper therefore removes it from GibWork automatically; its old GibWork rows stop being refreshed and expire after 7 days. `scripts/backfill_gibwork_ashby.py` backfills existing rows. GibWork's non-Ashby jobs (elmartillo, Pinpoint, SmartRecruiters, none) remain description-less.
- **DB-driven scraper config**: `scraper_config` table (`ScraperConfig` model). Each ATS scraper merges its hardcoded defaults with active rows from this table at runtime — adding a company requires no code change or Lambda deploy. Managed via `job-agent scraper add/list/disable/remove`.
- **ATS auto-detection**: `src/job_scrapers/ats_detector.py`. `detect_ats(url)` identifies the platform from URL patterns first, then page fingerprints (CSP + HTML), then blind probes (in order: SmartRecruiters, Greenhouse, Workable) that derive a slug from the hostname and hit the ATS's public API directly — these run even when the page fetch returns 403, so they also cover careers pages behind a bot challenge we can't read (`www.raspberrypi.com/jobs` is a Cloudflare challenge; the Workable probe finds account `raspberrypi` and takes the display name from Workable's response). They handle custom-domain sites that proxy the ATS server-side with zero client-visible fingerprint, e.g. `sixt.jobs` (SmartRecruiters) or `careers.nebius.com` (Greenhouse via a Next.js SSR proxy — the only leaked signal at all is `greenhouse.io/ai_opt_out_request` links, which carry a job ID, not the board token). Returns `(source_name, config_dict)` or `None`. For Teamtailor specifically, a page-fingerprint match (`teamtailor-cdn.com`) doesn't mean the matched page's own host serves `/jobs.json` — a marketing page can *embed* a Teamtailor jobs widget while living on an unrelated domain that 404s on `/jobs.json` itself, e.g. `multiversecomputing.com/join-us` embeds a widget pointing at `multiversecomputing.teamtailor.com` (the real career site) rather than being Teamtailor-hosted itself. `_find_teamtailor_subdomain()` looks for an explicit `{company}.teamtailor.com` reference in the page (excluding generic hosts every Teamtailor page links to — `app.`/`www.teamtailor.com`) and prefers it over the page's own host when present; a genuine custom-domain Teamtailor site (e.g. `careers.theworkshop.com`, in `DEFAULT_BOARDS`) never contains such a reference, so this doesn't disturb that case. Page fingerprints are a plain substring match, so before matching, input-placeholder values (`placeholder="..."` attributes and `"placeholder":"..."` JSON keys) are stripped, and slug extraction skips example words (`_PLACEHOLDER_SLUGS`: `company`, `yourcompany`, …). Both were added after the job aggregator `app.nodi.global` was "detected" as Lever with `{"company": "company"}`, purely from its import form's `https://jobs.lever.co/company/role` placeholder.
- **AI scraper draft generator**: `src/job_scrapers/scraper_generator.py`. `generate_scraper(url)` fetches the page, scans JS bundles for API patterns, and probes candidate endpoints; if nothing is found, renders the page in headless Chromium (Playwright — CLI-only, excluded from `requirements-lambda.txt`) and captures the real XHR/fetch calls it makes, since client-rendered pages (React/Vue/Sitecore) never expose their API in static HTML or JS source; if still nothing, falls back to scanning HTML for an embedded job-listing sample. Calls Claude Haiku to produce a draft `BaseScraper` subclass. Returns `(output_path, n_confirmed_endpoints)`. When `n_confirmed == 0`, the generated file includes a `LOW CONFIDENCE` header and the CLI prints a prominent warning — the API URL is a guess from JS analysis only. `insecure=True` (CLI: `--insecure`) skips TLS verification for a site with a known broken cert chain (server-side misconfig, not fixable locally) — never the default.
- **Generated-scraper validation**: `run_generated_scraper_check()` in `scraper_generator.py` runs automatically after `scraper add`/`scraper generate` writes a draft. It dynamically imports the draft, calls `_fetch_jobs()` once and `_parse_job()` on a live sample — never `scrape()`/`session.commit()`, so nothing is written to the DB — and validates two ways: `validate_parsed_job()` in `base_scraper.py` (per-job schema: required keys present, correct types) and `validate_job_batch()` (cross-record: multiple *different-titled* jobs sharing one `apply_url`/`source_job_id`, a sign the per-job link/ID extraction fell back to a generic page rather than each job's real one). The batch check exists because a per-job-valid dataset can still be semantically wrong — a broken selector once matched nav/UI chrome as "jobs," all pointing at the same listing-page URL, and no single dict's shape was wrong enough to catch it alone. Results print in the CLI as `problems` (per-job) and `batch_problems`.
- **`job-agent scraper` commands**: `add <url>` detects the ATS and inserts to DB; if detection fails, runs the AI generator automatically, then the live validation above. `generate <url>` runs the AI generator directly (same live validation); if a known ATS is detected, adds to DB directly instead. Neither command redirects to the other — both complete the action.
- **Lambda flow**: Two separate invocations dispatched by event payload. **Scrape phase** (`{}` or `{"action":"scrape"}`): scrape all sources concurrently → expire stale listings → invoke self async with `{"action":"match"}`. **Match phase** (`{"action":"match"}`): compute per-user scores → SNS notification. Each phase gets the full 600s budget. Writes directly to Neon (no S3 SQLite). The match phase has **two triggers**: the async self-invoke after each 6-hourly scrape, and a separate `ScheduledMatch` EventBridge rule (`MatchScheduleRate` in `template.yaml`, default `rate(2 hours)`, prod only) that runs `{"action":"match"}` between scrapes.
- **Concurrent scraping**: All scrapers run in parallel via `ThreadPoolExecutor` in `lambda_handler.py`. Each scraper gets its own `get_session()` — no shared mutable state between threads. Wall-clock time is the slowest single scraper, not the sum.
- **Lambda stability**: `ReservedConcurrentExecutions: 1` prevents overlapping invocations — the match invocation queues behind the scrape and starts when scrape exits. `EventInvokeConfig.MaximumRetryAttempts: 0` stops AWS retrying on failure.
- **Lambda timeout**: 600s per phase. Matching is capped at `MAX_MATCH_PER_RUN` (default 5000) divided evenly across profiled users (those with cv_text, skills, or target_titles set). Budget is not diluted by users who signed up but never set up a profile. Users are processed **least-recently-matched first** (never-matched first), and `_do_match()` stops starting new users when under `_MATCH_DEADLINE_MARGIN_MS` (30s) of the budget remains, so a run that can't finish ends cleanly and the skipped users lead the next run. It commits once per user (`compute_match_for_user(..., commit=False)`), not per job. Before issue #44 every match run timed out: users were iterated in arbitrary-but-stable order, and each `(job_id, user_id)` lookup in `compute_match_for_user` was a ~280ms seq scan of ~3.3M `job_matches` rows, so ~16s/user × 70 users never fit and the newest users got no matches for weeks. The fix's main part is the `ix_job_matches_user_job (user_id, job_id)` index (declared on `JobMatch`; created on prod with `CREATE INDEX CONCURRENTLY`, since `create_all()` never adds indexes to existing tables) — lookups are now ~0.03ms. To run matching locally: `DATABASE_URL="..." .venv/bin/job-agent match`.
- **Adzuna circuit breaker**: After 3 consecutive non-200 responses for a country, remaining search terms for that country are skipped. Prevents a flaky country (e.g. `sg`, `in` returning 502) from burning the full Lambda budget.
- **Lambda memory**: 512MB.
- **Multi-user**: multiple users supported. Each user has their own `JobMatch` rows. The matching query uses a per-user subquery (`Job.id.notin_(matched_job_ids_for_this_user)`) — not a global outerjoin. Sign-up is open — `is_approved` is retained in the DB but not enforced anywhere.
- **Job rejections ("not interested")**: `RejectedJob` model (`user_id`, `job_id`, `reason`, `created_at`) — distinct from `Application.status == "rejected"`, which means the *employer* rejected the candidate. Tracked via `src/job_rejections.py` (`reject_job`/`unreject_job`/`get_rejected_jobs`/`get_rejected_job_ids`). Every function requires a real `user_id` and raises on `None` — there is deliberately no unscoped mode: the CLI used to pass `None`, which matched *any* user's rejection of the same job, so `jobs reject`/`unreject` could overwrite or delete another user's row. The CLI commands now take a required `--user-id`. `GET /jobs` excludes a user's rejected jobs unconditionally (like inactive jobs); `GET /jobs/rejected` lists them for the frontend's "Not interested" tab (undo via `DELETE /jobs/{job_id}/reject`). Feeds back into scoring: `job_matcher._load_rejection_signals()` (cached per-user on the `User` instance passed into `compute_match_for_user`, since every call site loops per-user-then-per-job) computes a capped `rejection_penalty` — +15 pts if the job's company has ≥2 prior rejections, +15 pts if the job matches one of the user's rejection *reasons* (semantic, below), capped at 20 total — subtracted after the five weighted dimensions are summed. Rejections without a reason (or whose vectors aren't stored yet) fall back to the old up-to-+10 title-Jaccard overlap with the rejected title; a reasoned rejection never uses title overlap, because the reason says *why* ("Mexico based" must not penalise every Scrum Master role). Persisted on `JobMatch.rejection_penalty` (added via `ALTER TABLE job_matches ADD COLUMN IF NOT EXISTS rejection_penalty FLOAT NOT NULL DEFAULT 0`) so `ScoreBreakdown.tsx` can show *why* the total is lower than the five dimension bars sum to.
- **Semantic rejection reasons** (`src/rejection_semantics.py`, `src/embeddings.py`): each reason is embedded (OpenAI `text-embedding-3-small`, 512 dims, called via `requests` — no SDK in the Lambda image) and compared with job text. A reason is a *location* reason if its rejected job's location is closer to it than its title is ("India based"), else a *title* reason ("Internship"). Location reasons hit jobs at cosine ≥ 0.55 on location; title reasons hit only the top 0.5% of active jobs by title similarity and never below 0.60 — without that percentile cap a short generic reason ("Support Engineer") hit ~3,900 plain "Software Engineer" jobs in evaluation. A title hit is dropped when the job is at least as close to one of the user's `target_titles` as to the reason. Thresholds were tuned on real data (user 1, Oct 2026) — re-evaluate before changing them. **Per-user isolation is a hard requirement**: job title/location vectors are a shared cache (`text_embeddings`, keyed by model + sha1 of the text — job text only); a reason vector lives only on its own `RejectedJob.reason_vec` and target vectors only on that user's `UserPreferences.target_titles_vec` (with `target_titles_vec_source` to detect edits). Never move user-entered text into the shared cache. **Embeddings are created only by `ensure_embeddings()`**, at the start of the Lambda match phase (and CLI `match`), which needs `OPENAI_API_KEY` (already wired into the Lambda from SSM `/jobhunter/openai-api-key`). Scoring only *reads* stored vectors, so the Render API's CV-upload re-score works without a key; anything unembedded degrades to title overlap and the user stays flagged. Similarities are computed in numpy (`numpy` is in both `requirements-lambda.txt` and `web/api/requirements.txt`), not pgvector — keeps SQLite tests working. **Tests never call the real API**: `tests/conftest.py` unsets `OPENAI_API_KEY` for every test; tests that need vectors pass a fake bag-of-words embedder.
- **Multi-location grouping in the feed**: employers often post one role once per city/country (separate ATS postings with identical scores — e.g. Talan's 8 Latin American copies of one remote role), which flooded the feed. `GET /jobs` (`jobs_router.py`) collapses jobs sharing `_group_key()` — lowercased company, normalised title (whitespace + dash variants), `remote` — into one card: the first in sort order is the representative, the rest go in `JobOut.other_locations` (`JobCard.tsx` shows "+N locations"). Presentation only; stored jobs/matches are untouched. Pagination slices *groups*, over-fetching `_GROUP_OVERFETCH` (3×) rows from `JobSearcher`. Rejecting any posting hides its whole group, so "Not interested" writes one `RejectedJob` row — rejecting each sibling would trip the ≥2-rejections company penalty for that company's other jobs. Only `GET /jobs` groups; `/jobs/rejected` and `/jobs/{id}` don't.
- **Rejection penalty refresh**: `JobMatch` rows are never recomputed otherwise, so a new rejection used to affect only jobs scored after it. `reject_job`/`unreject_job` (and a changed reason, which also clears `reason_vec`) set `User.rejections_updated_at`; the Lambda match phase's `_refresh_rejection_scores()` runs `ensure_embeddings()` then `job_matcher.refresh_rejection_penalties()`, which re-scores only flagged users' existing active matches (penalty only — the stored five dimensions are reused) and sets `User.rejection_penalty_refreshed_at`. A degraded refresh leaves the user flagged so the next run retries. The new columns (`user.rejections_updated_at`, `user.rejection_penalty_refreshed_at`, `rejected_jobs.reason_vec`, `user_preferences.target_titles_vec` + `target_titles_vec_source`) were added with manual `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` before deploy; `text_embeddings` is created by `create_all()`.
- **Profile rescore**: a profile change used to affect only jobs scored after it (only CV upload rescored, via an in-API background task that walked all ~164k jobs on the free Render instance and could die mid-run). Now `PUT /preferences` (only when a field in `job_matcher.SCORING_PREFERENCE_FIELDS` actually changes value), skill delete and CV upload call `job_matcher.mark_profile_changed()`, which sets `User.profile_updated_at`; the Lambda match phase's `_refresh_profile_scores()` (after the rejection refresh, before new matches) runs `refresh_profile_scores()`, recomputing all five dimensions + rejection penalty on each flagged user's active matches in 1000-row keyset batches, written as one `UPDATE ... FROM (VALUES ...)` per batch on Postgres (`_bulk_update_matches()` — psycopg2's default `executemany_mode="values_only"` sends an ORM bulk UPDATE as one round trip *per row*, which made the first prod run take ~250s per 16k-row user and starve new matching; SQLite tests keep the ORM bulk path because SQLite can't alias VALUES columns), then sets `User.profile_rescored_at` to the time the rescore *started* (an edit mid-run stays flagged). It stops `_PROFILE_RESCORE_RESERVE_MS` (4 min) before the match deadline so new-job matching always keeps time; a user cut short stays flagged, and on retry its already-rescored rows are unchanged and so not rewritten. Latency is ≤2h via `ScheduledMatch`. `PUT /preferences` returns `rescore_scheduled: true` when it flagged, which drives the preferences page's "rescored within 2 hours" notice with **Undo** (PUTs back the pre-save server state). For that to restore unset fields, `PUT /preferences` uses `model_dump(exclude_unset=True)` — an explicit `null` now clears a field (it used to be ignored). The columns were added with `ALTER TABLE "user" ADD COLUMN IF NOT EXISTS profile_updated_at TIMESTAMP NULL, ADD COLUMN IF NOT EXISTS profile_rescored_at TIMESTAMP NULL` before deploy. A new scorer that reads another `UserPreferences` field must be added to `SCORING_PREFERENCE_FIELDS`, or edits to it won't trigger a rescore. Rescore cost per user is dominated by pure-Python scoring (Lambda at 512MB has roughly a third of a vCPU): `_score_title_cached()` and `_skill_tokens()` are process-wide `functools.lru_cache`s keyed on their arguments, and `_score_title` skips `SequenceMatcher.ratio()` when `quick_ratio()` can't beat the best score — all exact (verified identical on ~39k real jobs). Keep those functions pure: a cached scorer that reads anything other than its arguments would serve stale scores across users. An `onsite` preference with `preferred_locations` set now requires a location match (it used to give full location points to every non-remote job worldwide).
- **New tables auto-create on API boot too**: `web/api/main.py`'s `_lifespan()` calls `Base.metadata.create_all()` once at startup (same idempotent `CREATE TABLE IF NOT EXISTS`-shaped call `src.database.init_db()` already makes for Lambda/CLI on every run). Wrapped in try/except — a DB hiccup at boot logs `startup_create_tables_failed` rather than crash-looping the service, which also means it fails silently if genuinely misconfigured, so check logs if a brand-new table 500s as "relation does not exist" right after a deploy. This closes a gap that caused a real prod outage: `RejectedJob`/`rejected_jobs` shipped in a PR, passed all tests, deployed clean to Lambda and Render — but the *table* only gets created by `create_all()`, which the Render API never called, so `GET /jobs` 500'd until the table was created by hand in Neon. `create_all()` never alters existing tables — a new **column** on an existing table (like `rejection_penalty` above) still needs a manual `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` before/at deploy, this fix doesn't cover that case.
- **AI content generation**: `POST /jobs/{job_id}/generate` with `{ type: "cover_letter" | "tailored_cv" | "recruiter_message" }`. Implemented in `web/api/routers/generate_router.py`; delegates to `jobhunter_ai.content_generator` (private package). Returns 503 if the package is not installed, 400 if the user has no CV uploaded. Uses Claude Haiku (`claude-haiku-4-5-20251001`) via `LLMClient` in jobhunter-ai for cost efficiency.
- **jobhunter-ai package**: private GitHub repo (`PeteBoucher/jobhunter-ai`). Installed on Render via `pip install git+https://${GITHUB_TOKEN}@github.com/peteboucher/jobhunter-ai.git` in the build command. Exports: `generate_cover_letter`, `generate_tailored_cv`, `generate_recruiter_message`, `apply_to_job`, `auto_apply_jobs`, `init_db_extensions`. Imports inside `try/except ImportError` blocks don't need `# type: ignore` — mypy auto-suppresses.
- **SNS match threshold**: Notifications fire at ≥ 85% match score in prod (template default is 70). Controlled by `MinMatchScoreNotify` in `samconfig.toml` — config-only change, no Lambda rebuild needed.
- **CI Lambda build and the containerd image store**: `deploy-lambda` builds an arm64 image (`Dockerfile.lambda` `FROM --platform=linux/arm64`) on an amd64 runner via QEMU. From 2026-11-03 `ubuntu-latest` became ubuntu-26.04 with Docker 29, which turns on the containerd image store by default, and every `sam build` then failed with `failed to export image: NotFound: content digest sha256:... not found` right after the base-image pull. The job's "Disable containerd image store" step sets `features.containerd-snapshotter=false` in `/etc/docker/daemon.json` and restarts Docker. Don't remove it unless the build has been moved to a native arm64 runner.
- **CI/CD**: `.github/workflows/ci.yml` — Python lint + tests, then Vitest frontend tests, then Render deploy hook + Vercel CLI deploy (master only). Required secrets: `RENDER_DEPLOY_HOOK_URL`, `VERCEL_TOKEN`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID`. Vercel GitHub integration is disabled (`vercel.json` sets `"github": { "enabled": false }`) — deploy is driven entirely by CI.
- **Stale job expiry**: `Job.is_active` (Boolean, default True). After each scrape, `BaseScraper.scrape()` bulk-updates `scraped_at` and `is_active=True` for all jobs seen in the current fetch (resets the expiry clock). Lambda then marks any job with `scraped_at < now - 7 days` as `is_active=False` (`_EXPIRY_DAYS` in `lambda_handler.py`). `JobSearcher.search()` filters `is_active=True` — inactive jobs are hidden from the feed but rows are preserved for application history. Column added via `ALTER TABLE jobs ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE`.
- **Existing job rows are never re-parsed**: `BaseScraper.scrape()` skips any `source_job_id` it has already stored and only refreshes `scraped_at`/`is_active` — so a `_parse_job()` fix changes new rows only. Correcting a field on rows already in the DB needs a one-off backfill, and their `JobMatch` scores a rescore. `scripts/backfill_remote.py --source <name>` (first written for Lever in issue #38, generalised for Ashby/SmartRecruiters/Workable in #57) is the pattern — re-fetch, re-parse with the current `_parse_job()`, diff, update, then re-score just the affected dimension in one pass over `job_matches` (there is still no index leading on `job_id` alone); supports `--dry-run`. `"onsite"` and `NULL` score identically in `_score_location_remote()` and `JobSearcher`'s onsite filter, so a `NULL → onsite` backfill changes no scores — it only makes "unknown" distinguishable from "known on-site". Workplace sources: Ashby `workplaceType` (authoritative; `isRemote` is also true on hybrid roles), SmartRecruiters `location.remote`/`location.hybrid` (always present — both false means on-site), Workable v3 `workplace` (`remote`/`hybrid`/`on_site`; the `remote` bool has no hybrid state).
- **Application auto-archiving**: `Application.archived`/`archived_at` (added via `ALTER TABLE applications ADD COLUMN IF NOT EXISTS ...`). Right after the Lambda's stale-job-expiry sweep (same session, `lambda_handler.py`'s `_do_scrape()`), `archive_applications_for_inactive_jobs()` in `application_tracker.py` bulk-soft-archives any `Application` row (any status — Saved, Applied, Interview, Offer, Rejected) whose linked job has gone `is_active=False`. `ApplicationTracker`'s read methods (`get_all_applications`, `get_applications_by_status`, `get_saved_jobs`, `get_applied_jobs`, `get_interview_schedule`) all filter `archived=False` by default, so archived cards silently drop out of the kanban feed once their listing expires — no UI/cron changes needed, and the row stays in the DB (not hard-deleted) for potential recovery. `DELETE /applications/{id}` (manual "withdraw") is a separate, unrelated hard-delete path.
- **Neon idle SSL timeout**: Neon closes idle connections after ~5 min. `create_engine_instance()` sets TCP keepalives (`keepalives_idle=60`) and `pool_pre_ping=True`. `BaseScraper.scrape()` calls `session.invalidate()` after `_fetch_jobs()` so the connection is dropped cleanly before the DB write phase — `session.close()` would fail because it tries to rollback on a dead SSL link. Do not bypass `create_engine_instance()` with a bare `create_engine()` call.
- **Mobile layout**: `(app)/layout.tsx` uses `h-screen overflow-hidden` + flex column. Sidebar is `hidden md:flex`. Mobile gets a top bar (logo + avatar) and a bottom nav bar (`shrink-0`, not `fixed`). The `<main>` is `flex-1 overflow-auto` — content scrolls inside, nav stays pinned. Do not use `position: fixed` for the bottom nav — `overflow-x-auto` on child pages breaks fixed positioning.
