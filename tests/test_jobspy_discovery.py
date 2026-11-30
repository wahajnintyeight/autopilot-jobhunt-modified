import json
import sys
import types

import pytest

from job_hunt import jobspy_discovery as discovery
from job_hunt import scanner


class Frame:
    def __init__(self, rows, attrs):
        self.rows, self.attrs = rows, attrs

    def to_dict(self, orient):
        assert orient == "records"
        return self.rows


def test_jobspy_partial_failure_duplicate_retry_and_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123?utm_source=one", "title": "Backend Engineer", "company": "Acme", "location": "Remote", "description": "Build APIs"}
    duplicate = {**row, "job_url": "https://example.com/jobs/123?utm_source=two"}
    calls = []
    failed = {"value": True}

    def scrape_jobs(site_name, **kwargs):
        site = site_name[0]
        calls.append(site)
        if site == "indeed" and failed["value"]:
            return Frame([], {"errors": {"indeed": "blocked"}, "warnings": {}})
        return Frame([row, duplicate], {"errors": {}, "warnings": {}})

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape_jobs))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**j, "score": 90} for j in jobs])
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"jobspy": {"enabled": True, "sources": ["linkedin", "indeed"], "search_terms": ["backend"]},
           "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    assert discovery.run_jobspy_scan(cfg) is False
    statuses = json.loads(discovery.SOURCE_STATUS_FILE.read_text())
    statuses = [s for s in statuses if s["source"] not in {"scoring", "pending"}]
    assert [s["status"] for s in statuses] == ["success", "failed"]
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1
    assert any("incomplete" in msg for msg in messages)
    failed["value"] = False
    assert discovery.run_jobspy_scan(cfg) is True
    assert calls == ["linkedin", "indeed", "linkedin", "indeed"]
    assert len(json.loads(scanner.JOB_HISTORY_FILE.read_text())) == 1
    assert all(s["status"] == "success" for s in json.loads(discovery.SOURCE_STATUS_FILE.read_text()))


def test_discovered_company_reaches_review_and_explicit_approval(tmp_path, monkeypatch):
    from job_hunt import company_candidates, ui_server
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    watchlist = tmp_path / "companies.json"
    watchlist.write_text(json.dumps([{"name": "Acmex", "careers_url": "https://acmex.example/jobs"}]))
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", watchlist)
    row = {"job_url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "location": "Berlin", "company_addresses": "London", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    assert discovery.run_jobspy_scan(cfg)
    candidate = company_candidates.list_candidates(json.loads(watchlist.read_text()))[0]
    assert candidate["duplicate_hints"] == ["Acmex"]
    assert candidate["listings"][0]["listing_location"] == "Berlin"
    assert candidate["employer_location"]["value"] == "London"
    assert len(json.loads(watchlist.read_text())) == 1
    company_candidates.verify_candidate(candidate["id"], "https://acme.example/careers", lambda url: ("Acme careers", "Acme jobs"))
    ui_server._approve_candidate({"id": candidate["id"]})
    saved = json.loads(watchlist.read_text())
    assert [company["name"] for company in saved] == ["Acmex", "Acme"]
    assert saved[1]["location"] == "London" and saved[1]["region"] == "Unclassified"


def test_unknown_source_outcome_is_not_reported_as_empty_success(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([], {})))
    messages = []
    monkeypatch.setattr(scanner, "send_telegram", lambda t, c, msg: messages.append(msg) or True)
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["engineer"]},
           "candidate": {"resume_path": "resume.md"}, "telegram": {"token": "token", "chat_id": "chat"}}
    discovery.run_jobspy_scan(cfg)
    assert json.loads(discovery.SOURCE_STATUS_FILE.read_text())[0]["status"] == "uncertain"
    assert not any("No new matches" in msg for msg in messages)


def test_jobspy_passes_configured_indeed_country(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    calls = []
    def scrape_jobs(**kwargs):
        calls.append(kwargs)
        return Frame([], {"errors": {}, "warnings": {}})
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape_jobs))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["engineer"], "location": "Berlin", "country_indeed": "germany"}, "candidate": {"resume_path": "resume.md"}}
    assert discovery.run_jobspy_scan(cfg)
    assert calls[0]["location"] == "Berlin" and calls[0]["country_indeed"] == "germany"


