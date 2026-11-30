import json

import pytest

from job_hunt import company_candidates as candidates
from job_hunt import ui_server


def test_candidate_review_requires_verified_page_and_preserves_watchlist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    companies = tmp_path / "companies.json"
    companies.write_text(json.dumps([{"name": "Acmex", "careers_url": "https://acmex.example/jobs"}]))
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", companies)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1", "location": "Berlin", "source": "jobspy:indeed", "title": "Backend"}])
    item = candidates.list_candidates(json.loads(companies.read_text()))[0]
    assert item["duplicate_hints"] == ["Acmex"]
    assert item["employer_location"] is None
    assert item["listings"][0]["listing_location"] == "Berlin"
    with pytest.raises(ValueError, match="Verify"):
        ui_server._approve_candidate({"id": item["id"]})
    with pytest.raises(ValueError, match="did not identify"):
        candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Careers", "different employer"))
    assert len(json.loads(companies.read_text())) == 1
    candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Acme careers", "Acme jobs"))
    added = ui_server._approve_candidate({"id": item["id"]})
    assert added["name"] == "Acme"
    saved = json.loads(companies.read_text())
    assert len(saved) == 2 and saved[0]["name"] == "Acmex"
    assert saved[1]["location"] == "Location not specified" and saved[1]["region"] == "Unclassified"
    with pytest.raises(FileExistsError):
        ui_server._approve_candidate({"id": item["id"]})


def test_candidate_verification_rejects_unrelated_or_private_urls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    for url in ("https://other.example/careers", "http://127.0.0.1/jobs", "https://acme.internal/jobs"):
        with pytest.raises(ValueError):
            candidates.verify_candidate(item["id"], url, lambda _: ("Acme", "Acme"))


def test_candidate_search_returns_hints_without_adding(tmp_path, monkeypatch):
    import types

    from job_hunt import main
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    class Search:
        def query(self, query, language):
            assert '"Acme"' in query and language == "en"
            return types.SimpleNamespace(results=[types.SimpleNamespace(url="https://acme.example/careers")])
    import tinyfish
    monkeypatch.setattr(tinyfish, "TinyFish", lambda **kwargs: types.SimpleNamespace(search=Search()))
    monkeypatch.setattr(main, "load_config", lambda **kwargs: {"tinyfish_api_key": "key"})
    result = ui_server._find_candidate_pages({"id": item["id"]})
    assert result["urls"] == ["https://acme.example/careers"]
    assert not (tmp_path / "companies.json").exists()


def test_invalid_watchlist_is_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "companies.json"
    path.write_text("{invalid")
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", path)
    with pytest.raises(ValueError, match="preserved"):
        ui_server._add_company({"name": "Acme", "careers_url": "https://acme.example/careers"})
    assert path.read_text() == "{invalid"


