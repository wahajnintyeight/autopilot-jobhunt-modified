# 05 — Integrations

## Telegram and Discord notifications (optional)

After each scan, autopilot can message you the top matches through Telegram or a
Discord webhook. **Entirely optional** — if you skip both, results still save to CSV
and print to the terminal; nothing crashes.

### Set it up

Telegram:

1. Open Telegram, message **@BotFather**, send `/newbot`, follow the prompts.
2. Copy the **bot token** (looks like `8024470769:AAFw…`).
3. Message **@userinfobot** to get your numeric **chat_id** (e.g. `123456789`).

Discord:

1. In Discord, create a webhook for the channel you want.
2. Copy the webhook URL.

### Configure

Add Telegram values to `.env` (or the `telegram` block in `config.json`):

```bash
TELEGRAM_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_numeric_chat_id_here
```

Add Discord to `.env` (or the `discord` block in `config.json`):

```bash
DISCORD_WEBHOOK_URL=your_discord_webhook_url_here
```

Telegram and Discord are independent. Either one can be enabled on its own, and the
same high-scoring matches are sent to whichever notifier is configured. What gets sent:
the top `top_n` matches — company, title, location/remote, stack, one-line reason, and
the apply link. Scan errors (if any) are sent as a separate Telegram message when Telegram
is configured; Discord receives matching jobs.

> **What leaves your machine:** match summaries go to Telegram's servers or your
> Discord webhook, into your own chat/channel. It's a notification only — autopilot
> never applies to anything. See [PRIVACY.md](../PRIVACY.md).

### Verify

Run a scan with Telegram and/or Discord configured — you should receive a "Job Hunt —
<date>" message. If not, check [08 — Troubleshooting](08-troubleshooting.md); a
missing/incorrect token or webhook just means the scan completes without a notification
(results still in the CSV).

## Next

- [06 — MCP server & Skill](06-mcp-and-skill.md)

## JobSpy discovery (opt in)

Install `pip install 'autopilot-jobhunt[jobspy]'` and add this optional section to your existing `config.json`:

```json
"jobspy": {
  "enabled": true,
  "sources": [],
  "search_terms": ["backend engineer"],
  "location": "",
  "results_wanted": 20
}
```

Run `autopilot jobspy`. Choose source names only after checking the relevant site's terms; the empty list above must be filled before running. Sources and queries are checked independently; source results and errors are recorded in `state/source_status.json`. A source that does not expose error information is reported as uncertain. Jobs are scored and added to history; failed scoring remains retryable. Consult each job board's terms before enabling its source. JobSpy support and available fields depend on its installed version, and boards can block automated access.

For Indeed, set `"country_indeed"` to a country supported by the installed JobSpy version when searching outside the USA; otherwise JobSpy uses its USA default. For example, `"country_indeed": "germany"` selects the German catalogue. Check the provider's access rules before enabling it.

To schedule this source, explicitly add an entry such as `{"name": "jobspy_daily", "action": "jobspy_scan", "cron": "0 3 * * *"}` to `service.schedules`. No JobSpy schedule is added automatically.

## Provider research (26 November 2026)