def test_jobspy_scoring_failure_retries_job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    assert row["job_url"] not in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["url"] == row["job_url"]
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    discovery.run_jobspy_scan(cfg)
    assert row["job_url"] in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


def test_damaged_status_does_not_discard_discovered_jobs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    (tmp_path / "state").mkdir()
    status = tmp_path / "state/source_status.json"
    status.write_text("[null]")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    with pytest.raises(ValueError, match="Invalid source status"):
        discovery.run_jobspy_scan(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert row["job_url"] not in scanner.load_state()["seen_urls"]
    assert status.read_text() == "[null]"


def test_retry_keeps_new_description_when_scoring_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": ""}
    rows = [row]
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame(rows, {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    assert not discovery.run_jobspy_scan(cfg)
    row["description"] = "Build APIs"
    assert not discovery.run_jobspy_scan(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["content"] == "Build APIs"
    rows.clear()
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    assert discovery.run_jobspy_scan(cfg)
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90


@pytest.mark.parametrize("new_description", ["", "Updated APIs"])
def test_retry_uses_saved_description_when_new_listing_is_thinner(tmp_path, monkeypatch, new_description):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123?utm_source=old", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    assert not discovery.run_jobspy_scan(cfg)
    row.update(job_url="https://example.com/jobs/123?utm_source=new", description=new_description)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    assert discovery.run_jobspy_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["content"] == (new_description or "Build APIs") and history[0]["score"] == 90


def test_source_status_updates_preserve_other_sources(tmp_path, monkeypatch):
    from job_hunt.scanner_storage import update_source_status
    monkeypatch.chdir(tmp_path)
    update_source_status([{"source": "tinyfish", "query": "Acme", "status": "success"}])
    update_source_status([{"source": "jobspy:indeed", "query": "backend", "status": "failed"}])
    update_source_status([{"source": "tinyfish", "query": "Acme", "status": "failed"}])
    status = json.loads((tmp_path / "state/source_status.json").read_text())
    assert {(entry["source"], entry["status"]) for entry in status} == {("tinyfish", "failed"), ("jobspy:indeed", "failed")}


def test_malformed_jobspy_row_is_uncertain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([{"title": "Backend"}], {"errors": {}, "warnings": {}})))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    status = json.loads(discovery.SOURCE_STATUS_FILE.read_text())[0]
    assert status["status"] == "uncertain" and "lacked" in status["detail"]


def test_jobspy_missing_description_is_saved_and_retryable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(AssertionError("incomplete job scored")))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    assert row["job_url"] not in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["url"] == row["job_url"]
    assert json.loads(discovery.SOURCE_STATUS_FILE.read_text())[0]["status"] == "uncertain"


def test_installed_jobspy_interface_and_employer_evidence(tmp_path, monkeypatch):
    import logging

    import pytest
    jobspy = pytest.importorskip("jobspy")
    from jobspy.model import JobPost, Location, Site
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    class FakeScraper:
        error = None
        warnings = []
        log = logging.getLogger("jobspy-fixture")
        def scrape(self, inputs):
            assert inputs.fetch_description
            return [JobPost(job_url="https://example.com/jobs/1", title="Backend Engineer", company="Acme", location=Location(city="Berlin", country="Germany"), description="Build APIs", company_addresses="London", company_url_direct="https://acme.example")]
    monkeypatch.setitem(jobspy.SCRAPER_MAPPING, Site.INDEED, FakeScraper)
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    job = json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]
    assert job["location"] == "Berlin, Germany"
    leads = json.loads((tmp_path / "state/company_candidates.json").read_text())
    lead = next(iter(leads.values()))
    assert lead["employer_location"] == {"value": "London", "source_url": job["url"]}


def test_duplicate_with_description_completes_an_earlier_incomplete_job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    def scrape_jobs(site_name, **kwargs):
        return Frame([{"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs" if site_name[0] == "linkedin" else ""}], {"errors": {}, "warnings": {}})
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape_jobs))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed", "linkedin"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["score"] == 90
    assert history[0]["url"] in scanner.load_state()["seen_urls"]