def test_failed_recheck_clears_prior_verification(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Acme careers", "Acme"))
    with pytest.raises(ValueError, match="did not identify"):
        candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Unavailable", "No jobs"))
    with pytest.raises(ValueError, match="Verify"):
        candidates.verified_candidate(item["id"])


def test_missing_tinyfish_key_is_reported_as_validation_error(tmp_path, monkeypatch):
    from job_hunt import main
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    candidate = candidates.list_candidates([])[0]
    monkeypatch.setattr(main, "load_config", lambda **kwargs: {"tinyfish_api_key": "YOUR_TINYFISH_API_KEY"})
    with pytest.raises(ValueError, match="Configure TinyFish"):
        ui_server._find_candidate_pages({"id": candidate["id"]})


def test_dashboard_reports_invalid_state_without_overwriting_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    history = state / "job_history.json"
    history.write_text("{invalid")
    monkeypatch.setattr(ui_server, "STATE_DIR", state)
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")
    dashboard = ui_server.build_dashboard()
    assert any(item["source"] == "local state" and item["status"] == "failed" for item in dashboard["source_outcomes"])
    assert history.read_text() == "{invalid"


@pytest.mark.parametrize("damaged", ['{"bad": null}', '{"bad": {"id": "bad", "name": "Acme", "listings": [null]}}'])
def test_dashboard_reports_malformed_candidate_file_without_overwriting(tmp_path, monkeypatch, damaged):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    path = state / "company_candidates.json"
    path.write_text(damaged)
    monkeypatch.setattr(ui_server, "STATE_DIR", state)
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")
    dashboard = ui_server.build_dashboard()
    assert dashboard["candidates"] == []
    assert any(item["source"] == "local state" and item["status"] == "failed" for item in dashboard["source_outcomes"])
    assert path.read_text() == damaged


def test_candidate_rejects_unrelated_site_even_if_path_mentions_company(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    for url in ("https://unrelated.example/acme/jobs", "https://boards.greenhouse.io.unrelated.example/acme/jobs"):
        with pytest.raises(ValueError, match="does not identify"):
            candidates.verify_candidate(item["id"], url, lambda _: ("Acme jobs", "Acme careers"))
    checked = candidates.verify_candidate(item["id"], "https://boards.greenhouse.io/acme", lambda _: ("Acme careers", "Jobs at Acme"))
    assert checked["verification"]["url"] == "https://boards.greenhouse.io/acme"


def test_candidate_rejects_lookalike_employer_domains_and_ats_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    for url in ("https://notacme.example/careers", "https://acme.attacker.example/careers", "https://boards.greenhouse.io/notacme"):
        with pytest.raises(ValueError, match="does not identify"):
            candidates.verify_candidate(item["id"], url, lambda _: ("Acme careers", "Acme jobs"))
    checked = candidates.verify_candidate(item["id"], "https://careers.acme.co.uk/jobs", lambda _: ("Acme careers", "Acme jobs"))
    assert checked["verification"]["url"] == "https://careers.acme.co.uk/jobs"


def test_future_verification_is_not_accepted(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    monkeypatch.chdir(tmp_path)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Acme", "Acme careers"))
    path = tmp_path / "state/company_candidates.json"
    data = json.loads(path.read_text())
    data[item["id"]]["verification"]["checked_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="invalid"):
        candidates.verified_candidate(item["id"])


def test_approval_rejects_incomplete_saved_verification(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    companies = tmp_path / "companies.json"
    companies.write_text("[]")
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", companies)
    candidates.record_candidates([{"company": "Acme", "url": "https://board.example/jobs/1"}])
    item = candidates.list_candidates([])[0]
    candidates.verify_candidate(item["id"], "https://acme.example/careers", lambda url: ("Acme", "Acme jobs"))
    path = tmp_path / "state/company_candidates.json"
    data = json.loads(path.read_text())
    del data[item["id"]]["verification"]["url"]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Invalid verification"):
        ui_server._approve_candidate({"id": item["id"]})
    assert json.loads(companies.read_text()) == []


@pytest.mark.parametrize("filename", ["source_status.json", "seen_jobs.json"])
def test_dashboard_exposes_damaged_status_or_seen_state(tmp_path, monkeypatch, filename):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    damaged = state / filename
    damaged.write_text("{invalid")
    monkeypatch.setattr(ui_server, "STATE_DIR", state)
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")
    dashboard = ui_server.build_dashboard()
    assert any(item["source"] == "local state" and filename in item["detail"] for item in dashboard["source_outcomes"])
    assert damaged.read_text() == "{invalid"


@pytest.mark.parametrize("filename", ["config.json", "companies.json"])
def test_dashboard_exposes_invalid_project_json(tmp_path, monkeypatch, filename):
    monkeypatch.chdir(tmp_path)
    damaged = tmp_path / filename
    damaged.write_text("{invalid")
    monkeypatch.setattr(ui_server, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")
    dashboard = ui_server.build_dashboard()
    assert any(item["source"] == "local state" and filename in item["detail"] for item in dashboard["source_outcomes"])
    assert damaged.read_text() == "{invalid"


def test_dashboard_reports_invalid_source_status_entry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    status = state / "source_status.json"
    status.write_text('[null, {"source": "JobSpy", "status": "success"}]')
    monkeypatch.setattr(ui_server, "STATE_DIR", state)
    monkeypatch.setattr(ui_server, "COMPANIES_FILE", tmp_path / "companies.json")
    monkeypatch.setattr(ui_server, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(ui_server, "LOG_FILE", tmp_path / "scan.log")
    outcomes = ui_server.build_dashboard()["source_outcomes"]
    assert any(item["source"] == "JobSpy" for item in outcomes)
    assert any(item["source"] == "local state" and "Invalid entry" in item["detail"] for item in outcomes)
    assert json.loads(status.read_text())[0] is None


def test_dashboard_treats_malformed_saved_eligibility_as_unknown():
    job = ui_server._job_for_ui({"location_evidence": "Germany", "timezone_evidence": [None],
                                 "sponsorship_evidence": {"value": "yes"}, "employer_region_evidence": 5})
    assert job["location_evidence"] == job["timezone_evidence"] == []
    assert job["sponsorship_evidence"] == job["employer_region_evidence"] == ""
