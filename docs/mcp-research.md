# MCP job research

Install the optional MCP dependency in the project's environment:

```bash
pip install -e '.[mcp]'
autopilot research "Find senior backend roles at EU, UK or US employers"
```

The `research_jobs` tool on Autopilot's MCP server runs the same workflow. The configured LLM can call the public `search_jobs` tools at Himalayas and Startup Jobs. Only those read-only tools are exposed, and each request has a timeout and a bounded number of calls. Tool responses are passed to the model as untrusted source content. The query and returned listing text are sent to the configured model provider; the resume is not sent by this workflow.

Research tool calling currently supports OpenRouter and DeepSeek, using the configured primary model and API key. It does not use the normal provider fallback chain. A model that does not support tool calls cannot use this workflow. Source responses are capped at 18,000 characters per call and can be incomplete. Check the `sources` output for failures and consult the original listing; location queries do not verify employer headquarters or eligibility.

Results are research output only: they are not automatically scored, saved, deduplicated, scheduled, or used to add companies to the watchlist. OpeningsMCP, Hidden Jobs' authenticated catalogue, public-feed adapters and other providers are not integrated here. JobSpy is a separate direct library integration (`autopilot jobspy ... --save`).

## Optional JobSpy scans

Install `pip install -e '.[jobspy]'` and copy the `jobspy.queries` section from `config.example.json` into your existing configuration, adapting queries as needed. Run `autopilot jobspy-scan` to search, save unscored leads, and score results against the configured resume. Matching scores are appended to history; configured Discord notifications are sent for new matches. Scoring failures leave saved leads available for retry, and do not replace earlier history. Board searches can report an empty or blocked result without distinguishing the two.

To schedule this explicitly, add a `jobspy_scan` action to your existing `service.schedules` array. For example: `{"name":"jobspy_scan","action":"jobspy_scan","cron":"0 */6 * * *"}`. Existing schedules are not modified. JobSpy searches may be blocked or rate-limited by boards. Search location is not evidence of employer headquarters or remote eligibility.