def test_resolved_duplicate_reports_one_successful_job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": ""}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row, {**row, "description": "Build APIs"}], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    assert discovery.run_jobspy_scan(cfg)
    outcome = next(item for item in json.loads(discovery.SOURCE_STATUS_FILE.read_text()) if item["source"] == "jobspy:indeed")
    assert outcome["status"] == "success" and outcome["count"] == 1


def test_end_to_end_scoring_partial_failure_retry_and_duplicates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("Build APIs")
    first = {"job_url": "https://example.com/jobs/123?utm_source=a", "title": "Backend Engineer", "company": "Acme", "location": "Berlin", "description": "English-language API development"}
    second = {"job_url": "https://example.com/jobs/456", "title": "Backend Engineer", "company": "Beta", "location": "Paris", "description": "English-language API development"}
    failed = {"value": True}
    def scrape(site_name, **kwargs):
        if site_name[0] == "indeed" and failed["value"]:
            return Frame([], {"errors": {"indeed": "blocked"}, "warnings": {}})
        rows = [first, {**first, "job_url": "https://example.com/jobs/123?utm_source=b"}]
        if site_name[0] == "indeed":
            rows.append(second)
        return Frame(rows, {"errors": {}, "warnings": {}})
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape))
    monkeypatch.setattr(scanner, "chat_with_llm", lambda *args, **kwargs: json.dumps([{"job_number": 1, "score": 90, "title": "Backend Engineer", "english_working_language": True, "other_language_required": False, "worth_applying": True, "reason": "Relevant"}]))
    cfg = {"jobspy": {"enabled": True, "sources": ["linkedin", "indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert len(history) == 1 and history[0]["score"] == 90
    failed["value"] = False
    discovery.run_jobspy_scan(cfg)
    history = json.loads(scanner.JOB_HISTORY_FILE.read_text())
    assert {job["company"] for job in history} == {"Acme", "Beta"}
    assert all(job["score"] == 90 for job in history)
    assert len(scanner.load_state()["seen_urls"]) == 2


def test_saved_unscored_job_retries_when_source_no_longer_returns_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/123", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    later = {"value": False}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([] if later["value"] else [row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    discovery.run_jobspy_scan(cfg)
    assert row["job_url"] not in scanner.load_state()["seen_urls"]
    assert next(item for item in json.loads(discovery.SOURCE_STATUS_FILE.read_text()) if item["source"] == "pending")["status"] == "uncertain"
    later["value"] = True
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    discovery.run_jobspy_scan(cfg)
    assert row["job_url"] in scanner.load_state()["seen_urls"]
    assert json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]["score"] == 90
    assert next(item for item in json.loads(discovery.SOURCE_STATUS_FILE.read_text()) if item["source"] == "pending")["status"] == "success"


def test_retry_filtered_job_is_marked_processed_in_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"]}, "candidate": {"resume_path": "resume.md"}}
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: (_ for _ in ()).throw(RuntimeError("quota")))
    discovery.run_jobspy_scan(cfg)
    monkeypatch.setattr(scanner, "score_jobs", lambda *args: [])
    discovery.run_jobspy_scan(cfg)
    job = json.loads(scanner.JOB_HISTORY_FILE.read_text())[0]
    assert job["evaluation_status"] == "not_selected"
    assert job["url"] in scanner.load_state()["seen_urls"]
    assert next(item for item in json.loads(discovery.SOURCE_STATUS_FILE.read_text()) if item["source"] == "pending")["count"] == 0


def test_jobspy_result_cap_is_uncertain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume.md").write_text("resume")
    row = {"job_url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Acme", "description": "Build APIs"}
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kwargs: Frame([row], {"errors": {}, "warnings": {}})))
    monkeypatch.setattr(scanner, "score_jobs", lambda jobs, resume, config: [{**jobs[0], "score": 90}])
    cfg = {"jobspy": {"enabled": True, "sources": ["indeed"], "search_terms": ["backend"], "results_wanted": 1}, "candidate": {"resume_path": "resume.md"}}
    assert discovery.run_jobspy_scan(cfg) is False
    outcome = next(item for item in json.loads(discovery.SOURCE_STATUS_FILE.read_text()) if item["source"] == "jobspy:indeed")
    assert outcome["status"] == "uncertain" and "limit" in outcome["detail"]
