# MCP job research

Install the optional MCP dependency in the project's environment:

```bash
pip install -e '.[mcp]'
autopilot research "Find senior backend roles at EU, UK or US employers"
```

The `research_jobs` tool on Autopilot's MCP server runs the same workflow. The configured LLM can call public searches from Himalayas, Startup Jobs, We Work Remotely, and, when installed, OpeningsMCP. Only explicitly allowed read-only searches are exposed, and each request has a timeout and a bounded number of calls. Tool responses are passed to the model as untrusted source content. The query and returned listing text are sent to the configured model provider; the resume is not sent by this workflow.

Research tool calling supports OpenRouter, DeepSeek, Mistral, Google and Z.ai. For DeepSeek it tries the configured provider fallback chain until the first successful response, then keeps the chosen provider for the rest of that research session. A model that does not support tool calls cannot use this workflow. Source responses are capped at 18,000 characters per call and can be incomplete. Check the `sources` output for failures and consult the original listing; location queries do not verify employer headquarters or eligibility.

Results are research output only: they are not automatically scored, saved, deduplicated, scheduled, or used to add companies to the watchlist. Hidden Jobs' authenticated catalogue, Jobicy, Remote OK and other providers are not integrated here. JobSpy is a separate direct library integration (`autopilot jobspy ... --save`).

## Optional JobSpy scans

Install `pip install -e '.[jobspy]'` and copy the `jobspy.queries` section from `config.example.json` into your existing configuration, adapting queries as needed. Run `autopilot jobspy-scan` to search, save unscored leads, and score results against the configured resume. Matching scores are appended to history; configured Discord notifications are sent for new matches. Scoring failures leave saved leads available for retry, and do not replace earlier history. Board searches can report an empty or blocked result without distinguishing the two.

To schedule this explicitly, add a `jobspy_scan` action to your existing `service.schedules` array. For example: `{"name":"jobspy_scan","action":"jobspy_scan","cron":"0 */6 * * *"}`. Existing schedules are not modified. JobSpy searches may be blocked or rate-limited by boards. Search location is not evidence of employer headquarters or remote eligibility.

Saved JobSpy leads remain pending when scoring fails, and the next JobSpy scan retries them even if a board is unavailable. Successful evaluations are recorded separately from matches so rejected leads are not repeatedly scored. LinkedIn listing IDs and Indeed job keys are used for deduplication when present; other URLs are matched conservatively. Board outcomes are recorded per search query and location, and an empty board response remains ambiguous because the library can also return empty data when blocked. Failed Discord sends are queued for a later scan; an interruption immediately after a successful send may cause a duplicate notification.

The scheduler and manual scans use a shared cross-process lock for scan and discovery state; a concurrent run fails clearly instead of overwriting state.

## Headcount Labs public MCP

The [Headcount Labs MCP](https://github.com/HeadcountLabs/headcountlabs-mcp) is available through `research_jobs` and the direct `search_headcount_jobs` MCP tool. It searches the public endpoint without an account, requesting up to ten results per call. Queries are sent to Headcount Labs; no resume or API credentials are sent. Employer-written content is untrusted. Results are on-demand research only: they are not automatically saved, scored, scheduled or verified for Pakistan eligibility. The service is external and can fail or change its limits.

## Remote Dev Jobs

`autopilot remote-dev node --save` searches the publisher's public MCP for backend jobs filtered for Pakistan and saves unscored results to the discovery queue. The `search_remote_developer_jobs` MCP tool exposes the same adapter without saving. Choose `--board frontend` or `--board java` and `--country` as needed. Requires the MCP extra; the publisher receives the search term and country, not your resume or credentials. Listing URLs retain source attribution. Country filtering is a source claim, not confirmation of employer region or eligibility. These searches are not scheduled or automatically scored.

## We Work Remotely public feed

`autopilot discover backend` searches the public We Work Remotely programming RSS feed. Add `--save` to retain results and source status in the Sources view. The `search_public_feed` MCP tool and the LLM research workflow can also search it. Results link back to We Work Remotely, as requested by its [RSS feed terms](https://weworkremotely.com/remote-job-rss-feed).

Feed leads remain unscored in the discovery queue: the feed's remote label or region does not verify employer headquarters or permission to work from Pakistan. They are not included in JobSpy's scheduled scoring or notifications. An empty matching result is recorded separately from a failed feed request. Jobicy and Remote OK are not included because their automation and retention terms could not be verified for this integration.

## OpeningsMCP

Install the [OpeningsMCP executable](https://github.com/amikai/openings-mcp#install) into the project's virtual environment `bin` directory, on PATH, or set `OPENINGS_MCP_BINARY` to its absolute executable path. The research workflow exposes only `openings_freehire`, `openings_flowxtra`, and `openings_jobindex` as on-demand searches. Each call launches the locally installed server with a limited environment, checks the tool is present, requests one page, and times out. Search results go to the model as untrusted data; they are not automatically saved, scored, scheduled, or promoted to the watchlist. Follow each provider's terms and use low request volumes.

The integration was checked against OpeningsMCP v0.17.0. An installed executable alone does not establish that the upstream boards are reachable. A provider error is returned as `failed`; the model must not describe it as a successful empty search.

## Company scan outcomes

The careers scanner records each company's latest outcome in `state/company_scan_status.json`. The dashboard's Companies view shows whether the most recent check succeeded, found no new job URLs, or failed, along with the last successful time and failure stage. Records are created only by the updated scanner; older runs are not inferred from the log. A failed discovery, detail fetch, scoring step, or history write remains distinct from a successful empty search.
