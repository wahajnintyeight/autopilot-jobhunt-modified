import json

import pytest

from job_hunt import openings_discovery as openings
from job_hunt import scanner


def test_openings_normalization_and_invalid_response():
    payload = {"data": [{"url": "https://jobs.example/1", "title": "Backend Engineer", "company_name": "Acme", "location": "Berlin", "description": "APIs"}]}
    job = openings.normalize_openings(payload, "amazon_search_jobs")[0]
    assert job["source_url"] == job["url"] and job["company"] == "Acme" and job["region"] == "Unknown"
    assert openings.normalize_openings({"data": {"data": []}}, "x") == []
    with pytest.raises(ValueError):
        openings.normalize_openings({"data": None}, "x")


def test_openings_preserves_provider_location_list():
    payload = {"data": [{"url": "https://jobs.example/1", "title": "Engineer", "locations": ["Berlin", "Remote, US"]}]}
    job = openings.normalize_openings(payload, "meta_search_jobs")[0]
    assert job["location"] == "Berlin, Remote, US" and job["region"] == "Unknown"


@pytest.mark.parametrize(("tool", "company"), [
    ("amazon_search_jobs", "Amazon"), ("apple_search_jobs", "Apple"),
    ("meta_search_jobs", "Meta"), ("tsmc_search_jobs", "TSMC"),
    ("google_search_jobs", "Unknown company"),
])
def test_dedicated_source_supplies_employer_only_when_unambiguous(tool, company):
    payload = {"data": [{"url": "https://jobs.example/1", "title": "Engineer"}]}
    assert openings.normalize_openings(payload, tool)[0]["company"] == company


def test_apple_total_marks_first_page_uncertain():
    assert openings._has_more_results({"page": 1, "total": 4205}, "apple_search_jobs")
    assert not openings._has_more_results({"page": 211, "total": 4205}, "apple_search_jobs")


@pytest.mark.parametrize(("tool", "payload", "arguments"), [
    ("amazon_search_jobs", {"data": [{}] * 10, "total": 40}, {"offset": 10}),
    ("meta_search_jobs", {"data": [{}] * 10, "total": 40}, {}),
    ("tsmc_search_jobs", {"data": [{}] * 10, "total": 11}, {}),
    ("mynavi_search_jobs", {"data": [{}] * 50, "total": 51}, {}),
    ("google_search_jobs", {"data": [{}] * 20}, {}),
    ("linkedin_search_jobs", {"data": [{}] * 10}, {}),
    ("cake_search_jobs", {"current_page": 1, "total_pages": 2}, {}),
    ("104_search_jobs", {"metadata": {"pagination": {"currentPage": 1, "lastPage": 2}}}, {}),
])
def test_provider_pagination_is_not_reported_as_complete(tool, payload, arguments):
    assert openings._has_more_results(payload, tool, arguments)


@pytest.mark.parametrize(("tool", "payload", "company", "location"), [
    ("104_search_jobs", {"data": [{"url": "https://example.com/1", "jobName": "Engineer", "companyName": "Acme", "jobAddrNoDesc": "Taipei"}]}, "Acme", "Taipei"),
    ("jobindex_search_jobs", {"results": [{"url": "https://example.com/1", "headline": "Engineer", "company": {"name": "Acme"}, "area": "Copenhagen"}]}, "Acme", "Copenhagen"),
])
def test_provider_specific_fields_are_normalized(tool, payload, company, location):
    job = openings.normalize_openings(payload, tool)[0]
    assert (job["title"], job["company"], job["location"]) == ("Engineer", company, location)


@pytest.mark.parametrize("detail", [
    {"about": "Build APIs", "qualifications": "Python"},
    {"responsibilities": "Build APIs", "qualifications": "Python"},
    {"jobDescription": "Build APIs", "minimum_qualifications": ["Python"]},
])
def test_provider_detail_fields_are_available_for_scoring(detail):
    content = openings._detail_content(detail)
    assert "Build APIs" in content and "Python" in content


