import json

import pytest

from job_hunt.discovery_store import save_jobspy_results


def test_merges_leads_and_preserves_them_after_failure(tmp_path):
    companies = tmp_path / "companies.json"
    companies.write_text(json.dumps([{"name": "Acme"}]))
    state = tmp_path / "state"
    job = {"url": "https://example.com/jobs/1", "company": "Acme", "source": "jobspy_indeed"}
    save_jobspy_results({"jobs": [job], "sources": [{"source": "indeed", "status": "returned_results", "count": 1}]}, state, companies)
    save_jobspy_results({"jobs": [job], "sources": [{"source": "indeed", "status": "failed", "error": "blocked"}]}, state, companies)
    data = json.loads((state / "discovery.json").read_text())
    assert len(data["jobs"]) == 1
    assert data["candidates"][0]["status"] == "possible_match"
    assert data["candidates"][0]["verification"] == "not verified"
    assert data["sources"][0]["status"] == "failed"


def test_corrupt_state_is_not_overwritten(tmp_path):
    path = tmp_path / "discovery.json"
    path.write_text("broken")
    with pytest.raises(json.JSONDecodeError):
        save_jobspy_results({"jobs": []}, tmp_path, tmp_path / "missing.json")
    assert path.read_text() == "broken"


def test_board_identifiers_deduplicate_tracking_urls(tmp_path):
    results = {"jobs": [{"url": "https://www.linkedin.com/jobs/view/backend-engineer-12345/?trackingId=a", "company": "Acme"}, {"url": "https://linkedin.com/jobs/view/12345?trackingId=b", "company": "Acme"}], "sources": []}
    save_jobspy_results(results, tmp_path, tmp_path / "absent.json")
    assert len(json.loads((tmp_path / "discovery.json").read_text())["jobs"]) == 1


def test_source_results_keep_each_query(tmp_path):
    sources = [{"source": "indeed", "query": "backend", "location": "UK", "status": "failed"}, {"source": "indeed", "query": "php", "location": "UK", "status": "returned_results"}]
    save_jobspy_results({"jobs": [], "sources": sources}, tmp_path, tmp_path / "absent.json")
    assert len(json.loads((tmp_path / "discovery.json").read_text())["sources"]) == 2
