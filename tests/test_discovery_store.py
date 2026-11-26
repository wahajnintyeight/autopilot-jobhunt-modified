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
