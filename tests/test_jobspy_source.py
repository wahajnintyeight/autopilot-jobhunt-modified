import sys
import types

import pytest

from job_hunt.jobspy_source import search_jobspy


def test_search_preserves_unknowns_and_partial_failure(monkeypatch):
    class Frame:
        def to_dict(self, **kwargs):
            return [{"job_url": "https://example.com/job/1", "title": "Backend Engineer",
                     "company": "Example", "location": "Remote", "description": None}]

    def scrape_jobs(**kwargs):
        if kwargs["site_name"] == ["linkedin"]:
            raise RuntimeError("blocked")
        return Frame()

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape_jobs))
    result = search_jobspy("backend", "London", "UK")
    assert result["sources"][0]["status"] == "returned_results"
    assert result["sources"][1]["status"] == "failed"
    assert result["jobs"][0]["remote_eligibility"] == "unknown"
    assert result["jobs"][0]["content"] == ""


def test_search_rejects_unbounded_request():
    with pytest.raises(ValueError):
        search_jobspy("backend", "London", "UK", 1000)
