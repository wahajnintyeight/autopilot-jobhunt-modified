import pytest
from job_hunt import scanner


def test_incomplete_model_result_raises_in_strict_mode(monkeypatch):
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: "[]")
    jobs = [{"company": "Acme", "location": "UK", "title": "Backend Engineer", "url": "u"}]
    with pytest.raises(RuntimeError):
        scanner.score_jobs(jobs, "resume", {"_raise_scoring_errors": True})


def test_scoring_finds_json_after_bracketed_explanation_and_retries_invalid(monkeypatch):
    import json
    jobs = [{"company": "Acme", "location": "UK", "title": "Backend Engineer", "url": "u"}]
    result = [{"job_number": 1, "score": 80, "title": "Backend Engineer", "reason": "fit", "worth_applying": True}]
    responses = iter(["not valid JSON", "[analysis] example [wrong] " + json.dumps(result)])
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *a, **k: next(responses))
    assert scanner.score_jobs(jobs, "resume", {"_raise_scoring_errors": True})[0]["score"] == 80


def test_failed_publish_does_not_mark_jobs_seen(monkeypatch):
    def fail(*args):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(scanner, "score_jobs", fail)
    seen = set()
    errors = []
    jobs = [{"url": "https://example.com/jobs/1", "title": "Backend Engineer"}]
    result = scanner._score_and_publish_jobs(jobs, "resume", {}, source_label="test", seen_urls=seen, errors=errors)
    assert result == [] and not seen and errors


def test_apify_fetch_error_preserves_previous_scan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    scanner.LAST_SCAN_FILE.parent.mkdir()
    scanner.LAST_SCAN_FILE.write_text('[{"url":"previous"}]')
    def fail(*args):
        raise RuntimeError("source unavailable")
    monkeypatch.setattr(scanner, "fetch_apify_linkedin_jobs", fail)
    sent = []
    monkeypatch.setattr(scanner, "send_telegram", lambda *args: sent.append(args[-1]) or True)
    scanner.run_apify_scan({"apify_linkedin": {"enabled": True}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "x", "chat_id": "x"}})
    assert scanner.LAST_SCAN_FILE.read_text() == '[{"url":"previous"}]'
    assert sent and all("No new matches" not in message for message in sent)


def test_corrupt_history_does_not_mark_job_seen(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "state").mkdir()
    scanner.JOB_HISTORY_FILE.write_text("corrupt")
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [dict(jobs[0], score=90)])
    seen, errors = set(), []
    scanner._score_and_publish_jobs([{"url": "https://example.com/jobs/1"}], "resume", {}, source_label="test", seen_urls=seen, errors=errors)
    assert not seen and errors
    assert scanner.JOB_HISTORY_FILE.read_text() == "corrupt"


def test_failed_careers_fetch_is_not_a_successful_empty_search(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(scanner.time, "sleep", lambda *_: None)
    monkeypatch.setattr(scanner, "_fetch_with_ratelimit", lambda *args, **kwargs: None)
    tf = SimpleNamespace(search=SimpleNamespace(query=lambda *a, **kw: SimpleNamespace(results=[])))
    company = {"name": "Acme", "careers_url": "https://example.com/careers", "search_domain": "example.com", "location": "UK", "region": "UK"}
    with pytest.raises(RuntimeError, match="incomplete"):
        scanner.discover_job_urls(tf, company, set(), {})


def test_incomplete_careers_fetch_retains_search_results(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(scanner.time, "sleep", lambda *_: None)
    monkeypatch.setattr(scanner, "_fetch_with_ratelimit", lambda *a, **k: None)
    tf = SimpleNamespace(search=SimpleNamespace(query=lambda *a, **kw: SimpleNamespace(
        results=[SimpleNamespace(url="https://example.com/jobs/backend-engineer")])))
    company = {"name": "Acme", "careers_url": "https://example.com/careers", "search_domain": "example.com", "location": "UK", "region": "UK"}
    with pytest.raises(scanner.IncompleteDiscovery) as error:
        scanner.discover_job_urls(tf, company, set(), {})
    assert error.value.jobs[0]["url"] == "https://example.com/jobs/backend-engineer"


def test_remote_exception_only_applies_to_explicit_remote_location():
    config = {"candidate": {"excluded_locations": ["Pakistan", "India"], "remote_location_exceptions": ["Pakistan"]}}
    base = {"title": "Backend Engineer", "location": "Remote - Pakistan"}
    assert scanner._job_matches_candidate_filters(base, config)
    assert not scanner._job_matches_candidate_filters({**base, "location": "Karachi, Pakistan"}, config)
    assert not scanner._job_matches_candidate_filters({**base, "location": "Hybrid remote, Pakistan"}, config)
    assert not scanner._job_matches_candidate_filters({**base, "location": "Remote - India"}, config)
    assert "Remote-location exceptions" in scanner._build_candidate_profile(config)


def test_daily_fetch_allowance_stops_retry_immediately(monkeypatch):
    import httpx
    from tinyfish import RateLimitError
    from types import SimpleNamespace
    request = httpx.Request('POST', 'https://example.com')
    response = httpx.Response(429, request=request, json={'error': {'code': 'RATE_LIMIT_EXCEEDED', 'details': {'reason': 'free_allowance_exhausted'}}})
    calls = []
    def fetch(*args, **kwargs):
        calls.append(1)
        raise RateLimitError('quota reached', response=response)
    monkeypatch.setattr(scanner.time, 'sleep', lambda *_: pytest.fail('daily exhaustion must not sleep and retry'))
    with pytest.raises(scanner.DailyAllowanceExhausted):
        scanner._fetch_with_ratelimit(SimpleNamespace(fetch=SimpleNamespace(get_contents=fetch)), ['https://example.com'])
    assert len(calls) == 1


def test_daily_allowance_aborts_remaining_companies_without_empty_alert(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'resume.md').write_text('resume')
    monkeypatch.setattr(scanner, 'TinyFish', lambda **kwargs: object())
    checked = []
    def discover(tf, company, seen, config):
        checked.append(company['name'])
        raise scanner.DailyAllowanceExhausted('daily allowance exhausted')
    monkeypatch.setattr(scanner, 'discover_job_urls', discover)
    messages = []
    monkeypatch.setattr(scanner, 'send_telegram', lambda *args: messages.append(args[-1]) or True)
    previous = '[{"url":"previous"}]'
    scanner.LAST_SCAN_FILE.parent.mkdir()
    scanner.LAST_SCAN_FILE.write_text(previous)
    config = {'tinyfish_api_key':'key', 'candidate':{'resume_path':'resume.md'}, 'telegram':{'token':'t','chat_id':'c'}, 'scan_seed':1}
    companies = [{'name':name,'careers_url':f'https://{name}.example/careers','search_domain':f'{name}.example','location':'UK','region':'UK'} for name in ('one','two')]
    scanner.run_scan(config, companies)
    assert len(checked) == 1
    assert scanner.LAST_SCAN_FILE.read_text() == previous
    assert messages and all('No new matches today' not in message for message in messages)