The [Himalayas API](https://himalayas.app/api) and [Startup Jobs RSS feed](https://startup.jobs/api) both returned HTTP 200 during a bounded read-only check. Both feeds are available through the opt-in `autopilot feeds` command. Himalayas requires its application link and visible source attribution, and listings must be removed when closed; Startup Jobs requires linking back and source credit. See their [Himalayas terms](https://himalayas.app/terms) and [Startup Jobs terms](https://startup.jobs/terms).

On 27 November 2026, the installed adapters fetched and normalized 20 Himalayas listings (with a continuation available) and 50 Startup Jobs listings in a read-only check. A later Himalayas check confirmed its numeric UTC-offset restrictions and verified that one listing was open. These checks did not score jobs or modify scan state.

A separate isolated Startup Jobs pipeline check on 27 November fetched 50 live listings, scored them with a deterministic stub, saved 50 history records, and reported successful source and scoring outcomes with no pending jobs. It did not use a live LLM or alter project state.

The [Remote OK API](https://remoteok.com/api) returned live data through a web check on 27 November 2026, but this machine could not resolve its hostname during a direct adapter check. Its [FAQ](https://remoteok.com/faq) requires credit and a link back to the original Remote OK listing; the adapter retains both. The connected OpeningsMCP freehire search returned a decoding error on a read-only test; it is not currently configured as an application source. These checks do not establish ongoing availability.

To enable public feeds, add `"public_feeds": {"enabled": true, "sources": ["himalayas", "startup_jobs", "remote_ok"]}` to `config.json`, omitting any sources you do not want. Run `autopilot feeds`; an optional schedule uses action `public_feeds_scan`. Each Himalayas job is checked against the provider before it is shown, and the dashboard hides it after 15 minutes or its expiry. Provider availability can change and an unsuccessful verification prevents a match from being advertised.

JobSpy and public-feed discoveries also collect unfamiliar employer leads in `state/company_candidates.json`. The Companies view shows listing and employer-location evidence separately, suggests possible watchlist duplicates, and lets you search for and check a careers page. The page check matches the employer in its URL and content; review the linked evidence before explicitly adding the candidate. A check expires after seven days. Existing watchlist entries are never replaced by this flow.

## OpeningsMCP (opt in)

Install the MCP extra (`pip install 'autopilot-jobhunt[mcp]'`), install and run [OpeningsMCP](https://github.com/amikai/openings-mcp) locally, and add a section such as:

```json
"openings_mcp": {
  "enabled": true,
  "url": "http://127.0.0.1:8080",
  "queries": [{"tool": "amazon_search_jobs", "arguments": {}}]
}
```

Run `autopilot openings`. Supply search arguments supported by your installed server version. Only read-only search tools are accepted. A schedule is optional and must explicitly use the `openings_scan` action. The server is unofficial, uses public provider endpoints, and asks users to follow each provider's terms and query at a human pace; do not configure bulk harvesting. The client records failed, unavailable and authentication-required responses separately. A read-only check on 26 November 2026 returned Amazon results; Flowxtra and freehire returned decoding errors, so those providers should be treated as unavailable until a subsequent check succeeds.

Connection refusal is reported as unavailable. An explicit authentication error is reported separately; an HTTP 403 without such an indication is a failure because it can also mean a block or insufficient permission.

On 27 November 2026, bounded OpeningsMCP searches returned Google and Meta listings; a TSMC search for software engineer in Dresden returned a valid empty response. An Apple search for software engineer in the USA returned 20 listings and reported 4,205 total matches. These checks do not establish permission to automate any provider.

The [Cake terms](https://www.cake.me/terms-of-service?lang=en) prohibit automated extraction or monitoring without written consent, and [104's membership terms](https://accounts.104.com.tw/terms) prohibit using automation tools not provided by the platform. No live Cake or 104 search was performed for this verification. Verify applicable authorization before configuring either adapter. Mynavi's separate [student-site policy](https://job.mynavi.jp/sitepolicy/index.html) prohibits automated collection; it does not establish the terms for the Tenshoku adapter, which remain unverified here.

On 27 November 2026, [Mynavi Tenshoku's robots policy](https://tenshoku.mynavi.jp/robots.txt) disallowed several paths for general crawlers, including `/job/` and `/rss/`. No Tenshoku search was run; the robots file alone does not establish permission or availability for the adapter. Attempts to read the Jobindex, 104, and Cake robots files through the web checker were unsuccessful, so their crawler policies were not verified by that check.

Separate bounded Google, Apple, Meta, and TSMC search-to-detail checks on 27 November returned listings with IDs and public URLs and detail fields used by the adapter. Google supplied `about`, `qualifications`, and `responsibilities`; Apple and Meta supplied `description` and qualifications; TSMC supplied responsibilities and qualifications. The TSMC Arizona search reported 116 matches, with 10 on the first page. These checks did not score or save the jobs.

No local `config.json` or `.env` was present during the 26 November 2026 verification, so the configured LLM and credentialed TinyFish/Apify scans were not exercised. Existing configuration and state were not replaced. Apify, JobSpy, public feeds and OpeningsMCP can run without a TinyFish key; only operations that use TinyFish, such as careers-page searches and verification, require it.

On 27 November 2026, a synthetic single-job scoring check using available environment credentials did not succeed: Claude CLI returned an expired-login error and DeepSeek returned HTTP 402 (insufficient balance). No project configuration or scan state was written. Reauthenticate or fund a provider before verifying live scoring; TinyFish and Apify credentials were not available in the environment.

A later 27 November check confirmed that the root watchlist has no Git diff, `config.json` and `.env` are absent, and `state/` contains only `.gitkeep`. Both example configurations keep JobSpy, public feeds, and OpeningsMCP disabled, and their existing schedule lists match the original checkout.

The UI production build and a repository-wide check of tracked and unignored text files passed on 27 November 2026; no checked file exceeded 1,000 lines. The Python suite passed 295 tests with 85.29% coverage, exceeding the configured 85% gate. Coverage includes normalization and malformed-response checks for every supported OpeningsMCP search adapter and a discovery-to-watchlist review flow.

A wheel built successfully on 27 November with `uv build --wheel`; inspection confirmed the discovery, candidate-review, and storage modules, dashboard assets, and the `apify`, `jobspy`, and `mcp` optional extras are included. An extracted wheel served the dashboard over HTTP from a separate working directory. Run `npm run build` in `ui` to refresh both the local build and the packaged dashboard assets before building a wheel.

All scan commands, exports, candidate-page checks, and candidate approvals share an operating-system lock in `state/.scan.lock`. If another operation is running against the same working directory, a conflicting operation fails with a retry message rather than writing over its state. Dashboard reads remain available during a scan; expired-listing cleanup waits for a later dashboard load. The lock is released when the process exits; the lock file itself can remain in place.

JobSpy 1.5.0's installed Python interface was checked on 26 November 2026. Its `fetch_description` option is enabled by default here; jobs returned without a description remain retryable. [Indeed's site rules](https://www.indeed.com/legal) restrict automated access without express permission, and [LinkedIn's user agreement](https://www.linkedin.com/legal/user-agreement) also restricts automated access. No live JobSpy search was performed against those providers; availability and authorization should not be inferred from the adapter. Separate bounded OpeningsMCP LinkedIn and Indeed searches returned records during the check, but those results do not establish that automated access is permitted.

OpeningsMCP search results may contain only summaries. Where the provider returns the identifier required by its detail tool, the client fetches at most five missing descriptions per query in a pass, plus at most five saved pending details; remaining jobs are kept unscored and retryable. Other results without descriptions are also retained for retry rather than treated as non-matches. The local MCP transport was smoke-tested against a temporary mock server. A bounded live company search and detail lookup for Stripe succeeded on 26 November 2026.

Himalayas listings are excluded from CSV files because a static export cannot be withdrawn when a job closes. The dashboard shows them only shortly after a successful availability check. Expired or confirmed closed Himalayas listings are removed from managed results and candidate evidence on the next scan, dashboard load, or export; other records are retained. CSV files created before this change are not rewritten and should be reviewed or removed by their owner if they contain Himalayas listings.

Unscored jobs are retried from history on subsequent scans of their enabled source, even if they have fallen off the provider's current result page. A job with no usable description remains pending rather than being treated as a non-match. Careers-page retries still require TinyFish when the saved job lacks fetched content.

On 26 November 2026, bounded requests to the Indeed, LinkedIn, and Bayt `robots.txt` endpoints returned HTTP 200. These are reachability checks only: no JobSpy job search was performed, and the results do not establish permission or a working search interface. Check each provider's current terms and robots policy before configuring it.

For an installed package, enable Apify support with `pip install 'autopilot-jobhunt[apify]'`. The `apify-client` package is also included in the repository's `requirements.txt`. Apify requires its own token when the source is enabled.

History keeps numeric scores for evaluated jobs, including those below the threshold or ineligible under the language policy. Notifications still include only jobs marked worth applying to. Jobs screened out by deterministic filters are recorded as not selected without inventing a score.

A 26 November 2026 read of [HelloWork's robots policy](https://www.hellowork.com/robots.txt) showed its search path disallowed for general crawlers. No live JobSpy HelloWork search was run. This check does not assess the terms of the other JobSpy providers.

The installed TinyFish 0.11.0 and Apify client 3.5.1 method signatures were checked without credentials on 26 November 2026. Apify runs must report `SUCCEEDED`; a failed, unknown, malformed, or incomplete dataset is reported as failed or uncertain, while usable partial jobs are retained. Credentialed provider access remains unverified.

OpeningsMCP company-search queries without an explicit page read the first page on each scan and one saved continuation page when available. Their cursor advances only after results and seen state are saved, then resets after the last page. Other queries fetch one configured page; if the response reports additional pages or a next cursor, the source is marked uncertain. Configure further queries only where the provider's interface and terms permit.

The Himalayas integration reads the latest feed page (up to 20 jobs) on every scan and, when a continuation exists, one additional page from the saved cursor. The cursor advances only after results and seen state are saved, and resets when the feed ends. Until all pages are read, the scan records an uncertain outcome instead of claiming the full feed was searched. JobSpy similarly reports uncertainty when its configured result limit is reached. Returned jobs are still processed.