def test_openings_partial_failure_and_retry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(url, tool, arguments):
        if tool == "flowxtra_search_jobs":
            raise RuntimeError("blocked")
        return {"data": [{"url": "https://jobs.example/1", "title": "Backend Engineer", "company_name": "Acme", "location": "Remote", "description": "Build APIs"}]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**job, "score": 90} for job in jobs])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}, {"tool": "flowxtra_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    openings.run_openings_scan(cfg)
    statuses = json.loads((tmp_path / "state/source_status.json").read_text())
    statuses = [s for s in statuses if s["source"] not in {"scoring", "pending"}]
    assert [s["status"] for s in statuses] == ["success", "failed"]
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1
    assert not any("No new matches" in msg for msg in messages)
    assert any("openings:amazon_search_jobs" in msg for msg in messages)
    openings.run_openings_scan(cfg)
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1


def test_complete_duplicate_replaces_incomplete_openings_result(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"url": "https://jobs.example/1", "title": "Backend Engineer", "company": "Acme"}
    async def request(url, tool, arguments):
        return {"data": [row, {**row, "description": "Build APIs"}]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**job, "score": 90} for job in jobs])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}}
    assert openings.run_openings_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["content"] == "Build APIs" and history[0]["score"] == 90
    outcome = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == "openings:amazon_search_jobs")
    assert outcome["status"] == "success"


def test_openings_rejects_non_search_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "apply_to_job"}]}, "candidate": {"resume_path": "resume.md"}}
    with pytest.raises(ValueError, match="search tools"):
        openings.run_openings_scan(cfg)


def test_openings_auth_failure_is_distinct():
    assert openings._failure_status(RuntimeError("401 Unauthorized")) == "authentication_required"
    assert openings._failure_status(ExceptionGroup("request", [RuntimeError("authentication required")])) == "authentication_required"
    assert openings._failure_status(RuntimeError("connection refused")) == "unavailable"
    assert openings._failure_status(ExceptionGroup("request", [ConnectionError("offline")])) == "unavailable"
    assert openings._failure_status(RuntimeError("403 Forbidden")) == "failed"


def test_company_search_retrieves_details_and_preserves_company(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(url, tool, arguments):
        if tool == "get_job_detail_by_company":
            assert arguments == {"company": "Stripe", "job_id": "1"}
            return {"description": "Build APIs"}
        return {"data": [{"job_id": "1", "url": "https://stripe.com/jobs/1", "title": "Backend Engineer"}]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**job, "score": 90} for job in jobs])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "search_jobs_by_company", "arguments": {"company": "Stripe"}}]}, "candidate": {"resume_path": "resume.md"}}
    openings.run_openings_scan(cfg)
    saved = json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]
    assert saved["company"] == "Stripe" and saved["content"] == "Build APIs"


def test_saved_openings_job_retries_when_search_returns_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    gone = {"value": False}
    async def request(*args):
        return {"data": [] if gone["value"] else [{"url": "https://example.com/jobs/1", "title": "Backend Engineer", "company_name": "Acme", "description": "Build APIs"}]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}}
    openings.run_openings_scan(cfg)
    gone["value"] = True
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    openings.run_openings_scan(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


@pytest.mark.parametrize("new_description", ["", "Updated APIs"])
def test_openings_retry_uses_saved_description_for_thinner_result(tmp_path, monkeypatch, new_description):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"url": "https://example.com/jobs/1?utm_source=old", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    async def request(*args):
        return {"data": [row.copy()]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}}
    assert not openings.run_openings_scan(cfg)
    row.update(url="https://example.com/jobs/1?utm_source=new", description=new_description)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    assert openings.run_openings_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["content"] == (new_description or "Build APIs") and history[0]["score"] == 90


@pytest.mark.parametrize(("tool", "row", "expected"), [
    ("linkedin_search_jobs", {"id": "123"}, ("linkedin_get_job_detail", {"job_id": "123"})),
    ("indeed_search_jobs", {"key": "abc", "country": "Taiwan"}, ("indeed_get_job_detail", {"job_key": "abc", "country": "Taiwan"})),
    ("jobindex_search_jobs", {"tid": "x"}, ("jobindex_get_job_detail", {"tid": "x"})),
    ("cake_search_jobs", {"path": "/jobs/x"}, ("cake_get_job_detail", {"path": "/jobs/x"})),
    ("104_search_jobs", {"jobCode": "abc"}, ("104_get_job_detail", {"job_code": "abc"})),
])
def test_provider_detail_arguments(tool, row, expected):
    assert openings._detail_query(tool, row, {}) == expected


def test_indeed_detail_without_country_stays_pending():
    assert openings._detail_query("indeed_search_jobs", {"key": "abc"}, {}) is None


def test_missing_detail_retries_from_history_if_search_is_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    first = {"value": True}
    async def request(url, tool, arguments):
        if tool.endswith("get_job_detail"):
            if first["value"]:
                raise RuntimeError("temporarily blocked")
            return {"description": "Build APIs"}
        return {"data": [{"id": "1", "url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme"}] if first["value"] else []}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "linkedin_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}}
    openings.run_openings_scan(cfg)
    assert not scanner.load_state()["seen_urls"]
    first["value"] = False
    openings.run_openings_scan(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


@pytest.mark.parametrize("tool", sorted(openings.ALLOWED_TOOLS))
def test_each_search_adapter_rejects_malformed_results(tool):
    with pytest.raises(ValueError, match="job list"):
        openings.normalize_openings({"data": None}, tool)
    with pytest.raises(RuntimeError, match="source URL"):
        openings.normalize_openings({"data": [{"title": "Engineer"}]}, tool)


@pytest.mark.parametrize(("tool", "row", "arguments", "detail"), [
    ("search_jobs_by_company", {"job_id": "1"}, {"company": "Acme"}, ("get_job_detail_by_company", {"company": "Acme", "job_id": "1"})),
    ("amazon_search_jobs", {"id": "1"}, {}, ("amazon_get_job_detail", {"job_id": "1"})),
    ("apple_search_jobs", {"job_id": "1"}, {}, ("apple_get_job_detail", {"job_id": "1"})),
    ("google_search_jobs", {"id": "1"}, {}, ("google_get_job_detail", {"job_id": "1"})),
    ("meta_search_jobs", {"job_id": "1"}, {}, ("meta_get_job_detail", {"job_id": "1"})),
    ("tsmc_search_jobs", {"id": "1"}, {}, ("tsmc_get_job_detail", {"job_id": "1"})),
    ("flowxtra_search_jobs", {"job_id": "1"}, {}, ("flowxtra_get_job_detail", {"job_id": "1"})),
    ("freehire_search_jobs", {"public_slug": "1"}, {}, ("freehire_get_job_detail", {"job_id": "1"})),
    ("linkedin_search_jobs", {"id": "1"}, {}, ("linkedin_get_job_detail", {"job_id": "1"})),
    ("indeed_search_jobs", {"key": "1", "country": "Taiwan"}, {}, ("indeed_get_job_detail", {"job_key": "1", "country": "Taiwan"})),
    ("jobindex_search_jobs", {"tid": "1"}, {}, ("jobindex_get_job_detail", {"tid": "1"})),
    ("104_search_jobs", {"jobCode": "1"}, {}, ("104_get_job_detail", {"job_code": "1"})),
    ("cake_search_jobs", {"path": "1"}, {}, ("cake_get_job_detail", {"path": "1"})),
    ("mynavi_search_jobs", {"id": "1"}, {}, ("mynavi_get_job_detail", {"job_id": "1"})),
])
def test_each_search_adapter_normalizes_valid_listing(tool, row, arguments, detail):
    row.update(url="https://example.com/jobs/1", title="Engineer")
    job = openings.normalize_openings({"results" if tool == "jobindex_search_jobs" else "data": [row]}, tool, arguments)[0]
    assert job["url"] == job["source_url"] == row["url"]
    assert job["source"] == f"openings:{tool}" and job["region"] == "Unknown"
    assert job["detail_query"] == detail


def test_malformed_openings_result_preserves_valid_jobs_and_reports_uncertainty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(url, tool, arguments):
        return {"data": [{"url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}, {"title": "Missing URL"}]}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**jobs[0], "score": 90}])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}}
    assert openings.run_openings_scan(cfg) is False
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    outcomes = json.loads((tmp_path / "state/source_status.json").read_text())
    assert next(item for item in outcomes if item["source"] == "openings:amazon_search_jobs")["status"] == "uncertain"


@pytest.mark.parametrize("rows", [[], [{"url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}]])
def test_provider_error_with_results_is_not_empty_success(tmp_path, monkeypatch, rows):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(*args):
        return {"data": rows, "error": "blocked"}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**job, "score": 90} for job in jobs])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert not openings.run_openings_scan(cfg)
    outcome = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == "openings:amazon_search_jobs")
    assert outcome["status"] == "failed" and "blocked" in outcome["detail"]
    assert not any("No new matches" in msg for msg in messages)
    if rows:
        assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


def test_openings_more_pages_are_uncertain_and_never_report_empty_match(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(*args):
        return {"data": [], "page": 1, "total_pages": 2}
    monkeypatch.setattr(openings, "_request", request)
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "amazon_search_jobs"}]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert openings.run_openings_scan(cfg) is False
    outcome = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == "openings:amazon_search_jobs")
    assert outcome["status"] == "uncertain" and "pages" in outcome["detail"]
    assert not any("No new matches" in msg for msg in messages)


@pytest.mark.parametrize(("tool", "pagination"), [
    ("apple_search_jobs", {"page": 1, "total": 21}),
    ("amazon_search_jobs", {"offset": 0, "total": 2}),
    ("meta_search_jobs", {"total": 2}),
    ("cake_search_jobs", {"current_page": 1, "total_pages": 2}),
    ("104_search_jobs", {"metadata": {"pagination": {"currentPage": 1, "lastPage": 2}}}),
])
def test_provider_pagination_prevents_false_no_matches(tmp_path, monkeypatch, tool, pagination):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    async def request(*args):
        return {"data": [{"url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}], **pagination}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, cfg: [{**jobs[0], "score": 20}])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": tool}]}, "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert not openings.run_openings_scan(cfg)
    outcome = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == f"openings:{tool}")
    assert outcome["status"] == "uncertain"
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 20
    assert not any("No new matches" in msg for msg in messages)


def test_openings_company_cursor_keeps_fresh_page_and_progresses(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    calls = []
    async def request(url, tool, arguments):
        page = arguments.get("page", 1)
        calls.append(page)
        return {"data": [{"url": f"https://stripe.com/jobs/{page}", "title": "Backend Engineer", "company": "Stripe", "description": "Build APIs"}], "page": page, "total_pages": 2}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**job, "score": 90} for job in jobs])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "search_jobs_by_company", "arguments": {"company": "Stripe"}}]}, "candidate": {"resume_path": "resume.md"}}
    assert openings.run_openings_scan(cfg) is False
    assert openings.run_openings_scan(cfg) is True
    assert calls == [1, 1, 2]
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 2
    assert all(value is None for value in json.loads((tmp_path / "state/openings_cursors.json").read_text()).values())


def test_openings_failed_continuation_keeps_fresh_results_and_cursor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    (tmp_path / "state").mkdir()
    key = 'search_jobs_by_company:{"company": "Stripe"}'
    cursor_file = tmp_path / "state/openings_cursors.json"
    cursor_file.write_text(json.dumps({key: 2}))
    async def request(url, tool, arguments):
        if arguments.get("page") == 2:
            raise RuntimeError("unavailable")
        return {"data": [{"url": "https://stripe.com/jobs/1", "title": "Backend Engineer", "company": "Stripe", "description": "Build APIs"}], "page": 1, "total_pages": 2}
    monkeypatch.setattr(openings, "_request", request)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"openings_mcp": {"enabled": True, "queries": [{"tool": "search_jobs_by_company", "arguments": {"company": "Stripe"}}]}, "candidate": {"resume_path": "resume.md"}}
    assert openings.run_openings_scan(cfg) is False
    assert json.loads(cursor_file.read_text())[key] == 2
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    status = next(item for item in json.loads((tmp_path / "state/source_status.json").read_text()) if item["source"] == "openings:search_jobs_by_company")
    assert status["status"] == "failed"
